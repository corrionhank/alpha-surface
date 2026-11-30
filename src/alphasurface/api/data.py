"""What the API reads: stored history topped up through the gateway (collector.feed), live
tastytrade data when connected, and the collector's state. Each read is cached briefly so a
dashboard polling every few seconds does not multiply provider calls.

Without tastytrade, SPY, QQQ and DIA still get implied vol: their Cboe vol index (VIX, VXN, VXD)
from stored Yahoo closes, ranked against its own year, and for SPY a term curve from VIX9D, VIX,
VIX3M and VIX6M.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import os
import threading
import time
from collections.abc import Callable
from typing import Any

import pandas as pd

from alphasurface import clock
from alphasurface.collector import feed
from alphasurface.config import load_config
from alphasurface.storage import reference, schema
from alphasurface.symbols import display, to_store, to_tasty

log = logging.getLogger(__name__)
config = load_config()
NY = clock.NY

VOL_INDEX = {"SPY": "^VIX", "QQQ": "^VXN", "DIA": "^VXD"}  # Yahoo has no RVX history for IWM
SPY_TERM = [("^VIX9D", 9), ("^VIX", 30), ("^VIX3M", 93), ("^VIX6M", 186)]
STORE_EVERY = pd.Timedelta(minutes=5)  # a chain viewed in the app is stored at most this often
PRIOR_WINDOW = pd.Timedelta(days=4)  # "a week ago" must have been pulled within this of it


def option_names() -> list[str]:
    """The names the collector records option data for (config/universe.yaml), in its order."""
    from alphasurface.collector import universe as un

    try:
        uni = un.load(config)
    except Exception:
        log.warning("could not read the universe", exc_info=True)
        return []
    return uni.option_names if uni.from_file else []


def instrument_symbols() -> list[str]:
    """Every instrument in the universe file, in its order: the names the Charts page offers."""
    from alphasurface.collector import universe as un

    try:
        return list(un.load(config).symbols)
    except Exception:
        log.warning("could not read the universe", exc_info=True)
        return []


def fresh(at, now: pd.Timestamp | None = None) -> bool:
    """A pull is current if it was made after the previous session opened: Friday's metrics
    still count on Monday morning, last week's do not."""
    if at is None or pd.isna(at):
        return False
    return pd.Timestamp(at) >= clock.sessions_back(2, now)


def ttl(seconds: float) -> Callable:
    """Cache a function's result per argument tuple for `seconds`. Errors are not cached."""

    def wrap(fn: Callable) -> Callable:
        hits: dict[tuple, tuple[float, Any]] = {}
        lock = threading.Lock()

        @functools.wraps(fn)
        def inner(*args):
            now = time.monotonic()
            with lock:
                hit = hits.get(args)
                if hit and now - hit[0] < seconds:
                    return hit[1]
            value = fn(*args)
            with lock:
                hits[args] = (now, value)
            return value

        inner.cache_clear = hits.clear  # type: ignore[attr-defined]
        return inner

    return wrap


# --- The store -------------------------------------------------------------------------------

_conn = None
_conn_lock = threading.Lock()
_views_at = 0.0


def cursor():
    """A cursor on one shared in-memory connection, views re-globbed at most every 30 s so new
    collector files appear. In-memory: no file lock against a running collector."""
    global _conn, _views_at
    with _conn_lock:
        if _conn is None:
            _conn = schema.connect(config, persistent=False)
            _views_at = time.monotonic()
        elif time.monotonic() - _views_at > 30:
            schema.ensure_views(_conn, config)
            _views_at = time.monotonic()
        c = _conn.cursor()
    c.execute("SET TimeZone='UTC'")
    return c


@ttl(300)
def closes(symbol: str) -> pd.Series:
    """Daily closes by New York date, stored history topped up from Yahoo and written through
    (a symbol never seen is backfilled once, written on a thread)."""
    df = feed.daily(to_store(symbol), config=config, background=True)
    if df.empty:
        return pd.Series(dtype=float)
    s = pd.Series(df["close"].to_numpy(float), index=df["ts"].dt.tz_convert(NY).dt.date)
    return s[~s.index.duplicated(keep="last")]


BAR_COLUMNS = ["open", "high", "low", "close", "volume"]


@ttl(300)
def bars(symbol: str) -> pd.DataFrame:
    """Daily bars by New York date, from the same stored series as closes()."""
    df = feed.daily(to_store(symbol), config=config, background=True)
    if df.empty:
        return pd.DataFrame(columns=BAR_COLUMNS, dtype=float)
    out = df[BAR_COLUMNS].astype(float)
    out.index = df["ts"].dt.tz_convert(NY).dt.date
    return out[~out.index.duplicated(keep="last")]


@ttl(15)
def quotes(symbols: tuple[str, ...]) -> dict[str, dict]:
    return feed.quotes(list(symbols))


# --- Implied vol -----------------------------------------------------------------------------


@ttl(60)
def metrics(symbols: tuple[str, ...]) -> pd.DataFrame:
    """Latest tastytrade metrics per symbol, pulled live (and stored) when older than 15 min."""
    return feed.latest_metrics(list(symbols), config=config)


def _read(table: str, symbols: list[str], extra: str = "", params: list | None = None):
    marks = ", ".join("?" * len(symbols))
    try:
        return reference.read(
            table,
            config,
            where=f"WHERE symbol IN ({marks}) {extra}",
            params=[*symbols, *(params or [])],
        )
    except Exception:
        log.warning("could not read %s", table, exc_info=True)
        return pd.DataFrame()


@ttl(60)
def term(symbol: str, lag_days: int = 0) -> tuple[pd.DataFrame, pd.Timestamp | str | None]:
    """Per-expiry IV from the latest current tastytrade pull, or with lag_days from the latest
    pull in the few days before midnight lag_days ago, and when it was collected. For SPY without
    one, the VIX curve as constant-maturity points."""
    sym = to_tasty(symbol)
    before = None
    if lag_days:
        before = pd.Timestamp.now(tz=NY).normalize() - pd.Timedelta(days=lag_days - 1)
        extra, params = (
            "AND collected_at < ? AND collected_at >= ?",
            [before, before - PRIOR_WINDOW],
        )
    else:
        extra, params = "", []
    df = _read("iv_term", [sym], extra, params)
    if not df.empty:
        df = df[df["collected_at"] == df["collected_at"].max()]
        at = pd.Timestamp(df["collected_at"].iloc[0])
        if lag_days or fresh(at):
            return df[["expiry", "iv"]].reset_index(drop=True), at
    if display(symbol) == "SPY":
        return _vix_term(before)
    return pd.DataFrame(columns=["expiry", "iv"]), None


def _vix_term(before: pd.Timestamp | None) -> tuple[pd.DataFrame, str | None]:
    """VIX9D, VIX, VIX3M and VIX6M as constant maturities, each placed at today plus its tenor
    so a curve from a week ago lines up tenor by tenor. Returns the curve and its close date."""
    today = pd.Timestamp.now(tz=NY).tz_localize(None).normalize()
    pts, day = [], None
    for sym, days in SPY_TERM:
        s = closes(sym)
        if before is not None:
            s = s[s.index < before.tz_convert(NY).date()]
        if s.empty:
            continue
        day = day or s.index[-1]
        expiry = (today + pd.Timedelta(days=days)).strftime("%Y-%m-%d")
        pts.append({"expiry": expiry, "iv": float(s.iloc[-1]) / 100})
    return pd.DataFrame(pts, columns=["expiry", "iv"]), (day.isoformat() if day else None)


def index_iv(symbol: str) -> dict:
    """IV, rank and percentile from the name's Cboe vol index, for when tastytrade has none."""
    idx = VOL_INDEX.get(display(symbol))
    if idx is None:
        return {}
    s = closes(idx) / 100
    if s.empty:
        return {}
    year = s.tail(252)
    now = float(s.iloc[-1])
    lo, hi = float(year.min()), float(year.max())
    return {
        "iv": now,
        "iv_rank": (now - lo) / (hi - lo) if hi > lo else math.nan,
        "iv_percentile": float((year.iloc[:-1] < now).mean()),
        "iv_source": f"{display(idx)} close {s.index[-1]}",
        "asof": s.index[-1].isoformat(),  # a close date, not an instant
    }


@ttl(300)
def iv_history(symbol: str) -> pd.Series:
    """Daily 30-day IV by New York date, decimal: the last stored tastytrade IVx of each day,
    then the backfilled underlying candles' implied vol, then the Cboe vol index."""
    parts = []
    m = _read("market_metrics", [to_tasty(symbol)])
    if not m.empty:
        m = m.dropna(subset=["ivx"])
        days = pd.to_datetime(m["collected_at"], utc=True).dt.tz_convert(NY).dt.normalize()
        days -= pd.to_timedelta((days.dt.weekday - 4).clip(lower=0), unit="D")  # weekend: Friday
        parts.append(
            pd.Series(m["ivx"].to_numpy(float), index=days.dt.date).groupby(level=0).last()
        )
    try:
        c = (
            cursor()
            .execute(
                "SELECT ts, imp_volatility FROM candles WHERE symbol = ? AND interval = '1d' "
                "AND imp_volatility > 0 ORDER BY ts",
                [display(symbol)],
            )
            .df()
        )
    except Exception:
        c = pd.DataFrame()
    if not c.empty:
        iv = c["imp_volatility"].astype(float)
        iv = iv.where(iv < 3, iv / 100)  # dxfeed sends a decimal; a percent would read as > 3
        parts.append(pd.Series(iv.to_numpy(), index=c["ts"].dt.tz_convert(NY).dt.date))
    idx = VOL_INDEX.get(display(symbol))
    if idx:
        parts.append(closes(idx) / 100)
    if not parts:
        return pd.Series(dtype=float)
    out = parts[0]
    for p in parts[1:]:
        out = out.combine_first(p)
    return out.sort_index()


def rate() -> tuple[float, str]:
    try:
        return _rate()
    except Exception:
        return 0.04, "default"


@ttl(3600)
def _rate() -> tuple[float, str]:
    return feed.risk_free_rate(config=config)


# --- Chains ----------------------------------------------------------------------------------

_stored_at: dict[tuple[str, str, str], pd.Timestamp] = {}


def source() -> str:
    from alphasurface.collector import chains

    return chains.live_source()


@ttl(3600)
def expiries(symbol: str) -> list[str]:
    today = pd.Timestamp.now(tz=NY).strftime("%Y-%m-%d")
    try:
        listed = feed.expirations(source(), to_store(symbol))
    except Exception:
        log.warning("no expiries for %s", symbol, exc_info=True)
        listed = []
    if not listed:
        listed = _stored_expiries(symbol)
    return [e for e in listed if e >= today]


def _stored_expiries(symbol: str) -> list[str]:
    try:
        rows = (
            cursor()
            .execute(
                "SELECT DISTINCT expiry FROM option_chain WHERE symbol = ? "
                "AND collected_at > now() - INTERVAL 7 DAY ORDER BY expiry",
                [to_store(symbol)],
            )
            .fetchall()
        )
    except Exception:
        return []
    return [r[0] for r in rows]


@ttl(60)
def chain(symbol: str, expiry: str) -> tuple[pd.DataFrame, str, bool]:
    """One expiry's quotes: a live pull when a provider answers (stored at most every 5 min),
    else the latest stored pull. Returns the frame, its source and whether it came from the
    store."""
    src = source()
    key = (src, to_store(symbol), expiry)
    now = pd.Timestamp.now(tz="UTC")
    try:
        store = now - _stored_at.get(key, pd.Timestamp(0, tz="UTC")) >= STORE_EVERY
        frame = feed.chain(src, to_store(symbol), [expiry], config=config, store=store)
        if store:
            _stored_at[key] = now
        if not frame.empty:
            return frame, src, False
    except Exception:
        log.warning("live %s chain for %s %s unavailable", src, symbol, expiry, exc_info=True)
    stored = (
        cursor()
        .execute(
            "SELECT * FROM option_chain WHERE symbol = ? AND expiry = ? "
            "QUALIFY collected_at = max(collected_at) OVER ()",
            [to_store(symbol), expiry],
        )
        .df()
    )
    if stored.empty:
        return stored, src, True
    stored = stored.rename(columns={"collected_at": "ts"})
    return stored, str(stored["source"].iloc[0]), True


# --- Collector -------------------------------------------------------------------------------


def day_schedule(now: pd.Timestamp | None = None) -> dict:
    """The collection day as the services run it: today's when the market trades today, else the
    next trading day's. Every time is UTC; the page draws them on a New York day."""
    from alphasurface.collector import recorder as rc
    from alphasurface.collector import universe as un
    from alphasurface.collector.service import POST_CLOSE, PRE_OPEN, Schedule

    now = now or pd.Timestamp.now(tz="UTC")
    uni = un.load(config)
    section = un.settings(config, uni)
    sched = Schedule.from_config(section)
    session = clock.session(now)
    trading_today = session is not None
    if session is None:
        nxt = clock.next_open(now)
        session = clock.session(nxt) if nxt is not None else None
    if session is None:
        return {}
    open_, close = session
    day = close.tz_convert(NY).normalize()

    def at(hhmm: str) -> pd.Timestamp:
        hh, mm = (int(x) for x in hhmm.split(":"))
        return (day + pd.Timedelta(hours=hh, minutes=mm)).tz_convert("UTC")

    win = rc.window(uni, rc.Settings.from_config(section), section, open_)
    metrics_at = max(at(sched.metrics_at), close + pd.Timedelta(minutes=5))
    futures = clock.session(open_, "future") is not None and bool(uni.futures)
    midnight = day.tz_convert("UTC")
    end_of_day = (day + pd.Timedelta(days=1)).tz_convert("UTC")
    off = (open_ - PRE_OPEN, close + POST_CLOSE)
    return {
        "date": day.strftime("%Y-%m-%d"),
        "today": trading_today,
        "day_start": midnight,
        "day_end": end_of_day,
        "open": open_,
        "close": close,
        "ramp": win.ramp if win else None,
        "record_start": win.start if win else None,
        "record_end": win.end if win else None,
        "eod": win.eod if win else None,
        "metrics": metrics_at,
        "futures": at(sched.futures_at) if futures else None,
        "plan": midnight,
        "backfill": [[midnight, off[0]], [off[1], end_of_day]],
        "collector_off": list(off),
    }


def _job_groups(state) -> list[dict]:
    groups = {
        "underlying": "Underlying candles, 1m to 1d",
        ("listed", "1d"): "Option daily candles",
        ("listed", "1m"): "Option 1-minute candles",
        "future": "Futures candles, 1m and 1d",
        "expired": "Expired option candles",
    }
    out: dict[str, dict] = {}
    for j in state.jobs.values():
        key = groups.get(j.kind) or groups.get((j.kind, j.interval)) or f"{j.kind} {j.interval}"
        g = out.setdefault(
            key,
            {
                "label": key,
                "jobs": 0,
                "done": 0,
                "pending": 0,
                "retrying": 0,
                "failed": 0,
                "contracts": 0,
            },
        )
        g["jobs"] += 1
        if j.status in ("done", "closed", "missed", "unsupported"):
            g["done"] += 1
        elif j.status == "failed":
            g["failed"] += 1
        else:
            g["pending"] += 1
            g["retrying"] += bool(j.error)
        g["contracts"] += j.contracts
    order = list(groups.values())
    return sorted(
        out.values(), key=lambda g: order.index(g["label"]) if g["label"] in order else 99
    )


def collector_state() -> dict:
    from dataclasses import asdict

    from alphasurface.collector import universe as un
    from alphasurface.collector.history import Settings, State
    from alphasurface.collector.service import Schedule

    uni = un.load(config)
    section = un.settings(config, uni)
    recorder: dict = {}
    try:
        recorder = json.loads((config.data_dir / "collector" / "recorder.json").read_text())
    except (OSError, ValueError):
        recorder = {}
    walk: dict = {}
    try:
        walk = json.loads((config.data_dir / "collector" / "eod-walk.json").read_text())
        walk.pop("chunks", None)
    except (OSError, ValueError):
        walk = {}

    try:
        state = State.at(config)
    except Exception as exc:  # a half-written file is replaced atomically, so this is rare
        return {"error": f"{type(exc).__name__}: {exc}"}
    jobs = sorted(state.jobs.values(), key=lambda j: j.updated or "", reverse=True)
    per_symbol: dict[str, dict] = {}
    for j in state.jobs.values():
        p = per_symbol.setdefault(j.symbol, {"jobs": 0, "finished": 0, "rows": 0, "through": ""})
        p["jobs"] += 1
        p["finished"] += j.status in ("done", "closed")
        p["rows"] += j.rows
        if j.kind == "underlying":
            p["through"] = j.through
    import shutil

    try:
        usage = shutil.disk_usage(config.data_dir)
        disk = {"total": usage.total, "used": usage.used, "free": usage.free}
    except OSError:
        disk = {}
    try:
        schedule = day_schedule()
    except Exception:
        log.warning("could not lay out the collection day", exc_info=True)
        schedule = {}
    return {
        "settings": {
            "schedule": asdict(Schedule.from_config(section)),
            "backfill": asdict(Settings.from_config(section)),
            "universe": len(uni.instruments),
            "option_names": len(uni.option_names),
        },
        "day": schedule,
        "disk": disk,
        "jobs": _job_groups(state),
        "recorder": {
            "service": recorder.get("service", {}),
            "settings": recorder.get("settings", {}),
            "session": recorder.get("session") or {},
            "plan": recorder.get("plan"),
            "days": recorder.get("days", []),
        },
        "eod_walk": walk,
        "service": state.service,
        "tasks": state.tasks,
        "probe": state.probe,
        "cap": state.cap,
        "planned": state.planned,
        "summary": state.summary(),
        "symbols": per_symbol,
        "recent": [
            {
                k: getattr(j, k)
                for k in ("key", "status", "through", "rows", "contracts", "error", "updated")
            }
            for j in jobs[:25]
        ],
        "failed": [
            {"key": j.key, "error": j.error, "attempts": j.attempts}
            for j in jobs
            if j.status == "failed" or j.error
        ][:25],
    }


STORE_TABLES = {
    "option_quotes_1m": "ts",
    "option_ticks": "received_at",
    "option_chain": "collected_at",
    "candles": "ts",
    "option_contracts": "collected_at",
    "future_contracts": "collected_at",
    "market_metrics": "collected_at",
    "iv_term": "collected_at",
    "instruments": "collected_at",
    "universe_membership": "collected_at",
}


@ttl(300)
def store_stats(full: bool = True) -> list[dict]:
    return table_stats(config.parquet_dir, full)


def table_stats(root, full: bool = True) -> list[dict]:
    """Files and bytes per table the collector writes under `root`; with full, also rows, the
    time span and how many symbols (a scan, so callers cache it)."""
    out = []
    for table, col in STORE_TABLES.items():
        files = list((root / table).rglob("*.parquet")) if (root / table).exists() else []
        row = {"table": table, "files": len(files), "bytes": sum(os.path.getsize(f) for f in files)}
        if not full:
            pass
        elif files and table in ("option_quotes_1m", "option_ticks"):
            # Too large to scan every few minutes: rows from the Parquet footers, the span from
            # the session folders.
            import pyarrow.parquet as pq

            days = sorted({f.parent.name.split("=", 1)[1] for f in files})
            row |= {
                "rows": sum(pq.ParquetFile(f).metadata.num_rows for f in files),
                "first": days[0],
                "last": days[-1],
                "symbols": len({f.parent.parent.name for f in files}),
            }
        elif files:
            glob = str(root / table / "**" / "*.parquet").replace("'", "''")
            try:
                n, lo, hi, names = (
                    cursor()
                    .execute(
                        f"SELECT count(*), min({col}), max({col}), count(DISTINCT symbol) "
                        f"FROM read_parquet('{glob}', union_by_name=true, hive_partitioning=false)"
                    )
                    .fetchone()
                )
                row |= {"rows": n, "first": lo, "last": hi, "symbols": names}
            except Exception:
                log.warning("could not size %s", table, exc_info=True)
        out.append(row)
    return out

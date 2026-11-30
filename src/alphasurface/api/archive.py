"""One name's archive: everything the store holds for it, organized for browsing (the Charts
page). Candles come from the name's own folder (candles/underlying=<U>), the latest copy of each
candle winning as in the candles view; the recorder's minute rows from their session folders;
close snapshots, metrics and the term from their tables, filtered to the name.

    catalog(config, sym)                  what is stored, per dataset: how far back, how much
    candles(config, sym, interval, ...)   bars of the name, a futures contract or an option
    chain(config, sym, day, ...)          one day's chain from the option candles, the close
                                          snapshot or the recorder's minute rows
    vol(config, sym)                      the name's implied vol, realized vol, metrics, term
    minutes(config, sym, day, contract)   one contract's minute rows on one session

Read-only, like everything in the API.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from pathlib import Path

import pandas as pd

from alphasurface.config import Config
from alphasurface.derive.market_state import rolling_vol
from alphasurface.symbols import describe, display, to_tasty

log = logging.getLogger(__name__)

NY = "America/New_York"
INTERVALS = ("1d", "1h", "30m", "15m", "5m", "1m")
LIMIT = 60_000  # candles in one answer; a longer window keeps its newest
LATEST = (
    "QUALIFY row_number() OVER (PARTITION BY symbol, interval, ts ORDER BY collected_at DESC) = 1"
)
OPTION = "kind IN ('call', 'put')"
UNDERLYING = "(kind IS NULL OR kind NOT IN ('call', 'put', 'future'))"

_cache: dict[tuple, tuple[float, object]] = {}
_lock = threading.Lock()


def _cached(key: tuple, seconds: float, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < seconds:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (time.monotonic(), value)
    return value


def _q(sql: str, params: list | None = None) -> pd.DataFrame:
    import duckdb

    with duckdb.connect() as conn:
        conn.execute("SET TimeZone='UTC'")
        return conn.execute(sql, params or []).df()


def _files(folder: Path, pattern: str = "*.parquet") -> str | None:
    if not folder.exists() or not any(folder.glob(pattern)):
        return None
    return str(folder / pattern).replace("'", "''")


def _candles_glob(config: Config, sym: str) -> str | None:
    return _files(config.parquet_dir / "candles" / f"underlying={display(sym).replace('/', '_')}")


def _table_glob(config: Config, table: str) -> str | None:
    root = config.parquet_dir / table
    return _files(root, "**/*.parquet") if root.exists() else None


def _read(glob: str) -> str:
    return f"read_parquet('{glob}', union_by_name=true, hive_partitioning=false)"


def _iso(x) -> str | None:
    if x is None or (isinstance(x, float) and math.isnan(x)) or x is pd.NaT:
        return None
    try:
        return pd.Timestamp(x).isoformat()
    except (TypeError, ValueError):
        return str(x)


def _num(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _ny_date(ts) -> str:
    return pd.Timestamp(ts).tz_convert(NY).strftime("%Y-%m-%d")


# --- The catalog --------------------------------------------------------------------------------


def catalog(config: Config, sym: str) -> dict:
    """What the store holds for one name, dataset by dataset, cached five minutes."""
    return _cached(("catalog", str(config.data_dir), sym), 300, lambda: _catalog(config, sym))


def _catalog(config: Config, sym: str) -> dict:
    from alphasurface.collector import universe as un

    name = display(sym)
    try:
        inst = un.load(config).get(name)
    except Exception:
        inst = None
    out: dict = {
        "symbol": name,
        "name": (inst.description if inst else "") or describe(sym),
        "profile": inst.profile if inst else None,
        "prices": [],
        "iv": [],
        "options": [],
        "expiries": [],
        "futures": [],
        "snapshots": None,
        "minutes": None,
        "metrics": None,
        "term": None,
    }
    g = _candles_glob(config, sym)
    if g:
        df = _q(
            f"""
            WITH d AS (
                SELECT symbol, interval, ts, kind, expiry, imp_volatility
                FROM {_read(g)} {LATEST}
            )
            SELECT interval,
              CASE WHEN {OPTION} THEN 'option' WHEN kind = 'future' THEN 'future'
                   ELSE 'underlying' END AS what,
              count(*) AS n, min(ts) AS lo, max(ts) AS hi, count(DISTINCT symbol) AS symbols,
              count(*) FILTER (WHERE imp_volatility > 0) AS iv_n,
              min(ts) FILTER (WHERE imp_volatility > 0) AS iv_lo,
              max(ts) FILTER (WHERE imp_volatility > 0) AS iv_hi
            FROM d GROUP BY ALL
            """
        )
        order = {i: k for k, i in enumerate(INTERVALS)}
        df = df.sort_values("interval", key=lambda s: s.map(order).fillna(99))
        for r in df.itertuples():
            base = {
                "interval": r.interval,
                "rows": int(r.n),
                "first": _iso(r.lo),
                "last": _iso(r.hi),
            }
            if r.what == "option":
                out["options"].append({**base, "contracts": int(r.symbols), "iv_rows": int(r.iv_n)})
            elif r.what == "future":
                out["prices"].append({**base, "contracts": int(r.symbols)})
            else:
                out["prices"].append(base)
                if r.iv_n:
                    out["iv"].append(
                        {
                            "interval": r.interval,
                            "rows": int(r.iv_n),
                            "first": _iso(r.iv_lo),
                            "last": _iso(r.iv_hi),
                        }
                    )
        if out["options"]:
            e = _q(
                f"""
                SELECT expiry, interval, count(DISTINCT symbol) AS contracts, count(*) AS n,
                       min(ts) AS lo, max(ts) AS hi
                FROM (SELECT symbol, interval, ts, expiry FROM {_read(g)} WHERE {OPTION} {LATEST})
                GROUP BY ALL ORDER BY expiry
                """
            )
            by: dict[str, dict] = {}
            for r in e.itertuples():
                x = by.setdefault(str(r.expiry), {"expiry": str(r.expiry), "contracts": 0})
                x["contracts"] = max(x["contracts"], int(r.contracts))
                x[f"rows_{r.interval}"] = int(r.n)
                x["first"] = min(filter(None, [x.get("first"), _iso(r.lo)]))
                x["last"] = max(filter(None, [x.get("last"), _iso(r.hi)]))
            out["expiries"] = list(by.values())
        if any(p.get("contracts") for p in out["prices"]):
            f = _q(
                f"""
                SELECT symbol, any_value(expiry) AS expiry, interval, count(*) AS n,
                       min(ts) AS lo, max(ts) AS hi
                FROM (SELECT symbol, interval, ts, expiry FROM {_read(g)}
                      WHERE kind = 'future' {LATEST})
                GROUP BY symbol, interval ORDER BY expiry, symbol
                """
            )
            by = {}
            for r in f.itertuples():
                x = by.setdefault(str(r.symbol), {"symbol": str(r.symbol), "expiry": r.expiry})
                x[f"rows_{r.interval}"] = int(r.n)
                x["first"] = min(filter(None, [x.get("first"), _iso(r.lo)]))
                x["last"] = max(filter(None, [x.get("last"), _iso(r.hi)]))
            out["futures"] = list(by.values())
    snaps = _table_glob(config, "option_chain")
    if snaps:
        s = _q(
            f"""
            SELECT count(DISTINCT CAST(collected_at AT TIME ZONE '{NY}' AS DATE)) AS days,
                   min(collected_at) AS lo, max(collected_at) AS hi, count(*) AS n
            FROM {_read(snaps)} WHERE symbol = ?
            """,
            [name],
        )
        if len(s) and int(s["days"].iloc[0]):
            out["snapshots"] = {
                "days": int(s["days"].iloc[0]),
                "rows": int(s["n"].iloc[0]),
                "first": _iso(s["lo"].iloc[0]),
                "last": _iso(s["hi"].iloc[0]),
            }
    days = minute_days(config, sym)
    out["minute_days"] = [d["date"] for d in days]
    if days:
        out["minutes"] = {
            "days": len(days),
            "first": days[0]["date"],
            "last": days[-1]["date"],
            "rows": sum(d["rows"] for d in days),
        }
    for key, table in (("metrics", "market_metrics"), ("term", "iv_term")):
        tg = _table_glob(config, table)
        if not tg:
            continue
        s = _q(
            f"""
            SELECT count(DISTINCT CAST(collected_at AT TIME ZONE '{NY}' AS DATE)) AS days,
                   min(collected_at) AS lo, max(collected_at) AS hi, count(*) AS n
            FROM {_read(tg)} WHERE symbol = ?
            """,
            [to_tasty(sym)],
        )
        if len(s) and int(s["days"].iloc[0]):
            out[key] = {
                "days": int(s["days"].iloc[0]),
                "rows": int(s["n"].iloc[0]),
                "first": _iso(s["lo"].iloc[0]),
                "last": _iso(s["hi"].iloc[0]),
            }
    out["empty"] = not (
        out["prices"] or out["options"] or out["snapshots"] or out["minutes"] or out["metrics"]
    )
    return out


def minute_days(config: Config, sym: str) -> list[dict]:
    """The recorder's sessions for one name: date and rows, from the folders and footers."""
    import pyarrow.parquet as pq

    folder = (
        config.parquet_dir / "option_quotes_1m" / f"underlying={display(sym).replace('/', '_')}"
    )
    out = []
    for day in sorted(folder.glob("date=*")) if folder.exists() else []:
        rows = 0
        for f in day.glob("*.parquet"):
            try:
                rows += pq.ParquetFile(f).metadata.num_rows
            except Exception:
                log.warning("unreadable %s", f, exc_info=True)
        if rows:
            out.append({"date": day.name.split("=", 1)[1], "rows": rows})
    return out


# --- Candles ------------------------------------------------------------------------------------


def candles(
    config: Config,
    sym: str,
    interval: str,
    contract: str | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict:
    """Bars of the name (no contract), or of one option or futures contract, oldest first,
    between start and end (ISO dates or instants; either may be left open). At most LIMIT
    bars: a longer window keeps its newest and says so."""
    if interval not in INTERVALS:
        raise ValueError(f"interval must be one of {', '.join(INTERVALS)}")
    g = _candles_glob(config, sym)
    empty = {"symbol": display(sym), "interval": interval, "contract": contract, "rows": []}
    if g is None:
        return empty | {"truncated": False}
    where, params = ["interval = ?"], [interval]
    if contract:
        where.append("symbol = ?")
        params.append(contract)
    else:
        where.append(UNDERLYING)
    for bound, op in ((start, ">="), (end, "<=")):
        if bound:
            t = pd.Timestamp(bound)
            if t.tzinfo is None:  # a date: the New York day, the end day included whole
                t = t.tz_localize(NY) + (pd.Timedelta(days=1) if op == "<=" else pd.Timedelta(0))
                op = "<" if op == "<=" else op
            where.append(f"ts {op} ?")
            params.append(t.tz_convert("UTC").to_pydatetime())
    df = _q(
        f"""
        SELECT ts, open, high, low, close, volume, vwap, imp_volatility AS iv,
               open_interest AS oi, expiry, strike, kind
        FROM {_read(g)} WHERE {" AND ".join(where)} {LATEST} ORDER BY ts
        """,
        params,
    )
    truncated = len(df) > LIMIT
    if truncated:
        df = df.tail(LIMIT)
    meta = {}
    if contract and len(df):
        meta = {
            "expiry": df["expiry"].iloc[0],
            "strike": _num(df["strike"].iloc[0]),
            "kind": df["kind"].iloc[0],
        }
    rows = [
        {
            "t": _iso(r.ts),
            "o": _num(r.open),
            "h": _num(r.high),
            "l": _num(r.low),
            "c": _num(r.close),
            "v": _num(r.volume),
            "vwap": _num(r.vwap),
            "iv": _num(r.iv) if _num(r.iv) and r.iv > 0 else None,
            "oi": _num(r.oi),
        }
        for r in df.itertuples()
    ]
    return empty | {"rows": rows, "truncated": truncated, **meta}


# --- One day's chain ----------------------------------------------------------------------------


def chain_dates(config: Config, sym: str) -> list[str]:
    """New York dates with daily option candles for the name, oldest first."""

    def build():
        g = _candles_glob(config, sym)
        if g is None:
            return []
        d = _q(
            f"""
            SELECT DISTINCT CAST(ts AT TIME ZONE '{NY}' AS DATE) AS d FROM {_read(g)}
            WHERE {OPTION} AND interval = '1d' ORDER BY d
            """
        )
        return [x.strftime("%Y-%m-%d") for x in pd.to_datetime(d["d"])]

    return _cached(("dates", str(config.data_dir), sym), 300, build)


def chain(
    config: Config,
    sym: str,
    day: str | None = None,
    expiry: str | None = None,
    source: str = "candles",
    minute: str | None = None,
) -> dict:
    """One day's chain for one expiry: strike rows with the call and the put side by side.

    source candles: each contract's daily candle (close, volume, VWAP, implied vol, open
    interest). snapshot: the close snapshot (bid, ask, last, volume, open interest, 15:30 on).
    minute: the recorder's row for each contract at `minute` (HH:MM New York) or the last one
    before it: bid, ask, implied vol and Greeks."""
    name = display(sym)
    dates = chain_dates(config, sym)
    snaps = _snapshot_dates(config, name)
    mins = [d["date"] for d in minute_days(config, sym)]
    pool = {"candles": dates, "snapshot": snaps, "minute": mins}.get(source, [])
    if day is None:
        day = pool[-1] if pool else (dates[-1] if dates else None)
    out: dict = {
        "symbol": name,
        "date": day,
        "source": source,
        "dates": {"candles": dates, "snapshot": snaps, "minute": mins},
        "expiries": [],
        "expiry": None,
        "spot": None,
        "rows": [],
    }
    if day is None:
        return out
    frame = pd.DataFrame()
    if source == "candles":
        g = _candles_glob(config, sym)
        if g:
            frame = _q(
                f"""
                SELECT symbol, expiry, strike, kind, close, volume, vwap, imp_volatility AS iv,
                       open_interest AS oi
                FROM {_read(g)}
                WHERE {OPTION} AND interval = '1d'
                  AND CAST(ts AT TIME ZONE '{NY}' AS DATE) = CAST(? AS DATE) {LATEST}
                """,
                [day],
            )
    elif source == "snapshot":
        sg = _table_glob(config, "option_chain")
        if sg:
            frame = _q(
                f"""
                SELECT expiry, strike, kind, bid, ask, last, volume, open_interest AS oi,
                       underlying AS spot, collected_at
                FROM {_read(sg)}
                WHERE symbol = ? AND CAST(collected_at AT TIME ZONE '{NY}' AS DATE) = CAST(? AS DATE)
                  AND strftime(collected_at AT TIME ZONE '{NY}', '%H:%M') >= '15:30'
                QUALIFY row_number() OVER (PARTITION BY expiry, strike, kind
                                           ORDER BY collected_at DESC) = 1
                """,
                [name, day],
            )
    elif source == "minute":
        folder = (
            config.parquet_dir
            / "option_quotes_1m"
            / f"underlying={name.replace('/', '_')}"
            / f"date={day}"
        )
        mg = _files(folder)
        if mg:
            at = pd.Timestamp(f"{day} {minute or '16:00'}").tz_localize(NY).tz_convert("UTC")
            frame = _q(
                f"""
                SELECT symbol, expiry, strike, kind, bid, ask, iv, delta, gamma, theta, vega,
                       rho, open_interest AS oi, underlying_price AS spot, ts
                FROM {_read(mg)} WHERE ts <= ?
                QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY ts DESC) = 1
                """,
                [at.to_pydatetime()],
            )
            if len(frame):
                out["minute"] = pd.Timestamp(frame["ts"].max()).tz_convert(NY).strftime("%H:%M")
    if frame.empty:
        return out
    frame["expiry"] = frame["expiry"].astype(str)
    when = pd.Timestamp(day)
    counts = frame.groupby("expiry").size()
    out["expiries"] = [
        {"expiry": e, "dte": (pd.Timestamp(e) - when).days, "contracts": int(n)}
        for e, n in counts.sort_index().items()
    ]
    if expiry not in counts.index:
        later = [e for e in counts.index if e >= day]
        expiry = later[0] if later else counts.index[-1]
    out["expiry"] = expiry
    if "spot" in frame:
        spots = frame["spot"].dropna()
        out["spot"] = _num(spots.iloc[-1]) if len(spots) else None
    if out["spot"] is None:
        bar = candles(config, sym, "1d", start=day, end=day)["rows"]
        out["spot"] = bar[-1]["c"] if bar else None
    sub = frame[frame["expiry"] == expiry]
    fields = [
        c
        for c in sub.columns
        if c not in ("expiry", "strike", "kind", "spot", "collected_at", "ts")
    ]
    by: dict[float, dict] = {}
    for r in sub.to_dict("records"):
        side = {k: (r[k] if k == "symbol" else _num(r[k])) for k in fields}
        if "iv" in side and side["iv"] is not None and side["iv"] <= 0:
            side["iv"] = None
        by.setdefault(
            float(r["strike"]), {"strike": float(r["strike"]), "call": None, "put": None}
        )["call" if r["kind"] == "call" else "put"] = side
    out["rows"] = [by[k] for k in sorted(by)]
    return out


def _snapshot_dates(config: Config, name: str) -> list[str]:
    def build():
        sg = _table_glob(config, "option_chain")
        if not sg:
            return []
        d = _q(
            f"""
            SELECT DISTINCT CAST(collected_at AT TIME ZONE '{NY}' AS DATE) AS d FROM {_read(sg)}
            WHERE symbol = ? AND strftime(collected_at AT TIME ZONE '{NY}', '%H:%M') >= '15:30'
            ORDER BY d
            """,
            [name],
        )
        return [x.strftime("%Y-%m-%d") for x in pd.to_datetime(d["d"])]

    return _cached(("snapdates", str(config.data_dir), name), 300, build)


# --- Implied vol and the metrics ------------------------------------------------------------------


def vol(config: Config, sym: str, term_date: str | None = None) -> dict:
    """The name's own implied vol on its daily candles, realized vol over 21 sessions from the
    same candles, and tastytrade's nightly IVx, IV rank, percentile and 30-day historical vol;
    with the per-expiry implied vol on one night (term_date, else the latest)."""
    daily = pd.DataFrame(candles(config, sym, "1d")["rows"])
    frame = pd.DataFrame(columns=["date"])
    if not daily.empty:
        daily["date"] = pd.to_datetime(daily["t"]).dt.tz_convert(NY).dt.strftime("%Y-%m-%d")
        closes = daily.set_index("date")["c"].astype(float)
        rv = rolling_vol(closes, 21) / 100
        frame = pd.DataFrame(
            {"date": closes.index, "iv": daily["iv"].to_numpy(), "rv": rv.to_numpy()}
        )
    mg = _table_glob(config, "market_metrics")
    if mg:
        m = _q(
            f"""
            SELECT CAST(collected_at AT TIME ZONE '{NY}' AS DATE) AS d,
                   arg_max(ivx, collected_at) AS ivx, arg_max(iv_rank, collected_at) AS iv_rank,
                   arg_max(iv_percentile, collected_at) AS iv_percentile,
                   arg_max(hv30, collected_at) AS hv30
            FROM {_read(mg)} WHERE symbol = ? GROUP BY d ORDER BY d
            """,
            [to_tasty(sym)],
        )
        if len(m):
            m["date"] = pd.to_datetime(m["d"]).dt.strftime("%Y-%m-%d")
            frame = frame.merge(m.drop(columns="d"), on="date", how="outer").sort_values("date")
    rows = [
        {k: (v if k == "date" else _num(v)) for k, v in r.items()} for r in frame.to_dict("records")
    ]
    term = {"dates": [], "date": None, "points": []}
    tg = _table_glob(config, "iv_term")
    if tg:
        t = _q(
            f"""
            SELECT CAST(collected_at AT TIME ZONE '{NY}' AS DATE) AS d, expiry,
                   arg_max(iv, collected_at) AS iv
            FROM {_read(tg)} WHERE symbol = ? GROUP BY d, expiry ORDER BY d, expiry
            """,
            [to_tasty(sym)],
        )
        if len(t):
            t["date"] = pd.to_datetime(t["d"]).dt.strftime("%Y-%m-%d")
            term["dates"] = sorted(t["date"].unique().tolist())
            pick = term_date if term_date in term["dates"] else term["dates"][-1]
            one = t[(t["date"] == pick) & (t["iv"] > 0)]
            term["date"] = pick
            term["points"] = [
                {
                    "expiry": str(r.expiry),
                    "dte": (pd.Timestamp(str(r.expiry)) - pd.Timestamp(pick)).days,
                    "iv": _num(r.iv),
                }
                for r in one.itertuples()
                if (pd.Timestamp(str(r.expiry)) - pd.Timestamp(pick)).days >= 0
            ]
    return {"symbol": display(sym), "rows": rows, "term": term}


# --- The recorder's minute rows -------------------------------------------------------------------


def minutes(config: Config, sym: str, day: str, contract: str) -> dict:
    """One contract's minute rows on one session: quote, implied vol, Greeks, open interest and
    the underlying's price."""
    name = display(sym)
    folder = config.parquet_dir / "option_quotes_1m" / f"underlying={name.replace('/', '_')}"
    mg = _files(folder / f"date={day}")
    out = {"symbol": name, "date": day, "contract": contract, "rows": []}
    if mg is None:
        return out
    df = _q(
        f"""
        SELECT ts, bid, ask, bid_size, ask_size, iv, delta, gamma, theta, vega, rho,
               open_interest AS oi, underlying_price AS spot, greeks_from
        FROM {_read(mg)} WHERE symbol = ? ORDER BY ts
        """,
        [contract],
    )
    out["rows"] = [
        {k: (_iso(v) if k == "ts" else v if k == "greeks_from" else _num(v)) for k, v in r.items()}
        for r in df.to_dict("records")
    ]
    return out

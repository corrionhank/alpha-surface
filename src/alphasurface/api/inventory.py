"""The inventory: what the collector holds and what it has still to collect, per instrument and
dataset, with the collection profiles as a glossary. Read from config/universe.yaml, the
collector's and recorder's state files and the store; nothing here calls tastytrade.

Each instrument gets one cell per dataset, with a status:

    collected   rows are stored and the job is caught up (or only its nightly top-up waits)
    partial     a first pass is under way: some of it stored, the rest queued
    pending     its profile collects it and nothing is stored yet
    short       wanted by the recorder but over today's streaming budget
    unserved    tastytrade has none for it (VIX9D metrics, a far futures contract's candles)
    failed      the last tries failed; retried with backoff, reopened daily
    kept        stored from before, no longer collected: its profile stopped collecting it
    na          its profile does not collect it, and nothing is stored
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections import Counter
from pathlib import Path

import pandas as pd

from alphasurface import clock
from alphasurface.collector import universe as un
from alphasurface.config import Config

log = logging.getLogger(__name__)

NY = clock.NY
INTRADAY = ("1m", "5m", "15m", "30m", "1h")
DATASETS = [
    ("1d", "Daily candles", "Underlying daily bars, back 30 years where the feed has them"),
    (
        "iv",
        "IV history",
        "The name's own implied vol on its candles: daily back to 2016, intraday inside the "
        "feed's windows",
    ),
    ("1m", "1m", "Underlying 1-minute candles: the feed keeps about 20 sessions"),
    ("5m", "5m", "Underlying 5-minute candles: about 90 days kept"),
    ("15m", "15m", "Underlying 15-minute candles: about 90 days kept"),
    ("30m", "30m", "Underlying 30-minute candles: about 90 days kept"),
    ("1h", "1h", "Underlying hourly candles: about 285 days kept"),
    ("metrics", "Metrics", "Market metrics nightly: every field tastytrade returns"),
    ("metadata", "Metadata", "Instrument metadata, a daily snapshot"),
    ("contracts", "Contracts", "Option or futures contract lists, a daily snapshot"),
    (
        "option_candles",
        "Option candles",
        "Daily and 1-minute candles of every listed contract within two years, nightly",
    ),
    (
        "option_iv",
        "Option IV",
        "Implied vol per contract on its candles: daily back to the contract's listing, 1-minute "
        "inside the feed's 20 sessions",
    ),
    (
        "quotes_1m",
        "1-min rows",
        "Recorder: every contract each minute 09:20-16:20, quotes with Greeks solved from them",
    ),
    (
        "greeks",
        "Greeks",
        "Recorder: delta, gamma, theta, vega, rho and implied vol per contract each minute, "
        "solved from the quotes",
    ),
    ("ticks", "Ticks", "Recorder: every quote change of SPY's and QQQ's contracts"),
    ("eod", "Close snapshot", "Every listed contract's quote at 15:50"),
]
_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()


def _cached(key: str, seconds: float, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < seconds:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (time.monotonic(), value)
    return value


def _glob(config: Config, table: str) -> str | None:
    root = config.parquet_dir / table
    if not root.exists() or not any(root.rglob("*.parquet")):
        return None
    return str(root / "**" / "*.parquet").replace("'", "''")


def _query(sql: str, params: list | None = None) -> list[tuple]:
    import duckdb

    with duckdb.connect() as conn:
        conn.execute("SET TimeZone='UTC'")
        return conn.execute(sql, params or []).fetchall()


def _iso(x) -> str | None:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return None
    try:
        return pd.Timestamp(x).isoformat()
    except (TypeError, ValueError):
        return str(x)


# --- What the store holds -------------------------------------------------------------------


def candle_coverage(config: Config) -> dict[tuple[str, str, str], dict]:
    """(underlying, interval, what) -> rows, first, last, symbols, where what is underlying,
    option or future. Each candle counted once: top-ups store a session's candles again, and the
    latest copy is the one kept (as in the candles view)."""
    glob = _glob(config, "candles")
    if glob is None:
        return {}
    rows = _query(
        f"""
        WITH c AS (
            SELECT underlying, interval, kind, symbol, ts, imp_volatility
            FROM read_parquet('{glob}', union_by_name=true, hive_partitioning=false)
            QUALIFY row_number() OVER (PARTITION BY symbol, interval, ts
                                       ORDER BY collected_at DESC) = 1
        )
        SELECT underlying, interval,
          CASE WHEN kind IN ('call', 'put') THEN 'option'
               WHEN kind = 'future' THEN 'future' ELSE 'underlying' END AS what,
          count(*) AS n, min(ts) AS lo, max(ts) AS hi, count(DISTINCT symbol) AS symbols,
          count(*) FILTER (WHERE imp_volatility > 0) AS iv_n,
          min(ts) FILTER (WHERE imp_volatility > 0) AS iv_lo,
          max(ts) FILTER (WHERE imp_volatility > 0) AS iv_hi,
          count(DISTINCT symbol) FILTER (WHERE imp_volatility > 0) AS iv_symbols
        FROM c
        GROUP BY ALL
        """
    )
    out = {}
    for u, interval, what, n, lo, hi, symbols, iv_n, iv_lo, iv_hi, iv_symbols in rows:
        out[(str(u), interval, what)] = {
            "rows": int(n),
            "first": _iso(lo),
            "last": _iso(hi),
            "symbols": int(symbols),
            # Implied vol rides on the candles: the name's own for an underlying, the
            # contract's for an option.
            "iv_rows": int(iv_n or 0),
            "iv_first": _iso(iv_lo),
            "iv_last": _iso(iv_hi),
            "iv_symbols": int(iv_symbols or 0),
        }
    return out


def _filled(meta, column: str) -> int | None:
    """Rows of a Parquet file whose `column` is not null, from its footer's statistics; None
    when the footer does not say."""
    try:
        idx = meta.schema.names.index(column)
    except ValueError:
        return 0
    filled = 0
    for i in range(meta.num_row_groups):
        rg = meta.row_group(i)
        stats = rg.column(idx).statistics
        if stats is None or not stats.has_null_count:
            return None
        filled += rg.num_rows - stats.null_count
    return filled


def session_coverage(config: Config, table: str, filled: str | None = None) -> dict[str, dict]:
    """The recorder's tables from their folders: days, rows (from Parquet footers) and bytes per
    name, without reading a row. With `filled`, also the rows where that column is set and the
    days that have any (the minute rows' Greeks: `iv` is null where none could be solved)."""
    import pyarrow.parquet as pq

    root = config.parquet_dir / table
    out: dict[str, dict] = {}  # keyed by folder name: the symbol with / as _
    if not root.exists():
        return out
    for folder in sorted(root.glob("underlying=*")):
        name = folder.name.split("=", 1)[1]
        days, rows, size, set_rows, set_days = [], 0, 0, 0, []
        for day in sorted(folder.glob("date=*")):
            files = list(day.glob("*.parquet"))
            if not files:
                continue
            date = day.name.split("=", 1)[1]
            days.append(date)
            day_set = 0
            for f in files:
                try:
                    meta = pq.ParquetFile(f).metadata
                    rows += meta.num_rows
                    size += f.stat().st_size
                    if filled:
                        n = _filled(meta, filled)
                        day_set += meta.num_rows if n is None else n
                except Exception:
                    log.warning("unreadable %s", f, exc_info=True)
            if day_set:
                set_rows += day_set
                set_days.append(date)
        out[name] = {
            "days": len(days),
            "first": days[0] if days else None,
            "last": days[-1] if days else None,
            "rows": rows,
            "bytes": size,
        }
        if filled:
            out[name]["filled"] = {
                "rows": set_rows,
                "days": len(set_days),
                "first": set_days[0] if set_days else None,
                "last": set_days[-1] if set_days else None,
            }
    return out


def eod_coverage(config: Config) -> dict[str, dict]:
    """Close snapshots per name: New York dates with a pull from 15:30 on (the snapshot's time
    before 2026-11-30, 15:50 since), and the latest one's contracts."""
    glob = _glob(config, "option_chain")
    if glob is None:
        return {}
    rows = _query(
        f"""
        WITH e AS (
            SELECT symbol, CAST(collected_at AT TIME ZONE 'America/New_York' AS DATE) AS d,
                   expiry || ':' || CAST(strike AS VARCHAR) || kind AS contract
            FROM read_parquet('{glob}', union_by_name=true, hive_partitioning=false)
            WHERE strftime(collected_at AT TIME ZONE 'America/New_York', '%H:%M') >= '15:30'
        ), last AS (
            SELECT symbol, min(d) AS f, max(d) AS d, count(DISTINCT d) AS days FROM e GROUP BY symbol
        )
        SELECT l.symbol, l.days, l.f, l.d, count(DISTINCT e.contract)
        FROM last l JOIN e ON e.symbol = l.symbol AND e.d = l.d
        GROUP BY l.symbol, l.days, l.f, l.d
        """
    )
    return {
        str(s): {"days": int(d), "first": _iso(f), "last": _iso(last), "contracts": int(c)}
        for s, d, f, last, c in rows
    }


def reference_coverage(config: Config, table: str, by: str = "symbol") -> dict[str, dict]:
    glob = _glob(config, table)
    if glob is None:
        return {}
    rows = _query(
        f"""
        SELECT {by}, count(DISTINCT CAST(collected_at AT TIME ZONE 'America/New_York' AS DATE)),
               min(collected_at), max(collected_at), count(*)
        FROM read_parquet('{glob}', union_by_name=true, hive_partitioning=false)
        GROUP BY {by}
        """
    )
    return {
        str(k): {"days": int(d), "first": _iso(first), "last": _iso(last), "rows": int(n)}
        for k, d, first, last, n in rows
    }


def latest_counts(config: Config, table: str, by: str) -> dict[str, int]:
    """Rows of the latest snapshot per name (option_contracts, future_contracts)."""
    glob = _glob(config, table)
    if glob is None:
        return {}
    rows = _query(
        f"""
        WITH r AS (
            SELECT {by} AS k, collected_at
            FROM read_parquet('{glob}', union_by_name=true, hive_partitioning=false)
        ), m AS (SELECT k, max(collected_at) AS at FROM r GROUP BY k)
        SELECT r.k, count(*) FROM r JOIN m ON r.k = m.k AND r.collected_at = m.at GROUP BY r.k
        """
    )
    return {str(k): int(n) for k, n in rows}


def metadata_sources(config: Config) -> dict[str, str]:
    glob = _glob(config, "instruments")
    if glob is None:
        return {}
    rows = _query(
        f"""
        SELECT symbol, arg_max(source, collected_at)
        FROM read_parquet('{glob}', union_by_name=true, hive_partitioning=false)
        GROUP BY symbol
        """
    )
    return {str(s): str(src) for s, src in rows}


def table_sizes(config: Config) -> dict[str, dict]:
    out = {}
    root = config.parquet_dir
    if not root.exists():
        return out
    for table in sorted(p for p in root.iterdir() if p.is_dir()):
        files, size = 0, 0
        for dirpath, _, names in os.walk(table):
            for n in names:
                if n.endswith(".parquet"):
                    files += 1
                    size += os.path.getsize(os.path.join(dirpath, n))
        out[table.name] = {"files": files, "bytes": size}
    return out


def store(config: Config) -> dict:
    """Everything above, cached five minutes: the store only grows by batches."""

    def build():
        return {
            "candles": candle_coverage(config),
            "quotes_1m": session_coverage(config, "option_quotes_1m", filled="iv"),
            "ticks": session_coverage(config, "option_ticks"),
            "eod": eod_coverage(config),
            "metrics": reference_coverage(config, "market_metrics"),
            "iv_term": reference_coverage(config, "iv_term"),
            "metadata": reference_coverage(config, "instruments"),
            "metadata_source": metadata_sources(config),
            "membership": reference_coverage(config, "universe_membership"),
            "option_contracts": latest_counts(config, "option_contracts", "underlying"),
            "future_contracts": latest_counts(config, "future_contracts", "root"),
            "future_metadata": reference_coverage(config, "future_contracts", "root"),
            "sizes": table_sizes(config),
        }

    return _cached(f"store:{config.data_dir}", 300, build)


# --- The cells ------------------------------------------------------------------------------


def _tables(config: Config) -> list[dict]:
    from alphasurface.api import data

    def build():
        try:
            return data.table_stats(config.parquet_dir, True)
        except Exception:
            log.warning("could not summarize the store's tables", exc_info=True)
            return []

    return _cached(f"tables:{config.data_dir}", 300, build)


def _disk(config: Config) -> dict:
    import shutil

    try:
        usage = shutil.disk_usage(config.data_dir)
    except OSError:
        return {}
    return {"total": usage.total, "used": usage.used, "free": usage.free}


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _jobs(config: Config) -> dict:
    """Job statuses from the collector's state file, grouped by (symbol, kind, interval)."""
    raw = _read_json(config.data_dir / "collector" / "state.json").get("jobs", {})
    out: dict[tuple[str, str, str], dict] = {}
    for job in raw.values():
        key = (job.get("symbol", ""), job.get("kind", ""), job.get("interval", ""))
        g = out.setdefault(
            key, {"statuses": Counter(), "rows": 0, "contracts": 0, "through": "", "first_pass": 0}
        )
        g["statuses"][job.get("status", "")] += 1
        g["rows"] += int(job.get("rows", 0) or 0)
        g["contracts"] += int(job.get("contracts", 0) or 0)
        g["through"] = max(g["through"], job.get("through", "") or "")
        if job.get("status") == "pending" and not job.get("through"):
            g["first_pass"] += 1
    return out


def _cell(status: str, label: str = "", detail: str = "", **extra) -> dict:
    return {"status": status, "label": label, "detail": detail, **extra}


def _kept(rows: int, what: str, last: str | None = None) -> dict:
    """A dataset the profile no longer collects, with what stayed stored."""
    when = f", last {_date_label(last, '1m')} {pd.Timestamp(last).year}" if last else ""
    return _cell(
        "kept", _num(rows), f"{rows:,} {what} stored{when}; no longer collected", rows=rows
    )


def _date_label(iso: str | None, interval: str) -> str:
    if not iso:
        return ""
    t = pd.Timestamp(iso).tz_convert(NY) if pd.Timestamp(iso).tzinfo else pd.Timestamp(iso)
    return f"{t:%Y}" if interval == "1d" else f"{t:%b} {t.day}"


def _span(first: str | None, last: str | None) -> str:
    def one(x):
        t = pd.Timestamp(x)
        t = t.tz_convert(NY) if t.tzinfo else t
        return f"{t.day} {t:%b %Y}"

    return f"{one(first)} to {one(last)}" if first and last else ""


def _num(n: int | float | None) -> str:
    if n is None:
        return ""
    n = float(n)
    if n >= 1e9:
        return f"{n / 1e9:.1f}B"
    if n >= 1e6:
        return f"{n / 1e6:.1f}M"
    if n >= 1e4:
        return f"{n / 1e3:.0f}k"
    if n >= 1e3:
        return f"{n / 1e3:.1f}k"
    return f"{int(n)}"


def _candle_cell(cov: dict | None, job: dict | None, interval: str, applies: bool) -> dict:
    if not applies:
        return _cell("na")
    st = job["statuses"] if job else Counter()
    if cov and cov["rows"]:
        status = "failed" if st.get("failed") and not st.get("done") else "collected"
        if job and job["first_pass"] and not st.get("done"):
            status = "partial"
        detail = f"{cov['rows']:,} candles, {_span(cov['first'], cov['last'])}"
        return _cell(
            status,
            _date_label(cov["first"], interval),
            detail,
            rows=cov["rows"],
            first=cov["first"],
            last=cov["last"],
        )
    if st.get("unsupported"):
        return _cell("unserved", "none", "tastytrade returned no candles for it")
    if st.get("failed"):
        return _cell("failed", "", "the last tries failed; reopened daily")
    return _cell("pending", "", "queued for the backfill")


def _iv_cell(daily: dict | None, intraday: list[dict], applies: bool) -> dict:
    """The name's own implied vol, as it rides on its candles."""
    if not applies:
        return _cell("na")
    if daily and daily.get("iv_rows"):
        finer = sum(c.get("iv_rows", 0) for c in intraday)
        more = f"; {finer:,} intraday bars carry it too" if finer else ""
        return _cell(
            "collected",
            _date_label(daily["iv_first"], "1d"),
            f"implied vol on {daily['iv_rows']:,} daily bars, "
            f"{_span(daily['iv_first'], daily['iv_last'])}{more}",
            rows=daily["iv_rows"],
            first=daily["iv_first"],
            last=daily["iv_last"],
        )
    if daily and daily["rows"]:
        return _cell("unserved", "none", "the feed sends no implied vol for it (no options)")
    return _cell("pending", "", "comes with the daily candles")


def _option_iv_cell(daily: dict | None, minute: dict | None, collects: bool, partial: bool) -> dict:
    """Each contract's implied vol on the option candles."""
    have = [c for c in (daily, minute) if c and c.get("iv_rows")]
    if not have:
        if collects:
            return _cell("pending", "", "comes with the option candles, nightly")
        return _cell("na")
    rows = sum(c["iv_rows"] for c in have)
    parts = []
    if daily and daily.get("iv_rows"):
        parts.append(
            f"daily: {daily['iv_rows']:,} candles of {daily['iv_symbols']:,} contracts, "
            f"{_span(daily['iv_first'], daily['iv_last'])}"
        )
    if minute and minute.get("iv_rows"):
        parts.append(
            f"1-minute: {minute['iv_rows']:,} candles of {minute['iv_symbols']:,} contracts, "
            f"{_span(minute['iv_first'], minute['iv_last'])}"
        )
    if not collects:
        last = max(c["iv_last"] for c in have)
        return _kept(rows, "option candles with implied vol", last)
    first = min(c["iv_first"] for c in have)
    return _cell(
        "partial" if partial else "collected",
        _date_label(first, "1d"),
        "; ".join(parts),
        rows=rows,
        first=first,
        last=max(c["iv_last"] for c in have),
    )


def _greeks_cell(cov: dict | None, applies: bool) -> dict:
    """Delta, gamma, theta, vega, rho and implied vol in the recorder's minute rows."""
    got = (cov or {}).get("filled") or {}
    if not applies:
        if got.get("rows"):
            return _kept(got["rows"], "minute rows with Greeks", got["last"])
        return _cell("na")
    if got.get("rows"):
        share = got["rows"] / cov["rows"] if cov and cov["rows"] else 0
        return _cell(
            "collected",
            f"{got['days']}d",
            f"{got['rows']:,} contract-minutes with Greeks ({share:.0%} of rows) over "
            f"{got['days']} sessions, {got['first']} to {got['last']}",
            rows=got["rows"],
        )
    return _cell("pending", "", "every minute from the next session, solved from the quotes")


def instruments(config: Config) -> dict:
    """The universe, every instrument's cells, the profiles and the totals."""
    uni = un.load(config)
    s = store(config)
    jobs = _jobs(config)
    raw_state = _read_json(config.data_dir / "collector" / "state.json")
    svc = raw_state.get("service", {})
    unserved = (raw_state.get("tasks") or {}).get("unserved") or {}
    rec = _read_json(config.data_dir / "collector" / "recorder.json")
    sess = rec.get("session") or {}
    rec_names = sess.get("names") or {}
    unserved_metrics = set(unserved.get("metrics") or [])
    unserved_meta = set(unserved.get("metadata") or [])
    rows = []
    for inst in uni.instruments:
        prof = uni.profiles[inst.profile]
        cells: dict[str, dict] = {}
        sym = inst.symbol
        if prof.is_futures:
            cells["iv"] = _cell("na")
            for interval in ("1d", *INTRADAY):
                if interval not in prof.future_intervals():
                    cells[interval] = _cell("na")
                    continue
                cov = s["candles"].get((sym, interval, "future"))
                job = jobs.get((sym, "future", interval))
                cell = _candle_cell(cov, job, interval, True)
                if cov:
                    cell["detail"] = f"{cov['symbols']} contracts with candles; " + cell["detail"]
                cells[interval] = cell
            n = s["future_contracts"].get(sym)
            cells["contracts"] = (
                _cell("collected", _num(n), f"{n} contracts listed in the latest snapshot")
                if n
                else _cell("pending", "", "listed after the next futures session")
            )
        else:
            for interval in ("1d", *INTRADAY):
                cov = s["candles"].get((sym, interval, "underlying"))
                job = jobs.get((sym, "underlying", interval))
                wanted = interval in uni.underlying_intervals()
                cells[interval] = _candle_cell(cov, job, interval, wanted)
            cells["iv"] = _iv_cell(
                s["candles"].get((sym, "1d", "underlying")),
                [c for i in INTRADAY if (c := s["candles"].get((sym, i, "underlying")))],
                True,
            )
            if prof.option_metadata:
                n = s["option_contracts"].get(sym)
                cells["contracts"] = (
                    _cell("collected", _num(n), f"{n:,} listed contracts in the latest snapshot")
                    if n
                    else _cell("pending", "", "listed by the next plan, after midnight")
                )
            else:
                cells["contracts"] = _cell("na")
        safe = sym.replace("/", "_")
        old_candles = s["candles"].get((sym, "1d", "option")) or s["candles"].get(
            (sym, "1m", "option")
        )
        m = s["metrics"].get(sym)
        if m:
            cells["metrics"] = _cell(
                "collected", f"{m['days']}d", f"{m['days']} days, last {m['last']}"
            )
        elif sym in unserved_metrics:
            cells["metrics"] = _cell("unserved", "none", "tastytrade returns no metrics for it")
        else:
            cells["metrics"] = _cell("pending", "", "nightly, from 16:30")
        md = s["metadata"].get(sym)
        source = s["metadata_source"].get(sym)
        fmd = s["future_metadata"].get(sym)
        if prof.is_futures:
            cells["metadata"] = (
                _cell(
                    "collected", f"{fmd['days']}d", f"contract metadata daily, last {fmd['last']}"
                )
                if fmd
                else _cell("pending", "", "after the next futures session, 17:15")
            )
        elif md and source == "tastytrade":
            cells["metadata"] = _cell("collected", f"{md['days']}d", f"daily, last {md['last']}")
        elif md or sym in unserved_meta:
            cells["metadata"] = _cell(
                "unserved", "built-in", "tastytrade has no instrument record; the name is built in"
            )
        else:
            cells["metadata"] = _cell("pending", "", "daily, outside the session")
        # Option candles
        if prof.option_candles:
            cov = s["candles"].get((sym, "1d", "option"))
            job = jobs.get((sym, "listed", "1d"))
            st = job["statuses"] if job else Counter()
            total = sum(st.values())
            done = st.get("done", 0) + st.get("closed", 0)
            if cov and cov["rows"]:
                status = "partial" if job and job["first_pass"] else "collected"
                cells["option_candles"] = _cell(
                    status,
                    _num(cov["symbols"]),
                    f"{cov['symbols']:,} contracts with candles, {cov['rows']:,} candles; "
                    f"{done} of {total} expiry jobs done",
                    rows=cov["rows"],
                )
            elif total:
                cells["option_candles"] = _cell("pending", "", f"{total} expiry jobs queued")
            else:
                cells["option_candles"] = _cell("pending", "", "jobs made by the next plan")
        elif old_candles and old_candles["rows"]:
            cells["option_candles"] = _kept(
                old_candles["rows"], "option candles", old_candles["last"]
            )
        else:
            cells["option_candles"] = _cell("na")
        cells["option_iv"] = _option_iv_cell(
            s["candles"].get((sym, "1d", "option")),
            s["candles"].get((sym, "1m", "option")),
            prof.option_candles,
            cells["option_candles"]["status"] == "partial",
        )
        # Recorder
        info = rec_names.get(sym, {})
        for key, applies in (
            ("quotes_1m", prof.records),
            ("ticks", prof.records and prof.raw_ticks),
        ):
            cov = s[key].get(safe)
            if not applies:
                kept = cov and cov["rows"]
                cells[key] = _kept(cov["rows"], "rows", cov["last"]) if kept else _cell("na")
                continue
            held, want = info.get("held"), info.get("wanted")
            today = (
                f"; today {held:,} of {want:,} wanted contracts held"
                if held is not None and want
                else ""
            )
            if cov and cov["rows"]:
                cells[key] = _cell(
                    "collected",
                    f"{cov['days']}d",
                    f"{cov['rows']:,} rows over {cov['days']} sessions, last {cov['last']}{today}",
                    rows=cov["rows"],
                )
            elif held == 0 and want:
                cells[key] = _cell(
                    "short", "over budget", f"{want:,} contracts wanted, none fit today's budget"
                )
            else:
                cells[key] = _cell("pending", "", "from the next session, 09:20" + today)
        cells["greeks"] = _greeks_cell(s["quotes_1m"].get(safe), prof.records)
        if prof.eod_snapshot:
            e = s["eod"].get(sym)
            cells["eod"] = (
                _cell(
                    "collected",
                    f"{e['days']}d",
                    f"{e['days']} days; last {e['last']}, {e['contracts']:,} contracts",
                )
                if e
                else _cell("pending", "", "from 15:50 on the next session")
            )
        elif sym in s["eod"]:
            e = s["eod"][sym]
            cells["eod"] = _kept(e["days"], "days of close snapshots", e["last"])
        else:
            cells["eod"] = _cell("na")
        rows.append(
            {
                "symbol": sym,
                "type": inst.type,
                "group": inst.group,
                "section": inst.section,
                "profile": inst.profile,
                "description": inst.description,
                "note": inst.note,
                "options_rank": inst.options_rank,
                "cells": cells,
            }
        )
    return {"rows": rows, "recorder": rec, "service": svc}


SPAN_DATASETS = [
    ("1d", "Daily candles", "Prices"),
    ("1h", "Hourly candles", "Prices"),
    ("30m", "30-minute candles", "Prices"),
    ("15m", "15-minute candles", "Prices"),
    ("5m", "5-minute candles", "Prices"),
    ("1m", "1-minute candles", "Prices"),
    ("option_1d", "Option daily candles", "Options"),
    ("option_1m", "Option 1-minute candles", "Options"),
    ("quotes_1m", "Option minute rows", "Options"),
    ("ticks", "Option quote ticks", "Options"),
    ("eod", "Close snapshots", "Options"),
    ("iv_1d", "The name's IV, daily", "Implied vol and Greeks"),
    ("option_iv_1d", "Option IV, daily", "Implied vol and Greeks"),
    ("option_iv_1m", "Option IV, 1-minute", "Implied vol and Greeks"),
    ("greeks_1m", "Option Greeks, each minute", "Implied vol and Greeks"),
    ("iv_term", "IV by expiration", "Implied vol and Greeks"),
    ("metrics", "Market metrics", "Implied vol and Greeks"),
]


def spans(uni: un.Universe, s: dict) -> list[dict]:
    """How far back each dataset reaches for each instrument: first and last stamp, rows, and
    contracts where they count. The timeline on the Data page draws these."""
    out = []

    def add(sym, key, first, last, rows=None, contracts=None, days=None):
        if first and last:
            out.append(
                {
                    "symbol": sym,
                    "dataset": key,
                    "first": first,
                    "last": last,
                    "rows": rows,
                    "contracts": contracts,
                    "days": days,
                }
            )

    for inst in uni.instruments:
        sym = inst.symbol
        what = "future" if inst.type == "future" else "underlying"
        for interval in ("1d", "1h", "30m", "15m", "5m", "1m"):
            cov = s["candles"].get((sym, interval, what))
            if cov:
                add(
                    sym,
                    interval,
                    cov["first"],
                    cov["last"],
                    cov["rows"],
                    cov["symbols"] if what == "future" else None,
                )
        cov = s["candles"].get((sym, "1d", "underlying"))
        if cov and cov.get("iv_rows"):
            add(sym, "iv_1d", cov["iv_first"], cov["iv_last"], cov["iv_rows"])
        for interval in ("1d", "1m"):
            cov = s["candles"].get((sym, interval, "option"))
            if cov:
                add(
                    sym,
                    f"option_{interval}",
                    cov["first"],
                    cov["last"],
                    cov["rows"],
                    cov["symbols"],
                )
                if cov.get("iv_rows"):
                    add(
                        sym,
                        f"option_iv_{interval}",
                        cov["iv_first"],
                        cov["iv_last"],
                        cov["iv_rows"],
                        cov["iv_symbols"],
                    )
        safe = sym.replace("/", "_")
        for key in ("quotes_1m", "ticks"):
            cov = s[key].get(safe)
            if cov and cov["rows"]:
                add(sym, key, cov["first"], cov["last"], cov["rows"], days=cov["days"])
        got = (s["quotes_1m"].get(safe) or {}).get("filled") or {}
        if got.get("rows"):
            add(sym, "greeks_1m", got["first"], got["last"], got["rows"], days=got["days"])
        t = s["iv_term"].get(sym)
        if t:
            add(sym, "iv_term", t["first"], t["last"], t["rows"], days=t["days"])
        e = s["eod"].get(sym)
        if e:
            add(sym, "eod", e["first"], e["last"], contracts=e["contracts"], days=e["days"])
        m = s["metrics"].get(sym)
        if m:
            add(sym, "metrics", m["first"], m["last"], m["rows"], days=m["days"])
    return out


def greek_sources(s: dict) -> list[dict]:
    """Where implied vol and Greeks live in the store, across every stored name (those no longer
    collected included): what, which table and column, how far back, how much."""

    def candles(what: str, interval: str) -> dict:
        covs = [c for (_, i, w), c in s["candles"].items() if i == interval and w == what]
        covs = [c for c in covs if c.get("iv_rows")]
        if not covs:
            return {}
        out = {
            "first": min(c["iv_first"] for c in covs),
            "last": max(c["iv_last"] for c in covs),
            "rows": sum(c["iv_rows"] for c in covs),
            "names": len(covs),
        }
        if what == "option":  # contracts count only for options; a name's symbol is itself
            out["symbols"] = sum(c["iv_symbols"] for c in covs)
        return out

    def intraday_names() -> dict:
        covs = [
            c
            for (_, i, w), c in s["candles"].items()
            if i != "1d" and w == "underlying" and c.get("iv_rows")
        ]
        if not covs:
            return {}
        return {
            "first": min(c["iv_first"] for c in covs),
            "last": max(c["iv_last"] for c in covs),
            "rows": sum(c["iv_rows"] for c in covs),
            "names": len({u for (u, i, w), c in s["candles"].items() if c in covs}),
        }

    def reference(key: str) -> dict:
        covs = list(s[key].values())
        if not covs:
            return {}
        return {
            "first": min(c["first"] for c in covs),
            "last": max(c["last"] for c in covs),
            "rows": sum(c["rows"] for c in covs),
            "names": len(covs),
        }

    filled = [c["filled"] for c in s["quotes_1m"].values() if (c.get("filled") or {}).get("rows")]
    greeks = (
        {
            "first": min(f["first"] for f in filled),
            "last": max(f["last"] for f in filled),
            "rows": sum(f["rows"] for f in filled),
            "names": len(filled),
        }
        if filled
        else {}
    )
    return [
        {
            "key": "iv_1d",
            "what": "The name's implied vol, daily",
            "where": "candles: an instrument's 1d bars, imp_volatility",
            **candles("underlying", "1d"),
        },
        {
            "key": "iv_intraday",
            "what": "The name's implied vol, 1-minute to hourly",
            "where": "candles: an instrument's intraday bars, imp_volatility",
            **intraday_names(),
        },
        {
            "key": "option_iv_1d",
            "what": "Each contract's implied vol, daily, back to its listing",
            "where": "candles: option 1d bars, imp_volatility",
            **candles("option", "1d"),
        },
        {
            "key": "option_iv_1m",
            "what": "Each contract's implied vol, 1-minute",
            "where": "candles: option 1m bars, imp_volatility",
            **candles("option", "1m"),
        },
        {
            "key": "greeks_1m",
            "what": "Delta, gamma, theta, vega, rho and implied vol of every contract, each minute",
            "where": "option_quotes_1m: iv, delta, gamma, theta, vega, rho (greeks_from)",
            **greeks,
        },
        {
            "key": "iv_term",
            "what": "Implied vol of every listed expiration, nightly",
            "where": "iv_term",
            **reference("iv_term"),
        },
        {
            "key": "metrics",
            "what": "IVx, IV rank and percentile, historical vol, nightly",
            "where": "market_metrics",
            **reference("metrics"),
        },
    ]


def _profile_view(uni: un.Universe, p: un.Profile) -> dict:
    collects = []
    if p.records:
        horizon = f" within {uni.max_expiry_days // 365} years" if uni.max_expiry_days else ""
        if p.all_contracts:
            collects.append(f"Every listed strike and expiration{horizon}, streamed all session")
        elif p.band:
            collects.append(
                f"Strikes within ±{p.band.std_devs:g} standard deviations, expiries out to "
                f"{p.band.max_dte} days, at least {p.band.min_strikes_each_side} strikes each side"
            )
        s = p.session or ("", "")
        collects.append(f"One-minute rows, {s[0]} to {s[1]} ET")
        if p.feeds == ("Quote",):
            collects.append(
                "Greeks every minute: delta, gamma, theta, vega and rho with implied vol, solved "
                "from each minute's quote (tastytrade's rate, the name's dividend yield)"
            )
            collects.append("Quotes streamed; trades come as 1-minute bars each night")
        else:
            collects.append(f"Streams {', '.join(p.feeds)}")
        if p.raw_ticks:
            collects.append(f"Raw ticks: every {', '.join(p.feeds)} event")
    if p.eod_snapshot:
        collects.append("Close snapshot of every listed contract, 15:50 ET")
    if p.option_metadata:
        collects.append("Option contract list, daily")
    if p.option_candles:
        collects.append(
            "Daily and 1-minute candles of every listed contract, nightly, each with the "
            "contract's implied vol and open interest: daily back to the contract's listing"
        )
    if p.is_futures:
        f = p.futures
        collects.append(f"Every listed contract: {', '.join(p.future_intervals())} candles")
        if f.get("session"):
            collects.append(f"Session {f['session']}")
        if f.get("collection_time"):
            collects.append(f"Collected at {f['collection_time']}, after the session")
        if f.get("contract_metadata"):
            collects.append("Contract metadata, daily")
    if not p.options and not p.is_futures:
        collects.append("No options")
    return {
        "name": p.name,
        "description": p.description,
        "collects": collects,
        "budget_priority": p.budget_priority,
        "members": [i.symbol for i in uni.members(p.name)],
        "spec": p.spec,
    }


def inventory(config: Config) -> dict:
    uni = un.load(config)
    body = instruments(config)
    s = store(config)
    rec = body["recorder"]
    sess = rec.get("session") or {}
    # Rows of names no longer in the universe: kept, not topped up.
    current = set(uni.symbols)
    former: dict[str, dict] = {}
    for (u, _interval, _what), cov in s["candles"].items():
        if u in current:
            continue
        f = former.setdefault(u, {"rows": 0, "first": cov["first"], "last": cov["last"]})
        f["rows"] += cov["rows"]
        f["first"] = min(f["first"] or cov["first"], cov["first"])
        f["last"] = max(f["last"] or cov["last"], cov["last"])
    statuses = {
        key: Counter(r["cells"][key]["status"] for r in body["rows"]) for key, _, _ in DATASETS
    }
    every = uni.every
    return {
        "as_of": uni.as_of,
        "from_file": uni.from_file,
        "counts": {
            "instruments": len(uni.instruments),
            "by_section": dict(Counter(i.section for i in uni.instruments)),
            "by_profile": {p: len(uni.members(p)) for p in uni.profiles},
            "option_names": len(uni.option_names),
            "listed_contracts": sum(s["option_contracts"].get(n, 0) for n in uni.option_names)
            or None,
            "futures_contracts": sum(s["future_contracts"].values()) or None,
        },
        "every_instrument": [
            f"Underlying candles: {', '.join(str(i) for i in every.get('underlying_candles', []))}, "
            f"nightly; daily back {every.get('daily_years', 30)} years, with the name's implied "
            "vol where it has options",
            f"Market metrics: {every.get('market_metrics', 'nightly')}, every field tastytrade returns",
            f"Instrument metadata: {every.get('instrument_metadata', 'daily')} snapshot",
            f"Universe membership: {every.get('universe_membership', 'daily')} record",
        ],
        "deferred": uni.deferred,
        "profiles": [_profile_view(uni, p) for p in uni.profiles.values()],
        "datasets": [{"key": k, "label": label, "detail": d} for k, label, d in DATASETS],
        "statuses": {k: dict(v) for k, v in statuses.items()},
        "instruments": body["rows"],
        "recorder": {
            "service": rec.get("service", {}),
            "settings": rec.get("settings", {}),
            "session": {k: v for k, v in sess.items() if k != "names"},
            "days": rec.get("days", []),
            "plan": rec.get("plan"),
        },
        "former": [
            {"symbol": k, **v} for k, v in sorted(former.items(), key=lambda kv: -kv[1]["rows"])
        ],
        "sizes": s["sizes"],
        "spans": spans(uni, s),
        "tables": _tables(config),
        "span_datasets": [
            {"key": k, "label": label, "group": group} for k, label, group in SPAN_DATASETS
        ],
        "greek_sources": greek_sources(s),
        "disk": _disk(config),
        "generated": pd.Timestamp.now(tz="UTC").isoformat(),
    }

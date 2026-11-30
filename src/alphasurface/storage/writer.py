"""Parquet writes.

ohlcv: upsert. One file per series, ohlcv/<interval>/<symbol>.parquet, because bars are read a
symbol at a time; day partitions left thousands of tiny files for every query to open.
Read-modify-write with dedup on the primary key, under a file lock so two writers (a page and
the CLI, say) cannot interleave a read and a write of the same file.

option_chain and candles: append-only. Every pull is its own new file (in its day partition, or
its underlying's folder for candles), named by time and a random id, so concurrent writers never
touch the same file and nothing is ever re-read on write. Duplicates from a retried write are
dropped at read time by the view. compact() later merges finished days and months into one file
each, so the file count stays small over years.

option_quotes_1m and option_ticks (the recorder): append-only, ZSTD, one folder per underlying and
session date, merged into one file per folder once the session is over.
"""

from __future__ import annotations

import fcntl
import uuid
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pandas as pd

from alphasurface.config import Config
from alphasurface.storage.schema import (
    CANDLE_COLUMNS,
    CHAIN_COLUMNS,
    OHLCV_COLUMNS,
    PK_CHAIN,
    PK_OHLCV,
    normalize_daily,
    session_dates,
)


@contextmanager
def locked(path: Path):
    """Exclusive advisory lock across processes and threads (each open is its own lock)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _partition_dir(config: Config, table: str, ts: pd.Timestamp) -> Path:
    return config.parquet_dir / table / f"year={ts.year}" / f"month={ts.month}" / f"day={ts.day}"


def _series_path(config: Config, interval: str, symbol: str) -> Path:
    return config.parquet_dir / "ohlcv" / interval / f"{symbol.replace('/', '_')}.parquet"


def _write_series(config: Config, interval: str, symbol: str, part: pd.DataFrame) -> None:
    """Merge rows into one series file. Caller holds the ohlcv lock.

    Incoming rows win over stored ones on the same key. Daily series are re-keyed to the New
    York session date first, stored rows included, so a series holds one bar per session even
    if an older write stamped it differently.
    """
    path = _series_path(config, interval, symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    combined = (
        pd.concat([pd.read_parquet(path), part], ignore_index=True) if path.exists() else part
    )
    if interval == "1d":
        combined = combined.assign(ts=session_dates(combined["ts"]))
    combined = (
        combined.drop_duplicates(subset=PK_OHLCV, keep="last")
        .sort_values("ts")
        .reset_index(drop=True)
    )
    tmp = path.with_suffix(".tmp")  # write then rename, so a reader never sees half a file
    combined.to_parquet(tmp, index=False)
    tmp.replace(path)


def write_ohlcv(df: pd.DataFrame, config: Config) -> int:
    """Upsert rows into their series files, deduped on (ts, symbol, interval), daily bars keyed
    by New York session date (schema.session_dates). Returns rows in."""
    if df is None or df.empty:
        return 0

    df = normalize_daily(df.loc[:, OHLCV_COLUMNS].copy())
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    df["volume"] = df["volume"].fillna(0).astype("int64")
    df = df.dropna(subset=["open", "high", "low", "close"])
    if df.empty:
        return 0

    with locked(config.parquet_dir / "ohlcv" / ".lock"):
        for (interval, symbol), part in df.groupby(["interval", "symbol"], sort=False):
            _write_series(config, interval, symbol, part)

    return len(df)


def append_chain(
    chain: pd.DataFrame, source: str, config: Config, collected_at: pd.Timestamp | None = None
) -> Path | None:
    """Store one pull as a new file. Returns its path, or None for an empty pull.

    chain follows collector.chains.CHAIN_COLUMNS (extras optional). collected_at defaults to the
    pull's own capture time, so the stored row says when the quote was true, not when it landed.
    """
    if chain is None or chain.empty:
        return None
    out = pd.DataFrame(index=chain.index)
    ts = collected_at if collected_at is not None else pd.Timestamp(chain["ts"].iloc[0])
    out["collected_at"] = (
        pd.Timestamp(ts).tz_convert("UTC")
        if pd.Timestamp(ts).tzinfo
        else pd.Timestamp(ts, tz="UTC")
    )
    out["source"] = source
    for col in CHAIN_COLUMNS[2:]:
        out[col] = chain.get(col, np.nan)
    out["expiry"] = out["expiry"].astype(str)
    out["kind"] = out["kind"].astype(str)
    for col in (
        "strike",
        "bid",
        "ask",
        "last",
        "volume",
        "open_interest",
        "underlying",
        "underlying_prev",
        "change",
    ):
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")
    out["last_trade"] = pd.to_datetime(out["last_trade"], utc=True, errors="coerce")
    out = out.drop_duplicates(subset=PK_CHAIN, keep="last")

    stamp = out["collected_at"].iloc[0]
    folder = _partition_dir(config, "option_chain", stamp)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stamp:%H%M%S%f}-{uuid.uuid4().hex[:12]}.parquet"
    tmp = path.with_suffix(".tmp")
    out[CHAIN_COLUMNS].to_parquet(tmp, index=False)
    tmp.replace(path)
    return path


def append_candles(df: pd.DataFrame, config: Config) -> list[Path]:
    """Store candles as one new file per underlying, candles/underlying=<U>/<stamp>-<id>.parquet,
    so a study of one name opens only its own files. Returns the paths written."""
    if df is None or df.empty:
        return []
    out = df.reindex(columns=CANDLE_COLUMNS).copy()
    out["ts"] = pd.to_datetime(out["ts"], utc=True)
    out["collected_at"] = pd.to_datetime(out["collected_at"], utc=True)
    for col in ("symbol", "underlying", "expiry", "kind", "interval", "source"):
        out[col] = out[col].astype("string")
    for col in ("strike", "open", "high", "low", "close", "volume", "vwap"):
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")
    for col in ("imp_volatility", "open_interest"):
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")
    paths = []
    stamp = out["collected_at"].max()
    for underlying, part in out.groupby("underlying", sort=True):
        folder = config.parquet_dir / "candles" / f"underlying={str(underlying).replace('/', '_')}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{stamp:%Y%m%d%H%M%S%f}-{uuid.uuid4().hex[:12]}.parquet"
        tmp = path.with_suffix(".tmp")
        part.drop_duplicates(subset=["symbol", "interval", "ts"], keep="last").to_parquet(
            tmp, index=False
        )
        tmp.replace(path)
        paths.append(path)
    return paths


def session_folder(config: Config, table: str, underlying: str, day: str) -> Path:
    """<table>/underlying=<U>/date=<YYYY-MM-DD>: one folder per name and session."""
    safe = str(underlying).replace("/", "_")
    return config.parquet_dir / table / f"underlying={safe}" / f"date={day}"


def append_session(
    df: pd.DataFrame, table: str, config: Config, underlying: str, day: str
) -> Path | None:
    """Store one flush of the recorder as a new ZSTD file in its name's session folder."""
    if df is None or df.empty:
        return None
    folder = session_folder(config, table, underlying, day)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = pd.Timestamp.now(tz="UTC")
    path = folder / f"{stamp:%H%M%S%f}-{uuid.uuid4().hex[:12]}.parquet"
    tmp = path.with_suffix(".tmp")
    df.to_parquet(tmp, index=False, compression="zstd")
    tmp.replace(path)
    return path


def _stream_merge(files: list[Path], target: Path) -> int:
    """Merge large files through DuckDB, which streams rather than loading a session's rows
    into memory, then check the count and delete the originals."""
    import duckdb
    import pyarrow.parquet as pq

    want = sum(pq.ParquetFile(f).metadata.num_rows for f in files)
    tmp = target.with_suffix(".tmp")
    names = ", ".join("'" + str(f).replace("'", "''") + "'" for f in files)
    out = str(tmp).replace("'", "''")
    with duckdb.connect() as conn:
        conn.execute("SET TimeZone='UTC'")
        conn.execute(
            f"COPY (SELECT * FROM read_parquet([{names}], union_by_name=true)) "
            f"TO '{out}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    if pq.ParquetFile(tmp).metadata.num_rows != want:
        tmp.unlink()
        raise OSError(f"merged file for {target.parent} is short; originals kept")
    tmp.replace(target)
    for f in files:
        f.unlink()
    return len(files)


DAY_TABLES = (
    "option_chain",
    "market_metrics",
    "iv_term",
    "instruments",
    "option_contracts",
    "future_contracts",
    "universe_membership",
)
# The recorder's tables (collector.recorder): one folder per underlying and session date.
SESSION_TABLES = ("option_quotes_1m", "option_ticks")


def _merge(files: list[Path], target: Path, key: list[str] | None = None) -> int:
    """Write the files' rows as one file at target, then delete the files. With key, keep one
    row per key, the latest collected. The originals go only after the merged file is in place
    with every row they held, so a crash leaves duplicates (which reads drop), never a gap."""
    frames = [df for df in (pd.read_parquet(f) for f in files) if not df.empty]
    if not frames:
        for f in files:
            f.unlink()
        return len(files)
    merged = pd.concat(frames, ignore_index=True)
    if key:
        merged = merged.sort_values("collected_at").drop_duplicates(subset=key, keep="last")
    tmp = target.with_suffix(".tmp")
    merged.to_parquet(tmp, index=False)
    if len(pd.read_parquet(tmp, columns=[merged.columns[0]])) != len(merged):
        tmp.unlink()
        raise OSError(f"merged file for {target.parent} is short; originals kept")
    tmp.replace(target)
    for f in files:
        f.unlink()
    return len(files)


def compact(config: Config, today) -> dict[str, int]:
    """Merge the many small append-only files into few, so years of pulls stay cheap to scan.
    Each finished day partition of the per-pull tables becomes one file; each underlying's candles
    from a finished month become one file, one row per candle; each finished session of the
    recorder's tables becomes one file per name. Today's files and this month's candles are left
    alone, since writers are still adding to them. Returns files merged away per table."""
    day = pd.Timestamp(today).date()
    done: dict[str, int] = {}
    for table in DAY_TABLES:
        n = 0
        for folder in sorted((config.parquet_dir / table).glob("year=*/month=*/day=*")):
            y, m, d = (int(part.split("=")[1]) for part in folder.parts[-3:])
            files = sorted(folder.glob("*.parquet"))
            if (y, m, d) >= (day.year, day.month, day.day) or len(files) < 2:
                continue
            key = PK_CHAIN if table == "option_chain" else None
            n += _merge(files, folder / f"000000000000-{uuid.uuid4().hex[:12]}.parquet", key)
        done[table] = n
    month = f"{day:%Y%m}"
    n = 0
    for folder in sorted((config.parquet_dir / "candles").glob("underlying=*")):
        by_month: dict[str, list[Path]] = {}
        for f in sorted(folder.glob("*.parquet")):
            by_month.setdefault(f.name[:6], []).append(f)
        for ym, files in by_month.items():
            if ym < month and len(files) > 1:
                name = f"{ym}01000000000000-{uuid.uuid4().hex[:12]}.parquet"
                n += _merge(files, folder / name, ["symbol", "interval", "ts"])
    done["candles"] = n
    for table in SESSION_TABLES:
        n = 0
        for folder in sorted((config.parquet_dir / table).glob("underlying=*/date=*")):
            files = sorted(folder.glob("*.parquet"))
            if folder.name.split("=", 1)[1] >= f"{day:%Y-%m-%d}" or len(files) < 2:
                continue
            n += _stream_merge(files, folder / f"000000000000-{uuid.uuid4().hex[:12]}.parquet")
        done[table] = n
    return done

"""The recorder's live snapshot: the latest price of every instrument and the latest minute row of
every streamed option contract, rewritten each minute of the session (collector.recorder). The
dashboard reads it instead of opening a DXLink connection of its own, so the recorder can hold
every session a login allows.

    live/underlyings.parquet         one row per instrument: bid, ask, last, mark, closes
    live/options/<name>.parquet      one row per streamed contract: its latest minute row

Each file is written whole to a temp name and renamed, so a reader never sees half of one. A
snapshot older than max_age is treated as absent: outside the session the dashboard falls back
to stored data.
"""

from __future__ import annotations

import math
from pathlib import Path

import pandas as pd

from alphasurface.config import Config

MAX_AGE = pd.Timedelta(minutes=5)


def folder(config: Config) -> Path:
    return config.data_dir / "live"


def _write(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    df.to_parquet(tmp, index=False)
    tmp.replace(path)


def write_underlyings(config: Config, rows: list[dict]) -> None:
    if rows:
        _write(pd.DataFrame(rows), folder(config) / "underlyings.parquet")


def write_options(config: Config, name: str, frame: pd.DataFrame) -> None:
    if frame is not None and not frame.empty:
        _write(frame, folder(config) / "options" / f"{name.replace('/', '_')}.parquet")


def _fresh(df: pd.DataFrame, col: str, now: pd.Timestamp, max_age: pd.Timedelta) -> pd.DataFrame:
    if df.empty or col not in df:
        return df.iloc[0:0]
    at = pd.to_datetime(df[col], utc=True)
    return df[now - at <= max_age]


def underlyings(
    config: Config, now: pd.Timestamp | None = None, max_age: pd.Timedelta = MAX_AGE
) -> dict[str, dict]:
    """Latest price per instrument (tastytrade spelling) from a fresh snapshot, else empty."""
    path = folder(config) / "underlyings.parquet"
    if not path.exists():
        return {}
    now = now or pd.Timestamp.now(tz="UTC")
    try:
        df = _fresh(pd.read_parquet(path), "at", now, max_age)
    except Exception:
        return {}
    return {str(r["symbol"]): r for r in df.to_dict("records")}


def chain(
    config: Config,
    name: str,
    expiries: list[str] | None = None,
    now: pd.Timestamp | None = None,
    max_age: pd.Timedelta = MAX_AGE,
) -> pd.DataFrame:
    """A name's latest streamed contracts as chain rows (collector.chains columns plus implied
    vol), for these expiries; empty without a fresh snapshot."""
    path = folder(config) / "options" / f"{name.replace('/', '_')}.parquet"
    if not path.exists():
        return pd.DataFrame()
    now = now or pd.Timestamp.now(tz="UTC")
    try:
        df = _fresh(pd.read_parquet(path), "ts", now, max_age)
    except Exception:
        return pd.DataFrame()
    if expiries:
        df = df[df["expiry"].isin(expiries)]
    if df.empty:
        return df
    out = pd.DataFrame(
        {
            "ts": pd.to_datetime(df["ts"], utc=True),
            "symbol": df["underlying"],
            "expiry": df["expiry"],
            "strike": df["strike"],
            "kind": df["kind"],
            "bid": df["bid"],
            "ask": df["ask"],
            "last": df["last"],
            "volume": df["volume"].fillna(0.0),
            "open_interest": df["open_interest"].fillna(0.0),
            "underlying": df["underlying_price"],
            "underlying_prev": df.get("underlying_prev", math.nan),
            "change": math.nan,
            "last_trade": df.get("trade_time", pd.NaT),
            "settlement": df.get("settlement"),
            "iv": df["iv"],
        }
    )
    return out.reset_index(drop=True)

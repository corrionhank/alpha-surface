"""DuckDB connection and views over the Parquet store. Table DDL: docs/schema.md."""

from __future__ import annotations

import duckdb
import pandas as pd

from alphasurface.config import Config

OHLCV_COLUMNS = ["ts", "symbol", "interval", "open", "high", "low", "close", "volume"]
PK_OHLCV = ["ts", "symbol", "interval"]
NY = "America/New_York"


def session_dates(ts: pd.Series) -> pd.Series:
    """Daily bar stamps to their session date at 00:00 New York, in UTC.

    Providers stamp a daily bar at midnight in some timezone: Yahoo uses the exchange's (New
    York for most symbols, Chicago for Cboe indices) and other vendors use UTC, so one session
    can arrive under several instants and slip past the (ts, symbol, interval) key. A stamp in
    the New York evening, 18:00 or later, is a midnight east of New York and belongs to the
    next day's session.
    """
    ny = pd.to_datetime(ts, utc=True).dt.tz_convert(NY)
    return (ny + pd.Timedelta(hours=6)).dt.normalize().dt.tz_convert("UTC")


def normalize_daily(df: pd.DataFrame) -> pd.DataFrame:
    """The same frame with every 1d bar stamped by session_dates(). Other intervals untouched."""
    if df is None or df.empty or "interval" not in df:
        return df
    daily = df["interval"] == "1d"
    if not daily.any():
        return df
    out = df.copy()
    out["ts"] = pd.to_datetime(out["ts"], utc=True)
    out.loc[daily, "ts"] = session_dates(out.loc[daily, "ts"])
    return out


# Raw option quotes as the gateway (collector.feed) stored them: provider contract columns plus
# when and from where. Nothing derived; implied vol is solved at read time.
CHAIN_COLUMNS = [
    "collected_at",
    "source",
    "symbol",
    "expiry",
    "strike",
    "kind",
    "bid",
    "ask",
    "last",
    "volume",
    "open_interest",
    "underlying",
    "underlying_prev",
    "change",
    "last_trade",
]
PK_CHAIN = ["collected_at", "source", "symbol", "expiry", "strike", "kind"]
CHAIN_TYPES = {
    "collected_at": "TIMESTAMPTZ",
    "source": "VARCHAR",
    "symbol": "VARCHAR",
    "expiry": "VARCHAR",
    "strike": "DOUBLE",
    "kind": "VARCHAR",
    "bid": "DOUBLE",
    "ask": "DOUBLE",
    "last": "DOUBLE",
    "volume": "DOUBLE",
    "open_interest": "DOUBLE",
    "underlying": "DOUBLE",
    "underlying_prev": "DOUBLE",
    "change": "DOUBLE",
    "last_trade": "TIMESTAMPTZ",
}

# Daily (or intraday) candles from the DXLink history feed, options and underlyings alike:
# what the backfill collects (collector.history). Underlying rows leave expiry, strike and kind
# empty. imp_volatility and open_interest are as dxfeed sends them.
CANDLE_TYPES = {
    "ts": "TIMESTAMPTZ",
    "symbol": "VARCHAR",
    "underlying": "VARCHAR",
    "expiry": "VARCHAR",
    "strike": "DOUBLE",
    "kind": "VARCHAR",
    "interval": "VARCHAR",
    "open": "DOUBLE",
    "high": "DOUBLE",
    "low": "DOUBLE",
    "close": "DOUBLE",
    "volume": "DOUBLE",
    "vwap": "DOUBLE",
    "imp_volatility": "DOUBLE",
    "open_interest": "DOUBLE",
    "collected_at": "TIMESTAMPTZ",
    "source": "VARCHAR",
}
CANDLE_COLUMNS = list(CANDLE_TYPES)
PK_CANDLE = ["symbol", "interval", "ts"]

# The recorder's one-minute rows (collector.recorder): every streamed contract's latest quote,
# trade, Greeks and open interest at each minute of the session, with the source's own times.
QUOTE_1M_TYPES = {
    "ts": "TIMESTAMPTZ",  # the minute, UTC
    "underlying": "VARCHAR",
    "symbol": "VARCHAR",  # streamer symbol, .SPXW261218C7000
    "root": "VARCHAR",
    "expiry": "VARCHAR",
    "strike": "DOUBLE",
    "kind": "VARCHAR",
    "profile": "VARCHAR",
    "tier": "VARCHAR",
    "bid": "DOUBLE",
    "ask": "DOUBLE",
    "bid_size": "DOUBLE",
    "ask_size": "DOUBLE",
    "last": "DOUBLE",
    "last_size": "DOUBLE",
    "volume": "DOUBLE",  # the day's volume so far
    "open_interest": "DOUBLE",
    "iv": "DOUBLE",
    "delta": "DOUBLE",
    "gamma": "DOUBLE",
    "theta": "DOUBLE",
    "vega": "DOUBLE",
    "rho": "DOUBLE",
    "theo": "DOUBLE",
    "underlying_price": "DOUBLE",
    "quote_time": "TIMESTAMPTZ",
    "trade_time": "TIMESTAMPTZ",
    "greeks_time": "TIMESTAMPTZ",
    "greeks_from": "VARCHAR",  # tastytrade (its Greeks event) or quotes (solved from the mid)
}
QUOTE_1M_COLUMNS = list(QUOTE_1M_TYPES)

# Raw events of the full_ticks names as DXLink delivered them: one row per Quote, Greeks, Trade
# or Summary event, the fields that event type carries filled and the rest empty.
TICK_TYPES = {
    "received_at": "TIMESTAMPTZ",
    "underlying": "VARCHAR",
    "symbol": "VARCHAR",
    "event": "VARCHAR",
    "time": "TIMESTAMPTZ",  # the source's time: the trade, the Greeks, the later side of a quote
    "sequence": "DOUBLE",
    "bid": "DOUBLE",
    "ask": "DOUBLE",
    "bid_size": "DOUBLE",
    "ask_size": "DOUBLE",
    "bid_time": "TIMESTAMPTZ",
    "ask_time": "TIMESTAMPTZ",
    "price": "DOUBLE",
    "size": "DOUBLE",
    "change": "DOUBLE",
    "day_volume": "DOUBLE",
    "day_turnover": "DOUBLE",
    "theo": "DOUBLE",
    "iv": "DOUBLE",
    "delta": "DOUBLE",
    "gamma": "DOUBLE",
    "theta": "DOUBLE",
    "rho": "DOUBLE",
    "vega": "DOUBLE",
    "open_interest": "DOUBLE",
    "day_open": "DOUBLE",
    "day_high": "DOUBLE",
    "day_low": "DOUBLE",
    "day_close": "DOUBLE",
    "prev_close": "DOUBLE",
    "prev_volume": "DOUBLE",
}
TICK_COLUMNS = list(TICK_TYPES)

_OHLCV_EMPTY_VIEW = """
CREATE OR REPLACE VIEW ohlcv AS
SELECT
    CAST(NULL AS TIMESTAMPTZ) AS ts,
    CAST(NULL AS VARCHAR)     AS symbol,
    CAST(NULL AS VARCHAR)     AS interval,
    CAST(NULL AS DOUBLE)      AS open,
    CAST(NULL AS DOUBLE)      AS high,
    CAST(NULL AS DOUBLE)      AS low,
    CAST(NULL AS DOUBLE)      AS close,
    CAST(NULL AS BIGINT)      AS volume
WHERE FALSE
"""


def ohlcv_glob(config: Config) -> str:
    return str(config.parquet_dir / "ohlcv" / "**" / "*.parquet")


def chain_glob(config: Config) -> str:
    return str(config.parquet_dir / "option_chain" / "**" / "*.parquet")


def _has_parquet(config: Config, table: str = "ohlcv") -> bool:
    root = config.parquet_dir / table
    return root.exists() and any(root.rglob("*.parquet"))


def _chain_view(config: Config) -> str:
    """Every stored pull, one row per contract per pull. Each pull is its own file, so a retried
    write can leave the same rows twice; the window keeps one per primary key at read time."""
    if not _has_parquet(config, "option_chain"):
        cols = ", ".join(f"CAST(NULL AS {t}) AS {c}" for c, t in CHAIN_TYPES.items())
        return f"CREATE OR REPLACE VIEW option_chain AS SELECT {cols} WHERE FALSE"
    cols = ", ".join(f"CAST({c} AS {t}) AS {c}" for c, t in CHAIN_TYPES.items())
    glob = chain_glob(config).replace("'", "''")
    pk = ", ".join(PK_CHAIN)
    return (
        f"CREATE OR REPLACE VIEW option_chain AS SELECT {cols} FROM read_parquet('{glob}', "
        f"hive_partitioning=true, union_by_name=true) "
        f"QUALIFY row_number() OVER (PARTITION BY {pk}) = 1"
    )


def _candle_view(config: Config) -> str:
    """One row per symbol, interval and candle: a top-up re-fetches the last few sessions, and
    the latest collected copy of a candle wins (an open session's candle is still changing)."""
    if not _has_parquet(config, "candles"):
        cols = ", ".join(f"CAST(NULL AS {t}) AS {c}" for c, t in CANDLE_TYPES.items())
        return f"CREATE OR REPLACE VIEW candles AS SELECT {cols} WHERE FALSE"
    cols = ", ".join(f"CAST({c} AS {t}) AS {c}" for c, t in CANDLE_TYPES.items())
    glob = str(config.parquet_dir / "candles" / "**" / "*.parquet").replace("'", "''")
    return (
        f"CREATE OR REPLACE VIEW candles AS SELECT {cols} FROM read_parquet('{glob}', "
        f"hive_partitioning=false, union_by_name=true) "
        f"QUALIFY row_number() OVER (PARTITION BY {', '.join(PK_CANDLE)} "
        f"ORDER BY collected_at DESC) = 1"
    )


def _session_view(config: Config, table: str, types: dict[str, str]) -> str:
    """The recorder's tables, read straight from their files: rows are unique as written."""
    if not _has_parquet(config, table):
        cols = ", ".join(f"CAST(NULL AS {t}) AS {c}" for c, t in types.items())
        return f"CREATE OR REPLACE VIEW {table} AS SELECT {cols} WHERE FALSE"
    cols = ", ".join(f"CAST({c} AS {t}) AS {c}" for c, t in types.items())
    glob = str(config.parquet_dir / table / "**" / "*.parquet").replace("'", "''")
    return (
        f"CREATE OR REPLACE VIEW {table} AS SELECT {cols} FROM read_parquet('{glob}', "
        f"hive_partitioning=false, union_by_name=true)"
    )


def ensure_views(conn: duckdb.DuckDBPyConnection, config: Config) -> None:
    if _has_parquet(config):
        cols = ", ".join(OHLCV_COLUMNS)
        glob = ohlcv_glob(config).replace("'", "''")  # CREATE VIEW cannot bind params
        conn.execute(
            f"CREATE OR REPLACE VIEW ohlcv AS "
            f"SELECT {cols} FROM read_parquet('{glob}', hive_partitioning=true)"
        )
    else:
        conn.execute(_OHLCV_EMPTY_VIEW)  # typed empty view before any data exists
    conn.execute(_chain_view(config))
    conn.execute(_candle_view(config))
    conn.execute(_session_view(config, "option_quotes_1m", QUOTE_1M_TYPES))
    conn.execute(_session_view(config, "option_ticks", TICK_TYPES))


def connect(config: Config, *, persistent: bool = True) -> duckdb.DuckDBPyConnection:
    """persistent=True opens market.duckdb (writable); False is in-memory with no file lock."""
    if persistent:
        config.data_dir.mkdir(parents=True, exist_ok=True)
        conn = duckdb.connect(str(config.db_path))
    else:
        conn = duckdb.connect()
    conn.execute("SET TimeZone='UTC'")
    ensure_views(conn, config)
    return conn

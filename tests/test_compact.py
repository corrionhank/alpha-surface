"""Compaction merges finished days and months of small files without changing what reads see
(storage.writer.compact)."""

from __future__ import annotations

import pandas as pd

from alphasurface.collector.chains import SyntheticChains
from alphasurface.config import Config
from alphasurface.storage import reference, schema, writer


def files(root, table):
    return sorted((root / "parquet" / table).rglob("*.parquet"))


def test_finished_days_merge_into_one_file_and_reads_do_not_change(tmp_path):
    config = Config(data_dir=tmp_path)
    src = SyntheticChains()
    expiry = src.expirations("SPY")[1]
    for day, hours in (
        ("2026-11-24", (14, 15, 16)),
        ("2026-11-25", (14, 15)),
        ("2026-11-26", (14, 15)),
    ):
        for h in hours:
            at = pd.Timestamp(f"{day} {h}:00", tz="UTC")
            board = src.chain("SPY", [expiry]).assign(ts=at)
            writer.append_chain(board, "tastytrade", config)
            writer.append_chain(board, "tastytrade", config)  # a retried write: same rows twice
            metrics = pd.DataFrame(
                [{"collected_at": at, "source": "t", "symbol": "SPY", "ivx": h / 100}]
            )
            reference.append(metrics, "market_metrics", config)

    def view():
        conn = schema.connect(config, persistent=False)
        return conn.execute("SELECT * FROM option_chain ORDER BY ALL").df()

    before_chain = view()
    before_metrics = reference.read("market_metrics", config)
    assert len(files(tmp_path, "option_chain")) == 14

    done = writer.compact(config, pd.Timestamp("2026-11-26").date())
    assert done["option_chain"] == 10 and done["market_metrics"] == 5
    # Two days merged into one file each; today's four pulls untouched.
    assert len(files(tmp_path, "option_chain")) == 2 + 4
    pd.testing.assert_frame_equal(view(), before_chain)
    after_metrics = reference.read("market_metrics", config)
    pd.testing.assert_frame_equal(
        after_metrics.reset_index(drop=True), before_metrics.reset_index(drop=True)
    )
    assert writer.compact(config, pd.Timestamp("2026-11-26").date())["option_chain"] == 0


def test_candles_merge_per_finished_month_keeping_the_latest_copy(tmp_path):
    config = Config(data_dir=tmp_path)

    def candle(day, close, collected):
        return {
            "ts": pd.Timestamp(day, tz="America/New_York").tz_convert("UTC"),
            "symbol": "SPY",
            "underlying": "SPY",
            "interval": "1d",
            "close": close,
            "collected_at": pd.Timestamp(collected, tz="UTC"),
            "source": "tastytrade",
        }

    writer.append_candles(pd.DataFrame([candle("2026-10-01", 1.0, "2026-10-02")]), config)
    writer.append_candles(pd.DataFrame([candle("2026-10-01", 2.0, "2026-10-03")]), config)
    writer.append_candles(pd.DataFrame([candle("2026-11-02", 3.0, "2026-11-03")]), config)
    writer.append_candles(pd.DataFrame([candle("2026-11-03", 4.0, "2026-11-04")]), config)
    assert writer.compact(config, pd.Timestamp("2026-11-28").date())["candles"] == 2
    left = files(tmp_path, "candles")
    assert len(left) == 3  # October merged; November is still being written
    october = pd.read_parquet(left[0])
    assert october["close"].tolist() == [2.0]  # the copy collected last
    conn = schema.connect(config, persistent=False)
    assert conn.execute("SELECT count(*) FROM candles").fetchone()[0] == 3

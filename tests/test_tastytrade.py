"""tastytrade plumbing, offline: the SDK and the streamer are replaced with fakes."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from alphasurface.collector import chains, tasty
from alphasurface.collector.tastytrade_collector import metrics_frames


def _row(bid, ask, last=math.nan, prev=100.0, close=math.nan, oi=0.0, vol=0.0, t=None):
    return {
        "bid": bid,
        "ask": ask,
        "last": last,
        "volume": vol,
        "last_time": t,
        "open_interest": oi,
        "prev_close": prev,
        "day_close": close,
    }


def test_mark_prefers_mid_then_falls_back():
    assert tasty.mark(_row(1.0, 1.2)) == pytest.approx(1.1)
    assert tasty.mark(_row(0.0, 0.0, last=2.5)) == 2.5
    assert tasty.mark(_row(math.nan, math.nan, close=3.0)) == 3.0
    assert tasty.mark(_row(math.nan, math.nan, prev=4.0)) == 4.0


def test_metrics_frames_normalize_units():
    m = NS(
        symbol="SPY",
        implied_volatility_index=Decimal("0.154"),
        implied_volatility_index_5_day_change=Decimal("-0.01"),
        implied_volatility_index_rank="0.30",
        implied_volatility_index_rank_source="tos",
        tw_implied_volatility_index_rank=Decimal("0.12"),
        tos_implied_volatility_index_rank=Decimal("0.30"),
        implied_volatility_percentile="0.157",
        implied_volatility_30_day=Decimal("15.41"),
        historical_volatility_30_day=Decimal("9.88"),
        historical_volatility_60_day=Decimal("11"),
        historical_volatility_90_day=None,
        iv_hv_30_day_difference=Decimal("5.53"),
        liquidity_rating=4,
        beta=Decimal("1"),
        corr_spy_3month=Decimal("1"),
        earnings=NS(expected_report_date=date(2026, 10, 29), time_of_day="AMC"),
        dividend_ex_date=None,
        updated_at=datetime(2026, 10, 8, 21, 6),
        option_expiration_implied_volatilities=[
            NS(
                expiration_date=date(2026, 10, 16),
                settlement_type="PM",
                option_chain_type="Standard",
                implied_volatility=Decimal("0.13"),
            )
        ],
    )
    frame, term = metrics_frames([m], pd.Timestamp("2026-10-08 21:10", tz="UTC"))
    r = frame.iloc[0]
    assert r["iv30"] == pytest.approx(0.1541) and r["hv30"] == pytest.approx(
        0.0988
    )  # percent -> decimal
    assert r["ivx"] == pytest.approx(0.154) and r["iv_rank"] == pytest.approx(0.30)
    assert math.isnan(r["hv90"]) and r["iv_hv_diff"] == pytest.approx(5.53)  # vol points kept
    assert term.iloc[0]["expiry"] == "2026-10-16" and term.iloc[0]["iv"] == pytest.approx(0.13)


def _nested():
    strikes = [
        NS(
            strike_price=Decimal(k),
            call=f"SPY C{k}",
            put=f"SPY P{k}",
            call_streamer_symbol=f".SPYC{k}",
            put_streamer_symbol=f".SPYP{k}",
        )
        for k in (50, 95, 100, 105, 200)
    ]
    exp = NS(expiration_date=date(2026, 10, 16), settlement_type="PM", strikes=strikes)
    return [NS(expirations=[exp])]


def test_chain_from_nested_and_stream(monkeypatch):
    def quotes(symbols, wait=3.0):
        out = {"SPY": _row(99.9, 100.1, prev=99.0)}
        out.update(
            {
                s: _row(1.0, 1.1, last=1.05, prev=1.0, oi=10, vol=5, t=1_790_000_000_000)
                for s in symbols
                if s.startswith(".")
            }
        )
        return out

    monkeypatch.setattr(tasty, "nested_chain", lambda symbol: _nested())
    monkeypatch.setattr(tasty, "stream_quotes", quotes)
    df = chains.TastytradeChains().chain("SPY")
    assert set(df["strike"]) == {95.0, 100.0, 105.0}  # 50 and 200 fall outside the 25% band
    assert len(df) == 6 and set(df["kind"]) == {"call", "put"}
    assert df["underlying"].iloc[0] == pytest.approx(100.0)
    assert df["underlying_prev"].iloc[0] == pytest.approx(99.0)
    assert df["change"].iloc[0] == pytest.approx(0.05)
    assert list(df.columns) == chains.CHAIN_COLUMNS + chains.EXTRA_COLUMNS
    assert (df["settlement"] == "PM").all()
    assert chains.TastytradeChains().expirations("SPY") == ["2026-10-16"]


def test_not_configured_falls_back(monkeypatch):
    monkeypatch.setattr(tasty, "ready", lambda: False)
    assert chains.default_source() == "synthetic"
    assert chains.source_label("synthetic") == "sample data"
    assert chains.source_label("yfinance") == "yfinance, delayed"


def test_strike_band_scales_with_tenor():
    from alphasurface.collector.chains import TastytradeChains

    band = TastytradeChains().band
    assert band(0) == band(1) == 0.08
    assert 0.11 < band(7) < 0.13
    assert 0.24 < band(30) < 0.26
    assert band(180) == band(365) == 0.60


def test_a_malformed_token_never_reaches_the_sign_in(monkeypatch):
    monkeypatch.undo()  # conftest's stand-in client; this test needs the real one
    from alphasurface.config import Config, Tastytrade

    token = "eyJhbGciOiJFZERTQSJ9"  # gitleaks:allow (a lone JWT header, {"alg":"EdDSA"})
    bad = Config(data_dir=".", tastytrade=Tastytrade("secret", token))
    monkeypatch.setattr(tasty, "load_config", lambda: bad)
    monkeypatch.setattr(tasty, "_Client", lambda creds: pytest.fail("sign-in attempted"))
    monkeypatch.setattr(tasty, "_client", None)
    monkeypatch.setattr(tasty, "_failed", None)
    assert not tasty.ready() and "incomplete" in tasty.problem()
    with pytest.raises(tasty.NotConfigured, match="incomplete"):
        tasty.client()
    assert tasty._failed is None  # not counted as a failed sign-in either


def test_opening_a_session_puts_the_sdk_logger_back_to_warning(monkeypatch):
    import tastytrade as sdk

    from alphasurface.config import Tastytrade

    class FakeSession:
        def __init__(self, *args, **kwargs):
            pass

        async def refresh(self):
            pass

    monkeypatch.setattr(sdk, "Session", FakeSession)
    sdk_log = logging.getLogger("tastytrade")
    previous = sdk_log.level
    sdk_log.setLevel(logging.DEBUG)  # what the SDK's first import does
    try:
        client = object.__new__(tasty._Client)  # just the opening step: no thread, no streamer
        asyncio.run(client._open(Tastytrade("secret", "a.b.c")))
        assert sdk_log.level == logging.WARNING
    finally:
        sdk_log.setLevel(previous)


def test_candle_periods_compare_as_dxfeed_writes_them():
    assert tasty.candle_period("1d") == "d" and tasty.candle_period("1h") == "h"
    assert tasty.candle_period("5m") == "5m" and tasty.candle_period("d") == "d"
    assert tasty.candle_key("AAPL{=d,a=s,tho=true}") == ("AAPL", tasty.candle_period("1d"))
    assert tasty.candle_key(".SPY270115C600{tho=true,=d,a=s}") == (".SPY270115C600", "d")
    assert tasty.candle_key("SPY{=5m,a=s,tho=true}") == ("SPY", "5m")


def test_a_1d_request_collects_the_candles_the_feed_labels_d():
    """dxfeed echoes a 1d subscription as {=d,...}; the request has to find those events."""
    t0 = int(pd.Timestamp("2026-11-02 14:30", tz="UTC").timestamp() * 1000)

    class FakeStreamer:
        def __init__(self):
            self.queue: asyncio.Queue = asyncio.Queue()
            self.removed: list[tuple[str, str]] = []
            self.every_hour: list[bool] = []

        async def subscribe_candle(
            self, symbols, interval, start_time=None, extended_trading_hours=False
        ):
            self.every_hour.append(extended_trading_hours)
            unit, _, rest = interval.partition(",")
            echoed = f"{'d' if unit in ('1d', 'd') else unit},{rest}"
            for sym in symbols:
                for day in range(3):
                    await self.queue.put(
                        NS(
                            event_symbol=f"{sym}{{={echoed}}}",
                            time=t0 + day * 86_400_000,
                            close=Decimal("100"),
                            remove=False,
                            snapshot_end=day == 2,
                            snapshot_snip=False,
                        )
                    )

        async def unsubscribe_candle(self, ticker, interval=None, extended_trading_hours=False):
            self.every_hour.append(extended_trading_hours)
            self.removed.append((ticker, interval))

        async def listen(self, cls):
            while True:
                yield await self.queue.get()

    async def go():
        stream = object.__new__(tasty._Stream)
        stream.bars, stream.bars_done, stream.bar_locks = {}, set(), {}
        stream.streamer = fake = FakeStreamer()

        async def up():
            return None

        stream._ensure_up = up
        pump = asyncio.create_task(stream._pump_candles(fake, object))
        try:
            start = pd.Timestamp("2026-01-01", tz="UTC")
            got = await stream.candles(["AAPL", ".SPY270115C600"], "1d", start, 3.0, 0.3)
            return got, fake
        finally:
            pump.cancel()

    got, fake = asyncio.run(go())
    assert [len(got[s]) for s in ("AAPL", ".SPY270115C600")] == [3, 3]
    assert fake.removed == [("AAPL", "d,a=s"), (".SPY270115C600", "d,a=s")]
    # Never the SDK's regular-hours flag: it turns daily candles into partial ones.
    assert fake.every_hour == [True, True, True]

"""Earnings calendar: Yahoo's list completed from tastytrade metrics for tracked names, and the
upcoming and reported windows the News page shows."""

from __future__ import annotations

import math

import pandas as pd

from alphasurface.derive import earnings

TODAY = pd.Timestamp("2026-10-15")


def _listed() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "symbol": ["TSLA", "NFLX", "KLAC", "NOW", "MSFT"],
            "company": ["Tesla", "Netflix", "KLA", "ServiceNow", "Microsoft"],
            "market_cap": [1.2e12, 5e11, 2.2e11, 1.5e11, 4e12],
            # 20:00 UTC is 16:00 New York: the date stays the same
            "time": pd.to_datetime(
                [
                    "2026-10-21 20:00",
                    "2026-10-14 20:00",
                    "2026-10-21 20:00",
                    "2026-10-21 20:00",
                    "2026-10-28 20:00",
                ],
                utc=True,
            ),
            "timing": ["AMC", "AMC", "AMC", "AMC", "AMC"],
            "eps_estimate": [0.55, 5.1, 1.18, 1.02, 4.72],
            "eps_actual": [math.nan, 5.4, math.nan, math.nan, math.nan],
            "surprise": [math.nan, 0.059, math.nan, math.nan, math.nan],
        }
    )


def _metrics() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "symbol": ["TSLA", "AAPL", "SPY"],
            "earnings_date": pd.to_datetime(["2026-10-21", "2026-11-02", None]),
            "earnings_time": ["AMC", "BTO", None],
            "ivx": [0.55, 0.28, 0.14],
            "iv_rank": [0.4, 0.3, 0.2],
        }
    )


def test_calendar_adds_tracked_names_yahoo_misses_and_marks_them():
    cal = earnings.calendar(_listed(), _metrics(), ["TSLA", "AAPL", "SPY"])
    aapl = cal[cal["symbol"] == "AAPL"].iloc[0]
    assert aapl["date"] == pd.Timestamp("2026-11-02") and aapl["timing"] == "Before open"
    assert (cal["symbol"] == "TSLA").sum() == 1  # Yahoo's row, not a second one from metrics
    tsla = cal[cal["symbol"] == "TSLA"].iloc[0]
    assert tsla["tracked"] and tsla["ivx"] == 0.55 and tsla["timing"] == "After close"
    assert "SPY" not in set(cal["symbol"])  # no date, nothing to show
    oct21 = cal[cal["date"] == pd.Timestamp("2026-10-21")]
    assert list(oct21["symbol"]) == ["TSLA", "KLAC", "NOW"]  # tracked first, then by cap


def test_calendar_from_metrics_alone_and_from_nothing():
    cal = earnings.calendar(pd.DataFrame(), _metrics(), ["AAPL"])
    assert list(cal["symbol"]) == ["AAPL"]
    assert earnings.calendar(pd.DataFrame(), pd.DataFrame(), ["AAPL"]).empty


def test_window_caps_untracked_names_per_day_and_orders_by_direction():
    cal = earnings.calendar(_listed(), _metrics(), ["TSLA", "AAPL"])
    up = earnings.window(cal, TODAY, upcoming=True, days=14, per_day=1)
    assert list(up["symbol"]) == ["TSLA", "KLAC", "MSFT"]  # NOW is the second untracked name
    assert up["date"].is_monotonic_increasing
    done = earnings.window(cal, TODAY, upcoming=False, days=7, per_day=8)
    assert list(done["symbol"]) == ["NFLX"]

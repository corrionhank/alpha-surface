"""Shared test setup."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_tastytrade(monkeypatch, request):
    """Tests never reach tastytrade, whatever is in .env: pages fall back to stored or sample
    data. tests/test_tastytrade.py fakes the SDK itself."""
    from alphasurface.collector import tasty

    monkeypatch.setattr(tasty, "ready", lambda: False)
    monkeypatch.setattr(
        tasty, "client", lambda: (_ for _ in ()).throw(tasty.NotConfigured("tests"))
    )


@pytest.fixture(autouse=True)
def _no_yahoo(monkeypatch):
    """Bar top-ups never reach Yahoo in tests: pages read what is stored. Tests that exercise
    the gateway patch fetch_ohlcv themselves, which overrides this."""
    import pandas as pd

    from alphasurface.collector import yfinance_collector
    from alphasurface.storage import schema

    monkeypatch.setattr(
        yfinance_collector,
        "fetch_ohlcv",
        lambda *a, **k: pd.DataFrame(columns=schema.OHLCV_COLUMNS),
    )


@pytest.fixture
def same_day_chain():
    """Factory for an NDX-like same-day chain: Black-76 values off a skewed SVI smile, two-sided
    quotes a percent wide, three hours before the PM close unless told otherwise."""
    import math

    import numpy as np
    import pandas as pd

    from alphasurface.derive.forward import black76_price

    def make(
        expiry: str = "2026-10-15",
        settlement: str = "PM",
        now: str = "2026-10-15 13:00",
        spot: float = 30000.0,
        rate: float = 0.04,
        hours: float = 3.0,
    ) -> pd.DataFrame:
        T, atm = hours / (365 * 24), 0.35
        F = spot * math.exp(rate * T)
        ts = pd.Timestamp(now, tz="America/New_York").tz_convert("UTC")
        rows = []
        for K in np.arange(spot - 1000, spot + 1001, 10.0):
            x = math.log(K / F) / (atm * math.sqrt(T))
            y = 0.4 + 0.5 * (-0.6 * (x - 0.1) + math.sqrt((x - 0.1) ** 2 + 1.0))
            vol = atm * math.sqrt(y)
            for kind in ("call", "put"):
                fair = black76_price(F, K, T, rate, vol, kind)
                if fair < 0.05:
                    continue
                half = max(0.05, fair * 0.01)
                rows.append(
                    {
                        "ts": ts,
                        "symbol": "NDX",
                        "expiry": expiry,
                        "strike": K,
                        "kind": kind,
                        "bid": round(fair - half, 2),
                        "ask": round(fair + half, 2),
                        "last": fair,
                        "volume": 1.0,
                        "open_interest": 1.0,
                        "underlying": spot,
                        "underlying_prev": spot - 50,
                        "settlement": settlement,
                    }
                )
        return pd.DataFrame(rows)

    return make

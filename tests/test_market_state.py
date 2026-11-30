"""Market-state metrics and the regime flag."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from alphasurface.derive import market_state as ms


def test_percentile_rank():
    s = pd.Series([1.0, 2.0, 3.0, 4.0, np.nan])
    assert ms.percentile_rank(s, 2.5) == 0.5
    assert ms.percentile_rank(s, 0.0) == 0.0
    assert ms.percentile_rank(s, 10.0) == 1.0
    assert np.isnan(ms.percentile_rank(pd.Series(dtype=float), 1.0))
    assert np.isnan(ms.percentile_rank(s, float("nan")))


def test_rolling_vol_is_annualized_log_return_stdev():
    rng = np.random.default_rng(3)
    close = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 300))))
    rolled = ms.rolling_vol(close, window=60)
    point = np.log(close.tail(61)).diff().std(ddof=1) * np.sqrt(252) * 100
    assert rolled.iloc[-1] == pytest.approx(point)

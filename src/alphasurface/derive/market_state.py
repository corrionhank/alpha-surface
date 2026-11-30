"""Vol context shared by the gateway, the screener and the rich-or-cheap readings: the app's one
realized vol estimator and percentile rank. Inputs are daily close series; vol is annualized
percent, VIX units. Formulas: docs/formulas.md sections 2 and 9.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

TRADING_DAYS = 252


def percentile_rank(series: pd.Series, value: float) -> float:
    """Fraction of the series strictly below value. NaN if either side is empty."""
    s = series.dropna()
    if s.empty or pd.isna(value):
        return float("nan")
    return float((s < value).mean())


def rolling_vol(
    close: pd.Series, window: int = 21, periods_per_year: float = TRADING_DAYS
) -> pd.Series:
    """Rolling close-to-close realized vol, annualized percent. The app's one RV estimator."""
    logret = np.log(close / close.shift(1))
    return logret.rolling(window).std(ddof=1) * np.sqrt(periods_per_year) * 100

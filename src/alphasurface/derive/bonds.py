"""Fixed-rate bonds and bills: price from yield, yield from price, and rate risk.

Semiannual coupons and semiannually compounded yields, time counted in coupon periods (the
Treasury convention). A quoted price is clean, per 100 face; the value a yield move
changes is the dirty price, clean plus accrued interest. Duration, convexity and DV01 come from
repricing one basis point either side, so a bill, a zero and a coupon bond share one code path.
Formulas: docs/formulas.md section 16.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import brentq

BP = 1e-4


def _schedule(coupon: float, maturity, settle) -> tuple[np.ndarray, np.ndarray, float]:
    """Remaining cash flows per 100 face: (coupon periods from settle, amounts), and accrued
    interest. Periods count actual days within the current period, whole periods after it."""
    mat, s = pd.Timestamp(maturity).normalize(), pd.Timestamp(settle).normalize()
    if mat <= s:
        return np.array([]), np.array([]), 0.0
    dates = [mat]
    while dates[-1] - pd.DateOffset(months=6) > s:
        dates.append(dates[-1] - pd.DateOffset(months=6))
    dates.reverse()
    prev = dates[0] - pd.DateOffset(months=6)
    first = (dates[0] - s).days / max((dates[0] - prev).days, 1)
    periods = first + np.arange(len(dates))
    cf = np.full(len(dates), 100 * coupon / 2)
    cf[-1] += 100
    return periods, cf, 100 * coupon / 2 * (1 - first)


def dirty_price(ytm: float, coupon: float, maturity, settle) -> float:
    """Present value of the remaining cash flows per 100 face. NaN once matured."""
    periods, cf, _ = _schedule(coupon, maturity, settle)
    if not len(periods) or ytm != ytm:
        return math.nan
    return float((cf * (1 + ytm / 2) ** (-periods)).sum())


def accrued(coupon: float, maturity, settle) -> float:
    return _schedule(coupon, maturity, settle)[2]


def ytm_from_price(clean: float, coupon: float, maturity, settle) -> float:
    """Yield that reprices the bond to a clean quote, NaN when none in -5% to 100% does."""
    t, _, acc = _schedule(coupon, maturity, settle)
    if not len(t) or not clean > 0:
        return math.nan
    target = clean + acc

    def gap(y: float) -> float:
        return dirty_price(y, coupon, maturity, settle) - target

    try:
        return float(brentq(gap, -0.05, 1.0, xtol=1e-10))
    except ValueError:
        return math.nan


@dataclass(frozen=True)
class Risk:
    price: float  # dirty, per 100 face
    duration: float  # modified, years
    convexity: float
    dv01: float  # price change per 100 face for yields up 1 bp; negative for a long bond


def risk(ytm: float, coupon: float, maturity, settle) -> Risk:
    p0 = dirty_price(ytm, coupon, maturity, settle)
    if p0 != p0:
        return Risk(math.nan, math.nan, math.nan, math.nan)
    up = dirty_price(ytm + BP, coupon, maturity, settle)
    dn = dirty_price(ytm - BP, coupon, maturity, settle)
    return Risk(
        price=p0,
        duration=(dn - up) / (2 * BP * p0),
        convexity=(up + dn - 2 * p0) / (p0 * BP * BP),
        dv01=(up - dn) / 2,
    )

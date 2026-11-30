"""Standard-deviation bands for the intraday recorder (config/universe.yaml, banded_1m and
narrow_1m):

    band = S * exp(+-n * sigma * sqrt(T))

S is the underlying price, sigma that expiration's at-the-money implied vol, and T the time to
expiration in years: calendar days over 365, or for a same-day expiry what is left of the
session. Calls and puts at every strike inside the band are taken, and at least
min_strikes_each_side strikes below and above the price, so a 0DTE never shrinks to a few.
Pure functions; the recorder supplies the prices and vols.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

import pandas as pd

from alphasurface.collector.contracts import Contract, moneyness
from alphasurface.collector.universe import Band

YEAR_SECONDS = 365 * 24 * 3600
FALLBACK_IV = 0.6  # a wide guess when no implied vol is known at all


def years(expiry: str, now: pd.Timestamp, close: pd.Timestamp | None = None) -> float:
    """T in years: calendar days / 365, or the rest of the session for an expiry today (at least
    a minute, so the band never closes to nothing)."""
    ny = pd.Timestamp(now).tz_convert("America/New_York")
    days = (pd.Timestamp(expiry).date() - ny.date()).days
    if days > 0:
        return days / 365
    if close is None:
        close = ny.normalize() + pd.Timedelta(hours=16)
    left = (pd.Timestamp(close) - pd.Timestamp(now)).total_seconds()
    return max(left, 60.0) / YEAR_SECONDS


def edges(spot: float, iv: float, t: float, n: float) -> tuple[float, float]:
    width = n * iv * math.sqrt(max(t, 0.0))
    return spot * math.exp(-width), spot * math.exp(width)


def pick_strikes(
    strikes: Iterable[float], spot: float, lo: float, hi: float, min_each_side: int
) -> set[float]:
    """Strikes inside [lo, hi], and the min_each_side nearest below and at or above spot."""
    ks = sorted(set(strikes))
    inside = {k for k in ks if lo <= k <= hi}
    if min_each_side > 0:
        below = [k for k in ks if k < spot]
        above = [k for k in ks if k >= spot]
        inside |= set(below[-min_each_side:]) | set(above[:min_each_side])
    return inside


def select(
    contracts: list[Contract],
    spot: float,
    ivs: dict[str, float],
    band: Band,
    now: pd.Timestamp,
    close: pd.Timestamp | None = None,
    fallback_iv: float = FALLBACK_IV,
) -> list[Contract]:
    """The contracts inside the band, expiry by expiry, out to band.max_dte days. Without a
    price there is no band and nothing is selected."""
    if not (spot and spot > 0):
        return []
    today = pd.Timestamp(now).tz_convert("America/New_York").date()
    by_expiry: dict[str, list[Contract]] = {}
    for c in contracts:
        d = c.days(today)
        if 0 <= d <= band.max_dte:
            by_expiry.setdefault(c.expiry, []).append(c)
    out = []
    for expiry, group in sorted(by_expiry.items()):
        iv = ivs.get(expiry)
        if not (iv and iv > 0 and math.isfinite(iv)):
            iv = fallback_iv
        lo, hi = edges(spot, iv, years(expiry, now, close), band.std_devs)
        keep = pick_strikes((c.strike for c in group), spot, lo, hi, band.min_strikes_each_side)
        out += [c for c in group if c.strike in keep]
    return out


def order(contracts: list[Contract], spot: float, today) -> list[Contract]:
    """Nearest expiry first, then nearest the money: who goes first when the budget is short."""
    return sorted(contracts, key=lambda c: (c.days(today), moneyness(c, spot), c.kind, c.root))


def atm_iv(rows: Iterable[tuple[str, float, float]], spot: float) -> dict[str, float]:
    """At-the-money implied vol per expiry from (expiry, strike, iv) observations: the mean of
    the usable vols at the strike nearest the price."""
    best: dict[str, tuple[float, list[float]]] = {}
    for expiry, strike, iv in rows:
        if not (iv and iv > 0 and math.isfinite(iv)) or not (spot and spot > 0):
            continue
        gap = abs(strike - spot)
        held = best.get(expiry)
        if held is None or gap < held[0] - 1e-9:
            best[expiry] = (gap, [iv])
        elif abs(gap - held[0]) <= 1e-9:
            held[1].append(iv)
    return {e: sum(v) / len(v) for e, (_, v) in best.items()}

"""The forward implied by an expiry's own quotes, and Black-76 on it.

Put-call parity, C - P = e^(-rT) (F - K), holds for European options whatever the dividends,
borrow or rate assumptions, so solving it at the strikes nearest the money gives the forward the
market is actually pricing. Implied vol taken from Black-76 on that forward and discounted at
e^(-rT) then needs no spot, no dividend yield and barely any rate: an error in r moves calls and
puts the same way and cancels in the smile, where a spot-based Black-Scholes with the wrong
dividend splits the put and call wings at the money.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy.stats import norm

from alphasurface.derive.black_scholes import price
from alphasurface.derive.implied_vol import implied_vol

ET = "America/New_York"
SETTLE = {"PM": "16:00", "AM": "09:30"}
T_MIN = 1 / (365 * 24)  # an hour, in years


def settlement_time(expiry: str, settlement: str = "PM") -> pd.Timestamp:
    """When an expiry settles, as a UTC instant: 16:00 ET for PM-settled, 09:30 for AM."""
    hhmm = SETTLE.get(str(settlement).upper(), SETTLE["PM"])
    return pd.Timestamp(f"{expiry} {hhmm}").tz_localize(ET).tz_convert("UTC")


def tenor_years(
    expiry: str, now: pd.Timestamp, settlement: str = "PM", floor: float = T_MIN
) -> float:
    """Years from now to settlement, floored at `floor` (an hour) so a same-day expiry cannot
    blow up. A naive `now` is taken as UTC."""
    t = pd.Timestamp(now)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    seconds = (settlement_time(expiry, settlement) - t).total_seconds()
    return max(seconds / (365 * 86400), floor)


def two_sided(frame: pd.DataFrame) -> pd.Series:
    """A real market: a positive bid and an ask above it."""
    return (frame["bid"] > 0) & (frame["ask"] > frame["bid"])


def parity_forward(board: pd.DataFrame, rate: float, tenor: float, n: int = 5) -> float:
    """F = K + e^(rT) (C - P), the median over the `n` strikes nearest the money where both the
    call and the put have two-sided quotes. `board` is one expiry: strike, kind, bid, ask.
    NaN when no strike has both sides quoted."""
    quoted = board[two_sided(board)]
    if quoted.empty:
        return math.nan
    mids = quoted.assign(mid=(quoted["bid"] + quoted["ask"]) / 2).pivot_table(
        index="strike", columns="kind", values="mid", aggfunc="first"
    )
    if not {"call", "put"} <= set(mids.columns):
        return math.nan
    pairs = mids.dropna(subset=["call", "put"])
    if pairs.empty:
        return math.nan
    # Nearest the money is where calls and puts are worth the same, so rank by |C - P|.
    near = pairs.assign(gap=(pairs["call"] - pairs["put"]).abs()).nsmallest(n, "gap")
    implied = near.index.to_numpy(float) + math.exp(rate * tenor) * (near["call"] - near["put"])
    return float(np.median(implied))


def black76_price(F: float, K: float, T: float, r: float, sigma: float, kind: str) -> float:
    """e^(-rT) [F N(d1) - K N(d2)] for a call; Black-Scholes with the carry equal to the rate."""
    return price(F, K, T, r, sigma, r, kind)


def black76_iv(target: float, F: float, K: float, T: float, r: float, kind: str) -> float:
    """Black-76 implied vol of an option price on forward F, NaN when the price admits none."""
    return implied_vol(target, F, K, T, r, r, kind)


def forward_delta(F: float, K: float, T: float, sigma: float, kind: str) -> float:
    """Undiscounted delta against the forward: N(d1) for a call, N(d1) - 1 for a put. The
    convention surfaces are quoted in (25-delta, 10-delta)."""
    if not (F > 0 and K > 0 and T > 0 and sigma > 0):
        return math.nan
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / (sigma * math.sqrt(T))
    return float(norm.cdf(d1)) if kind == "call" else float(norm.cdf(d1) - 1.0)


def black76_iv_many(
    prices: np.ndarray, F: float, K: np.ndarray, T: float, r: float, calls: np.ndarray
) -> np.ndarray:
    """black76_iv for a whole expiry at once: bisection on arrays, 60 halvings of the same
    (1e-4, 5) bracket, NaN where the price sits outside the no-arbitrage bounds. A chain of a
    thousand contracts solves in milliseconds rather than a second."""
    from scipy.special import ndtr

    p, K, calls = np.asarray(prices, float), np.asarray(K, float), np.asarray(calls, bool)
    disc = math.exp(-r * T)
    intrinsic = disc * np.where(calls, np.maximum(F - K, 0), np.maximum(K - F, 0))
    upper = disc * np.where(calls, F, K)
    valid = (p > intrinsic + 1e-10) & (p < upper - 1e-10) & (K > 0) & (T > 0)
    lo, hi = np.full(p.shape, 1e-4), np.full(p.shape, 5.0)
    root = math.sqrt(T)
    with np.errstate(divide="ignore", invalid="ignore"):
        for _ in range(60):
            mid = (lo + hi) / 2
            d1 = (np.log(F / K) + 0.5 * mid * mid * T) / (mid * root)
            d2 = d1 - mid * root
            call = disc * (F * ndtr(d1) - K * ndtr(d2))
            value = np.where(calls, call, call - disc * (F - K))  # put by parity
            high = value > p
            hi, lo = np.where(high, mid, hi), np.where(high, lo, mid)
    out = (lo + hi) / 2
    out[~valid | (out >= 5.0 - 1e-6) | (out <= 1e-4 + 1e-6)] = np.nan
    return out

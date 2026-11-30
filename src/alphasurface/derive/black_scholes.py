"""Black-Scholes-Merton option pricing and Greeks.

European options with continuous dividend yield q. Formulas: docs/formulas.md section 3.
Rates and vol are decimals (0.05 = 5%). Vega is per 1.00 of vol, theta per year, rho per
1.00 of rate; scale at the display layer.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from scipy.stats import norm


@dataclass(frozen=True)
class Greeks:
    price: float
    delta: float
    gamma: float
    vega: float
    theta: float
    rho: float


def _d1_d2(S: float, K: float, T: float, r: float, sigma: float, q: float) -> tuple[float, float]:
    v = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + 0.5 * sigma**2) * T) / v
    return d1, d1 - v


def price(
    S: float, K: float, T: float, r: float, sigma: float, q: float = 0.0, kind: str = "call"
) -> float:
    """Option price. kind is 'call' or 'put'."""
    if T <= 0 or sigma <= 0:  # degenerate: discounted intrinsic
        fwd = S * math.exp(-q * T) - K * math.exp(-r * T)
        return max(fwd, 0.0) if kind == "call" else max(-fwd, 0.0)
    d1, d2 = _d1_d2(S, K, T, r, sigma, q)
    if kind == "call":
        return S * math.exp(-q * T) * norm.cdf(d1) - K * math.exp(-r * T) * norm.cdf(d2)
    return K * math.exp(-r * T) * norm.cdf(-d2) - S * math.exp(-q * T) * norm.cdf(-d1)


def itm_probability(
    S: float, K: float, T: float, r: float, sigma: float, q: float = 0.0, kind: str = "call"
) -> float:
    """Probability of expiring in the money: Phi(d2) for a call, Phi(-d2) for a put.

    Read it as P(S_T > K) and P(S_T < K). Pass implied vol and you get the market's own odds;
    pass realized vol and you get the odds under the historical distribution. The gap between
    the two is the variance risk premium. Risk-neutral, so it drifts at r - q, not at any
    expected return.
    """
    if T <= 0 or sigma <= 0:
        itm = (S > K) if kind == "call" else (S < K)
        return 1.0 if itm else 0.0
    _, d2 = _d1_d2(S, K, T, r, sigma, q)
    return float(norm.cdf(d2) if kind == "call" else norm.cdf(-d2))


def greeks(
    S: float, K: float, T: float, r: float, sigma: float, q: float = 0.0, kind: str = "call"
) -> Greeks:
    p = price(S, K, T, r, sigma, q, kind)
    if T <= 0 or sigma <= 0:
        itm = (S > K) if kind == "call" else (S < K)
        delta = (1.0 if kind == "call" else -1.0) if itm else 0.0
        return Greeks(p, delta, 0.0, 0.0, 0.0, 0.0)

    d1, d2 = _d1_d2(S, K, T, r, sigma, q)
    dq, dr = math.exp(-q * T), math.exp(-r * T)
    pdf = norm.pdf(d1)
    gamma = dq * pdf / (S * sigma * math.sqrt(T))
    vega = S * dq * pdf * math.sqrt(T)
    theta_common = -S * dq * pdf * sigma / (2 * math.sqrt(T))
    if kind == "call":
        delta = dq * norm.cdf(d1)
        theta = theta_common - r * K * dr * norm.cdf(d2) + q * S * dq * norm.cdf(d1)
        rho = K * T * dr * norm.cdf(d2)
    else:
        delta = -dq * norm.cdf(-d1)
        theta = theta_common + r * K * dr * norm.cdf(-d2) - q * S * dq * norm.cdf(-d1)
        rho = -K * T * dr * norm.cdf(-d2)
    return Greeks(p, delta, gamma, vega, theta, rho)


# --- Many contracts at once ----------------------------------------------------------------


def implied_vol_many(prices, S, K, T, r: float, q, calls, steps: int = 50):
    """Black-Scholes-Merton implied vol for arrays of contracts, each with its own spot, strike,
    time and dividend yield: bisection on (1e-4, 5), NaN where the price sits outside the
    no-arbitrage bounds or a bound of the bracket. Ninety thousand contracts take about a
    second, so a whole chain can be solved every minute."""
    import numpy as np
    from scipy.special import ndtr

    p, S, K, T, q = (np.asarray(x, float) for x in np.broadcast_arrays(prices, S, K, T, q))
    calls = np.broadcast_to(np.asarray(calls, bool), p.shape)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        dr, dq = np.exp(-r * T), np.exp(-q * T)
        F = S * dq / dr
        intrinsic = dr * np.where(calls, np.maximum(F - K, 0), np.maximum(K - F, 0))
        upper = np.where(calls, S * dq, K * dr)
        valid = (p > intrinsic + 1e-10) & (p < upper - 1e-10) & (K > 0) & (T > 0) & (S > 0)
        lo, hi = np.full(p.shape, 1e-4), np.full(p.shape, 5.0)
        root = np.sqrt(T)
        for _ in range(steps):
            mid = (lo + hi) / 2
            d1 = (np.log(F / K) + 0.5 * mid * mid * T) / (mid * root)
            d2 = d1 - mid * root
            call = dr * (F * ndtr(d1) - K * ndtr(d2))
            value = np.where(calls, call, call - dr * (F - K))  # put by parity
            high = value > p
            hi, lo = np.where(high, mid, hi), np.where(high, lo, mid)
    out = (lo + hi) / 2
    out[~valid | (out >= 5.0 - 1e-6) | (out <= 1e-4 + 1e-6)] = np.nan
    return out


def greeks_many(S, K, T, r: float, q, sigma, calls) -> dict:
    """Black-Scholes-Merton Greeks for arrays, in a trader's units: delta per share, gamma per
    1.00 of spot, theta per calendar day, vega and rho per 1 point (0.01) of vol and rate. NaN
    wherever sigma is."""
    import numpy as np
    from scipy.special import ndtr

    S, K, T, q, sigma = (np.asarray(x, float) for x in np.broadcast_arrays(S, K, T, q, sigma))
    calls = np.broadcast_to(np.asarray(calls, bool), S.shape)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        root = np.sqrt(T)
        v = sigma * root
        d1 = (np.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / v
        d2 = d1 - v
        dq, dr = np.exp(-q * T), np.exp(-r * T)
        pdf = np.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi)
        gamma = dq * pdf / (S * v)
        vega = S * dq * pdf * root
        common = -S * dq * pdf * sigma / (2 * root)
        call_theta = common - r * K * dr * ndtr(d2) + q * S * dq * ndtr(d1)
        put_theta = common + r * K * dr * ndtr(-d2) - q * S * dq * ndtr(-d1)
        return {
            "delta": np.where(calls, dq * ndtr(d1), -dq * ndtr(-d1)),
            "gamma": gamma,
            "theta": np.where(calls, call_theta, put_theta) / 365.0,
            "vega": vega / 100.0,
            "rho": np.where(calls, K * T * dr * ndtr(d2), -K * T * dr * ndtr(-d2)) / 100.0,
        }

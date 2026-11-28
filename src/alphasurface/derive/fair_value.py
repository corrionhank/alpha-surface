"""Fair value for one expiry: every strike priced off a smooth smile fitted to that expiry's own
quotes. Formulas: docs/formulas.md section 17.

Mids scatter around the smile by up to half a spread. The fit is SVI (Gatheral's raw form) through
the out-of-the-money two-sided mids that derive.vol_surface keeps, each weighted by the vol points
its spread spans, so a tight market pulls the curve harder than a wide one, and a robust loss stops
one stale quote from bending it. Every contract, call and put, in or out of the money, is then
priced with Black-76 at the fitted vol on the expiry's put-call parity forward. That suits a
European cash-settled index like NDX: no spot or dividend estimate enters, and time runs to the
second against the actual AM or PM settlement, so a same-day expiry prices like any other.

A bid above fair or an ask below it puts the quote off the expiry's own curve, judged only inside
the strikes the fit saw. Relative value inside one expiry, not a forecast.

    w(k) = a + b (rho (k - m) + sqrt((k - m)^2 + s^2)),   w = sigma^2 T,   k = ln(K / F)

Fitted in standardized units, k over atm sqrt(T) and w over atm^2 T, so a same-day smile two
percent wide and a one-year smile forty percent wide start from the same guess.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np
import pandas as pd
from scipy.optimize import least_squares

from alphasurface.derive import vol_surface as vs
from alphasurface.derive.black_scholes import greeks, itm_probability
from alphasurface.derive.forward import black76_iv, black76_price, parity_forward, two_sided

T_FLOOR = 60 / (365 * 86400)  # a minute, so the last hour of a same-day expiry still prices
MIN_SVI = 5  # SVI has five parameters; fewer points get the linear smile
VOL_TICK = 0.002  # no spread counts as tighter than 0.2 vol points when weighting
Y_MIN = 1e-6  # standardized total variance floor, keeps the root real
SVI_START = (0.5, 0.5, -0.5, 0.1, 1.0)  # a skewed smile near 1.0 at the money
SVI_BOUNDS = ([-2.0, 0.0, -0.999, -3.0, 0.01], [2.0, 5.0, 0.999, 3.0, 5.0])

RICH, CHEAP, IN_LINE, NO_MARKET = "rich", "cheap", "in line", "no market"
# Past the fitted strikes the fair value is the fit's extrapolation, and a minimum-tick wing quote
# (0.05 bid on a contract worth nothing) would read rich every time. No verdict there.
OUTSIDE = "outside fit"

BOARD_COLUMNS = [
    "strike",
    "kind",
    "bid",
    "ask",
    "mid",
    "last",
    "volume",
    "open_interest",
    "fit_iv",
    "fair",
    "edge",  # mid - fair
    "verdict",
    "in_range",  # inside the strikes the smile was fitted to
]


def _svi(u: np.ndarray, a: float, b: float, rho: float, m: float, s: float) -> np.ndarray:
    return a + b * (rho * (u - m) + np.sqrt((u - m) ** 2 + s * s))


@dataclass(frozen=True)
class Smile:
    """One expiry's fitted smile. params are SVI's a, b, rho, m, s in standardized units, empty
    for the linear fallback, which interpolates the quoted vols and holds them flat past the ends."""

    forward: float
    tenor: float
    atm: float  # market vol at the forward, the standardizing scale
    params: tuple[float, ...]
    k: np.ndarray  # quoted log-moneyness, sorted
    iv: np.ndarray  # quoted mid vols
    rmse: float = 0.0  # vol points against the quoted mids

    @property
    def method(self) -> str:
        return "SVI" if self.params else "linear"

    def vol(self, strike) -> np.ndarray:
        k = np.log(np.asarray(strike, dtype=float) / self.forward)
        if not self.params:
            return np.interp(k, self.k, self.iv)
        y = _svi(k / (self.atm * math.sqrt(self.tenor)), *self.params)
        return self.atm * np.sqrt(np.maximum(y, Y_MIN))

    def inside(self, strike) -> np.ndarray:
        k = np.log(np.asarray(strike, dtype=float) / self.forward)
        return (k >= self.k[0]) & (k <= self.k[-1])


def fit(points: pd.DataFrame, forward: float, tenor: float, rate: float) -> Smile | None:
    """SVI through one expiry's surface rows (derive.vol_surface.build). Linear when there are
    fewer than MIN_SVI points or the solver fails; None with fewer than two."""
    p = points.sort_values("log_moneyness")
    k, iv = p["log_moneyness"].to_numpy(float), p["iv"].to_numpy(float)
    if len(k) < 2:
        return None
    atm = float(np.interp(0.0, k, iv))
    linear = Smile(forward, tenor, atm, (), k, iv)
    if len(k) < MIN_SVI:
        return linear

    vega = np.array(
        [
            greeks(forward, K, tenor, rate, v, rate, kind).vega
            for K, v, kind in zip(p["strike"], iv, p["kind"], strict=True)
        ]
    )
    width = (p["ask"] - p["bid"]).to_numpy(float) / np.maximum(vega, 1e-12)
    weight = 1 / np.maximum(width, VOL_TICK)
    u = k / (atm * math.sqrt(tenor))

    def residual(x: np.ndarray) -> np.ndarray:
        return (atm * np.sqrt(np.maximum(_svi(u, *x), Y_MIN)) - iv) * weight

    # soft_l1 at f_scale 1: a mid more than one spread off the curve stops pulling it linearly.
    try:
        sol = least_squares(residual, SVI_START, bounds=SVI_BOUNDS, loss="soft_l1", f_scale=1.0)
    except (ValueError, np.linalg.LinAlgError):
        return linear
    if not sol.success:
        return linear
    smile = Smile(forward, tenor, atm, tuple(float(x) for x in sol.x), k, iv)
    rmse = float(np.sqrt(np.mean((smile.vol(p["strike"]) - iv) ** 2)) * 100)
    return replace(smile, rmse=rmse)


@dataclass(frozen=True)
class Expiry:
    expiry: str
    settlement: str  # AM | PM
    settles: pd.Timestamp  # UTC
    now: pd.Timestamp  # UTC, the quote capture the tenor runs from
    tenor: float  # years
    spot: float
    forward: float
    forward_source: str  # parity | carry
    rate: float
    smile: Smile | None
    board: pd.DataFrame  # BOARD_COLUMNS, one row per contract

    @property
    def carry(self) -> float:
        """ln(F / S) / T: the financing rate less the dividend yield the forward prices in, with
        no rate assumption. Forward noise swamps it at short tenors, where a point on NDX is
        several percent a year."""
        if not (self.spot > 0 and self.forward > 0):
            return math.nan
        return math.log(self.forward / self.spot) / self.tenor

    @property
    def atm_vol(self) -> float:
        return float(self.smile.vol(self.forward)) if self.smile else math.nan

    @property
    def straddle(self) -> float:
        """The at-the-forward straddle at the fitted vol: the move the expiry prices, in points."""
        return straddle(self.forward, self.tenor, self.rate, self.atm_vol)


def straddle(F: float, T: float, r: float, sigma: float) -> float:
    """Call plus put struck at the forward, Black-76."""
    if not sigma > 0:
        return math.nan
    return black76_price(F, F, T, r, sigma, "call") + black76_price(F, F, T, r, sigma, "put")


def _settlement(chain: pd.DataFrame) -> str:
    if "settlement" in chain and chain["settlement"].notna().any():
        return str(chain["settlement"].dropna().iloc[0]).upper()
    return "PM"


def price(chain: pd.DataFrame, rate: float, now: pd.Timestamp | None = None) -> Expiry:
    """Fit and price one expiry of a raw chain (collector.chains columns). `now` defaults to the
    quote capture, so time and prices come from the same instant."""
    expiry = str(chain["expiry"].iloc[0])
    settlement = _settlement(chain)
    now = pd.Timestamp(now if now is not None else chain["ts"].max())
    now = now.tz_localize("UTC") if now.tzinfo is None else now.tz_convert("UTC")
    T = vs.tenor_years(expiry, now, settlement, T_FLOOR)
    spot = float(chain["underlying"].iloc[0])
    F, source = parity_forward(chain, rate, T), "parity"
    if not F > 0:
        F, source = spot * math.exp(rate * T), "carry"

    points = vs.build(chain, rate, now=now, settlement=settlement, min_points=2, t_min=T_FLOOR)
    smile = fit(points, F, T, rate)

    board = chain[[c for c in BOARD_COLUMNS if c in chain]].copy().reset_index(drop=True)
    quoted = two_sided(board)
    board["mid"] = ((board["bid"] + board["ask"]) / 2).where(quoted)
    board["fit_iv"] = smile.vol(board["strike"]) if smile else math.nan
    board["fair"] = [
        black76_price(F, K, T, rate, v, kind) if v > 0 else math.nan
        for K, v, kind in zip(board["strike"], board["fit_iv"], board["kind"], strict=True)
    ]
    board["edge"] = board["mid"] - board["fair"]
    board["in_range"] = smile.inside(board["strike"]) if smile else False
    board["verdict"] = np.select(
        [
            board["fair"].isna(),
            ~quoted,
            ~board["in_range"],
            board["bid"] > board["fair"],
            board["ask"] < board["fair"],
        ],
        ["", NO_MARKET, OUTSIDE, RICH, CHEAP],
        IN_LINE,
    )
    return Expiry(
        expiry=expiry,
        settlement=settlement,
        settles=vs.settlement_time(expiry, settlement),
        now=now,
        tenor=T,
        spot=spot,
        forward=F,
        forward_source=source,
        rate=rate,
        smile=smile,
        board=board[BOARD_COLUMNS].sort_values(["strike", "kind"]).reset_index(drop=True),
    )


@dataclass(frozen=True)
class Detail:
    """One contract against its fair value. Greeks at the fitted vol, against spot: delta per
    point, gamma per point, vega per vol point, theta per year with the forward held."""

    fair: float
    fit_iv: float
    iv_bid: float
    iv_mid: float
    iv_ask: float
    delta: float
    gamma: float
    vega: float
    theta: float
    prob_itm: float  # risk-neutral, at the fitted vol


def detail(ex: Expiry, strike: float, kind: str) -> Detail:
    row = ex.board[(ex.board["strike"] == strike) & (ex.board["kind"] == kind)]
    F, T, r, K = ex.forward, ex.tenor, ex.rate, float(strike)
    sigma = float(ex.smile.vol(K)) if ex.smile else math.nan
    bid, ask, mid = (float(row[c].iloc[0]) if len(row) else math.nan for c in ("bid", "ask", "mid"))
    ivs = [black76_iv(p, F, K, T, r, kind) if p > 0 else math.nan for p in (bid, mid, ask)]
    if not sigma > 0:
        return Detail(math.nan, sigma, *ivs, *[math.nan] * 5)
    # Black-Scholes with carry equal to the rate is Black-76: Greeks against the forward, moved to
    # spot by F / S, which is fixed for a given expiry.
    g, ratio = greeks(F, K, T, r, sigma, r, kind), F / ex.spot
    return Detail(
        fair=float(g.price),
        fit_iv=sigma,
        iv_bid=ivs[0],
        iv_mid=ivs[1],
        iv_ask=ivs[2],
        delta=float(g.delta * ratio),
        gamma=float(g.gamma * ratio * ratio),
        vega=float(g.vega / 100),
        theta=float(g.theta),
        prob_itm=itm_probability(F, K, T, r, sigma, r, kind),
    )

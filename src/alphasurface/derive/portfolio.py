"""A book of positions across asset classes: Greeks in dollars, exposure by category, the book
replayed over history, and hedges sized against it.

A book is a frame with BOOK columns, one row per position. The page joins the market inputs on
(spot, iv, q, beta); everything here is pure. Formulas: docs/formulas.md section 16.

Per position, in dollars:
    delta_usd     stock-equivalent exposure: qty x multiplier x delta x spot
    beta_usd      delta_usd x beta, the exposure in benchmark dollars (beta to the chosen benchmark)
    gamma_usd     change in delta_usd for a 1% move: qty x multiplier x gamma x spot^2 / 100
    bw_gamma_usd  gamma_usd x beta^2: the change in beta_usd for a 1% move in the benchmark
    theta_usd     value change over one calendar day, nothing else moving
    vega_usd      value change for one vol point
    dv01_usd      value change for yields up one basis point
Equity options are Black-Scholes on spot with the dividend yield; options on futures are Black-76
on the futures price. Stock, ETFs and futures are delta one. Bonds carry rate risk only.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from alphasurface.derive import black_scholes as bs
from alphasurface.derive import bonds
from alphasurface.derive.positions import bs_price
from alphasurface.symbols import display, to_store

NY = "America/New_York"
KINDS = {
    "stock": "Stock or ETF",
    "option": "Option",
    "future": "Future",
    "future_option": "Future option",
    "bond": "Bond",
}
BOOK = [
    "id",
    "kind",
    "symbol",  # ticker, option underlying, futures root (/ES) or a bond's name
    "qty",  # shares, contracts or bond face value; negative is short
    "multiplier",
    "expiry",  # options: YYYY-MM-DD
    "strike",
    "right",  # call | put
    "cost",  # average open price per unit; bonds, clean per 100
    "mark",  # last known price per unit, used when there is no live one; bonds, clean per 100
    "coupon",  # bonds: annual, decimal
    "maturity",  # bonds: YYYY-MM-DD
    "ytm",  # bonds: yield to maturity, decimal; solved from mark when blank
    "contract",  # the broker's instrument symbol when imported (OCC, /ESZ6)
    "source",  # manual | tastytrade | csv
]
GREEKS = [
    "value_usd",
    "delta_usd",
    "beta_usd",
    "gamma_usd",
    "bw_gamma_usd",
    "theta_usd",
    "vega_usd",
    "dv01_usd",
]

# Futures roots: (multiplier, asset class, ETF whose sectors an equity index future looks through to).
FUTURES = {
    "/ES": (50, "Equity", "SPY"),
    "/MES": (5, "Equity", "SPY"),
    "/NQ": (20, "Equity", "QQQ"),
    "/MNQ": (2, "Equity", "QQQ"),
    "/RTY": (50, "Equity", "IWM"),
    "/M2K": (5, "Equity", "IWM"),
    "/YM": (5, "Equity", "DIA"),
    "/MYM": (0.5, "Equity", "DIA"),
    "/ZT": (2000, "Fixed income", None),
    "/ZF": (1000, "Fixed income", None),
    "/ZN": (1000, "Fixed income", None),
    "/TN": (1000, "Fixed income", None),
    "/ZB": (1000, "Fixed income", None),
    "/UB": (1000, "Fixed income", None),
    "/CL": (1000, "Commodity", None),
    "/MCL": (100, "Commodity", None),
    "/NG": (10000, "Commodity", None),
    "/RB": (42000, "Commodity", None),
    "/HO": (42000, "Commodity", None),
    "/GC": (100, "Commodity", None),
    "/MGC": (10, "Commodity", None),
    "/SI": (5000, "Commodity", None),
    "/SIL": (1000, "Commodity", None),
    "/HG": (25000, "Commodity", None),
    "/ZC": (50, "Commodity", None),
    "/ZS": (50, "Commodity", None),
    "/ZW": (50, "Commodity", None),
    "/6E": (125000, "Currency", None),
    "/6J": (12500000, "Currency", None),
    "/6B": (62500, "Currency", None),
    "/6A": (100000, "Currency", None),
    "/6C": (100000, "Currency", None),
    "/BTC": (5, "Crypto", None),
    "/MBT": (0.1, "Crypto", None),
    "/ETH": (50, "Crypto", None),
}
FIXED_INCOME_ETFS = frozenset(
    [
        "AGG",
        "BIL",
        "BIV",
        "BLV",
        "BND",
        "BSV",
        "EDV",
        "EMB",
        "GOVT",
        "HYG",
        "IEF",
        "IEI",
        "JNK",
        "LQD",
        "MBB",
        "MUB",
        "SCHO",
        "SCHR",
        "SCHZ",
        "SGOV",
        "SHV",
        "SHY",
        "SPTL",
        "TBF",
        "TBT",
        "TIP",
        "TLH",
        "TLT",
        "TMF",
        "USFR",
        "VCIT",
        "VCSH",
        "VGIT",
        "VGLT",
        "VGSH",
        "VMBS",
        "ZROZ",
    ]
)
COMMODITY_ETFS = frozenset(
    ["BNO", "CPER", "DBA", "DBC", "GLD", "GLDM", "IAU", "PDBC", "SGOL", "SLV", "UNG", "USO"]
)
VOLATILITY = frozenset(
    ["SVIX", "SVXY", "UVIX", "UVXY", "VIXM", "VIXY", "VXX", "^VIX", "^VIX9D", "^VIX3M", "^VXN"]
)
CRYPTO_ETFS = frozenset(["ARKB", "BITB", "BITO", "ETHA", "ETHE", "FBTC", "GBTC", "IBIT"])
INDEX_PROXY = {"^GSPC": "SPY", "^NDX": "QQQ", "^RUT": "IWM", "^DJI": "DIA", "XSP": "SPY"}

# Yahoo's fund sector keys, named as Yahoo names a stock's sector.
SECTOR_KEYS = {
    "technology": "Technology",
    "financial_services": "Financial Services",
    "healthcare": "Healthcare",
    "consumer_cyclical": "Consumer Cyclical",
    "consumer_defensive": "Consumer Defensive",
    "communication_services": "Communication Services",
    "industrials": "Industrials",
    "energy": "Energy",
    "basic_materials": "Basic Materials",
    "realestate": "Real Estate",
    "utilities": "Utilities",
}
SECTOR_ETFS = {
    "Technology": "XLK",
    "Financial Services": "XLF",
    "Healthcare": "XLV",
    "Consumer Cyclical": "XLY",
    "Consumer Defensive": "XLP",
    "Communication Services": "XLC",
    "Industrials": "XLI",
    "Energy": "XLE",
    "Basic Materials": "XLB",
    "Real Estate": "XLRE",
    "Utilities": "XLU",
}
CLASS_SECTOR = {
    "Fixed income": "Rates",
    "Commodity": "Commodities",
    "Currency": "Currencies",
    "Volatility": "Volatility",
    "Crypto": "Crypto",
}
# Treasury yields stored daily, in percent, and the tenor in years each one stands for.
YIELD_NODES = {"^IRX": 0.25, "^FVX": 5.0, "^TNX": 10.0, "^TYX": 30.0}


def ok(x) -> bool:
    return x is not None and x == x


def root(symbol: str) -> str:
    """Futures root of /ES, /ESZ6, /ESZ26:XCME or ES=F."""
    store = to_store(symbol)
    return "/" + store[:-2] if store.endswith("=F") else store


def asset_class(kind: str, symbol: str) -> str:
    if kind == "bond":
        return "Fixed income"
    if kind in ("future", "future_option"):
        return FUTURES.get(root(symbol), (0, "Other", None))[1]
    sym = to_store(symbol)
    if sym in FIXED_INCOME_ETFS:
        return "Fixed income"
    if sym in COMMODITY_ETFS:
        return "Commodity"
    if sym in VOLATILITY:
        return "Volatility"
    if sym in CRYPTO_ETFS or sym.endswith("-USD"):
        return "Crypto"
    return "Equity"


def driver(kind: str, symbol: str) -> str | None:
    """The stored price series that moves a position: its own symbol, the futures root's
    continuous contract, or None for a bond, which moves with yields."""
    if kind == "bond":
        return None
    if kind in ("future", "future_option"):
        return to_store(root(symbol))
    return to_store(symbol)


def drivers(frame: pd.DataFrame) -> pd.Series:
    """driver() for every row of a book, on the book's index."""
    keys = [driver(k, s) for k, s in zip(frame["kind"], frame["symbol"], strict=True)]
    return pd.Series(keys, index=frame.index, dtype=object)


def lookthrough(kind: str, symbol: str) -> str | None:
    """The symbol whose sectors a position carries: a stock or fund itself, the ETF behind an
    index or an equity index future."""
    if kind in ("stock", "option"):
        sym = to_store(symbol)
        return INDEX_PROXY.get(sym, sym)
    if kind in ("future", "future_option"):
        return FUTURES.get(root(symbol), (0, "", None))[2]
    return None


def multiplier(kind: str, symbol: str) -> float:
    """The usual contract size: 1 share, 100 shares an equity option, the futures contract's."""
    if kind in ("future", "future_option"):
        return float(FUTURES.get(root(symbol), (1, "", None))[0])
    return {"option": 100.0, "bond": 1.0}.get(kind, 1.0)


def label(row: dict) -> str:
    kind, sym = row["kind"], display(str(row["symbol"]))
    if kind in ("option", "future_option"):
        return f"{sym} {pd.Timestamp(row['expiry']):%b %-d '%y} {row['strike']:g} {row['right']}"
    if kind == "bond":
        name = str(row["symbol"] or "Bond")
        return (
            f"{name} {round(row['coupon'] * 100, 3):g}% {pd.Timestamp(row['maturity']):%b %-d %Y}"
        )
    return sym


def expiry_years(expiry, now: pd.Timestamp) -> float:
    """Years to 4:00 PM New York on the expiry date; 0 once it has passed."""
    if not expiry or not ok(expiry):
        return math.nan
    close = pd.Timestamp(expiry).tz_localize(NY) + pd.Timedelta(hours=16)
    return max((close - now).total_seconds(), 0.0) / (365 * 86400)


def expiry_bucket(years: float) -> str:
    if not ok(years):
        return "No expiry"
    days = years * 365
    if days <= 7:
        return "0 to 7 days"
    if days <= 30:
        return "8 to 30 days"
    if days <= 90:
        return "31 to 90 days"
    return "Over 90 days"


# --- Valuation ------------------------------------------------------------------------------


def _num(row: dict[str, Any], key: str) -> float:
    x = row.get(key)
    return float(x) if x is not None and x == x and x != "" else math.nan


def _row(row: dict[str, Any], r: float, now: pd.Timestamp) -> dict[str, Any]:
    kind = row["kind"]
    size = float(row["qty"]) * float(row["multiplier"] or 1)
    S, beta = _num(row, "spot"), _num(row, "beta")
    out: dict[str, Any] = dict.fromkeys(
        ["years", "price", "delta", "duration", "convexity", "value_usd", "pnl_usd"], math.nan
    )
    out |= dict.fromkeys(GREEKS[1:], 0.0)
    out |= {"asset_class": asset_class(kind, row["symbol"]), "label": label(row), "priced": False}
    if kind in ("stock", "future") and S > 0:
        out |= {"price": S, "delta": 1.0, "delta_usd": size * S, "priced": True}
        if kind == "stock":
            out["value_usd"] = size * S
    elif kind in ("option", "future_option") and S > 0:
        T, K, sigma = expiry_years(row["expiry"], now), _num(row, "strike"), _num(row, "iv")
        q = r if kind == "future_option" else (_num(row, "q") if ok(_num(row, "q")) else 0.0)
        if ok(T) and K > 0 and (T == 0 or sigma > 0):
            g = bs.greeks(S, K, T, r, sigma if ok(sigma) else 0.0, q, row["right"])
            out |= {
                "years": T,
                "price": g.price,
                "delta": g.delta,
                "value_usd": size * g.price,
                "delta_usd": size * g.delta * S,
                "gamma_usd": size * g.gamma * S * S / 100,
                "theta_usd": size * g.theta / 365,
                "vega_usd": size * g.vega / 100,
                "priced": True,
            }
    elif kind == "bond":
        settle = now.tz_convert(NY).date()
        coupon, maturity = _num(row, "coupon") if ok(_num(row, "coupon")) else 0.0, row["maturity"]
        y, mark = _num(row, "ytm"), _num(row, "mark")
        if not ok(y) and ok(mark):
            y = bonds.ytm_from_price(mark, coupon, maturity, settle)
        risk = bonds.risk(y, coupon, maturity, settle) if ok(y) else None
        if risk is not None and ok(risk.price):
            out |= {
                "years": (pd.Timestamp(maturity) - pd.Timestamp(settle)).days / 365.25,
                "price": risk.price - bonds.accrued(coupon, maturity, settle),
                "ytm": y,
                "duration": risk.duration,
                "convexity": risk.convexity,
                "value_usd": float(row["qty"]) * risk.price / 100,
                "dv01_usd": float(row["qty"]) * risk.dv01 / 100,
                "priced": True,
            }
    out["beta_usd"] = out["delta_usd"] * beta if ok(beta) else 0.0
    out["bw_gamma_usd"] = out["gamma_usd"] * beta * beta if ok(beta) else 0.0
    rate_beta = _num(row, "rate_beta")
    if kind != "bond" and ok(rate_beta):  # a bond fund or Treasury future: measured, not modeled
        out["dv01_usd"] = out["delta_usd"] * rate_beta * bonds.BP
    cost = _num(row, "cost")
    if out["priced"] and ok(cost) and ok(out["price"]):
        units = float(row["qty"]) / 100 if kind == "bond" else size
        out["pnl_usd"] = (out["price"] - cost) * units
    return out


def value(frame: pd.DataFrame, r: float, now: pd.Timestamp) -> pd.DataFrame:
    """The book with each position's price, value and dollar Greeks. frame carries the BOOK
    columns plus spot, iv, q and beta, and rate_beta (return per unit of yield change) where a
    position's rate risk is measured from history; a position missing what it needs is left
    unpriced."""
    rows = [row | _row(row, r, now) for row in frame.to_dict("records")]
    return pd.DataFrame(rows).reset_index(drop=True)


# --- Categories -----------------------------------------------------------------------------


def sector_weights(valued: pd.DataFrame, sectors: dict[str, dict[str, float]]) -> pd.DataFrame:
    """(id, group, weight): each position split across the sectors it holds, weights summing
    to 1. sectors maps a look-through symbol to its sector weights; a fund holds many, a stock
    one. Outside equities the asset class stands in for the sector."""
    rows = []
    for r in valued.to_dict("records"):
        if r["asset_class"] != "Equity":
            rows.append((r["id"], CLASS_SECTOR.get(r["asset_class"], "Other"), 1.0))
            continue
        w = sectors.get(lookthrough(r["kind"], r["symbol"]) or "", {})
        total = sum(v for v in w.values() if ok(v) and v > 0)
        if total <= 0:
            rows.append((r["id"], "Unclassified", 1.0))
            continue
        rows += [(r["id"], s, v / total) for s, v in w.items() if ok(v) and v > 0]
    return pd.DataFrame(rows, columns=["id", "group", "weight"])


def grouping(
    valued: pd.DataFrame, by: str, sectors: dict[str, dict[str, float]] | None = None
) -> pd.DataFrame:
    """(id, group, weight) for a category: sector, asset_class, instrument, underlying, expiry."""
    if by == "sector":
        return sector_weights(valued, sectors or {})
    key = {
        "asset_class": lambda v: v["asset_class"],
        "instrument": lambda v: v["kind"].map(KINDS),
        "underlying": lambda v: v.apply(
            lambda r: str(r["symbol"]) if r["kind"] == "bond" else display(str(r["symbol"])), axis=1
        ),
        "expiry": lambda v: (
            v["years"].where(v["kind"].isin(["option", "future_option"])).map(expiry_bucket)
        ),
    }[by](valued)
    return pd.DataFrame({"id": valued["id"], "group": key, "weight": 1.0})


def exposure(valued: pd.DataFrame, groups: pd.DataFrame) -> pd.DataFrame:
    """Dollar Greeks summed by group, largest SPY-equivalent exposure first."""
    m = groups.merge(valued[["id", *GREEKS]], on="id")
    for col in GREEKS:
        m[col] = m[col] * m["weight"]
    out = m.groupby("group")[GREEKS].sum(min_count=1)
    out["positions"] = m.groupby("group")["id"].nunique()
    gross = out["delta_usd"].abs()
    out["share"] = gross / gross.sum() if gross.sum() > 0 else math.nan
    return out.sort_values("beta_usd", key=lambda s: -s.abs())


def effective_count(weights: pd.Series) -> float:
    """1 / sum of squared shares: how many equal positions the spread is worth."""
    w = weights.abs()
    return float(1 / ((w / w.sum()) ** 2).sum()) if w.sum() > 0 else math.nan


# --- Scenarios ------------------------------------------------------------------------------


def pnl(
    valued: pd.DataFrame,
    ret: np.ndarray,
    dy: np.ndarray,
    dt: float,
    r: float,
    iv_scale: float = 1.0,
) -> np.ndarray:
    """P&L per position (rows) per scenario (columns).

    ret is the log return of each position's driver and dy the yield change, decimal, at each
    bond's maturity, both shaped (positions, scenarios); dt is the years that pass. Options are
    revalued in full at their implied vol times iv_scale; unpriced positions add nothing.
    """
    ret, dy = np.nan_to_num(np.asarray(ret, float)), np.nan_to_num(np.asarray(dy, float))
    out = np.zeros_like(ret)
    for i, row in enumerate(valued.to_dict("records")):
        if not row["priced"]:
            continue
        kind, size, S = row["kind"], float(row["qty"]) * float(row["multiplier"] or 1), row["spot"]
        if kind in ("stock", "future"):
            out[i] = size * S * np.expm1(ret[i])
        elif kind in ("option", "future_option"):
            q = r if kind == "future_option" else (row["q"] if ok(row.get("q")) else 0.0)
            K, sigma, right = (
                float(row["strike"]),
                row["iv"] if ok(row["iv"]) else 0.0,
                row["right"],
            )
            T0 = row["years"]
            base = bs_price(S, K, T0, r, sigma, q, right)
            moved = bs_price(
                S * np.exp(ret[i]), K, max(T0 - dt, 0.0), r, sigma * iv_scale, q, right
            )
            out[i] = size * (moved - base)
        elif kind == "bond":
            d = dy[i]
            out[i] = row["value_usd"] * (-row["duration"] * d + 0.5 * row["convexity"] * d * d)
    return out


def profile(
    valued: pd.DataFrame, moves: np.ndarray, dt: float, r: float, iv_scale: float = 1.0
) -> np.ndarray:
    """Book P&L for each benchmark log return in moves, every position moving by its beta
    times that, yields unchanged."""
    beta = valued["beta"].fillna(0.0).to_numpy(float)[:, None]
    ret = beta * np.asarray(moves, float)[None, :]
    return pnl(valued, ret, np.zeros_like(ret), dt, r, iv_scale).sum(axis=0)


def rate_shift(valued: pd.DataFrame, bps: np.ndarray) -> np.ndarray:
    """Book P&L for parallel yield shifts in basis points: bonds repriced on duration and
    convexity, everything else on its dv01."""
    bps = np.asarray(bps, float)
    out = np.zeros_like(bps)
    for row in valued.to_dict("records"):
        if row["kind"] == "bond" and row["priced"]:
            d = bps * 1e-4
            out += row["value_usd"] * (-row["duration"] * d + 0.5 * row["convexity"] * d * d)
        elif ok(row["dv01_usd"]):
            out += row["dv01_usd"] * bps
    return out


def _tenor_weights(years: float, tenors: np.ndarray) -> np.ndarray:
    """Linear interpolation weights of a maturity across the yield nodes, flat beyond the ends."""
    w = np.zeros(len(tenors))
    if years <= tenors[0]:
        w[0] = 1.0
    elif years >= tenors[-1]:
        w[-1] = 1.0
    else:
        j = int(np.searchsorted(tenors, years))
        f = (years - tenors[j - 1]) / (tenors[j] - tenors[j - 1])
        w[j - 1], w[j] = 1 - f, f
    return w


def replay(
    valued: pd.DataFrame,
    returns: pd.DataFrame,
    yields: pd.DataFrame,
    dt: float,
    r: float,
) -> pd.DataFrame:
    """Today's book on each historical window: P&L per date (rows) and position (columns).

    returns holds each driver's log return over the window (dates x symbols) and yields the
    change in each node's yield, decimal (dates x tenor in years), on the same dates. A position
    whose driver has no history is left out.
    """
    dates = returns.index
    tenors = np.array(sorted(yields.columns), float) if not yields.empty else np.array([])
    ylevels = yields[sorted(yields.columns)].to_numpy(float) if not yields.empty else None
    n = len(valued)
    ret, dy = np.zeros((n, len(dates))), np.zeros((n, len(dates)))
    kept = []
    for i, row in enumerate(valued.to_dict("records")):
        if row["kind"] == "bond":
            if ylevels is None or not ok(row["years"]):
                continue
            dy[i] = ylevels @ _tenor_weights(row["years"], tenors)
        else:
            d = driver(row["kind"], row["symbol"])
            if d not in returns:
                continue
            ret[i] = returns[d].to_numpy(float)
        kept.append(i)
    out = pd.DataFrame(pnl(valued, ret, dy, dt, r).T, index=dates, columns=valued["id"])
    return out.iloc[:, kept]


def window_returns(closes: pd.DataFrame, h: int) -> pd.DataFrame:
    """Overlapping h-session log returns of each column. A close at or below zero (crude in
    April 2020) has no log return and reads as missing."""
    c = closes.where(closes > 0)
    return np.log(c / c.shift(h)).iloc[h:]


def tail(pnl_series, level: float = 0.95) -> dict[str, float]:
    """Distribution of P&L outcomes: value at risk and expected shortfall at `level` (as losses,
    positive), mean, median, spread, extremes, the share of losing outcomes, and the shape:
    skew (negative when losses run longer than gains) and excess kurtosis (fat tails above 0)."""
    x = np.asarray(pnl_series, float)
    x = x[np.isfinite(x)]
    keys = ["n", "mean", "median", "std", "var", "es", "worst", "best", "p_loss", "skew", "kurt"]
    if len(x) < 20:
        return dict.fromkeys(keys, math.nan)
    cut = np.quantile(x, 1 - level)
    return {
        "n": float(len(x)),
        "mean": float(x.mean()),
        "median": float(np.median(x)),
        "std": float(x.std(ddof=1)),
        "var": float(-cut),
        "es": float(-x[x <= cut].mean()),
        "worst": float(x.min()),
        "best": float(x.max()),
        "p_loss": float((x < 0).mean()),
        "skew": float(stats.skew(x)),
        "kurt": float(stats.kurtosis(x)),
    }


def tail_share(rows: pd.DataFrame, level: float = 0.95) -> pd.Series:
    """Each position's average P&L on the book's worst (1 - level) outcomes. They sum to minus
    the expected shortfall, so they split it by position."""
    if rows.empty:
        return pd.Series(dtype=float)
    total = rows.sum(axis=1)
    return rows[total <= np.quantile(total, 1 - level)].mean()


# --- Betas and hedges -----------------------------------------------------------------------


def slope(y: pd.Series, x: pd.Series, min_obs: int = 60) -> float:
    """OLS slope of y on x over the dates both have: a beta, or a rate sensitivity."""
    j = pd.concat([y, x], axis=1, join="inner").dropna()
    if len(j) < min_obs:
        return math.nan
    v = float(np.var(j.iloc[:, 1], ddof=1))
    return float(np.cov(j.iloc[:, 0], j.iloc[:, 1], ddof=1)[0, 1] / v) if v > 0 else math.nan


def min_variance(book: pd.Series, unit: pd.Series) -> dict[str, float]:
    """Units of a hedge that minimize the variance of book + units x unit, where unit is one
    unit's P&L on the same outcomes; the share of variance that removes; the hedged tail."""
    j = pd.concat([book, unit], axis=1, join="inner").dropna()
    nan = {"units": math.nan, "removed": math.nan, "es": math.nan}
    if len(j) < 20 or float(np.var(j.iloc[:, 1], ddof=1)) <= 0:
        return nan
    b, u = j.iloc[:, 0], j.iloc[:, 1]
    units = -float(np.cov(b, u, ddof=1)[0, 1] / np.var(u, ddof=1))
    corr = float(np.corrcoef(b, u)[0, 1])
    return {"units": units, "removed": corr * corr, "es": tail(b + units * u)["es"]}


def beta_hedge(beta_usd: float, price: float, mult: float, beta: float) -> float:
    """Units of an instrument that cancel the book's benchmark-equivalent exposure, given the
    instrument's own beta to that benchmark."""
    if not (ok(beta_usd) and ok(price) and ok(beta)) or price <= 0 or abs(beta) < 0.2:
        return math.nan
    return -beta_usd / (price * mult * beta)


# Protective structures for a net long book, as (right, strike / spot, contracts per unit of
# cover). A net short book gets the mirror: calls for puts, strikes reflected through spot.
STRUCTURES = {
    "Put, 5% out": (("put", 0.95, 1),),
    "Tail put, 10% out": (("put", 0.90, 1),),
    "Put spread, 5 to 15%": (("put", 0.95, 1), ("put", 0.85, -1)),
    "Collar, 5% each side": (("put", 0.95, 1), ("call", 1.05, -1)),
}


def structure_legs(name: str, side: int) -> list[tuple[str, float, int]]:
    """The legs that protect a book that is net long (side 1) or net short (side -1)."""
    legs = STRUCTURES[name]
    if side >= 0:
        return list(legs)
    flip = {"put": "call", "call": "put"}
    return [(flip[k], 2 - m, n) for k, m, n in legs]


# --- Tails ----------------------------------------------------------------------------------

# Peak-to-trough stress episodes for the S&P 500, by close.
EPISODES = {
    "Volmageddon, 2018": ("2018-01-26", "2018-02-08"),
    "Q4 selloff, 2018": ("2018-09-20", "2018-12-24"),
    "Covid crash, 2020": ("2020-02-19", "2020-03-23"),
    "Rate shock, 2022": ("2022-01-03", "2022-10-12"),
    "Carry unwind, 2024": ("2024-07-16", "2024-08-05"),
    "Tariff shock, 2025": ("2025-04-02", "2025-04-08"),
}


def episode_levels(closes: pd.DataFrame, start, end) -> tuple[pd.Series, pd.Series]:
    """Each column's last close on or before start and on or before end; NaN where a series has
    no close by start."""
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    before = closes[closes.index <= s].ffill()
    after = closes[closes.index <= e].ffill()
    if before.empty or after.empty:
        blank = pd.Series(np.nan, index=closes.columns)
        return blank, blank
    return before.iloc[-1], after.iloc[-1]


def wings(valued: pd.DataFrame) -> pd.DataFrame:
    """Per underlying, how the book behaves at the extremes: the units it holds as the price
    rises without limit (calls, stock and futures; negative means losses that grow without
    limit) and its P&L if the price goes to zero, options at intrinsic."""
    rows = []
    priced = valued[valued["priced"] & (valued["kind"] != "bond")]
    for d, grp in priced.groupby(drivers(priced)):
        up, zero = 0.0, 0.0
        for p in grp.to_dict("records"):
            size = float(p["qty"]) * float(p["multiplier"] or 1)
            if p["kind"] in ("stock", "future"):
                up += size
                zero -= size * p["spot"]
            elif p["right"] == "call":
                up += size
                zero -= size * p["price"]
            else:
                zero += size * (float(p["strike"]) - p["price"])
        spot = float(grp["spot"].iloc[0])
        rows.append(
            {
                "driver": d,
                "underlying": display(str(d)),
                "spot": spot,
                "up_units": up,
                "up_usd_per_pct": up * spot / 100,
                "zero_pnl": zero,
                "positions": ", ".join(grp["label"]),
            }
        )
    cols = ["driver", "underlying", "spot", "up_units", "up_usd_per_pct", "zero_pnl", "positions"]
    return pd.DataFrame(rows, columns=cols)

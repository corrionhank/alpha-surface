"""Rich or cheap: whether options are priced above or below what the name usually charges and
what the market has delivered. Formulas: docs/formulas.md section 12.

By name, four readings, each scored +1 (rich), -1 (cheap) or 0, summed into the verdict. Each
is read at a tenor: 1 week, 30 days (the default) or 90 days.

    IV rank         where 30-day IV sits in its 52-week range (tastytrade's published rank; the
                    only year-long rank, so it reads the same at every tenor)
    VRP             the tenor's IV over realized vol across as many sessions (5, 21 or 63)
    Expected move   how often the last year's moves over those sessions beat today's priced
                    1 SD move to the tenor
    Term structure  the tenor's IV against the next one out (7 to 30, 30 to 90, 90 to 180
                    days); an inverted curve prices the nearer one rich

By expiry, each listed expiry's IV against the curve through its neighbors. By contract, its bid
and ask in vol terms against the smile its neighboring strikes imply, and its IV against
realized.

Units: vols and ranks are decimals (0.18), vol gaps are reported in points (1.5 = 1.5%).
Descriptive only: a statement about price against history, not a forecast or a trade.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from alphasurface.derive.forward import (
    black76_iv_many,
    forward_delta,
    parity_forward,
    tenor_years,
    two_sided,
)
from alphasurface.derive.market_state import percentile_rank, rolling_vol

NAN = math.nan
HORIZON = 21  # sessions, the realized window and the expected-move test horizon
HORIZON_DAYS = 30  # calendar days IVx is quoted for
# Per tenor in calendar days: the sessions it spans (realized vol, the move test) and the
# tenor its term reading compares it with.
TENORS = {7: (5, 30), 30: (HORIZON, 90), 90: (63, 180)}
PRICED_BREACH = 2 * (1 - 0.8413447460685429)  # P(|Z| > 1), what a fairly priced 1 SD implies

# Thresholds. Each reading is rich at or beyond the first number, cheap at or beyond the second.
IV_RANK = (0.50, 0.20)
VRP_RATIO = (1.30, 0.95)  # index IV runs about 1.2x realized on average, so 1.3 is above usual
BREACH = (0.20, 0.42)  # fewer breaches than priced: rich; more: cheap
TERM_PTS = (-1.0, 4.0)  # 90d minus 30d in vol points: inverted is rich, very steep is cheap
FLAT_PTS = 0.5  # 90d and 30d IV closer than this, in vol points, read as a flat curve
NEIGHBOR_PTS = 1.5  # an expiry this far off the curve through its neighbors is flagged
SMILE_PTS = 0.5  # a bid this far over the neighbors' smile (or an ask under it) is flagged
NEIGHBORS = 3  # smile points each side a contract is compared against

VERDICTS = {2: "Expensive", 1: "Leaning rich", 0: "Fair", -1: "Leaning cheap", -2: "Cheap"}


def _ok(x) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _score(value: float, rich: float, cheap: float, rich_above: bool = True) -> int:
    """+1 at or past the rich threshold, -1 at or past the cheap one, 0 between or unknown."""
    if not _ok(value):
        return 0
    if rich_above:
        return 1 if value >= rich else -1 if value <= cheap else 0
    return 1 if value <= rich else -1 if value >= cheap else 0


@dataclass(frozen=True)
class Signal:
    key: str  # iv_rank | vrp | move | term
    label: str
    value: float
    points: int  # +1 rich, -1 cheap, 0 neither or unknown
    reading: str  # one line a page can show

    @property
    def known(self) -> bool:
        return _ok(self.value)


# --- Inputs computed from history ------------------------------------------------------------


def realized(closes: pd.Series, window: int = HORIZON) -> float:
    """Latest close-to-close realized vol over `window` sessions, decimal. NaN when short."""
    s = closes.dropna()
    if len(s) <= window:
        return NAN
    return float(rolling_vol(s, window).iloc[-1]) / 100


def expected_move(spot: float, iv: float, days: float) -> float:
    """1 SD move in price to a horizon `days` calendar days out (formulas section 5)."""
    if not (_ok(spot) and _ok(iv) and days > 0):
        return NAN
    return spot * iv * math.sqrt(days / 365)


def breach_rate(
    closes: pd.Series, move_pct: float, horizon: int = HORIZON, lookback: int = 252
) -> float:
    """Share of overlapping `horizon`-session windows in the last `lookback` sessions whose
    absolute log move exceeded `move_pct` (a decimal, e.g. 0.05). A fairly priced 1 SD move is
    beaten about 32% of the time. NaN with fewer than 60 windows."""
    s = closes.dropna().tail(lookback + horizon)
    if not _ok(move_pct) or move_pct <= 0 or len(s) < horizon + 60:
        return NAN
    moves = np.log(s / s.shift(horizon)).dropna().abs()
    return float((moves > math.log1p(move_pct)).mean())


def term_points(term: pd.DataFrame, today: pd.Timestamp, days: tuple[int, ...]) -> dict[int, float]:
    """IV at each horizon in `days`, interpolated in total variance between listed expiries
    (term: expiry, iv). Outside the listed range the nearest expiry stands in. NaN if empty."""
    t = _term_frame(term, today)
    if t.empty:
        return dict.fromkeys(days, NAN)
    x, w = t["years"].to_numpy(float), (t["iv"] ** 2 * t["years"]).to_numpy(float)
    out = {}
    for d in days:
        y = d / 365
        if y <= x[0]:
            out[d] = float(t["iv"].iloc[0])
        elif y >= x[-1]:
            out[d] = float(t["iv"].iloc[-1])
        else:
            out[d] = float(math.sqrt(np.interp(y, x, w) / y))
    return out


def listed_span(term: pd.DataFrame, today: pd.Timestamp) -> tuple[int, int] | None:
    """Days to the nearest and the farthest listed expiry with an IV; None without one."""
    t = _term_frame(term, today)
    return None if t.empty else (int(t["dte"].iloc[0]), int(t["dte"].iloc[-1]))


def _term_frame(term: pd.DataFrame, today: pd.Timestamp) -> pd.DataFrame:
    if term is None or term.empty:
        return pd.DataFrame(columns=["expiry", "dte", "years", "iv"])
    t = term[["expiry", "iv"]].copy()
    t["iv"] = pd.to_numeric(t["iv"], errors="coerce")
    t["dte"] = (pd.to_datetime(t["expiry"]) - pd.Timestamp(today).normalize()).dt.days
    t = t[(t["dte"] >= 1) & (t["iv"] > 0)].drop_duplicates("expiry").sort_values("dte")
    t["years"] = t["dte"] / 365
    return t.reset_index(drop=True)


def vrp_percentile(iv: pd.Series, closes: pd.Series, window: int = HORIZON) -> float:
    """Today's IV minus realized against its own history: the share of past dates with a lower
    gap. iv is decimal and closes are daily, both indexed by date. NaN under 60 shared dates."""
    rv = rolling_vol(closes.dropna(), window) / 100
    both = pd.concat({"iv": iv, "rv": rv}, axis=1).dropna()
    if len(both) < 60:
        return NAN
    gap = both["iv"] - both["rv"]
    return percentile_rank(gap.iloc[:-1], float(gap.iloc[-1]))


# --- The name-level verdict -----------------------------------------------------------------


@dataclass(frozen=True)
class Assessment:
    iv: float
    iv_rank: float
    iv_percentile: float
    rv: float
    vrp: float  # IV - RV, decimal
    vrp_ratio: float
    move: float  # 1 SD move to the tenor, in price
    move_pct: float
    move_1d_pct: float
    tenor: int  # calendar days the readings are for
    sessions: int  # the realized window and the move test's horizon
    term_days: tuple[int, int]  # the term reading: this tenor against the next out
    breach: float
    iv_front: float
    iv_back: float
    term_slope: float  # back - front, decimal
    term_shape: str  # flat, inverted or upward; empty without a slope
    signals: tuple[Signal, ...]
    score: int
    verdict: str

    @property
    def known(self) -> int:
        return sum(s.known for s in self.signals)

    def as_dict(self) -> dict:
        out = asdict(self)
        out["signals"] = [asdict(s) for s in self.signals]
        out["known"] = self.known
        return out


def verdict(score: int) -> str:
    return VERDICTS[max(-2, min(2, score))]


def term_shape(slope: float) -> str:
    """flat, inverted or upward for a term slope (the longer tenor's IV minus the shorter's,
    decimal); empty without one."""
    if not _ok(slope):
        return ""
    if abs(slope) * 100 < FLAT_PTS:
        return "flat"
    return "inverted" if slope < 0 else "upward"


def assess(
    spot: float,
    iv: float,
    iv_rank: float,
    closes: pd.Series,
    term: pd.DataFrame | None = None,
    *,
    iv_percentile: float = NAN,
    today: pd.Timestamp | None = None,
    tenor: int = HORIZON_DAYS,
) -> Assessment:
    """The four readings and the verdict for one name at a tenor of 7, 30 or 90 calendar days.
    iv is the tenor's IV (tastytrade IVx at 30 days), closes the daily closes, term the
    per-expiry IV (expiry, iv). Missing inputs score 0."""
    today = pd.Timestamp(today if today is not None else pd.Timestamp.now(tz="America/New_York"))
    today = (today.tz_localize(None) if today.tzinfo else today).normalize()
    sessions, next_out = TENORS[tenor]
    rv = realized(closes, sessions)
    move = expected_move(spot, iv, tenor)
    move_pct = move / spot if _ok(move) and spot else NAN
    breach = breach_rate(closes, move_pct, sessions)
    front, back = term_points(term, today, (tenor, next_out)).values()
    slope = back - front
    shape = term_shape(slope)
    vrp = iv - rv if _ok(iv) and _ok(rv) else NAN
    ratio = iv / rv if _ok(vrp) and rv > 0 else NAN

    signals = (
        Signal(
            "iv_rank",
            "IV rank",
            iv_rank,
            _score(iv_rank, *IV_RANK),
            f"30-day IV is at {iv_rank:.0%} of its 52-week range" if _ok(iv_rank) else "No rank",
        ),
        Signal(
            "vrp",
            "IV vs realized",
            ratio,
            _score(ratio, *VRP_RATIO),
            f"{tenor}-day IV {iv:.1%} against {rv:.1%} realized over {sessions} sessions, "
            f"{ratio:.2f}x"
            if _ok(ratio)
            else ("No implied vol" if not _ok(iv) else "Not enough history for realized vol"),
        ),
        Signal(
            "move",
            "Expected move",
            breach,
            _score(breach, *BREACH, rich_above=False),
            f"The priced 1 SD {tenor}-day move, {move_pct:.1%}, was beaten in {breach:.0%} of "
            f"the last year's {sessions}-session windows ({PRICED_BREACH:.0%} if fairly priced)"
            if _ok(breach)
            else (
                "No implied vol to price the move"
                if not _ok(iv)
                else "Not enough history to test the priced move"
            ),
        ),
        Signal(
            "term",
            "Term structure",
            slope,
            _score(slope * 100, *TERM_PTS, rich_above=False),
            (
                f"{next_out}-day IV {back:.1%} against {tenor}-day {front:.1%}: "
                + {
                    "flat": "flat",
                    "inverted": "inverted, the near term is bid",
                    "upward": "upward sloping",
                }[shape]
            )
            if shape
            else "No per-expiry IV",
        ),
    )
    score = sum(s.points for s in signals)
    return Assessment(
        iv=iv,
        iv_rank=iv_rank,
        iv_percentile=iv_percentile,
        rv=rv,
        vrp=vrp,
        vrp_ratio=ratio,
        move=move,
        move_pct=move_pct,
        move_1d_pct=iv / math.sqrt(252) if _ok(iv) else NAN,
        tenor=tenor,
        sessions=sessions,
        term_days=(tenor, next_out),
        breach=breach,
        iv_front=front,
        iv_back=back,
        term_slope=slope,
        term_shape=shape,
        signals=signals,
        score=score,
        verdict=verdict(score),
    )


# --- By expiry ------------------------------------------------------------------------------


def term_table(term: pd.DataFrame, spot: float, today: pd.Timestamp) -> pd.DataFrame:
    """One row per listed expiry: dte, iv, the 1 SD move to it, and the IV the curve through
    its two neighbors implies there (linear in total variance), with the gap and a flag."""
    t = _term_frame(term, today)
    if t.empty:
        return pd.DataFrame(
            columns=["expiry", "dte", "iv", "move", "move_pct", "curve_iv", "vs_curve", "flag"]
        )
    w = (t["iv"] ** 2 * t["years"]).to_numpy(float)
    x = t["years"].to_numpy(float)
    curve = np.full(len(t), NAN)
    for i in range(1, len(t) - 1):
        wi = w[i - 1] + (w[i + 1] - w[i - 1]) * (x[i] - x[i - 1]) / (x[i + 1] - x[i - 1])
        curve[i] = math.sqrt(wi / x[i]) if wi > 0 else NAN
    t["curve_iv"] = curve
    t["vs_curve"] = (t["iv"] - t["curve_iv"]) * 100
    t["flag"] = np.select(
        [t["vs_curve"] >= NEIGHBOR_PTS, t["vs_curve"] <= -NEIGHBOR_PTS], ["rich", "cheap"], ""
    )
    t["move"] = [expected_move(spot, v, d) for v, d in zip(t["iv"], t["dte"], strict=True)]
    t["move_pct"] = t["move"] / spot if spot else NAN
    return t[["expiry", "dte", "iv", "move", "move_pct", "curve_iv", "vs_curve", "flag"]]


# --- By contract ----------------------------------------------------------------------------

CONTRACT_COLUMNS = [
    "strike",
    "kind",
    "otm",
    "bid",
    "ask",
    "mark",
    "volume",
    "open_interest",
    "iv",
    "iv_bid",
    "iv_ask",
    "delta",
    "fit_iv",
    "vs_smile",
    "vs_rv",
    "flag",
]


def price_board(
    board: pd.DataFrame, rate: float, now: pd.Timestamp, settlement: str = "PM"
) -> tuple[pd.DataFrame, float, float]:
    """One expiry's contracts with IV at the mid (Black-76 on the forward put-call parity
    implies, derive.forward), forward delta, log-moneyness and whether each is out
    of the money against the forward; IV at the bid and the ask for those out of the money.
    Returns the frame, the forward and the tenor in years."""
    expiry = str(board["expiry"].iloc[0])
    T = tenor_years(expiry, now, settlement)
    F = parity_forward(board, rate, T)
    if not F > 0:
        F = float(board["underlying"].iloc[0]) * math.exp(rate * T)
    df = board.copy()
    for col in ("bid", "ask", "last", "volume", "open_interest", "strike"):
        df[col] = pd.to_numeric(df.get(col), errors="coerce")
    quoted = two_sided(df)
    df["mark"] = np.where(quoted, (df["bid"] + df["ask"]) / 2, df["last"])

    calls = (df["kind"] == "call").to_numpy()
    otm = np.where(calls, df["strike"] >= F, df["strike"] < F)

    def solve(prices: pd.Series) -> np.ndarray:
        return black76_iv_many(
            prices.to_numpy(float), F, df["strike"].to_numpy(float), T, rate, calls
        )

    df["otm"] = otm
    df["iv"] = solve(df["mark"].where(quoted))
    df["iv_bid"] = solve(df["bid"].where(quoted & otm))  # the flags read the smile's side only
    df["iv_ask"] = solve(df["ask"].where(quoted & otm))
    df["delta"] = [
        forward_delta(F, k, T, v, kind) if v == v else NAN
        for k, v, kind in zip(df["strike"], df["iv"], df["kind"], strict=True)
    ]
    df["x"] = np.log(df["strike"] / F)
    return df, F, T


def _smile_points(priced: pd.DataFrame) -> pd.DataFrame:
    """The smile's points: one out-of-the-money two-sided IV per strike, spread under half the
    mid, with a weight for how tight the quote is in vol terms."""
    pts = priced[priced["otm"] & (priced["iv"] > 0)]
    pts = pts[(pts["ask"] - pts["bid"]) / pts["mark"] <= 0.5].sort_values("x")
    width = (pts["iv_ask"] - pts["iv_bid"]).clip(lower=0.002).fillna(0.05)
    return pd.DataFrame({"strike": pts["strike"], "x": pts["x"], "iv": pts["iv"], "w": 1 / width})


def smile_at(points: pd.DataFrame, x: float, strike: float = NAN, k: int = NEIGHBORS) -> float:
    """IV the neighboring strikes imply at log-moneyness x: a weighted quadratic through up to
    k smile points on each side, leaving out the point at `strike` itself. NaN unless at least
    two points lie on each side, so the wings are never extrapolated."""
    others = points[points["strike"] != strike]
    below = others[others["x"] < x].tail(k)
    above = others[others["x"] > x].head(k)
    if len(below) < 2 or len(above) < 2:
        return NAN
    near = pd.concat([below, above])
    coef = np.polyfit(near["x"] - x, near["iv"], 2, w=near["w"])
    return float(coef[-1])


def flag_contracts(
    board: pd.DataFrame, rate: float, now: pd.Timestamp, rv: float, settlement: str = "PM"
) -> tuple[pd.DataFrame, dict]:
    """Every contract of one expiry against its smile and against realized vol.

    The smile at a strike is what its neighbors imply (smile_at), so a contract is judged
    against the strikes around it, not a curve forced through the whole expiry. Out-of-the-money
    contracts only: in the money a quote is mostly intrinsic, wide, and on an American option
    carries early-exercise value a European model reads as extra vol. Rich when even the bid
    sits SMILE_PTS or more over the smile, cheap when even the ask sits that far under it: a mid
    off the curve inside the spread is not flagged, nor is anything past the last two quoted
    strikes of a wing. vs_rv is the contract's IV minus realized, in points. Returns the
    contracts (CONTRACT_COLUMNS) and the expiry summary: forward, tenor, ATM IV, the straddle at
    the strike nearest the forward and the 1 SD move."""
    priced, F, T = price_board(board, rate, now, settlement)
    points = _smile_points(priced)
    fits = {k: smile_at(points, x, k) for k, x in priced.groupby("strike")["x"].first().items()}
    priced["fit_iv"] = priced["strike"].map(fits).astype(float)
    priced["vs_smile"] = ((priced["iv"] - priced["fit_iv"]) * 100).where(priced["otm"])
    tol = SMILE_PTS / 100
    priced["flag"] = np.select(
        [priced["iv_bid"] - priced["fit_iv"] >= tol, priced["fit_iv"] - priced["iv_ask"] >= tol],
        ["rich", "cheap"],
        "",
    )
    priced["vs_rv"] = (priced["iv"] - rv) * 100 if _ok(rv) else NAN

    atm = smile_at(points, 0.0)
    near = priced.loc[(priced["strike"] - F).abs().idxmin(), "strike"] if len(priced) else NAN
    legs = priced[(priced["strike"] == near) & (priced["mark"] > 0)]
    straddle = float(legs["mark"].sum()) if set(legs["kind"]) == {"call", "put"} else NAN
    spot = float(board["underlying"].iloc[0])
    summary = {
        "forward": F,
        "tenor": T,
        "atm_iv": atm,
        "straddle_strike": float(near) if near == near else NAN,
        "straddle": straddle,
        "move": spot * atm * math.sqrt(T) if _ok(atm) else NAN,
        "rv": rv,
        "fitted": bool(priced["fit_iv"].notna().any()),
        "rich": int((priced["flag"] == "rich").sum()),
        "cheap": int((priced["flag"] == "cheap").sum()),
    }
    out = priced.sort_values(["strike", "kind"]).reset_index(drop=True)
    return out[CONTRACT_COLUMNS], summary

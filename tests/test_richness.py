"""Rich or cheap readings: by name, by expiry and by contract (derive.richness)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from alphasurface.collector.chains import SyntheticChains
from alphasurface.derive import richness as rc

TODAY = pd.Timestamp("2026-11-27")


def closes(vol: float, n: int = 400, seed: int = 1) -> pd.Series:
    """Daily closes with a known annual vol."""
    rng = np.random.default_rng(seed)
    r = rng.normal(0, vol / math.sqrt(252), n)
    dates = pd.bdate_range(end=TODAY, periods=n)
    return pd.Series(500 * np.exp(np.cumsum(r)), index=dates)


def term(*pairs: tuple[int, float]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "expiry": [(TODAY + pd.Timedelta(days=d)).strftime("%Y-%m-%d") for d, _ in pairs],
            "iv": [v for _, v in pairs],
        }
    )


def test_realized_recovers_the_vol_that_went_in():
    assert rc.realized(closes(0.20, 2000)) == pytest.approx(0.20, abs=0.06)
    assert math.isnan(rc.realized(closes(0.2, 10)))


def test_breach_rate_is_about_a_third_when_the_move_is_priced_at_realized():
    s = closes(0.20, 3000)
    move = 0.20 * math.sqrt(21 / 252)
    assert rc.breach_rate(s, move, lookback=2900) == pytest.approx(rc.PRICED_BREACH, abs=0.08)
    assert rc.breach_rate(s, 3 * move) < 0.05  # a move priced far too wide is rarely beaten
    assert math.isnan(rc.breach_rate(s.tail(50), move))


def test_term_points_interpolate_in_total_variance_and_hold_flat_past_the_ends():
    t = term((10, 0.30), (60, 0.20), (120, 0.25))
    pts = rc.term_points(t, TODAY, (5, 30, 200))
    assert pts[5] == 0.30 and pts[200] == 0.25
    w = np.interp(30 / 365, [10 / 365, 60 / 365], [0.09 * 10 / 365, 0.04 * 60 / 365])
    assert pts[30] == pytest.approx(math.sqrt(w / (30 / 365)))


def test_rich_name_scores_every_reading():
    calm = closes(0.10)
    a = rc.assess(500, 0.30, 0.80, calm, term((30, 0.32), (90, 0.27)), today=TODAY)
    assert [s.points for s in a.signals] == [1, 1, 1, 1]
    assert a.score == 4 and a.verdict == "Expensive" and a.known == 4
    assert a.move == pytest.approx(500 * 0.30 * math.sqrt(30 / 365))


def test_each_tenor_reads_its_own_window_and_the_next_tenor_out():
    s = closes(0.20)
    curve = term((7, 0.40), (30, 0.30), (90, 0.25), (180, 0.24))
    week = rc.assess(500, 0.40, 0.50, s, curve, today=TODAY, tenor=7)
    assert week.sessions == 5 and week.term_days == (7, 30)
    assert week.rv == pytest.approx(rc.realized(s, 5))
    assert week.move == pytest.approx(500 * 0.40 * math.sqrt(7 / 365))
    assert week.breach == pytest.approx(rc.breach_rate(s, week.move_pct, 5))
    assert week.iv_front == pytest.approx(0.40) and week.iv_back == pytest.approx(0.30)
    assert week.term_shape == "inverted" and "30-day IV 30.0% against 7-day 40.0%" in (
        week.signals[3].reading
    )
    quarter = rc.assess(500, 0.25, 0.50, s, curve, today=TODAY, tenor=90)
    assert quarter.sessions == 63 and quarter.term_days == (90, 180)
    assert quarter.rv == pytest.approx(rc.realized(s, 63))
    assert "over 63 sessions" in quarter.signals[1].reading
    month = rc.assess(500, 0.30, 0.50, s, curve, today=TODAY)
    assert (month.tenor, month.sessions, month.term_days) == (30, 21, (30, 90))
    assert rc.listed_span(curve, TODAY) == (7, 180) and rc.listed_span(term(), TODAY) is None


def test_cheap_name_and_missing_inputs():
    wild = closes(0.45)
    a = rc.assess(500, 0.25, 0.05, wild, term((30, 0.20), (90, 0.27)), today=TODAY)
    assert a.verdict == "Cheap" and a.score <= -2
    blank = rc.assess(500, math.nan, math.nan, pd.Series(dtype=float), None, today=TODAY)
    assert blank.score == 0 and blank.known == 0 and blank.verdict == "Fair"
    assert all(isinstance(s.reading, str) and s.reading for s in blank.signals)


def test_the_reading_names_what_is_missing():
    no_iv = rc.assess(500, math.nan, math.nan, closes(0.20), None, today=TODAY)
    said = {s.key: s.reading for s in no_iv.signals}
    assert not math.isnan(no_iv.rv) and no_iv.known == 0
    assert said["vrp"] == "No implied vol"
    assert said["move"] == "No implied vol to price the move"
    short = rc.assess(500, 0.25, math.nan, closes(0.20, 10), None, today=TODAY)
    said = {s.key: s.reading for s in short.signals}
    assert said["vrp"] == "Not enough history for realized vol"
    assert said["move"] == "Not enough history to test the priced move"


def test_a_curve_within_half_a_point_reads_flat():
    assert rc.term_shape(0.0001) == "flat" and rc.term_shape(-0.004) == "flat"
    assert rc.term_shape(-0.02) == "inverted" and rc.term_shape(0.02) == "upward"
    assert rc.term_shape(math.nan) == ""
    a = rc.assess(500, 0.24, 0.5, closes(0.20), term((30, 0.2381), (93, 0.2382)), today=TODAY)
    assert a.term_shape == "flat" and a.signals[3].reading.endswith(": flat")
    assert a.signals[3].points == 0


def test_term_table_flags_an_expiry_off_the_curve():
    t = rc.term_table(term((7, 0.20), (14, 0.30), (21, 0.21), (45, 0.22)), 500, TODAY)
    assert list(t["flag"]) == ["", "rich", "cheap", ""]
    assert t.loc[0, "move"] == pytest.approx(500 * 0.20 * math.sqrt(7 / 365))


def board(spot: float = 500.0, days: int = 30, bump: dict | None = None) -> pd.DataFrame:
    """One synthetic expiry, with chosen contracts' quotes moved by a vol bump."""
    src = SyntheticChains(spot=spot)
    expiry = pd.Timestamp.now(tz="UTC").tz_localize(None).normalize() + pd.Timedelta(days=days)
    b = src.chain("SPY", [expiry.strftime("%Y-%m-%d")])
    for (strike, kind), vol_pts in (bump or {}).items():
        from alphasurface.derive.black_scholes import price

        i = b.index[(b["strike"] == strike) & (b["kind"] == kind)][0]
        T = days / 365
        fair = price(spot, strike, T, src.rate, src.iv(strike, T) + vol_pts / 100, src.div, kind)
        b.loc[i, ["bid", "ask", "last"]] = [fair - 0.02, fair + 0.02, fair]
    return b


def test_a_clean_smile_flags_nothing_and_a_bumped_contract_is_found():
    now = pd.Timestamp.now(tz="UTC")
    clean, summary = rc.flag_contracts(board(), 0.04, now, rv=0.15)
    assert summary["fitted"] and summary["atm_iv"] == pytest.approx(0.17, abs=0.03)
    assert (clean["flag"] == "").mean() > 0.9
    bumped, s = rc.flag_contracts(
        board(bump={(475.0, "put"): 3, (525.0, "call"): -3}), 0.04, now, rv=0.15
    )
    flags = bumped.set_index(["strike", "kind"])["flag"]
    assert flags[(475.0, "put")] == "rich" and flags[(525.0, "call")] == "cheap"
    assert s["rich"] >= 1 and s["cheap"] >= 1
    assert (bumped["vs_rv"].dropna() > -20).all()
    assert s["straddle"] > 0 and s["move"] > 0


def test_too_few_quotes_leave_contracts_unflagged():
    tiny = board().query("strike in (495.0, 500.0, 505.0)")
    out, s = rc.flag_contracts(tiny, 0.04, pd.Timestamp.now(tz="UTC"), rv=math.nan)
    assert not s["fitted"] and (out["flag"] == "").all() and out["vs_rv"].isna().all()


def test_the_vector_solver_matches_the_scalar_one():
    from alphasurface.derive.forward import black76_iv, black76_iv_many, black76_price

    F, T, r = 500.0, 0.2, 0.04
    K = np.array([300, 450, 500, 550, 700, 500, 450, 550], float)
    calls = np.array([1, 1, 1, 1, 1, 0, 0, 0], bool)
    vols = np.array([0.6, 0.25, 0.2, 0.18, 0.3, 0.2, 0.28, 0.17])
    prices = np.array(
        [
            black76_price(F, k, T, r, v, "call" if c else "put")
            for k, v, c in zip(K, vols, calls, strict=True)
        ]
    )
    got = black76_iv_many(prices, F, K, T, r, calls)
    assert got == pytest.approx(vols, abs=1e-6)
    ref = [
        black76_iv(p, F, k, T, r, "call" if c else "put")
        for p, k, c in zip(prices, K, calls, strict=True)
    ]
    assert got == pytest.approx(ref, abs=1e-6)
    bad = black76_iv_many(
        np.array([0.0, 1e6, 0.5]), F, np.array([500, 500, 100.0]), T, r, calls[:3]
    )
    assert np.isnan(bad).all()  # no price, above the bound, below intrinsic


def test_in_the_money_contracts_are_never_flagged():
    now = pd.Timestamp.now(tz="UTC")
    b = board(bump={(475.0, "call"): 6, (525.0, "put"): 6})
    out, _ = rc.flag_contracts(b, 0.04, now, rv=0.15)
    itm = out[~out["otm"]]
    assert (itm["flag"] == "").all() and itm["vs_smile"].isna().all() and itm["iv"].notna().any()

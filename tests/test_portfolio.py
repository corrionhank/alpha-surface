"""Book valuation must agree with the single-contract model, split exposure without losing any,
and replay and hedge on numbers whose answer is known."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm

from alphasurface import symbols
from alphasurface.derive import black_scholes as bs
from alphasurface.derive import bonds
from alphasurface.derive import portfolio as pf

NOW = pd.Timestamp("2026-10-12 12:00", tz="America/New_York").tz_convert("UTC")
R = 0.04


def _row(**kw) -> dict:
    base = dict.fromkeys(pf.BOOK, None) | {
        "id": kw.get("id", kw["kind"]),
        "multiplier": pf.multiplier(kw["kind"], kw.get("symbol", "")),
        "spot": math.nan,
        "iv": math.nan,
        "q": 0.0,
        "beta": 1.0,
    }
    return base | kw


def _book(*rows: dict) -> pd.DataFrame:
    return pf.value(pd.DataFrame(list(rows)), R, NOW)


def test_bond_prices_to_par_and_round_trips_its_yield():
    assert bonds.dirty_price(0.05, 0.05, "2036-10-12", "2026-10-12") == pytest.approx(100)
    y = bonds.ytm_from_price(97.25, 0.0425, "2034-11-15", "2026-10-12")
    clean = bonds.dirty_price(y, 0.0425, "2034-11-15", "2026-10-12") - bonds.accrued(
        0.0425, "2034-11-15", "2026-10-12"
    )
    assert clean == pytest.approx(97.25)


def test_bond_risk_matches_a_full_reprice():
    risk = bonds.risk(0.045, 0.04, "2034-11-15", "2026-10-12")
    assert 6 < risk.duration < 7 and risk.dv01 < 0
    moved = bonds.dirty_price(0.045 + 0.01, 0.04, "2034-11-15", "2026-10-12")
    approx = risk.price * (1 - risk.duration * 0.01 + 0.5 * risk.convexity * 0.01**2)
    assert approx == pytest.approx(moved, rel=1e-4)
    zero = bonds.risk(0.04, 0.0, "2027-04-12", "2026-10-12")
    assert zero.price == pytest.approx(100 / 1.02)


def test_option_greeks_are_the_contract_model_in_dollars():
    v = _book(
        _row(
            kind="option",
            symbol="SPY",
            qty=-2,
            spot=580.0,
            iv=0.18,
            q=0.012,
            expiry="2026-11-20",
            strike=550.0,
            right="put",
        )
    ).iloc[0]
    T = pf.expiry_years("2026-11-20", NOW)
    g = bs.greeks(580.0, 550.0, T, R, 0.18, 0.012, "put")
    assert v["delta_usd"] == pytest.approx(-200 * g.delta * 580)
    assert v["delta_usd"] > 0 and v["gamma_usd"] < 0 and v["theta_usd"] > 0 and v["vega_usd"] < 0
    assert v["gamma_usd"] == pytest.approx(-200 * g.gamma * 580**2 / 100)
    assert v["vega_usd"] == pytest.approx(-200 * g.vega / 100)
    assert v["value_usd"] == pytest.approx(-200 * g.price)


def test_future_option_is_black_76():
    v = _book(
        _row(
            kind="future_option",
            symbol="/ES",
            qty=1,
            spot=5800.0,
            iv=0.17,
            expiry="2026-12-18",
            strike=5600.0,
            right="call",
        )
    ).iloc[0]
    T = pf.expiry_years("2026-12-18", NOW)
    d1 = (math.log(5800 / 5600) + 0.5 * 0.17**2 * T) / (0.17 * math.sqrt(T))
    assert v["multiplier"] == 50
    assert v["delta"] == pytest.approx(math.exp(-R * T) * norm.cdf(d1))


def test_stock_future_and_bond_rows():
    v = _book(
        _row(kind="stock", symbol="AAPL", qty=100, spot=200.0, beta=1.2, cost=150.0, id="aapl"),
        _row(kind="future", symbol="/MESZ6", qty=1, spot=5800.0),
        _row(
            kind="bond",
            symbol="UST",
            qty=50_000,
            coupon=0.05,
            maturity="2036-10-12",
            ytm=0.05,
            beta=0.0,
        ),
        _row(kind="stock", symbol="TLT", qty=100, spot=80.0, beta=0.2, rate_beta=-17.0, id="tlt"),
    ).set_index("id", drop=False)
    stock, fut, bond = v.iloc[0], v.iloc[1], v.iloc[2]
    assert stock["beta_usd"] == pytest.approx(24_000) and stock["pnl_usd"] == pytest.approx(5_000)
    assert fut["delta_usd"] == pytest.approx(29_000) and math.isnan(fut["value_usd"])
    assert fut["asset_class"] == "Equity" and pf.root("/MESZ6") == "/MES"
    assert bond["value_usd"] == pytest.approx(50_000, rel=1e-3)
    assert bond["dv01_usd"] == pytest.approx(-50_000 * bond["duration"] * 1e-4, rel=1e-3)
    assert v.iloc[3]["dv01_usd"] == pytest.approx(8_000 * -17 * 1e-4)
    assert v.iloc[3]["asset_class"] == "Fixed income"


def test_unpriced_rows_add_nothing():
    v = _book(_row(kind="stock", symbol="ZZZ", qty=10))
    assert not v.iloc[0]["priced"] and v.iloc[0]["delta_usd"] == 0
    assert pf.profile(v, np.array([-0.1, 0.1]), 0.0, R).tolist() == [0.0, 0.0]


def test_sector_split_keeps_every_dollar():
    v = _book(
        _row(kind="stock", symbol="AAPL", qty=100, spot=200.0, id="aapl"),
        _row(kind="future", symbol="/ES", qty=1, spot=5000.0, id="es"),
        _row(kind="stock", symbol="GLD", qty=10, spot=300.0, beta=0.1, id="gld"),
    )
    sectors = {"AAPL": {"Technology": 1.0}, "SPY": {"Technology": 0.3, "Financial Services": 0.2}}
    groups = pf.grouping(v, "sector", sectors)
    assert groups.groupby("id")["weight"].sum().tolist() == pytest.approx([1, 1, 1])
    ex = pf.exposure(v, groups)
    assert ex["delta_usd"].sum() == pytest.approx(v["delta_usd"].sum())
    assert ex.loc["Technology", "delta_usd"] == pytest.approx(20_000 + 250_000 * 0.6)
    assert "Commodities" in ex.index
    assert set(pf.exposure(v, pf.grouping(v, "expiry")).index) == {"No expiry"}


def test_profile_is_flat_at_zero_and_decays_with_time():
    v = _book(
        _row(
            kind="option",
            symbol="SPY",
            qty=1,
            spot=580.0,
            iv=0.2,
            expiry="2026-11-20",
            strike=580.0,
            right="call",
        )
    )
    assert pf.profile(v, np.array([0.0]), 0.0, R)[0] == pytest.approx(0)
    assert pf.profile(v, np.array([0.0]), 5 / 252, R)[0] < 0  # long premium pays theta
    up, down = pf.profile(v, np.array([0.05, -0.05]), 0.0, R)
    assert up > 0 > down and up > -down  # convex


def test_replay_moves_each_position_with_its_own_series():
    v = _book(
        _row(kind="stock", symbol="AAA", qty=10, spot=100.0, id="a"),
        _row(kind="stock", symbol="BBB", qty=-5, spot=50.0, id="b"),
        _row(kind="stock", symbol="CCC", qty=1, spot=10.0, id="c"),
    )
    dates = pd.date_range("2025-01-01", periods=3)
    rets = pd.DataFrame({"AAA": [0.1, -0.1, 0.0], "BBB": [0.0, 0.2, -0.2]}, index=dates)
    rows = pf.replay(v, rets, pd.DataFrame(index=dates), 1 / 252, R)
    assert list(rows.columns) == ["a", "b"]  # CCC has no history
    assert rows.loc[dates[0], "a"] == pytest.approx(1000 * math.expm1(0.1))
    assert rows.loc[dates[1], "b"] == pytest.approx(-250 * math.expm1(0.2))


def test_tail_and_its_split():
    x = np.arange(-50, 50, dtype=float)
    t = pf.tail(x, 0.95)
    assert t["var"] == pytest.approx(-np.quantile(x, 0.05))
    assert t["es"] == pytest.approx(-x[x <= np.quantile(x, 0.05)].mean())
    rows = pd.DataFrame({"a": x * 0.75, "b": x * 0.25})
    assert pf.tail_share(rows).sum() == pytest.approx(-t["es"])


def test_min_variance_recovers_a_known_hedge():
    rng = np.random.default_rng(1)
    unit = pd.Series(rng.normal(0, 1, 2000))
    noise = pd.Series(rng.normal(0, 0.5, 2000))
    fit = pf.min_variance(3 * unit + noise, unit)
    assert fit["units"] == pytest.approx(-3, abs=0.05)
    assert fit["removed"] == pytest.approx(9 / 9.25, abs=0.02)
    assert pf.beta_hedge(100_000, 500.0, 1.0, 1.0) == pytest.approx(-200)
    assert math.isnan(pf.beta_hedge(100_000, 90.0, 1.0, 0.05))  # no equity beta to hedge with


def test_rate_shift_is_convex_for_bonds():
    v = _book(
        _row(
            kind="bond",
            symbol="UST",
            qty=100_000,
            coupon=0.04,
            maturity="2046-10-12",
            ytm=0.045,
            beta=0.0,
        )
    )
    down, up = pf.rate_shift(v, np.array([-100, 100]))
    assert down > 0 > up and down > -up


def test_every_futures_root_has_a_spelling():
    assert set(pf.FUTURES) <= set(symbols.FUTURES)
    for root in pf.FUTURES:
        assert symbols.to_store(root + "Z6") == root[1:] + "=F", root


def test_beta_weighted_gamma_scales_by_beta_squared():
    v = _book(
        _row(
            kind="option",
            symbol="TSLA",
            qty=1,
            spot=400.0,
            iv=0.5,
            beta=2.0,
            expiry="2026-11-20",
            strike=400.0,
            right="call",
        )
    ).iloc[0]
    assert v["bw_gamma_usd"] == pytest.approx(4 * v["gamma_usd"])
    assert v["beta_usd"] == pytest.approx(2 * v["delta_usd"])


def test_short_book_gets_mirrored_protection():
    assert pf.structure_legs("Collar, 5% each side", 1) == [("put", 0.95, 1), ("call", 1.05, -1)]
    assert pf.structure_legs("Collar, 5% each side", -1) == [
        ("call", pytest.approx(1.05), 1),
        ("put", pytest.approx(0.95), -1),
    ]


def test_wings_flag_unlimited_loss_and_the_drop_to_zero():
    v = _book(
        _row(
            kind="option",
            symbol="TSLA",
            qty=-2,
            spot=400.0,
            iv=0.5,
            id="call",
            expiry="2026-11-20",
            strike=440.0,
            right="call",
        ),
        _row(
            kind="option",
            symbol="SPY",
            qty=-1,
            spot=600.0,
            iv=0.2,
            id="put",
            expiry="2026-11-20",
            strike=570.0,
            right="put",
        ),
        _row(kind="stock", symbol="SPY", qty=100, spot=600.0, id="spy"),
    )
    w = pf.wings(v).set_index("underlying")
    assert w.loc["TSLA", "up_units"] == -200  # naked short calls: no ceiling
    assert w.loc["TSLA", "zero_pnl"] == pytest.approx(200 * v.iloc[0]["price"])
    put_price = v.iloc[1]["price"]
    assert w.loc["SPY", "up_units"] == 100
    assert w.loc["SPY", "zero_pnl"] == pytest.approx(-60_000 - 100 * (570 - put_price))


def test_episode_levels_and_masked_returns():
    idx = pd.to_datetime(["2020-02-18", "2020-02-19", "2020-03-20", "2020-03-23", "2020-04-20"])
    closes = pd.DataFrame(
        {"SPY": [330.0, 338.0, 230.0, 222.0, 280.0], "CL=F": [52.0, 53.0, 22.0, 23.0, -37.0]},
        index=idx,
    )
    a, b = pf.episode_levels(closes, "2020-02-19", "2020-03-23")
    assert (a["SPY"], b["SPY"]) == (338.0, 222.0)
    late, _ = pf.episode_levels(closes, "2019-01-01", "2020-03-23")
    assert math.isnan(late["SPY"])
    assert pf.window_returns(closes, 1)["CL=F"].isna().iloc[-1]  # no log of a negative close


def test_tail_shape():
    rng = np.random.default_rng(4)
    crashy = np.concatenate([rng.normal(0, 1, 980), rng.normal(-12, 1, 20)])
    t = pf.tail(crashy)
    assert t["skew"] < -1 and t["kurt"] > 3
    assert pf.tail(crashy, 0.99)["es"] > t["es"]

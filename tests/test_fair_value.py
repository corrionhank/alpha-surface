"""Fair value off a fitted smile: the fit recovers the vols a chain was priced from, a same-day
expiry prices to the minute, and a quote pushed off the curve is the one flagged."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from alphasurface.collector.chains import SyntheticChains
from alphasurface.derive import fair_value as fv

S, R = 30000.0, 0.04
ET = "America/New_York"


def test_same_day_prices_to_the_minute_and_on_the_curve(same_day_chain):
    ex = fv.price(same_day_chain(), R)
    assert ex.tenor * 365 * 24 == pytest.approx(3.0)
    assert ex.settlement == "PM" and ex.forward_source == "parity"
    assert ex.forward == pytest.approx(S * math.exp(R * ex.tenor), abs=0.05)
    assert ex.smile.method == "SVI" and ex.smile.rmse < 0.05
    quoted = ex.board[~ex.board["verdict"].isin([fv.NO_MARKET, fv.OUTSIDE])]
    assert (quoted["verdict"] == fv.IN_LINE).all()
    assert quoted["edge"].abs().max() < 0.02
    # The at-the-forward straddle is about 0.8 F sigma sqrt(T) this close to expiry.
    assert ex.straddle == pytest.approx(
        math.sqrt(2 / math.pi) * ex.forward * ex.atm_vol * math.sqrt(ex.tenor), rel=0.01
    )


def test_off_curve_quotes_are_flagged(same_day_chain):
    chain = same_day_chain()
    up = (chain["strike"] == 30100) & (chain["kind"] == "call")
    down = (chain["strike"] == 29900) & (chain["kind"] == "put")
    chain.loc[up, ["bid", "ask"]] += 15
    chain.loc[down, ["bid", "ask"]] -= 8
    b = fv.price(chain, R).board.set_index(["strike", "kind"])
    assert b.loc[(30100.0, "call"), "verdict"] == fv.RICH
    assert b.loc[(29900.0, "put"), "verdict"] == fv.CHEAP
    assert b.loc[(30100.0, "put"), "verdict"] == fv.IN_LINE  # the fit does not follow one quote


def test_am_settlement_runs_to_the_open(same_day_chain):
    ex = fv.price(same_day_chain("2026-10-16", "AM"), R)
    assert ex.tenor * 365 * 24 == pytest.approx(20.5)  # 13:00 to 09:30 the next day
    assert ex.settles == pd.Timestamp("2026-10-16 09:30", tz=ET)


def test_synthetic_round_trip_recovers_vol_and_dividend():
    syn = SyntheticChains()
    expiry = syn.expirations("X")[5]  # 120 days
    chain = syn.chain("X", [expiry])
    # The synthetic chain prices whole days from today's UTC date; settle the clock the same way.
    today = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d")
    ex = fv.price(chain, syn.rate, now=pd.Timestamp(f"{today} 16:00", tz=ET))
    b = ex.board[ex.board["in_range"]]
    true = np.array([syn.iv(k, ex.tenor) for k in b["strike"]])
    assert np.abs(b["fit_iv"].to_numpy() - true).max() < 0.002
    assert ex.carry == pytest.approx(syn.rate - syn.div, abs=5e-4)


def test_detail_greeks_against_spot(same_day_chain):
    ex = fv.price(same_day_chain(), R)
    call, put = fv.detail(ex, 30000.0, "call"), fv.detail(ex, 30000.0, "put")
    row = ex.board[(ex.board["strike"] == 30000.0) & (ex.board["kind"] == "call")].iloc[0]
    assert call.fair == pytest.approx(row["fair"])
    assert call.fit_iv == pytest.approx(row["fit_iv"])
    # Parity: call delta minus put delta is the discounted forward per point of spot.
    assert call.delta - put.delta == pytest.approx(math.exp(-R * ex.tenor) * ex.forward / S)
    assert call.gamma == pytest.approx(put.gamma) and call.vega > 0 and call.theta < 0
    assert call.prob_itm + put.prob_itm == pytest.approx(1.0)
    assert call.iv_bid < call.iv_mid < call.iv_ask


def test_few_quotes_fall_back_then_give_up(same_day_chain):
    chain = same_day_chain()
    near = chain[chain["strike"].isin([29980.0, 30000.0, 30020.0])]
    ex = fv.price(near, R)
    assert ex.smile.method == "linear"
    one = chain[chain["strike"] == 30000.0]
    ex = fv.price(one, R)
    assert ex.smile is None and ex.board["fair"].isna().all() and (ex.board["verdict"] == "").all()


def test_minimum_tick_wings_get_no_verdict(same_day_chain):
    chain = same_day_chain()
    wing = pd.DataFrame(
        [chain.iloc[0].to_dict() | {"strike": 27500.0, "kind": "put", "bid": 0.05, "ask": 0.10}]
    )
    b = fv.price(pd.concat([chain, wing], ignore_index=True), R).board
    row = b[(b["strike"] == 27500.0) & (b["kind"] == "put")].iloc[0]
    assert row["fair"] < 0.05 and not row["in_range"] and row["verdict"] == fv.OUTSIDE

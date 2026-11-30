"""Pricing inputs: the IV solver, the forward put-call parity implies, Black-76 on it, expiry
timing, and the chain providers' contract (derive.implied_vol, derive.forward, collector.chains).
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from alphasurface.collector.chains import CHAIN_COLUMNS, SyntheticChains, _today, get_provider
from alphasurface.derive import forward as fw
from alphasurface.derive import richness as rc
from alphasurface.derive.black_scholes import price
from alphasurface.derive.implied_vol import bounds, implied_vol

# The synthetic chain counts tenor in whole days from its own date. At 16:00 New York on that
# date, time to a 16:00 settlement is the same whole number of days, so the two conventions agree.
NOW = pd.Timestamp(f"{_today().date()} 16:00", tz=fw.ET)


@pytest.mark.parametrize("sigma", [0.08, 0.20, 0.65, 1.50])
@pytest.mark.parametrize("K", [80.0, 100.0, 130.0])
@pytest.mark.parametrize("kind", ["call", "put"])
def test_implied_vol_inverts_the_pricer(sigma, K, kind):
    S, T, r, q = 100.0, 0.5, 0.04, 0.01
    target = price(S, K, T, r, sigma, q, kind)
    assert implied_vol(target, S, K, T, r, q, kind) == pytest.approx(sigma, abs=1e-6)


def test_prices_outside_the_no_arb_bounds_have_no_solution():
    S, K, T, r, q = 100.0, 100.0, 1.0, 0.04, 0.0
    low, high = bounds(S, K, T, r, q, "call")
    assert math.isnan(implied_vol(low - 0.01, S, K, T, r, q, "call"))  # below intrinsic
    assert math.isnan(implied_vol(high + 0.01, S, K, T, r, q, "call"))  # above the forward
    assert math.isnan(implied_vol(0.0, S, K, T, r, q, "call"))
    assert math.isnan(implied_vol(5.0, S, K, 0.0, r, q, "call"))  # expired


def test_a_price_at_intrinsic_has_no_volatility():
    # A quote exactly at intrinsic implies zero vol, which is not a number the surface can use.
    intrinsic = 100 * math.exp(-0.0) - 90 * math.exp(-0.04 * 1.0)
    assert math.isnan(implied_vol(intrinsic, 100.0, 90.0, 1.0, 0.04, 0.0, "call"))


def test_deep_wing_quotes_still_solve():
    # Vega collapses here, which is exactly where Newton would fall over and Brent does not.
    target = price(100.0, 200.0, 0.05, 0.04, 0.60, 0.0, "call")
    assert implied_vol(target, 100.0, 200.0, 0.05, 0.04, 0.0, "call") == pytest.approx(
        0.60, abs=1e-5
    )


def test_synthetic_chain_has_the_provider_contract():
    chain = SyntheticChains().chain("TEST")
    assert list(chain.columns) == CHAIN_COLUMNS
    assert not chain.empty
    assert set(chain["kind"]) == {"call", "put"}
    assert (chain["ask"] > chain["bid"]).all()


def test_providers_are_registered():
    assert get_provider("synthetic").name == "synthetic"
    assert get_provider("yfinance").name == "yfinance"
    with pytest.raises(KeyError):
        get_provider("not-a-feed")


def test_parity_recovers_the_forward_the_chain_was_priced_on():
    provider = SyntheticChains(spot=750.0, rate=0.04, div=0.012)
    chain = provider.chain("TEST")
    for expiry, board in chain.groupby("expiry"):
        T = fw.tenor_years(expiry, NOW)
        expected = 750.0 * math.exp((0.04 - 0.012) * T)
        assert fw.parity_forward(board, 0.04, T) == pytest.approx(expected, abs=0.02)


def test_parity_needs_both_sides_quoted():
    board = pd.DataFrame(
        {"strike": [100.0, 100.0], "kind": ["call", "put"], "bid": [2.0, 0.0], "ask": [2.2, 0.0]}
    )
    assert math.isnan(fw.parity_forward(board, 0.04, 0.25))


@pytest.mark.parametrize("sigma", [0.10, 0.25, 0.80])
@pytest.mark.parametrize("K", [90.0, 100.0, 115.0])
@pytest.mark.parametrize("kind", ["call", "put"])
def test_black76_inverts_its_own_price(sigma, K, kind):
    F, T, r = 101.0, 0.4, 0.045
    target = fw.black76_price(F, K, T, r, sigma, kind)
    assert fw.black76_iv(target, F, K, T, r, kind) == pytest.approx(sigma, abs=1e-6)


def test_forward_delta_conventions():
    assert fw.forward_delta(100.0, 100.0, 0.25, 0.2, "call") == pytest.approx(0.52, abs=0.01)
    assert fw.forward_delta(100.0, 100.0, 0.25, 0.2, "put") == pytest.approx(-0.48, abs=0.01)
    assert math.isnan(fw.forward_delta(100.0, 100.0, 0.0, 0.2, "call"))


def test_settlement_time_and_the_floor():
    assert fw.settlement_time("2026-10-16", "PM") == pd.Timestamp("2026-10-16 20:00", tz="UTC")
    assert fw.settlement_time("2026-10-16", "AM") == pd.Timestamp("2026-10-16 13:30", tz="UTC")
    after = pd.Timestamp("2026-10-16 17:00", tz=fw.ET)
    assert fw.tenor_years("2026-10-16", after) == fw.T_MIN


def test_a_synthetic_chain_solves_back_to_the_vol_it_was_priced_from():
    """The load-bearing check: every out-of-the-money contract's IV at the mid, solved on the
    parity forward, has to return the volatility SyntheticChains priced it with."""
    src = SyntheticChains()
    for expiry in src.expirations("SPY")[1:6]:
        board = src.chain("SPY", [expiry])
        priced, _, _ = rc.price_board(board, src.rate, NOW)
        otm = priced[priced["otm"] & priced["iv"].notna()]
        assert len(otm) >= 10
        want = [src.iv(k, (pd.Timestamp(expiry) - _today()).days / 365) for k in otm["strike"]]
        # Quotes are rounded to the cent, which moves a far wing's IV by a few tenths of a point.
        assert np.allclose(otm["iv"], want, atol=0.004), expiry
        assert (otm["iv_bid"] <= otm["iv"]).all() and (otm["iv"] <= otm["iv_ask"]).all()

"""Mispricing rules: each no-arbitrage bound caught at its exact edge on a hand-made board, a quote
pushed off the smile caught against fair value, and events tracked across scans."""

from __future__ import annotations

import pandas as pd
import pytest

from alphasurface.derive import fair_value as fv
from alphasurface.derive import mispricing as mp

NOW = pd.Timestamp("2026-10-15 17:00", tz="UTC")

# Calls and puts at 100, 105, 110 around a forward of 105, rate zero: clean, every bound holds.
CLEAN = {
    (100.0, "call"): (6.0, 6.2),
    (105.0, "call"): (3.0, 3.2),
    (110.0, "call"): (1.0, 1.2),
    (100.0, "put"): (1.0, 1.2),
    (105.0, "put"): (3.0, 3.2),
    (110.0, "put"): (6.0, 6.2),
}


def _expiry(quotes: dict | None = None) -> fv.Expiry:
    """A priced expiry from (bid, ask) per contract, no smile, so only the bounds apply."""
    book = CLEAN | {(float(k), kind): q for (k, kind), q in (quotes or {}).items()}
    board = pd.DataFrame(
        [
            {
                "strike": k,
                "kind": kind,
                "bid": b,
                "ask": a,
                "mid": (b + a) / 2,
                "fair": float("nan"),
            }
            for (k, kind), (b, a) in book.items()
        ]
    ).assign(in_range=False)
    return fv.Expiry("2026-10-15", "PM", NOW, NOW, 0.01, 105.0, 105.0, "parity", 0.0, None, board)


def _only(signals: pd.DataFrame, rule: str) -> pd.DataFrame:
    return signals[signals["rule"] == rule].reset_index(drop=True)


def test_clean_quotes_break_nothing():
    assert mp.detect(_expiry(), 0.01).empty


def test_inverted_vertical():
    s = _only(mp.detect(_expiry({(105, "call"): (6.5, 6.7)}), 0.01), mp.INVERTED)
    assert s.loc[0, "legs"] == "100/105 call vertical" and s.loc[0, "edge"] == pytest.approx(0.3)
    assert s.loc[0, "contracts"] == ((100.0, "call"), (105.0, "call"))


def test_vertical_over_width():
    s = _only(mp.detect(_expiry({(100, "call"): (8.5, 8.7)}), 0.01), mp.OVER_WIDTH)
    assert s.loc[0, "legs"] == "100/105 call vertical"
    assert s.loc[0, "quote"] == pytest.approx(5.3) and s.loc[0, "bound"] == pytest.approx(5.0)
    assert s.loc[0, "edge"] == pytest.approx(0.3)


def test_negative_butterfly():
    s = _only(mp.detect(_expiry({(105, "call"): (4.0, 4.2)}), 0.01), mp.BUTTERFLY)
    assert s.loc[0, "legs"] == "100/105/110 call butterfly"
    assert s.loc[0, "quote"] == pytest.approx(-0.3) and s.loc[0, "edge"] == pytest.approx(0.3)


def test_box_off_par_both_ways():
    # A cheap 105 put makes the 100/105 box cheap to buy and the 105/110 box rich to sell.
    s = _only(mp.detect(_expiry({(105, "put"): (2.5, 2.6)}), 0.01), mp.BOX).set_index("legs")
    assert s.loc["100/105 box", "quote"] == pytest.approx(4.8)
    assert s.loc["100/105 box", "edge"] == pytest.approx(0.2)
    assert s.loc["105/110 box", "quote"] == pytest.approx(5.2)
    assert s.loc["105/110 box", "edge"] == pytest.approx(0.2)
    assert len(s.loc["100/105 box", "contracts"]) == 4


def test_min_edge_filters():
    ex = _expiry({(105, "call"): (6.5, 6.7)})
    assert not _only(mp.detect(ex, 0.25), mp.INVERTED).empty
    assert _only(mp.detect(ex, 0.35), mp.INVERTED).empty


def test_off_smile_quote_against_fair(same_day_chain):
    chain = same_day_chain()
    hit = (chain["strike"] == 30100) & (chain["kind"] == "call")
    chain.loc[hit, ["bid", "ask"]] += 15
    s = mp.detect(fv.price(chain, 0.04), 0.05)
    rich = _only(s, mp.BID_OVER_FAIR)
    assert list(rich["legs"]) == ["30100 call"]
    assert rich.loc[0, "edge"] == pytest.approx(rich.loc[0, "quote"] - rich.loc[0, "bound"])
    assert rich.loc[0, "edge"] > 14
    assert s["edge"].is_monotonic_decreasing


def test_clean_same_day_chain_is_quiet(same_day_chain):
    s = mp.detect(fv.price(same_day_chain(), 0.04), 0.05)
    assert (s["basis"] != mp.BOUNDS).all() and s.empty


def test_track_opens_updates_and_closes():
    sig = pd.DataFrame(
        [["Inverted vertical", mp.BOUNDS, "100/105 call vertical", (), 0.2, 0.0, 0.2]],
        columns=mp.SIGNAL_COLUMNS,
    )
    t1, t2, t3 = NOW, NOW + pd.Timedelta(seconds=1), NOW + pd.Timedelta(seconds=2)
    open_, closed = mp.track({}, sig, "2026-10-15", t1)
    assert len(open_) == 1 and not closed
    open_, closed = mp.track(open_, sig.assign(edge=0.5), "2026-10-15", t2)
    ev = next(iter(open_.values()))
    assert ev.scans == 2 and ev.edge == 0.5 and ev.peak == 0.5
    open_, closed = mp.track(open_, sig.assign(edge=0.1), "2026-10-15", t3)
    assert ev.peak == 0.5 and ev.edge == 0.1
    open_, closed = mp.track(open_, mp.empty(), "2026-10-15", t3)
    assert not open_ and closed == [ev] and ev.seconds == 2.0

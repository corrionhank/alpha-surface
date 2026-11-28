"""Mispricings in one expiry's quotes, against its fitted smile and against no-arbitrage bounds.
Formulas: docs/formulas.md section 18.

Against the smile (derive.fair_value): a bid above fair value or an ask below it, inside the
strikes the fit saw. Against the bounds, which need no model, at the quoted bid and ask of
adjacent listed strikes K1 < K2 (K1 < K2 < K3 for a butterfly), with D = e^(-rT):

    inverted vertical    the higher-strike call bid over the lower call's ask (puts mirrored)
    vertical over width  a vertical's bid over its most possible payoff, D (K2 - K1)
    negative butterfly   wings at the ask and body at the bid, together a credit
    box off par          the K1/K2 box at the asks under D (K2 - K1), or at the bids over it

A broken bound is a credit for a payoff that cannot be negative, or a cost under a payoff that is
fixed. These are what the screen showed: displayed sizes are often one lot and can be gone before
an order lands. Descriptive, not a trade.

Each scan's signals feed track(), which keeps the open ones and closes the rest, so a page can
say how long a mispricing has stood and a store can keep the ones that lasted.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
import pandas as pd

from alphasurface.derive import fair_value as fv

SMILE, BOUNDS = "smile", "no-arbitrage"
BID_OVER_FAIR, ASK_UNDER_FAIR = "Bid over fair", "Ask under fair"
INVERTED, OVER_WIDTH = "Inverted vertical", "Vertical over width"
BUTTERFLY, BOX = "Negative butterfly", "Box off par"

# contracts: the (strike, kind) legs, so a page can mark them on the board
SIGNAL_COLUMNS = ["rule", "basis", "legs", "contracts", "quote", "bound", "edge"]


def empty() -> pd.DataFrame:
    return pd.DataFrame(columns=SIGNAL_COLUMNS)


def _quoted(board: pd.DataFrame, kind: str) -> pd.DataFrame:
    """Rows with an ask and a bid at or under it (a zero bid counts), one per strike."""
    side = board[(board["kind"] == kind) & (board["ask"] > 0) & (board["bid"] >= 0)]
    side = side[side["ask"] >= side["bid"]]
    return side.drop_duplicates("strike").sort_values("strike").reset_index(drop=True)


def _rows(
    rule: str, basis: str, legs: list, contracts: list, quote, bound, edge, min_edge: float
) -> list[dict]:
    edge, quote = np.asarray(edge, float), np.asarray(quote, float)
    bound = np.broadcast_to(np.asarray(bound, float), edge.shape)
    return [
        {
            "rule": rule,
            "basis": basis,
            "legs": legs[i],
            "contracts": contracts[i],
            "quote": float(quote[i]),
            "bound": float(bound[i]),
            "edge": float(edge[i]),
        }
        for i in np.flatnonzero(edge >= min_edge)
    ]


def _k(x: float) -> str:
    return f"{x:g}"


def detect(ex: fv.Expiry, min_edge: float) -> pd.DataFrame:
    """Every mispricing of at least `min_edge` points in one priced expiry, largest first."""
    rows: list[dict] = []
    b = ex.board
    D = math.exp(-ex.rate * ex.tenor)

    on = b[b["in_range"] & b["mid"].notna() & b["fair"].notna()]
    for rule, edge in (
        (BID_OVER_FAIR, on["bid"] - on["fair"]),
        (ASK_UNDER_FAIR, on["fair"] - on["ask"]),
    ):
        quote = on["bid"] if rule == BID_OVER_FAIR else on["ask"]
        one = list(zip(on["strike"].astype(float), on["kind"], strict=True))
        legs = [f"{_k(k)} {kind}" for k, kind in one]
        rows += _rows(rule, SMILE, legs, [(c,) for c in one], quote, on["fair"], edge, min_edge)

    sides = {kind: _quoted(b, kind) for kind in ("call", "put")}
    for kind, s in sides.items():
        k, bid, ask = (s[c].to_numpy(float) for c in ("strike", "bid", "ask"))
        if len(k) < 2:
            continue
        width = D * (k[1:] - k[:-1])
        pair = [f"{_k(lo)}/{_k(hi)} {kind} vertical" for lo, hi in pairwise(k)]
        pair_legs = [((float(lo), kind), (float(hi), kind)) for lo, hi in pairwise(k)]
        if kind == "call":  # long the lower strike is worth more; short it pays at most the width
            inverted, credit = bid[1:] - ask[:-1], bid[:-1] - ask[1:]
        else:
            inverted, credit = bid[:-1] - ask[1:], bid[1:] - ask[:-1]
        rows += _rows(INVERTED, BOUNDS, pair, pair_legs, inverted, 0.0, inverted, min_edge)
        rows += _rows(OVER_WIDTH, BOUNDS, pair, pair_legs, credit, width, credit - width, min_edge)
        if len(k) >= 3:
            w = (k[2:] - k[1:-1]) / (k[2:] - k[:-2])  # weight on the low wing
            cost = w * ask[:-2] + (1 - w) * ask[2:] - bid[1:-1]
            trios = list(zip(k[:-2], k[1:-1], k[2:], strict=True))
            fly = [f"{_k(a)}/{_k(m)}/{_k(c)} {kind} butterfly" for a, m, c in trios]
            fly_legs = [tuple((float(x), kind) for x in t) for t in trios]
            rows += _rows(BUTTERFLY, BOUNDS, fly, fly_legs, cost, 0.0, -cost, min_edge)

    both = sides["call"].merge(sides["put"], on="strike", suffixes=("_c", "_p"))
    if len(both) >= 2:
        k = both["strike"].to_numpy(float)
        bc, ac, bp, ap = (both[c].to_numpy(float) for c in ("bid_c", "ask_c", "bid_p", "ask_p"))
        par = D * (k[1:] - k[:-1])
        buy = ac[:-1] - bc[1:] + ap[1:] - bp[:-1]
        sell = bc[:-1] - ac[1:] + bp[1:] - ap[:-1]
        box = [f"{_k(lo)}/{_k(hi)} box" for lo, hi in pairwise(k)]
        box_legs = [
            ((float(lo), "call"), (float(hi), "call"), (float(lo), "put"), (float(hi), "put"))
            for lo, hi in pairwise(k)
        ]
        rows += _rows(BOX, BOUNDS, box, box_legs, buy, par, par - buy, min_edge)
        rows += _rows(BOX, BOUNDS, box, box_legs, sell, par, sell - par, min_edge)

    if not rows:
        return empty()
    return pd.DataFrame(rows, columns=SIGNAL_COLUMNS).sort_values(
        "edge", ascending=False, ignore_index=True
    )


@dataclass
class Event:
    """One mispricing from the scan it appeared in to the last one that still showed it."""

    expiry: str
    rule: str
    basis: str
    legs: str
    quote: float
    bound: float
    edge: float  # latest, points
    peak: float  # largest seen, points
    first_seen: pd.Timestamp
    last_seen: pd.Timestamp
    scans: int = 1
    contracts: tuple = ()  # (strike, kind) legs

    @property
    def key(self) -> tuple[str, str, str]:
        return self.expiry, self.rule, self.legs

    @property
    def seconds(self) -> float:
        return (self.last_seen - self.first_seen).total_seconds()


def track(
    open_: dict[tuple, Event], signals: pd.DataFrame, expiry: str, now: pd.Timestamp
) -> tuple[dict[tuple, Event], list[Event]]:
    """Carry the open events into this scan: update the ones it shows again, open the new ones,
    close the rest. Returns the open events and the ones that closed."""
    out: dict[tuple, Event] = {}
    for r in signals.itertuples(index=False):
        key = (expiry, r.rule, r.legs)
        ev = open_.get(key)
        if ev is None:
            ev = Event(expiry, r.rule, r.basis, r.legs, r.quote, r.bound, r.edge, r.edge, now, now)
            ev.contracts = r.contracts
        else:
            ev.quote, ev.bound, ev.edge = r.quote, r.bound, r.edge
            ev.peak, ev.last_seen, ev.scans = max(ev.peak, r.edge), now, ev.scans + 1
        out[key] = ev
    return out, [ev for key, ev in open_.items() if key not in out]

"""Every listed option contract of an underlying, across all its roots (SPX lists SPX, SPXW and
SPXO; NDX lists NDX and NDXP), from tastytrade's nested chain (collector.tasty, cached an hour).
Definitions only, no quotes: what the option_contracts table snapshots daily and what the
recorder, the close snapshot and the candle backfill work from.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import pandas as pd

SOURCE = "tastytrade"


@dataclass(frozen=True)
class Contract:
    underlying: str  # SPX
    root: str  # SPXW
    expiry: str  # 2026-12-18
    strike: float
    kind: str  # call | put
    streamer: str  # .SPXW261218C7000
    symbol: str = ""  # OCC: SPXW  261218C07000000
    settlement: str = ""  # AM | PM
    expiration_type: str = ""  # Regular, Weekly, Quarterly, End-Of-Month
    shares: float = 100.0

    def days(self, today) -> int:
        return (pd.Timestamp(self.expiry).date() - pd.Timestamp(today).date()).days


COLUMNS = [
    "collected_at",
    "source",
    "underlying",
    "root",
    "expiry",
    "strike",
    "kind",
    "streamer",
    "symbol",
    "settlement",
    "expiration_type",
    "shares",
]


def from_chains(underlying: str, chains: list) -> list[Contract]:
    """Contracts from NestedOptionChain objects, sorted by expiry, strike, kind and root."""
    out = []
    for chain in chains:
        root = str(getattr(chain, "root_symbol", "") or underlying)
        shares = float(getattr(chain, "shares_per_contract", 100) or 100)
        for e in chain.expirations:
            expiry = e.expiration_date.isoformat()
            for s in e.strikes:
                k = float(s.strike_price)
                for kind, streamer, occ in (
                    ("call", s.call_streamer_symbol, getattr(s, "call", "")),
                    ("put", s.put_streamer_symbol, getattr(s, "put", "")),
                ):
                    if streamer:
                        out.append(
                            Contract(
                                underlying=underlying,
                                root=root,
                                expiry=expiry,
                                strike=k,
                                kind=kind,
                                streamer=streamer,
                                symbol=str(occ or ""),
                                settlement=str(getattr(e, "settlement_type", "") or ""),
                                expiration_type=str(getattr(e, "expiration_type", "") or ""),
                                shares=shares,
                            )
                        )
    return sorted(out, key=lambda c: (c.expiry, c.strike, c.kind, c.root))


def listed(symbol: str) -> list[Contract]:
    """Every listed contract of an underlying, any spelling (SPX, ^GSPC, AAPL)."""
    from alphasurface.collector import tasty
    from alphasurface.symbols import to_tasty

    sym = to_tasty(symbol)
    return from_chains(sym, tasty.nested_chain(sym))


def frame(contracts: list[Contract], at: pd.Timestamp) -> pd.DataFrame:
    """Rows for the option_contracts table."""
    rows = [{"collected_at": at, "source": SOURCE, **asdict(c)} for c in contracts]
    return pd.DataFrame(rows, columns=COLUMNS)


def from_frame(df: pd.DataFrame) -> list[Contract]:
    """Contracts back from stored option_contracts rows."""
    if df is None or df.empty:
        return []
    out = []
    for r in df.itertuples(index=False):
        out.append(
            Contract(
                underlying=str(r.underlying),
                root=str(r.root),
                expiry=str(r.expiry),
                strike=float(r.strike),
                kind=str(r.kind),
                streamer=str(r.streamer),
                symbol=str(r.symbol or ""),
                settlement=str(r.settlement or ""),
                expiration_type=str(r.expiration_type or ""),
                shares=float(r.shares) if r.shares == r.shares else 100.0,
            )
        )
    return sorted(out, key=lambda c: (c.expiry, c.strike, c.kind, c.root))


def moneyness(c: Contract, spot: float) -> float:
    """|ln(K/S)|: how far from the money, for ordering. Infinite without a price."""
    if not (spot and spot > 0 and c.strike > 0):
        return math.inf
    return abs(math.log(c.strike / spot))

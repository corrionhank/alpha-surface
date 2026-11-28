"""0DTE: today's NDX, SPX or XSP expiry re-priced every second off its own fitted smile, with the
mispricings its quotes show against that smile and against no-arbitrage bounds.

collector.zero_dte scans in a background thread from the live quote feed, once a second while the
market is open, so the scan goes on while another page is open; this page draws its latest state
every PAGE_REFRESH seconds. A mispricing lists once it has shown on two scans in a row, and moves
to the session log when it goes. Formulas: docs/formulas.md sections 17 and 18.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from alphasurface import clock
from alphasurface.collector import zero_dte as zd
from alphasurface.collector.chains import default_source, source_label
from alphasurface.derive import mispricing as mp
from alphasurface.present import data, pricing, theme

ET = "America/New_York"
PAGE_REFRESH = 2  # seconds


@st.cache_resource
def watcher(source: str) -> zd.Watcher:
    """One watcher per process, shared by every session."""
    return zd.Watcher(source, data.config)


def _table(events: list[mp.Event], now: pd.Timestamp, live: bool) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Seen": [ev.first_seen.tz_convert(ET).strftime("%-I:%M:%S %p") for ev in events],
            "For, s": [
                ((now if live else ev.last_seen) - ev.first_seen).total_seconds() for ev in events
            ],
            "Rule": [ev.rule for ev in events],
            "Contracts": [ev.legs for ev in events],
            "Quote": [ev.quote for ev in events],
            "Bound": [ev.bound for ev in events],
            "Edge, pts": [ev.edge if live else ev.peak for ev in events],
            "Per contract, $": [(ev.edge if live else ev.peak) * 100 for ev in events],
            "Against": [ev.basis for ev in events],
        }
    )


COLUMNS = {
    "For, s": st.column_config.NumberColumn(format="%.0f"),
    "Quote": st.column_config.NumberColumn(
        format="%.2f", help="The bid, the ask, or the structure at the quotes"
    ),
    "Bound": st.column_config.NumberColumn(
        format="%.2f", help="Fair value, or the no-arbitrage limit"
    ),
    "Edge, pts": st.column_config.NumberColumn(format="%.2f"),
    "Per contract, $": st.column_config.NumberColumn(format="$%.0f"),
}

source = default_source()
with st.sidebar:
    st.header("0DTE")
    symbol = st.selectbox("Underlying", list(zd.ROOTS), key="z_symbol")
    min_usd = st.number_input(
        "Min edge, $ per contract",
        min_value=0.0,
        value=10.0,
        step=5.0,
        key="z_edge",
        help="Points x 100. The scan keeps everything from a tick up; this filters what shows.",
    )
    st.caption(
        f"Scanned every {zd.INTERVAL:g} s from the live feed while the market is open, in the "
        f"background. A mispricing lists after {zd.CONFIRM} scans in a row."
    )

w = watcher(source)
w.watch(symbol)
if w.book(symbol).scanned is None:  # first visit: draw now rather than on the thread's next pass
    with st.spinner(f"Pulling today's {symbol} chain..."):
        w.scan(symbol)

theme.intro(
    "0DTE pricer",
    eyebrow="Options",
    tag=source_label(source),
    lead="Today's expiry re-priced every second off its own smile, and every quote that breaks "
    "that smile or a no-arbitrage bound.",
)


@st.fragment(run_every=PAGE_REFRESH if data.market_open() else None)
def live() -> None:
    b, now = w.book(symbol), pd.Timestamp.now(tz="UTC")
    ex = b.expiry
    if ex is None or ex.smile is None:
        resume = clock.next_open(now) if not clock.is_open(now) else None
        st.info(
            (b.note or f"No {symbol} expiry left today.")
            + (
                f" The scan resumes at the open, {resume.tz_convert(ET):%a %b %-d, %-I:%M %p} ET."
                if resume
                else ""
            )
        )
        return
    min_edge = min_usd / 100

    pricing.tiles(ex, symbol, b.prev_close, pricing.realized_vol(zd.ROOTS[symbol]))
    status = f"Scanned {(now - b.scanned).total_seconds():.0f}s ago in {b.took * 1000:.0f} ms"
    if b.note:  # a failed scan leaves the last good one on screen
        st.warning(b.note)

    active = [ev for ev in b.active() if ev.edge >= min_edge]
    with theme.card("z-now"):
        theme.panel_head("Mispricings now", status)
        if active:
            st.dataframe(
                _table(active, now, live=True),
                hide_index=True,
                width="stretch",
                column_config=COLUMNS,
            )
        else:
            st.caption(f"None at ${min_usd:,.0f} a contract or more.")
        st.caption(
            "Against the smile: a bid over fair or an ask under it. Against no-arbitrage: a "
            "structure whose quotes pay more than it can lose, outlined in violet on the board. "
            "Displayed sizes, often one lot; what the screen showed, not a fill."
        )

    marks = frozenset(c for ev in active if ev.basis == mp.BOUNDS for c in ev.contracts)
    meta = f"As of {ex.now.tz_convert(ET):%-I:%M:%S %p} ET"
    if b.coverage == b.coverage and b.coverage < 0.995:
        meta += f", {b.coverage:.0%} of contracts quoted"
    view, strike, kind = pricing.board(
        ex, f"{symbol} {ex.expiry}, {ex.settlement} settled", meta, key="z", marks=marks
    )
    pricing.contract_and_smile(ex, symbol, view, strike, kind, key="z")

    today = now.tz_convert(ET).strftime("%Y-%m-%d")
    closed = [ev for ev in b.log if ev.expiry == today and ev.peak >= min_edge]
    with theme.card("z-log"):
        theme.panel_head("Session log", f"{len(closed)} closed today, peak edge")
        if closed:
            st.dataframe(
                _table(closed, now, live=False),
                hide_index=True,
                width="stretch",
                column_config=COLUMNS,
                height=min(35 * (len(closed) + 1) + 3, 388),
            )
        else:
            st.caption("Nothing has come and gone yet today.")


live()

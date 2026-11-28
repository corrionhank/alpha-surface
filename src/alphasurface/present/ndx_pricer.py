"""NDX fair value: any NDX expiry, the same-day one included, with every contract priced off that
expiry's own fitted smile and set against its bid and ask. derive.fair_value does the math;
formulas in docs/formulas.md section 17. The 0DTE page watches today's expiry continuously.

On a date both roots list, the PM-settled NDXP contracts are the ones shown (collector.chains),
which is what a same-day trade is in; the AM-settled NDX monthlies price where they list alone.
During the session the board refreshes every 30 seconds; a pull is stored at most every 5 minutes.
"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from alphasurface.collector import feed
from alphasurface.collector.chains import default_source, source_label
from alphasurface.derive import fair_value as fv
from alphasurface.derive import vol_surface as vs
from alphasurface.present import data, pricing, theme

ET = "America/New_York"
SYMBOL = "NDX"
STORE_EVERY = pd.Timedelta(minutes=5)


@st.cache_data(ttl=300, show_spinner="Pulling expiries...")
def load_expiries(source: str) -> list[str]:
    return feed.expirations(source, SYMBOL)


@st.cache_resource
def _last_stored() -> dict[tuple[str, str], pd.Timestamp]:
    """When each (source, expiry) chain was last stored, shared by every session."""
    return {}


@st.cache_data(ttl=20, show_spinner="Pricing the chain...")
def load(source: str, expiry: str, rate: float) -> tuple[pd.DataFrame, fv.Expiry | None]:
    key, now = (source, expiry), pd.Timestamp.now(tz="UTC")
    last = _last_stored().get(key)
    store = last is None or now - last >= STORE_EVERY
    chain = feed.chain(source, SYMBOL, [expiry], store=store)
    if store:
        _last_stored()[key] = now
    return chain, fv.price(chain, rate) if not chain.empty else None


source = default_source()
now = pd.Timestamp.now(tz="UTC")

with st.sidebar:
    st.header("Chain")
    try:
        listed = load_expiries(source)
    except Exception as exc:  # a dead feed should not blank the page
        st.error(f"Could not list {SYMBOL} expiries from {source}: {exc}")
        st.stop()
    # An expiry whose PM close has passed is settled; an AM one stops trading the day before.
    expiries = [e for e in listed if vs.settlement_time(e, "PM") > now]
    if not expiries:
        st.warning(f"No open {SYMBOL} expiries.")
        st.stop()
    today = now.tz_convert(ET).date()

    def _label(e: str) -> str:
        days = (pd.Timestamp(e).date() - today).days
        return f"{pd.Timestamp(e):%a %b %-d}, " + ("0DTE" if days == 0 else f"{days}d")

    expiry = st.selectbox("Expiry", expiries, format_func=_label, key="ndx_expiry")
    st.header("Model inputs")
    live_rate, rate_src = data.rate_source()
    rate = (
        st.number_input(
            "Risk-free rate (%)",
            value=round(live_rate * 100, 2),
            step=0.25,
            help=f"From {rate_src}.",
        )
        / 100
    )

theme.intro(
    "NDX fair value",
    eyebrow="Options",
    tag=source_label(source),
    lead="Every contract priced off its expiry's own smile: Black-76 on the put-call parity "
    "forward, time counted to the minute against the AM or PM settlement.",
)


@st.fragment(run_every=30 if data.market_open() else None)
def panels() -> None:
    tiles = st.container()
    try:
        chain, ex = load(source, expiry, rate)
    except Exception as exc:
        st.error(f"Could not load the {SYMBOL} {expiry} chain from {source}: {exc}")
        return
    if ex is None:
        st.warning(f"No {SYMBOL} contracts quoted for {expiry}.")
        return
    if ex.smile is None:
        st.warning("Too few two-sided quotes to fit a smile; no fair values for this expiry.")
        return

    meta = f"As of {ex.now.tz_convert(ET):%-I:%M:%S %p} ET"
    coverage = chain.attrs.get("coverage")
    if coverage is not None and coverage < 0.995:
        meta += f", {coverage:.0%} of contracts quoted"
    view, strike, kind = pricing.board(
        ex, f"{SYMBOL} {expiry}, {ex.settlement} settled", meta, key="ndx"
    )
    prev = chain["underlying_prev"].iloc[0] if "underlying_prev" in chain else float("nan")
    with tiles:
        pricing.tiles(ex, SYMBOL, prev, pricing.realized_vol("^NDX"))
    pricing.contract_and_smile(ex, SYMBOL, view, strike, kind, key="ndx")


panels()

"""Panels shared by the pages that price off a fitted smile (NDX, 0DTE): the tiles, the board,
the contract panel and the smile chart. derive.fair_value does the math."""

from __future__ import annotations

import math
from html import escape

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from alphasurface import clock
from alphasurface.derive import fair_value as fv
from alphasurface.derive.market_state import rolling_vol
from alphasurface.present import data, theme
from alphasurface.present.surface_charts import apply_layout

T = theme.TOKENS
ET = "America/New_York"
RV_WINDOW = 21
STRIKES = {"10": 10, "20": 20, "40": 40, "All": None}  # strikes each side of the forward


def fmt(x: float | None, spec: str, na: str = "n/a") -> str:
    return na if x is None or x != x else format(x, spec)


def time_left(delta: pd.Timedelta) -> str:
    """2h 47m inside a day, 4d 6h beyond it."""
    minutes = max(int(delta.total_seconds() // 60), 0)
    days, rest = divmod(minutes, 1440)
    return f"{days}d {rest // 60}h" if days else f"{rest // 60}h {rest % 60:02d}m"


@st.cache_data(ttl=3600, show_spinner=False)
def realized_vol(store_symbol: str) -> float:
    """21-session close-to-close realized vol of an index, decimal."""
    closes = data.closes(store_symbol)
    if len(closes) <= RV_WINDOW:
        return math.nan
    return float(rolling_vol(closes.tail(RV_WINDOW * 3), RV_WINDOW).iloc[-1]) / 100


def tiles(ex: fv.Expiry, label: str, prev: float, rv: float) -> None:
    """Index, forward, time to settlement, ATM vol, the priced move and the same straddle at
    realized vol over the trading time left."""
    sessions = clock.sessions_between(ex.now, ex.settles)
    rv_straddle = fv.straddle(ex.forward, sessions / 252, ex.rate, rv) if sessions > 0 else math.nan
    c = st.columns(6)
    c[0].metric(label, f"{ex.spot:,.2f}", f"{ex.spot - prev:+,.2f}" if prev == prev else None)
    c[1].metric(
        "Forward",
        f"{ex.forward:,.2f}",
        f"basis {ex.forward - ex.spot:+,.2f}"
        + (f", carry {ex.carry:.2%}" if ex.tenor >= 14 / 365 else ""),
        delta_color="off",
        delta_arrow="off",
        help="From put-call parity at the strikes nearest the money. Carry, ln(F/S)/T, is the "
        "financing rate less the dividend yield it prices in, shown from 14 days out."
        if ex.forward_source == "parity"
        else "No strike quoted both sides: spot carried at the rate, no dividend.",
    )
    c[2].metric(
        "To settlement",
        time_left(ex.settles - ex.now),
        f"{ex.settlement}, " + ("4:00 PM close" if ex.settlement == "PM" else "opening print"),
        delta_color="off",
        delta_arrow="off",
    )
    c[3].metric(
        "ATM vol, fit",
        fmt(ex.atm_vol, ".1%"),
        help="Calendar time to the minute, so a same-day vol reads higher than one quoted in "
        "trading days.",
    )
    c[4].metric(
        "Priced move",
        f"±{fmt(ex.straddle, ',.1f')}",
        f"{ex.straddle / ex.forward:.2%} of the forward",
        delta_color="off",
        delta_arrow="off",
        help="The at-the-forward straddle at the fitted vol.",
    )
    c[5].metric(
        "Straddle at realized",
        f"±{fmt(rv_straddle, ',.1f')}",
        f"{RV_WINDOW}d RV {fmt(rv, '.1%')}, {sessions:.2f} sessions",
        delta_color="off",
        delta_arrow="off",
        help="The same straddle at trailing realized vol over the trading time left. Above it, "
        "the market prices more movement than the index has been making.",
    )


def board_view(ex: fv.Expiry, each: int | None) -> pd.DataFrame:
    """Calls and puts side by side around the strike, prices innermost, `each` strikes on either
    side of the forward."""
    b = ex.board
    sides = {
        kind: b[b["kind"] == kind]
        .set_index("strike")[["edge", "fair", "bid", "ask", "verdict"]]
        .add_prefix(f"{kind}_")
        for kind in ("call", "put")
    }
    fit = b.groupby("strike").agg(fit_iv=("fit_iv", "first"), in_range=("in_range", "first"))
    view = sides["call"].join(fit, how="outer").join(sides["put"], how="outer").reset_index()
    if each is not None:
        near = int((view["strike"] - ex.forward).abs().argmin())
        view = view.iloc[max(near - each, 0) : near + each + 1].reset_index(drop=True)
    cols = ["call_edge", "call_fair", "call_bid", "call_ask", "strike", "fit_iv"]
    cols += [
        "put_bid",
        "put_ask",
        "put_fair",
        "put_edge",
        "call_verdict",
        "put_verdict",
        "in_range",
    ]
    return view[cols]


def board(
    ex: fv.Expiry,
    title: str,
    meta: str,
    key: str,
    marks: frozenset[tuple[float, str]] = frozenset(),
    default: str = "20",
) -> tuple[pd.DataFrame, float, str]:
    """The board in a card, a contract picked by clicking a cell. `marks` are (strike, kind)
    legs of a no-arbitrage mispricing, outlined on their bid and ask. Returns the view and the
    picked strike and kind."""
    with theme.card(f"{key}-board"):
        head, pick = st.columns([3, 1.2], vertical_alignment="center")
        head.markdown(
            f'<span class="panel-title">{escape(title)}</span>'
            f'<span style="margin-left:10px;font-size:12px;color:var(--fg-subtle)">{meta}</span>',
            unsafe_allow_html=True,
        )
        each = STRIKES[
            pick.segmented_control(
                "Strikes",
                list(STRIKES),
                default=default,
                key=f"{key}_strikes",
                label_visibility="collapsed",
            )
            or default
        ]
        view = board_view(ex, each)
        atm = int((view["strike"] - ex.forward).abs().argmin())
        shown = view.drop(columns=["call_verdict", "put_verdict", "in_range"])

        def _shade(frame: pd.DataFrame) -> pd.DataFrame:
            """In the money against the forward on a raised fill, the strike nearest it in ink, a
            fair value the market sits off in accent, legs of a broken bound outlined in violet,
            and a fit past the quoted strikes muted."""
            styles = pd.DataFrame("", index=frame.index, columns=frame.columns)
            raised = f"background-color: {T['surface_raised']}"
            styles.loc[
                frame["strike"] < ex.forward, ["call_edge", "call_fair", "call_bid", "call_ask"]
            ] = raised
            styles.loc[
                frame["strike"] > ex.forward, ["put_bid", "put_ask", "put_fair", "put_edge"]
            ] = raised
            for kind in ("call", "put"):
                off = view[f"{kind}_verdict"].isin([fv.RICH, fv.CHEAP])
                styles.loc[off, [f"{kind}_fair", f"{kind}_edge"]] = (
                    f"background-color: {T['accent_tint']}; color: {T['accent_strong']}; "
                    "font-weight: 600"
                )
                legs = view["strike"].isin([k for k, side in marks if side == kind])
                styles.loc[legs, [f"{kind}_bid", f"{kind}_ask"]] = (
                    f"color: {T['violet']}; font-weight: 600; box-shadow: inset 0 0 0 1px {T['violet']}"
                )
            styles.loc[~view["in_range"].astype(bool), "fit_iv"] = (
                f"color: {T['fg_subtle']}; font-style: italic"
            )
            styles.loc[atm, "strike"] = f"background-color: {T['fg']}; color: {T['surface']}"
            return styles

        fmts = {"strike": lambda k: f"{k:g}", "fit_iv": "{:.1%}"}
        for kind in ("call", "put"):
            fmts |= {f"{kind}_{f}": "{:.2f}" for f in ("fair", "bid", "ask")}
            fmts |= {f"{kind}_edge": "{:+.2f}"}
        labels = {"edge": "Mid - fair", "fair": "Fair", "bid": "Bid", "ask": "Ask"}
        config = {
            "strike": st.column_config.Column("Strike"),
            "fit_iv": st.column_config.Column("Fit IV"),
        }
        config |= {
            c: st.column_config.Column(labels[c.split("_", 1)[1]])
            for c in shown.columns
            if c.startswith(("call_", "put_"))
        }
        st.markdown(
            '<div style="display:flex;justify-content:space-between;margin:0 6px 4px;'
            'font-size:0.75rem;font-weight:600;color:var(--fg-subtle)">'
            "<span>Calls</span><span>Puts</span></div>",
            unsafe_allow_html=True,
        )
        base = f"{key}-{ex.expiry}"
        saved = st.session_state.get(f"{key}_pick")
        default_cell = (atm, "call_fair")
        if saved and saved[0] == base and (view["strike"] == saved[1]).any():
            default_cell = (int(view.index[view["strike"] == saved[1]][0]), saved[2])
        event = st.dataframe(
            shown.style.apply(_shade, axis=None).format(fmts, na_rep=""),
            key=f"{base}-{each}",
            on_select="rerun",
            selection_mode="single-cell",
            selection_default={"selection": {"cells": [default_cell]}},
            hide_index=True,
            column_config=config,
            width="stretch",
            placeholder="",
            height=min(35 * (len(view) + 1) + 3, 738),
        )
        st.caption(
            f"Fair: Black-76 at the fitted vol ({ex.smile.method if ex.smile else 'none'}, "
            f"{ex.smile.rmse if ex.smile else math.nan:.2f} vol pts from the mids) on the parity "
            "forward. Highlighted fair: the bid is above it (rich) or the ask below it (cheap). "
            "Italic fit IV: past the fitted strikes, no verdict."
        )

    cells = event["selection"].get("cells", []) if event else []
    row, col = cells[0] if cells else default_cell
    row = min(int(row), len(view) - 1)
    strike = float(view.at[row, "strike"])
    kind = (
        col.split("_", 1)[0]
        if col.startswith(("call_", "put_"))
        else ("call" if strike >= ex.forward else "put")
    )
    st.session_state[f"{key}_pick"] = (base, strike, col)
    return view, strike, kind


def contract(ex: fv.Expiry, label: str, strike: float, kind: str) -> None:
    """One contract against its fair value: quotes, vols, probability and Greeks."""
    quote = ex.board[(ex.board["strike"] == strike) & (ex.board["kind"] == kind)]
    if quote.empty:
        st.info(f"No {kind} listed at {strike:g}.")
        return
    q, d = quote.iloc[0], fv.detail(ex, strike, kind)
    theme.panel_head(
        f"{label} {strike:g} {kind}, {ex.expiry}", theme.badge_html(q["verdict"] or "no fit", None)
    )
    m = st.columns(3)
    m[0].metric("Bid / ask", f"{fmt(q['bid'], '.2f')} / {fmt(q['ask'], '.2f')}")
    m[1].metric(
        "Fair",
        fmt(d.fair, ".2f"),
        f"mid {fmt(q['edge'], '+.2f')} vs fair",
        delta_color="off",
        delta_arrow="off",
    )
    m[2].metric("Per contract at fair", f"${fmt(d.fair * 100, ',.0f')}")
    m = st.columns(3)
    m[0].metric(
        "IV at mid",
        fmt(d.iv_mid, ".1%"),
        f"bid {fmt(d.iv_bid, '.1%')}, ask {fmt(d.iv_ask, '.1%')}",
        delta_color="off",
        delta_arrow="off",
    )
    m[1].metric(
        "Fit IV",
        fmt(d.fit_iv, ".1%"),
        f"mid {fmt((d.iv_mid - d.fit_iv) * 100, '+.1f')} vol pts",
        delta_color="off",
        delta_arrow="off",
    )
    m[2].metric("Probability ITM", fmt(d.prob_itm, ".0%"), help="Risk-neutral, at the fit.")
    hourly = ex.settles - ex.now < pd.Timedelta(days=1)  # per day overstates a same-day decay
    greeks = pd.DataFrame(
        {"Index points": [d.delta, d.gamma, d.vega, d.theta / (8760 if hourly else 365)]},
        index=[
            "Delta",
            "Gamma",
            "Vega, per vol point",
            "Theta, per hour" if hourly else "Theta, per day",
        ],
    )
    greeks["Per contract, $"] = greeks["Index points"] * 100
    st.dataframe(
        greeks.style.format({"Index points": "{:+.4f}", "Per contract, $": "{:+,.2f}"}),
        width="stretch",
    )
    st.caption("At the fitted vol, against the index. $ per contract is points x 100.")


def smile_chart(ex: fv.Expiry, s: fv.Smile, strike: float, lo: float, hi: float) -> go.Figure:
    quoted = ex.forward * np.exp(s.k)
    keep = (quoted >= lo) & (quoted <= hi)
    grid = np.linspace(lo, hi, 200)
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=quoted[keep],
            y=s.iv[keep] * 100,
            mode="markers",
            name="Market mid",
            marker={"size": 7, "color": T["ink_2"], "line": {"width": 1, "color": T["surface"]}},
            hovertemplate="K %{x:,.0f}<br>mid IV %{y:.2f}%<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=grid,
            y=s.vol(grid) * 100,
            mode="lines",
            name=f"Fit ({s.method})",
            line={"color": T["accent"], "width": 2},
            hovertemplate="K %{x:,.0f}<br>fit IV %{y:.2f}%<extra></extra>",
        )
    )
    fig.add_vline(
        x=ex.forward,
        line={"color": T["fg_subtle"], "width": 1, "dash": "dot"},
        annotation_text=f"F {ex.forward:,.2f}",
        annotation_position="top",
        annotation_font={"color": T["fg_subtle"], "size": 11},
    )
    fig.add_vline(x=strike, line={"color": T["fg"], "width": 1})
    fig = apply_layout(fig, 320)
    fig.update_xaxes(title="strike")
    fig.update_yaxes(title=None, ticksuffix="%")
    fig.update_layout(legend={"orientation": "h", "x": 0, "y": 1.12})
    return fig


def contract_and_smile(
    ex: fv.Expiry, label: str, view: pd.DataFrame, strike: float, kind: str, key: str
) -> None:
    """The contract panel beside the smile, both following the board's pick."""
    left, right = st.columns([1, 1.15], gap="medium")
    with left, theme.card(f"{key}-contract"):
        contract(ex, label, strike, kind)
    if ex.smile is None:
        return
    with right, theme.card(f"{key}-smile"):
        theme.panel_head("Smile", f"{len(ex.smile.k)} out-of-the-money mids")
        st.plotly_chart(
            smile_chart(
                ex, ex.smile, strike, float(view["strike"].min()), float(view["strike"].max())
            ),
            width="stretch",
            config={"displayModeBar": False},
            key=f"{key}-smile-{ex.expiry}",
        )

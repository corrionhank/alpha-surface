"""Plotly figures for the Risk page: the book's P&L against a market move, and its replayed
distribution. Themed from present.theme; the accent carries the reading, gray the reference."""

from __future__ import annotations

import numpy as np
import plotly.graph_objects as go

from alphasurface.present import theme
from alphasurface.present.surface_charts import apply_layout

T = theme.TOKENS


def profile_chart(
    moves: np.ndarray,
    reference: tuple[str, np.ndarray],
    main: tuple[str, np.ndarray],
    sd: float,
    bench: str,
) -> go.Figure:
    """P&L against the benchmark's move in percent: a dashed gray reference curve and the
    accent curve being read, with the priced 1 and 2 SD moves marked."""
    fig = go.Figure()
    fig.add_hline(y=0, line={"color": T["line_strong"], "width": 1})
    for k in (-2, -1, 1, 2):
        fig.add_vline(
            x=k * sd,
            line={"color": T["line"], "width": 1, "dash": "dot"},
            annotation_text=f"{k:+d} SD",
            annotation_position="top",
            annotation_font={"color": T["fg_subtle"], "size": 10},
        )
    hover = bench + " %{x:+.1f}%<br>%{fullData.name} %{y:$,.0f}<extra></extra>"
    for (name, values), line in (
        (reference, {"color": T["ink_2"], "width": 2, "dash": "dash"}),
        (main, {"color": T["accent"], "width": 2}),
    ):
        fig.add_trace(
            go.Scatter(x=moves, y=values, name=name, mode="lines", line=line, hovertemplate=hover)
        )
    fig = apply_layout(fig, 300)
    # The legend sits above the SD labels, which ride the top edge of the plot.
    fig.update_layout(
        legend={"orientation": "h", "x": 0, "y": 1.2}, hovermode="x unified", margin={"t": 52}
    )
    fig.update_xaxes(ticksuffix="%", title_text=f"{bench} move over the horizon")
    fig.update_yaxes(tickformat="$~s", title_text="P&L")
    return fig


def distribution_chart(pnl: np.ndarray, var: float, es: float, level: float) -> go.Figure:
    """Histogram of replayed outcomes, the tail past value at risk set apart, both cut-offs
    labeled."""
    x = np.asarray(pnl, float)
    x = x[np.isfinite(x)]
    edges = np.histogram_bin_edges(x, bins=min(48, max(12, len(x) // 10)))
    counts, _ = np.histogram(x, edges)
    mids, width = (edges[:-1] + edges[1:]) / 2, float(np.diff(edges).mean())
    tail = mids <= -var
    fig = go.Figure()
    for mask, name, color in ((~tail, "Outcomes", T["ink_2"]), (tail, "Past VaR", T["risk"])):
        fig.add_trace(
            go.Bar(
                x=mids[mask],
                y=counts[mask],
                width=width * 0.9,
                name=name,
                marker={"color": color, "line": {"width": 0}},
                hovertemplate="%{x:$,.0f}<br>%{y} windows<extra></extra>",
            )
        )
    pct = f"{level:.0%}"
    # Shortfall sits left of VaR, so its label goes left of its line and VaR's right.
    for at, text, side in (
        (-var, f"VaR {pct}", "top right"),
        (-es, "Expected shortfall", "top left"),
    ):
        fig.add_vline(
            x=at,
            line={"color": T["fg_muted"], "width": 1, "dash": "dot"},
            annotation_text=text,
            annotation_position=side,
            annotation_font={"color": T["fg_muted"], "size": 10},
        )
    fig = apply_layout(fig, 300)
    fig.update_layout(bargap=0, showlegend=False, margin={"t": 28})
    fig.update_xaxes(tickformat="$~s", title_text="Book P&L over the horizon")
    fig.update_yaxes(title_text="Windows")
    return fig

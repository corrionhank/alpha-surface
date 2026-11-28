"""Risk: what the book is exposed to, what moves it, what is coming up, and what would offset it.

Positions come from the signed-in user's book (present.book): added by hand, imported read-only
from tastytrade, or loaded from a CSV. Each is priced from the live mark when the feed has one,
else the latest close; an option at the vol its own mark implies, else the name's implied vol for
that horizon. Betas are measured against the chosen benchmark. derive.portfolio turns the book
into dollar Greeks, exposure by category, today's book replayed over two years of history and
over past stress episodes, and hedge sizes in shares, futures and options. Everything here
describes the book; nothing recommends a trade, and nothing can place one.
"""

from __future__ import annotations

import logging
import math
from html import escape

import numpy as np
import pandas as pd
import streamlit as st

from alphasurface.collector import feed
from alphasurface.collector import fundamentals as fa
from alphasurface.collector import reference as ref
from alphasurface.derive import portfolio as pf
from alphasurface.derive.implied_vol import implied_vol
from alphasurface.derive.market_state import rolling_vol
from alphasurface.derive.positions import strike_step
from alphasurface.present import auth, book, data, risk_charts, theme
from alphasurface.symbols import display

log = logging.getLogger(__name__)

ET = "America/New_York"
NA = "&ndash;"
NO_BAR = {"displayModeBar": False}
USER = auth.user() or "guest"
DEMO = "demo@example.com"
HORIZONS = {"1D": 1, "1W": 5, "1M": 21}  # sessions
LEVEL = 0.95
LOOKBACK = 504  # sessions replayed: two years
GROUPS = {
    "Sector": "sector",
    "Asset class": "asset_class",
    "Instrument": "instrument",
    "Underlying": "underlying",
    "Expiry": "expiry",
}
# (label, stored series, multiplier): the broad hedges every book is fitted against.
HEDGES = [
    ("SPY", "SPY", 1.0),
    ("QQQ", "QQQ", 1.0),
    ("IWM", "IWM", 1.0),
    ("/ES", "ES=F", 50.0),
    ("/MES", "ES=F", 5.0),
    ("TLT", "TLT", 1.0),
]
# Benchmarks to beta-weight against: (stored series, multiplier, ETF whose options hedge it).
BENCHMARKS = {
    "SPY": ("SPY", 1.0, "SPY"),
    "QQQ": ("QQQ", 1.0, "QQQ"),
    "IWM": ("IWM", 1.0, "IWM"),
    "/ES": ("ES=F", 50.0, "SPY"),
    "/NQ": ("NQ=F", 20.0, "QQQ"),
}
OPTION_TENORS = {"1M": 30, "2M": 61, "3M": 91}  # calendar days to the hedge's expiry
WINDOWS = {"2W": 14, "1M": 31, "3M": 92}
SD_MOVES = (-3, -2, -1, 0, 1, 2, 3)
IV_SHIFTS = {"IV -20%": 0.8, "IV unchanged": 1.0, "IV +25%": 1.25, "IV +50%": 1.5}
RATE_SHIFTS = (-100, -50, -25, 25, 50, 100)


# --- Formatting -----------------------------------------------------------------------------


def ok(x) -> bool:
    return x is not None and x == x


def usd(x, sign: bool = False) -> str:
    """Dollars, compact past ten thousand: $12.3K, -$1.25M."""
    if not ok(x):
        return NA
    a, lead = abs(x), ("-" if x < 0 else "+" if sign and x > 0 else "")
    if a >= 1e6:
        body = f"{a / 1e6:,.2f}M"
    elif a >= 1e4:
        body = f"{a / 1e3:,.1f}K"
    else:
        body = f"{a:,.0f}"
    return f"{lead}${body}"


def signed(x, sign: bool = True) -> str:
    """Dollars colored by sign, for P&L."""
    if not ok(x) or abs(x) < 0.5:
        return usd(x, sign)
    return f'<span class="{"up" if x > 0 else "down"}">{usd(x, sign)}</span>'


def html(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.splitlines()), unsafe_allow_html=True)


def empty(text: str) -> None:
    html(f'<p class="rk-empty">{escape(text)}</p>')


def head_row(title: str, meta: str, key: str, widths: list[float]):
    """Panel header with right-aligned controls; returns one container per control."""
    cols = st.columns(widths, vertical_alignment="center")
    cols[0].markdown(
        f'<span class="panel-title">{escape(title)}</span><span class="rk-meta">{meta}</span>',
        unsafe_allow_html=True,
    )
    out = [col.container(key=f"rk-ctl-{key}-{i}") for i, col in enumerate(cols[1:])]
    html('<div class="panel-rule"></div>')
    return out


def table(head: list[str], rows: list[list[str]], cls: str = "") -> None:
    th = "".join(
        f'<th class="l">{h}</th>' if i == 0 else f"<th>{h}</th>" for i, h in enumerate(head)
    )
    body = "".join(
        "<tr>"
        + "".join(f'<td class="l">{c}</td>' if i == 0 else f"<td>{c}</td>" for i, c in enumerate(r))
        + "</tr>"
        for r in rows
    )
    html(f'<table class="rk-table {cls}"><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>')


def diverging(x: float, scale: float) -> str:
    """A centered bar: right of the axis for long, left for short."""
    if not ok(x) or not scale:
        return ""
    w = min(abs(x) / scale, 1.0) * 50
    side = f"left:50%;width:{w:.1f}%" if x >= 0 else f"left:{50 - w:.1f}%;width:{w:.1f}%"
    return f'<span class="rk-div"><i style="{side}"></i></span>'


# --- Loads ----------------------------------------------------------------------------------


@st.cache_data(ttl=300, show_spinner="Loading price history...")
def history(symbols: tuple[str, ...]) -> pd.DataFrame:
    """Every stored daily close, one column per symbol: the replay reads the last LOOKBACK
    sessions, the stress episodes go back to 2018. A symbol never seen before is backfilled once
    through the gateway."""
    cols = {}
    for sym in symbols:
        try:
            s = data.closes(sym, live=False)
        except Exception:
            log.warning("no history for %s", sym, exc_info=True)
            continue
        if len(s):
            cols[sym] = s
    if not cols:
        return pd.DataFrame()
    frame = pd.DataFrame(cols)
    frame.index = pd.to_datetime(frame.index)
    return frame.sort_index()


@st.cache_data(ttl=600, show_spinner="Classifying holdings...")
def sectors(symbols: tuple[str, ...]) -> tuple[dict[str, dict[str, float]], set[str]]:
    """Sector weights per symbol (a stock's own sector, a fund's from its holdings) and the
    symbols that are single stocks."""
    snaps = fa.refresh_many(
        "fundamentals",
        "symbol",
        list(symbols),
        fa.fetch_snapshot,
        config=data.config,
        max_age=fa.MAX_AGE["fundamentals"],
    )
    out: dict[str, dict[str, float]] = {}
    stocks, funds = set(), []
    for sym in symbols:
        rows = snaps[snaps["symbol"] == sym] if not snaps.empty else snaps
        last = rows.iloc[-1] if len(rows) else None
        if last is not None and str(last.get("sector") or ""):
            out[sym] = {str(last["sector"]): 1.0}
            stocks.add(sym)
        else:
            funds.append(sym)
    held = fa.refresh_many(
        "etf_holdings",
        "fund",
        funds,
        lambda f: ref.fetch_holdings([f]),
        config=data.config,
        max_age=fa.MAX_AGE["etf_holdings"],
    )
    for fund in funds:
        if held.empty:
            break
        h = held[(held["fund"] == fund) & (held["kind"] == "sector")]
        if len(h):
            out[fund] = {
                pf.SECTOR_KEYS.get(k, str(k).replace("_", " ").title()): float(w)
                for k, w in zip(h["key"], h["weight"], strict=True)
            }
    return out, stocks


@st.cache_data(ttl=600, show_spinner=False)
def earnings_dates(symbols: tuple[str, ...]) -> dict[str, pd.Timestamp]:
    """Next report date per stock: tastytrade's when it has one, else Yahoo's."""
    out: dict[str, pd.Timestamp] = {}
    m = data.metrics_table(symbols)
    if not m.empty and "earnings_date" in m:
        for sym, d in zip(m["symbol"], m["earnings_date"], strict=True):
            if pd.notna(d):
                out[str(sym)] = pd.Timestamp(d).tz_localize(None).normalize()
    rest = [s for s in symbols if display(s) not in out]
    yahoo = fa.refresh_many(
        "earnings",
        "symbol",
        rest,
        fa.fetch_earnings,
        config=data.config,
        max_age=fa.MAX_AGE["earnings"],
        wait=4.0,
    )
    if not yahoo.empty:
        today = pd.Timestamp.now(tz=ET).tz_localize(None).normalize()
        dates = (
            pd.to_datetime(yahoo["report_date"], utc=True).dt.tz_convert(ET).dt.tz_localize(None)
        )
        ahead = yahoo.assign(day=dates.dt.normalize())[dates.dt.normalize() >= today]
        for sym, grp in ahead.groupby("symbol"):
            out.setdefault(display(str(sym)), grp["day"].min())
    return out


@st.cache_data(ttl=60, show_spinner=False)
def calendar() -> pd.DataFrame:
    now = pd.Timestamp.now(tz="UTC")  # the Dashboard's window, so every page shares one pull
    got = ref.refresh(
        "econ_calendar",
        lambda: ref.fetch_calendar(now - pd.Timedelta(days=3), now + pd.Timedelta(days=10)),
        config=data.config,
    )
    return got.frame


def daily_returns(hist: pd.DataFrame) -> pd.DataFrame:
    """The last year of daily log returns of every price series (yields left out)."""
    if hist.empty:
        return pd.DataFrame()
    prices = hist[[c for c in hist.columns if c not in pf.YIELD_NODES]]
    return pf.window_returns(prices, 1).tail(252)


def last_close(hist: pd.DataFrame, sym: str) -> tuple[float, str]:
    if sym in hist and hist[sym].notna().any():
        s = hist[sym].dropna()
        return float(s.iloc[-1]), f"close {s.index[-1]:%b %-d}"
    return math.nan, ""


def assemble(
    bk: pd.DataFrame, hist: pd.DataFrame, now: pd.Timestamp, r: float, bench: str
) -> pd.DataFrame:
    """The book with what pricing needs per position (spot, implied vol, dividend yield, beta to
    the benchmark, a measured rate sensitivity for bond funds and Treasury futures) and where
    each came from. bench is the benchmark's stored series."""
    records = bk.to_dict("records")
    drivers = [pf.driver(p["kind"], p["symbol"]) for p in records]
    live = data.quotes(tuple(sorted({d for d in drivers if d})))
    streamers = {p["id"]: book.streamer_symbol(p) for p in records}
    marks = data.quotes(tuple(sorted({s for s in streamers.values() if s})))
    daily = daily_returns(hist)
    market = daily.get(bench)
    ten_year = (hist["^TNX"].diff() / 100).tail(252) if "^TNX" in hist else None
    m = data.metrics_table(tuple(sorted({display(d) for d in drivers if d})))
    tasty_beta = dict(zip(m["symbol"], m["beta"], strict=True)) if "beta" in m else {}

    rows = []
    for p, driven in zip(records, drivers, strict=True):
        d = driven or ""
        cls = pf.asset_class(p["kind"], p["symbol"])
        spot, spot_src = math.nan, ""
        if d:
            q = live.get(d)
            spot, spot_src = (q["last"], q.get("source", "live")) if q else last_close(hist, d)
            if not ok(spot) and p["kind"] in ("stock", "future") and ok(p["mark"]):
                spot, spot_src = float(p["mark"]), "position mark"
        iv, iv_src, div = math.nan, "", 0.0
        if p["kind"] in ("option", "future_option") and ok(spot):
            div = data.dividend_yield(d) if p["kind"] == "option" else 0.0
            T = pf.expiry_years(p["expiry"], now)
            carry = r if p["kind"] == "future_option" else div
            mk = marks.get(streamers[p["id"]] or "")
            if mk and T > 0:
                iv = implied_vol(mk["last"], spot, float(p["strike"]), T, r, carry, p["right"])
                iv_src = "own mark" if ok(iv) else ""
            if not ok(iv):
                iv, iv_src = data.implied_vol(d, max(round(T * 365), 1))
            if not ok(iv) and d in hist and hist[d].notna().sum() > 22:
                iv, iv_src = (
                    float(rolling_vol(hist[d].dropna(), 21).iloc[-1]) / 100,
                    "realized vol, 21D",
                )
        beta, beta_src, rate_beta = math.nan, "", math.nan
        if p["kind"] == "bond":
            beta, beta_src = 0.0, "bond"
        else:
            # tastytrade publishes beta to SPY only: a fallback and a check for that benchmark.
            vendor = float(tasty_beta.get(display(d), math.nan)) if bench == "SPY" else math.nan
            if market is not None and d in daily:
                beta, beta_src = pf.slope(daily[d], market, 120), f"1Y daily vs {display(bench)}"
                if ok(beta) and ok(vendor) and abs(beta - vendor) > 0.25:  # flag, never replace
                    beta_src += f" (tastytrade {vendor:.2f})"
            if not ok(beta) and ok(vendor):
                beta, beta_src = vendor, "tastytrade"
            if not ok(beta):
                beta, beta_src = (1.0 if cls == "Equity" else 0.0), "assumed"
            if cls == "Fixed income" and ten_year is not None and d in daily:
                rate_beta = pf.slope(daily[d], ten_year, 120)
        rows.append(
            p
            | {
                "spot": spot,
                "spot_src": spot_src,
                "iv": iv,
                "iv_src": iv_src,
                "q": div,
                "beta": beta,
                "beta_src": beta_src,
                "rate_beta": rate_beta,
            }
        )
    return pd.DataFrame(rows)


def replay(
    v: pd.DataFrame, hist: pd.DataFrame, h: int, r: float
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Today's book over every h-session window of the last two years: P&L per window and
    position, and the windows' returns per series (for hedges). A position whose series has
    under a year of history is left out."""
    if hist.empty:
        return pd.DataFrame(), pd.DataFrame()
    prices = hist[[c for c in hist.columns if c not in pf.YIELD_NODES]].ffill(limit=3)
    rets = pf.window_returns(prices, h)
    needed = {
        pf.driver(k, s)
        for k, s, priced in zip(v["kind"], v["symbol"], v["priced"], strict=True)
        if priced and k != "bond"
    }
    have = [d for d in needed if d in rets and rets[d].notna().sum() >= 250]
    nodes = [c for c in pf.YIELD_NODES if c in hist]
    ych = (hist[nodes].ffill(limit=3).diff(h) / 100).rename(columns=pf.YIELD_NODES)
    if have:
        index = rets[have].dropna().index
    elif (v["kind"] == "bond").any() and nodes:
        index = ych.dropna().index
    else:
        return pd.DataFrame(), pd.DataFrame()
    index = index[-LOOKBACK:]
    rows = pf.replay(v, rets.reindex(index)[have], ych.reindex(index).fillna(0.0), h / 252, r)
    return rows, rets.reindex(index)


# --- Book management ------------------------------------------------------------------------


def _save_rows(frame: pd.DataFrame, problems: list[str], source: str = "") -> None:
    # An account import always replaces the last one, even with nothing open; a file that read
    # nothing leaves the last file's rows alone.
    if not frame.empty or source == "tastytrade":
        book.append(USER, frame, data.config, replace_source=source)
        verb = "Imported" if source else "Added"
        st.session_state["rk_flash"] = f"{verb} {len(frame)} position{'s' * (len(frame) != 1)}."
    if problems:
        st.session_state["rk_problems"] = problems
    st.rerun()


@st.dialog("Add a position", width="large")
def add_dialog() -> None:
    kind = (
        st.segmented_control(
            "Kind",
            list(pf.KINDS),
            format_func=lambda k: pf.KINDS[k],
            default="stock",
            key="rk_add_kind",
        )
        or "stock"
    )
    today = pd.Timestamp.now(tz=ET).date()
    row: dict = {"kind": kind, "source": "manual"}
    c = st.columns(3)
    if kind == "bond":
        row["symbol"] = c[0].text_input("Name", value="UST", help="Any label, such as a CUSIP")
        row["qty"] = c[1].number_input("Face value", value=10000.0, step=1000.0)
        row["coupon"] = c[2].number_input("Coupon %", value=4.25, step=0.125) / 100
        c = st.columns(4)
        row["maturity"] = c[0].date_input("Maturity", value=today + pd.DateOffset(years=5))
        ytm = c[1].number_input("Yield %", value=None, step=0.01, placeholder="or a price")
        row["ytm"] = ytm / 100 if ytm is not None else None
        row["mark"] = c[2].number_input("Price per 100", value=None, step=0.125)
        row["cost"] = c[3].number_input("Cost per 100", value=None, step=0.125)
    else:
        names = {
            "stock": "Symbol",
            "option": "Underlying",
            "future": "Root",
            "future_option": "Root",
        }
        row["symbol"] = c[0].text_input(
            names[kind], value="/ES" if kind.startswith("future") else "SPY", max_chars=12
        )
        row["qty"] = c[1].number_input(
            "Quantity", value=1.0, step=1.0, help="Shares or contracts; negative for short"
        )
        row["cost"] = c[2].number_input("Cost per unit", value=None, step=0.05)
        if kind in ("option", "future_option"):
            c = st.columns(3)
            row["expiry"] = c[0].date_input("Expiry", value=today + pd.Timedelta(days=30))
            row["strike"] = c[1].number_input("Strike", value=None, step=1.0)
            with c[2]:
                row["right"] = (
                    st.segmented_control("Side", ["call", "put"], default="put", key="rk_add_right")
                    or "put"
                )
        if kind != "stock":
            row["multiplier"] = st.number_input(
                "Multiplier",
                value=None,
                placeholder=f"{pf.multiplier(kind, row['symbol'] or ''):g}",
                help="Blank uses the contract's usual size",
            )
    if st.button("Add", type="primary"):
        frame, problems = book.normalize([row])
        if problems:
            st.error(problems[0])
        else:
            _save_rows(frame, [])


def import_menu() -> None:
    from alphasurface.collector import tasty

    st.markdown("**tastytrade**")
    blocked = (
        "Not available on the demo account."
        if USER == DEMO
        else ""
        if tasty.ready()
        else "Connect tastytrade in .env to import."
    )
    st.caption(
        blocked or "Reads current positions, read-only. Importing again replaces the last import."
    )
    if st.button("Import positions", disabled=bool(blocked), width="stretch"):
        try:
            frame, problems = book.from_tastytrade(tasty.positions())
        except Exception as exc:
            log.warning("tastytrade positions unavailable", exc_info=True)
            st.error(f"Import failed: {type(exc).__name__}")
            return
        _save_rows(frame, problems, "tastytrade")
    st.markdown("**CSV file**")
    st.caption("Columns as in the template. Loading a file replaces the last file's positions.")
    up = st.file_uploader("CSV", type="csv", label_visibility="collapsed", key="rk_csv")
    if up is not None and st.button("Load file", width="stretch"):
        frame, problems = book.parse_csv(up.getvalue().decode("utf-8", errors="replace"))
        _save_rows(frame, problems, "csv")
    st.download_button(
        "Template",
        book.TEMPLATE.encode(),
        file_name="positions-template.csv",
        mime="text/csv",
        type="tertiary",
        icon=":material/download:",
    )
    st.markdown("**Sample book**")
    st.caption("A cross-asset book with uncapped short positions. Replaces earlier sample rows.")
    if st.button("Load sample positions", width="stretch"):
        _save_rows(sample_book(), [], "sample")


def sample_book() -> pd.DataFrame:
    names = ("SPY", "NVDA", "TSLA")
    hist = history((*names, "^TNX"))
    spots = {s: float(hist[s].dropna().iloc[-1]) for s in names if s in hist}
    ten = float(hist["^TNX"].dropna().iloc[-1]) / 100 if "^TNX" in hist else math.nan
    return book.sample(spots, ten, pd.Timestamp.now(tz=ET).tz_localize(None))


# --- Panels ---------------------------------------------------------------------------------


def bench_units(beta_usd: float, bench: str, px: float) -> str:
    """Benchmark-equivalent exposure in its own units: shares, or contracts for a future."""
    _, mult, _ = BENCHMARKS[bench]
    if not ok(px) or px <= 0:
        return NA
    units = beta_usd / (px * mult)
    return f"{units:+,.1f} {bench}" if mult > 1 else f"{units:+,.0f} {bench}"


def kpis(
    v: pd.DataFrame, stats: dict, horizon: str, bench: str, bench_px: float, by_sector: pd.DataFrame
) -> None:
    beta_usd = v["beta_usd"].sum()
    tiles = [
        ("Net delta", usd(v["delta_usd"].sum(), True), f"gross {usd(v['delta_usd'].abs().sum())}"),
        (
            f"Delta, beta-weighted to {bench}",
            bench_units(beta_usd, bench, bench_px),
            usd(beta_usd, True) + " equivalent",
        ),
        (
            f"Gamma, per 1% {bench}",
            usd(v["bw_gamma_usd"].sum(), True),
            f"own moves {usd(v['gamma_usd'].sum(), True)}",
        ),
        ("Theta, per day", usd(v["theta_usd"].sum(), True), "time alone"),
        ("Vega, per vol point", usd(v["vega_usd"].sum(), True), "IV up 1 point"),
        ("DV01", usd(v["dv01_usd"].sum(), True), "yields up 1 bp"),
        (
            f"VaR {LEVEL:.0%}, {horizon}",
            usd(stats.get("var")),
            f"ES {usd(stats.get('es'))}, {stats['n']:.0f} windows"
            if ok(stats.get("n"))
            else "no history",
        ),
    ]
    eq = by_sector.drop(index=[g for g in pf.CLASS_SECTOR.values() if g in by_sector.index])
    if len(eq) and eq["delta_usd"].abs().sum() > 0:
        gross = eq["delta_usd"].abs()
        top = gross.idxmax()
        tiles.append(
            (
                "Largest sector",
                f"{top} {gross[top] / gross.sum():.0%}",
                f"{pf.effective_count(eq['delta_usd']):.1f} effective sectors",
            )
        )
    else:
        tiles.append(("Largest sector", NA, ""))
    cells = "".join(
        f'<div class="t"><div class="l">{escape(label)}</div><div class="v">{escape(value)}</div>'
        f'<div class="s">{escape(sub)}</div></div>'
        for label, value, sub in tiles
    )
    html(f'<div class="rk-kpis">{cells}</div>')


def profile_panel(v: pd.DataFrame, h: int, horizon: str, r: float, sd: float, bench: str) -> None:
    with theme.card("rk-profile"):
        meta = f"{bench} 1 SD over {horizon} priced at {sd * 100:.1f}%, each position moved by its beta"
        theme.panel_head("Risk profile", escape(meta))
        if not v["priced"].any() or not ok(sd):
            empty("Nothing priced to draw.")
            return
        moves = np.linspace(-3 * sd, 3 * sd, 61)
        now = pf.profile(v, moves, 0.0, r)
        later = pf.profile(v, moves, h / 252, r)
        fig = risk_charts.profile_chart(
            moves * 100, ("Now", now), (f"In {horizon}", later), sd * 100, bench
        )
        st.plotly_chart(fig, width="stretch", config=NO_BAR)


def stress_panel(v: pd.DataFrame, h: int, horizon: str, r: float, sd: float, bench: str) -> None:
    with theme.card("rk-stress"):
        theme.panel_head(
            "Stress grid", escape(f"P&L after {horizon}: {bench} move by SD, every IV scaled")
        )
        if not v["priced"].any() or not ok(sd):
            empty("Nothing priced to stress.")
            return
        moves = np.array(SD_MOVES, float) * sd
        head = [
            "",
            *(
                f"{k:+d} SD<br><small>{m * 100:+.1f}%</small>" if k else "0"
                for k, m in zip(SD_MOVES, moves, strict=True)
            ),
        ]
        rows = []
        for name, scale in IV_SHIFTS.items():
            out = pf.profile(v, moves, h / 252, r, iv_scale=scale)
            rows.append([name, *(signed(x) for x in out)])
        table(head, rows, "rk-grid")
        if v["dv01_usd"].abs().sum() > 0:
            shifts = pf.rate_shift(v, np.array(RATE_SHIFTS, float))
            table(
                ["Yields", *(f"{b:+d} bp" for b in RATE_SHIFTS)],
                [["Parallel shift", *(signed(x) for x in shifts)]],
                "rk-grid",
            )


def exposure_panel(
    v: pd.DataFrame, sector_map: dict, tail_by_id: pd.Series, es: float, bench: str
) -> None:
    with theme.card("rk-exposure"):
        (ctl,) = head_row("Exposure", "dollar Greeks by category", "exposure", [3, 2.2])
        with ctl:
            choice = (
                st.segmented_control(
                    "Group by",
                    list(GROUPS),
                    default="Sector",
                    key="rk_group",
                    label_visibility="collapsed",
                )
                or "Sector"
            )
        groups = pf.grouping(v, GROUPS[choice], sector_map)
        ex = pf.exposure(v, groups)
        if ex.empty:
            empty("No exposure to show.")
            return
        tail = (
            groups.assign(t=groups["id"].map(tail_by_id) * groups["weight"])
            .groupby("group")["t"]
            .sum(min_count=1)
            if len(tail_by_id)
            else pd.Series(dtype=float)
        )
        scale = float(ex["beta_usd"].abs().max())
        rows = []
        for g, e in ex.iterrows():
            t = tail.get(g, math.nan)
            share = f" <small>{-t / es:.0%}</small>" if ok(t) and ok(es) and es > 0 else ""
            rows.append(
                [
                    escape(str(g)),
                    f"{int(e['positions'])}",
                    usd(e["delta_usd"], True),
                    f"{diverging(e['beta_usd'], scale)}{usd(e['beta_usd'], True)}",
                    usd(e["gamma_usd"], True),
                    usd(e["theta_usd"], True),
                    usd(e["vega_usd"], True),
                    usd(e["dv01_usd"], True),
                    (usd(-t) + share) if ok(t) else NA,
                ]
            )
        table(
            [
                choice,
                "Positions",
                "Delta",
                f"Beta-weighted to {bench}",
                "Gamma 1%",
                "Theta/day",
                "Vega/pt",
                "DV01",
                "Tail loss",
            ],
            rows,
            "rk-ex",
        )
        html(
            '<p class="rk-note">Funds and index futures are split across the sectors they hold. '
            "Tail loss is the group's average loss on the book's worst 5% of replayed windows; "
            "the shares add up to the expected shortfall.</p>"
        )


def hedge_panel(
    v: pd.DataFrame,
    rows: pd.DataFrame,
    rets: pd.DataFrame,
    hist: pd.DataFrame,
    sector_groups: pd.DataFrame,
    horizon: str,
    stats: dict,
    bench: str,
) -> None:
    with theme.card("rk-hedge"):
        theme.panel_head("Hedges", escape(f"sized to the {horizon} replay, last two years"))
        if rows.empty:
            empty("Hedges need the book's replayed history.")
            return
        total = rows.sum(axis=1)
        # The two largest sectors also get their own ETF, fitted to that sector's slice only.
        ex = pf.exposure(v, sector_groups)
        top = [
            g
            for g in ex["delta_usd"].abs().sort_values(ascending=False).index
            if g in pf.SECTOR_ETFS
        ][:2]
        sleeves = {}
        for g in top:
            w = sector_groups[sector_groups["group"] == g].set_index("id")["weight"]
            cols = [c for c in rows.columns if c in w.index]
            sleeves[pf.SECTOR_ETFS[g]] = (g, rows[cols].mul(w[cols]).sum(axis=1))
        if sleeves:
            more = history(tuple(sleeves))
            if not more.empty:
                more_rets = pf.window_returns(more.ffill(limit=3), HORIZONS[horizon])
                rets = rets.join(more_rets.reindex(rets.index), how="left", rsuffix="_x")
                hist = hist.join(more, how="outer", rsuffix="_x")
        candidates = HEDGES + [(etf, etf, 1.0) for etf in sleeves]
        live = data.quotes(tuple(sorted({s for _, s, _ in candidates})))
        daily = daily_returns(hist)
        beta_usd = v["beta_usd"].sum()
        out = []
        for label, series, mult in candidates:
            if series not in rets or rets[series].notna().sum() < 120:
                continue
            q = live.get(series)
            price = q["last"] if q else last_close(hist, series)[0]
            if not ok(price):
                continue
            unit = price * mult * np.expm1(rets[series])
            sector, target = sleeves.get(series, ("", total))
            fit = pf.min_variance(target, unit)
            after = (
                pf.tail(total + fit["units"] * unit, LEVEL)["es"] if ok(fit["units"]) else math.nan
            )
            neutral = math.nan
            market = BENCHMARKS[bench][0]
            if not sector and pf.asset_class("stock", series) == "Equity" and market in daily:
                b = pf.slope(daily[series], daily[market], 120)
                neutral = pf.beta_hedge(beta_usd, price, mult, b)
            unit_name = "ct" if series.endswith("=F") else "sh"
            spec = "{:+,.1f} " if unit_name == "ct" else "{:+,.0f} "
            out.append(
                [
                    escape(label) + (f" <small>{escape(sector)} only</small>" if sector else ""),
                    f"{price:,.2f}",
                    (spec.format(neutral) + unit_name) if ok(neutral) else NA,
                    (spec.format(fit["units"]) + unit_name) if ok(fit["units"]) else NA,
                    f"{fit['removed']:.0%}" if ok(fit["removed"]) else NA,
                    usd(after),
                ]
            )
        if not out:
            empty("No hedge instrument has enough history yet.")
            return
        table(
            [
                "Instrument",
                "Price",
                "Beta-neutral",
                "Min-variance",
                "Variance removed",
                "Book ES after",
            ],
            out,
        )
        html(
            f'<p class="rk-note">Beta-neutral cancels the delta beta-weighted to {bench}. '
            "Min-variance is the "
            f"size that would have best offset the book's {horizon} P&L over the replay, or one "
            "sector's slice of it for a sector ETF; variance removed is its R squared. Book ES "
            f"before: {usd(stats.get('es'))}. Quantities describe the book, not a recommendation.</p>"
        )


def distribution_panel(rows: pd.DataFrame, stats: dict, horizon: str, excluded: list[str]) -> None:
    with theme.card("rk-dist"):
        meta = f"today's book over {stats['n']:.0f} {horizon} windows" if ok(stats.get("n")) else ""
        theme.panel_head("Replayed P&L", escape(meta))
        if rows.empty or not ok(stats.get("var")):
            empty("Not enough price history to replay the book.")
            return
        st.plotly_chart(
            risk_charts.distribution_chart(
                rows.sum(axis=1).to_numpy(), stats["var"], stats["es"], LEVEL
            ),
            width="stretch",
            config=NO_BAR,
        )
        cells = [
            ("Median", signed(stats["median"])),
            ("Mean", signed(stats["mean"])),
            ("Spread, 1 SD", usd(stats["std"])),
            ("Worst", signed(stats["worst"])),
            ("Best", signed(stats["best"])),
            ("Losing windows", f"{stats['p_loss']:.0%}"),
        ]
        html(
            '<div class="rk-stats">'
            + "".join(f"<span>{escape(k)} <b>{v}</b></span>" for k, v in cells)
            + "</div>"
        )
        note = "Each position moves with its own history; implied vol is held where it is."
        if excluded:
            note += f" Left out for lack of history: {', '.join(excluded)}."
        html(f'<p class="rk-note">{escape(note)}</p>')


def events_panel(
    v: pd.DataFrame, r: float, now: pd.Timestamp, stocks: set[str], bench: str
) -> None:
    with theme.card("rk-events"):
        (ctl,) = head_row("Upcoming events", "what each one touches in the book", "events", [3, 1])
        with ctl:
            window = (
                st.segmented_control(
                    "Window",
                    list(WINDOWS),
                    default="1M",
                    key="rk_window",
                    label_visibility="collapsed",
                )
                or "1M"
            )
        today = now.tz_convert(ET).tz_localize(None).normalize()
        end = today + pd.Timedelta(days=WINDOWS[window])
        priced = v[v["priced"]]
        series = pd.Series(
            [
                display(pf.driver(k, s) or "")
                for k, s in zip(priced["kind"], priced["symbol"], strict=True)
            ],
            index=priced.index,
            dtype=object,
        )
        out: list[tuple[pd.Timestamp, list[str]]] = []

        def shock(sub: pd.DataFrame, move: float, days: float) -> tuple[float, float]:
            ret = np.tile([-move, move], (len(sub), 1))
            pnl = pf.pnl(sub, ret, np.zeros_like(ret), days / 365, r).sum(axis=0)
            return float(pnl[0]), float(pnl[1])

        def greeks(sub: pd.DataFrame) -> list[str]:
            return [usd(sub[c].sum(), True) for c in ("delta_usd", "gamma_usd", "vega_usd")]

        names = tuple(sorted({s for s in series if s in stocks}))
        reports = earnings_dates(names) if names else {}
        m = data.metrics_table(names) if names else pd.DataFrame()
        ex_div = (
            {
                str(s): pd.Timestamp(d).tz_localize(None).normalize()
                for s, d in zip(m["symbol"], m["dividend_ex_date"], strict=True)
                if pd.notna(d) and pd.Timestamp(d).year > 1970
            }
            if "dividend_ex_date" in m
            else {}
        )
        for name in names:
            sub = priced[series == name]
            day = reports.get(name)
            if day is not None and today <= day <= end:
                days = max((day - today).days, 1)
                iv = data.implied_vol(name, days + 1)[0]
                move = iv * math.sqrt((days + 1) / 365) if ok(iv) else math.nan
                down, up = shock(sub, move, days + 1) if ok(move) else (math.nan, math.nan)
                out.append(
                    (
                        day,
                        [
                            f"{name} earnings",
                            f"{len(sub)} position{'s' * (len(sub) != 1)}, 1 SD {move:.1%} through the report"
                            if ok(move)
                            else f"{len(sub)} positions",
                            *greeks(sub),
                            signed(down),
                            signed(up),
                        ],
                    )
                )
            day = ex_div.get(name)
            if day is not None and today <= day <= end:
                shares = sub.loc[sub["kind"] == "stock", "qty"].sum()
                calls = sub[(sub["kind"] == "option") & (sub["right"] == "call") & (sub["qty"] < 0)]
                itm = int((calls["spot"] > calls["strike"]).sum())
                text = f"{shares:+,.0f} shares"
                if len(calls):
                    text += f", {-calls['qty'].sum():,.0f} short calls ({itm} in the money)"
                out.append((day, [f"{name} ex-dividend", text, NA, NA, NA, NA, NA]))
        opts = priced[priced["kind"].isin(["option", "future_option"])]
        for exp, sub in opts.groupby("expiry"):
            day = pd.Timestamp(exp)
            if today <= day <= end:
                out.append(
                    (
                        day,
                        [
                            "Options expire",
                            f"{len(sub)} position{'s' * (len(sub) != 1)}: {', '.join(sorted(set(sub['label'])))[:120]}",
                            *greeks(sub),
                            NA,
                            NA,
                        ],
                    )
                )
        cal = calendar()
        if not cal.empty:
            key = cal[(cal["region"] == "US") & cal["key"].astype(bool)].copy()
            key["day"] = (
                pd.to_datetime(key["time"], utc=True)
                .dt.tz_convert(ET)
                .dt.tz_localize(None)
                .dt.normalize()
            )
            key = key[(key["day"] >= today) & (key["day"] <= end)].drop_duplicates(["event", "day"])
            iv = data.implied_vol(BENCHMARKS[bench][0], 30)[0]
            sd1 = iv / math.sqrt(252) if ok(iv) else math.nan
            down, up = math.nan, math.nan
            if ok(sd1):
                down, up = pf.profile(v, np.array([-sd1, sd1]), 1 / 252, r)
            beta_usd, dv01 = v["beta_usd"].sum(), v["dv01_usd"].sum()
            text = f"Whole book: {usd(beta_usd, True)} beta-weighted to {bench}"
            if abs(dv01) > 0:
                text += f", DV01 {usd(dv01, True)}"
            for day, grp in key.groupby("day"):
                titles = list(dict.fromkeys(grp["event"].astype(str).str.split(",").str[0]))
                label = ", ".join(titles[:3]) + (
                    f" +{len(titles) - 3} more" if len(titles) > 3 else ""
                )
                out.append(
                    (
                        day,
                        [escape(label), text, NA, NA, NA, signed(down), signed(up)],
                    )
                )
        if not out:
            empty(f"Nothing scheduled in the next {window} for what the book holds.")
            return
        out.sort(key=lambda x: x[0])
        table(
            ["Date", "Event", "Exposure", "Delta", "Gamma 1%", "Vega/pt", "-1 SD", "+1 SD"],
            [[f"{d:%a %b %-d}", *cells] for d, cells in out],
            "rk-ev",
        )
        html(
            '<p class="rk-note">Earnings: the name\'s positions revalued at a 1 SD move priced '
            f"through the report date. Macro releases: the whole book at {bench}'s 1-day SD. The "
            "economic calendar reaches about ten days ahead.</p>"
        )


# --- Option hedges and tails ----------------------------------------------------------------


def _monthly(today: pd.Timestamp, days: int) -> str:
    """The third-Friday expiry nearest `days` out, at least a week away."""
    fridays = []
    for m in range(6):
        first = (today + pd.DateOffset(months=m)).replace(day=1)
        friday = first + pd.offsets.WeekOfMonth(week=2, weekday=4)
        if (friday - today).days >= 7:
            fridays.append(friday)
    return min(fridays, key=lambda d: abs((d - today).days - days)).strftime("%Y-%m-%d")


@st.cache_data(ttl=300, show_spinner="Pricing option hedges...")
def hedge_chain(symbol: str, days: int) -> tuple[str, pd.DataFrame]:
    """The listed expiry nearest `days` out and its live chain from tastytrade, stored on the
    way. Without a connection, the nearest monthly expiry and no quotes: legs price on the
    model."""
    from alphasurface.collector import tasty

    today = pd.Timestamp.now(tz=ET).tz_localize(None).normalize()
    if tasty.ready():
        try:
            listed = [
                e
                for e in feed.expirations("tastytrade", symbol)
                if (pd.Timestamp(e) - today).days >= 7
            ]
            if listed:
                expiry = min(listed, key=lambda e: abs((pd.Timestamp(e) - today).days - days))
                return expiry, feed.chain("tastytrade", symbol, [expiry], config=data.config)
        except Exception:
            log.warning("hedge chain for %s unavailable", symbol, exc_info=True)
    return _monthly(today, days), pd.DataFrame()


def hedge_legs(
    name: str,
    side: int,
    contracts: int,
    quote: dict,
    expiry: str,
    chain: pd.DataFrame,
    now: pd.Timestamp,
    r: float,
) -> pd.DataFrame:
    """One protective structure as priced book rows. Strikes snap to the listed strike nearest
    each target; a leg takes the IV its quoted mid implies, else the flat IV on the model.
    quote carries the underlying's symbol, spot, flat IV, dividend yield and beta."""
    und, spot, T = quote["symbol"], quote["spot"], pf.expiry_years(expiry, now)
    rows = []
    for right, moneyness, n in pf.structure_legs(name, side):
        target, iv, src = spot * moneyness, quote["iv"], "model"
        board = chain[chain["kind"] == right] if not chain.empty else chain
        if len(board):
            q = board.iloc[int((board["strike"] - target).abs().argmin())]
            strike = float(q["strike"])
            two_sided = ok(q["bid"]) and ok(q["ask"]) and q["bid"] > 0 and q["ask"] >= q["bid"]
            mid = (q["bid"] + q["ask"]) / 2 if two_sided else q["last"]
            if ok(mid) and mid > 0 and T > 0:
                solved = implied_vol(float(mid), spot, strike, T, r, quote["q"], right)
                if ok(solved):
                    iv, src = solved, "mid"
        else:
            step = strike_step(spot)
            strike = round(target / step) * step
        rows.append(
            dict.fromkeys(pf.BOOK, None)
            | {
                "id": f"hedge-{right}-{strike:g}",
                "kind": "option",
                "symbol": und,
                "qty": float(n * contracts),
                "multiplier": 100.0,
                "expiry": expiry,
                "strike": strike,
                "right": right,
                "source": src,
                "spot": spot,
                "iv": iv,
                "q": quote["q"],
                "beta": quote["beta"],
            }
        )
    return pf.value(pd.DataFrame(rows), r, now)


def option_hedge_panel(
    v: pd.DataFrame,
    rows: pd.DataFrame,
    rets: pd.DataFrame,
    hist: pd.DataFrame,
    h: int,
    horizon: str,
    r: float,
    now: pd.Timestamp,
    bench: str,
    sd: float,
    stats: dict,
) -> None:
    with theme.card("rk-ohedge"):
        market, _, und = BENCHMARKS[bench]
        beta_usd = v["beta_usd"].sum()
        live = data.quote(und)
        spot = live["last"] if live else last_close(hist, und)[0]
        if not ok(spot) or not ok(sd):
            head_row("Option hedges", "", "ohedge", [1])
            empty(f"Needs a price and implied vol for {und} to size a hedge.")
            return
        if abs(beta_usd) < 100:
            head_row("Option hedges", "", "ohedge", [1])
            empty("No net beta-weighted exposure to protect.")
            return
        side = 1 if beta_usd > 0 else -1
        daily = daily_returns(hist)
        beta_und = 1.0
        if und != market and und in daily and market in daily:
            beta_und = pf.slope(daily[und], daily[market], 120)
            beta_und = beta_und if ok(beta_und) and beta_und > 0.2 else 1.0
        contracts = max(1, round(abs(beta_usd) / (spot * 100 * beta_und)))
        tenor_ctl, pick_ctl = head_row("Option hedges", "", "ohedge", [2.2, 1.3, 1.7])
        with tenor_ctl:
            tenor = (
                st.segmented_control(
                    "Tenor",
                    list(OPTION_TENORS),
                    default="1M",
                    key="rk_otenor",
                    label_visibility="collapsed",
                )
                or "1M"
            )
        with pick_ctl:
            pick = st.selectbox(
                "Structure", list(pf.STRUCTURES), key="rk_opick", label_visibility="collapsed"
            )
        expiry, chain = hedge_chain(und, OPTION_TENORS[tenor])
        days = max((pd.Timestamp(expiry) - now.tz_convert(ET).tz_localize(None)).days, 1)
        quote = {
            "symbol": und,
            "spot": spot,
            "iv": data.implied_vol(und, days)[0],
            "q": data.dividend_yield(und),
            "beta": beta_und,
        }
        bad = -side  # the benchmark direction that hurts the book
        moves = np.array([2, 3], float) * sd * bad
        before = pf.profile(v, moves, h / 252, r)
        total = rows.sum(axis=1) if not rows.empty else None
        sign = "-" if bad < 0 else "+"
        out = [
            [
                "No hedge",
                "",
                NA,
                NA,
                NA,
                bench_units(beta_usd, bench, quote_px(hist, market)),
                usd(v["vega_usd"].sum(), True),
                signed(before[0]),
                signed(before[1]),
                usd(stats.get("es")),
            ]
        ]
        legs_by_name = {}
        for name in pf.STRUCTURES:
            legs = hedge_legs(name, side, contracts, quote, expiry, chain, now, r)
            if not legs["priced"].all():
                continue
            legs_by_name[name] = legs
            both = pd.concat([v, legs], ignore_index=True)
            after = pf.profile(both, moves, h / 252, r)
            premium = float(legs["value_usd"].sum())
            es_after = math.nan
            if total is not None and und in rets:
                leg_pnl = pf.replay(legs, rets[[und]], pd.DataFrame(index=rets.index), h / 252, r)
                es_after = pf.tail(total + leg_pnl.sum(axis=1), LEVEL)["es"]
            text = "; ".join(
                f"{'Buy' if q > 0 else 'Sell'} {abs(q):g} {escape(lbl)}"
                for q, lbl in zip(legs["qty"], legs["label"], strict=True)
            )
            out.append(
                [
                    escape(name),
                    f"<small>{text}</small>",
                    f"{usd(abs(premium))} {'debit' if premium > 0 else 'credit'}",
                    f"{abs(premium) / abs(beta_usd):.2%}",
                    usd(legs["theta_usd"].sum(), True),
                    bench_units(both["beta_usd"].sum(), bench, quote_px(hist, market)),
                    usd(both["vega_usd"].sum(), True),
                    signed(after[0]),
                    signed(after[1]),
                    usd(es_after),
                ]
            )
        priced_on = "tastytrade mids" if not chain.empty else "the model at ATM IV, no skew"
        html(
            f'<p class="rk-note">{contracts} {und} contracts per leg cover '
            f"{bench_units(beta_usd, bench, quote_px(hist, market))} beta-weighted; "
            f"{pd.Timestamp(expiry):%b %-d} expiry, priced on {priced_on}.</p>"
        )
        table(
            [
                "Structure",
                "Legs",
                "Premium",
                "Of exposure",
                "Theta/day",
                "Delta after",
                "Vega after",
                f"{sign}2 SD, {horizon}",
                f"{sign}3 SD, {horizon}",
                "Book ES after",
            ],
            out,
            "rk-oh",
        )
        legs = legs_by_name.get(pick)
        if legs is not None:
            grid = np.linspace(-3 * sd, 3 * sd, 61)
            both = pd.concat([v, legs], ignore_index=True)
            fig = risk_charts.profile_chart(
                grid * 100,
                ("Book", pf.profile(v, grid, h / 252, r)),
                (f"With {pick.lower()}", pf.profile(both, grid, h / 252, r)),
                sd * 100,
                bench,
            )
            st.plotly_chart(fig, width="stretch", config=NO_BAR)
        html(
            '<p class="rk-note">Without a live chain, legs are priced at the at-the-money IV: '
            "out-of-the-money puts trade above that in the market, so model premiums run low. "
            "ES after replays the legs through the same windows with IV held.</p>"
        )


def quote_px(hist: pd.DataFrame, sym: str) -> float:
    q = data.quote(sym)
    return q["last"] if q else last_close(hist, sym)[0]


def episodes(v: pd.DataFrame, hist: pd.DataFrame, bench: str, r: float) -> list[list[str]]:
    """Today's book hit at once by each stress episode's full move: every series by its own
    move over the episode, a series without history then by its beta times the benchmark's,
    bonds by the yield change at their maturity, every IV scaled by VIX's ratio."""
    market = BENCHMARKS[bench][0]
    priced = v[v["priced"]].reset_index(drop=True)
    if priced.empty or hist.empty:
        return []
    prices = hist[[c for c in hist.columns if c not in pf.YIELD_NODES]]
    nodes = [c for c in pf.YIELD_NODES if c in hist]
    out = []
    for name, (start, end) in pf.EPISODES.items():
        a, b = pf.episode_levels(prices, start, end)
        moves = np.log(b.where(b > 0) / a.where(a > 0))
        if not ok(moves.get(market)):
            continue
        tenors, dys = np.array([]), np.array([])
        if nodes:
            ya, yb = pf.episode_levels(hist[nodes], start, end)
            change = ((yb - ya) / 100).rename(pf.YIELD_NODES).dropna().sort_index()
            tenors, dys = change.index.to_numpy(float), change.to_numpy(float)
        vix = math.exp(moves["^VIX"]) if ok(moves.get("^VIX")) else 1.0
        ret, dy = np.zeros((len(priced), 1)), np.zeros((len(priced), 1))
        mapped = 0
        for i, p in enumerate(priced.to_dict("records")):
            if p["kind"] == "bond":
                if len(tenors):
                    dy[i, 0] = np.interp(p["years"], tenors, dys)
                continue
            m = moves.get(pf.driver(p["kind"], p["symbol"]))
            if ok(m):
                ret[i, 0] = m
            else:
                ret[i, 0] = p["beta"] * moves[market]
                mapped += 1
        pnl = pf.pnl(priced, ret, dy, 0.0, r, iv_scale=vix)[:, 0]
        worst = int(np.argmin(pnl))
        out.append(
            [
                escape(name),
                f"{pd.Timestamp(start):%b %-d} to {pd.Timestamp(end):%b %-d, %Y}",
                f"{math.expm1(moves[market]):+.1%}",
                f"{vix:.1f}x",
                signed(float(pnl.sum())),
                f"{escape(priced.loc[worst, 'label'])} {usd(pnl[worst], True)}",
                str(mapped) if mapped else "",
            ]
        )
    return out


def worst_windows(rows: pd.DataFrame, v: pd.DataFrame, h: int, n: int = 5) -> list[list[str]]:
    """The n worst replayed windows that do not overlap, and the position that lost most in each."""
    total = rows.sum(axis=1)
    where = {d: i for i, d in enumerate(total.index)}
    picked: list[pd.Timestamp] = []
    for d in total.sort_values().index:
        if all(abs(where[d] - where[x]) >= h for x in picked):
            picked.append(d)
        if len(picked) == n:
            break
    labels = v.set_index("id")["label"]
    out = []
    for d in picked:
        day = rows.loc[d]
        loser = day.idxmin()
        out.append(
            [
                f"{d:%b %-d, %Y}",
                signed(total[d]),
                f"{escape(labels[loser])} {usd(day[loser], True)}",
            ]
        )
    return out


def wing_rows(v: pd.DataFrame, hist: pd.DataFrame, h: int, r: float) -> list[list[str]]:
    """Per underlying: P&L at 3 and 5 SD of its own implied move over the horizon either way,
    if the price went to zero, and what happens as it rises without limit."""
    out = []
    w = pf.wings(v)
    priced = v[v["priced"] & (v["kind"] != "bond")]
    series = pf.drivers(priced)
    for rec in w.sort_values("zero_pnl").to_dict("records"):
        sub = priced[series == rec["driver"]]
        iv = data.implied_vol(rec["driver"], max(round(h * 365 / 252), 1))[0]
        if not ok(iv) and rec["driver"] in hist and hist[rec["driver"]].notna().sum() > 22:
            iv = float(rolling_vol(hist[rec["driver"]].dropna(), 21).iloc[-1]) / 100
        sd = iv * math.sqrt(h / 252) if ok(iv) else math.nan
        shocks = [math.nan] * 4
        if ok(sd):
            moves = np.array([-5, -3, 3, 5], float) * sd
            ret = np.tile(moves, (len(sub), 1))
            shocks = list(pf.pnl(sub, ret, np.zeros_like(ret), h / 252, r).sum(axis=0))
        if rec["up_units"] < 0:
            far = (
                theme.badge_html("Unlimited loss", "risk")
                + f" {usd(rec['up_usd_per_pct'], True)} per 1% higher"
            )
        elif rec["up_units"] > 0:
            far = f"{usd(rec['up_usd_per_pct'], True)} per 1% higher"
        else:
            far = "Flat"
        out.append(
            [
                f"{escape(rec['underlying'])}<br><small>1 SD {sd:.1%}</small>"
                if ok(sd)
                else escape(rec["underlying"]),
                *(signed(x) for x in shocks),
                signed(rec["zero_pnl"]),
                far,
            ]
        )
    return out


def tail_panel(
    v: pd.DataFrame,
    rows: pd.DataFrame,
    hist: pd.DataFrame,
    h: int,
    horizon: str,
    r: float,
    bench: str,
) -> None:
    with theme.card("rk-tail"):
        theme.panel_head(
            "Tail risk", escape("past the usual range: crises, worst windows, extremes")
        )
        if not rows.empty:
            total = rows.sum(axis=1)
            t95, t99 = pf.tail(total, 0.95), pf.tail(total, 0.99)
            ratio = t99["es"] / t99["var"] if ok(t99["var"]) and t99["var"] > 0 else math.nan
            cells = [
                (f"VaR 99%, {horizon}", usd(t99["var"])),
                ("ES 99%", usd(t99["es"])),
                ("ES 95%", usd(t95["es"])),
                ("ES 99% over VaR 99%", f"{ratio:.2f}x" if ok(ratio) else NA),
                ("Skew", f"{t95['skew']:+.2f}" if ok(t95["skew"]) else NA),
                ("Excess kurtosis", f"{t95['kurt']:+.1f}" if ok(t95["kurt"]) else NA),
            ]
            html(
                '<div class="rk-stats rk-tailstats">'
                + "".join(f"<span>{escape(k)} <b>{x}</b></span>" for k, x in cells)
                + "</div>"
            )
        left, right = st.columns([1.5, 1], gap="large")
        with left:
            html('<p class="rk-sub">Past stress episodes, today\'s book</p>')
            eps = episodes(v, hist, bench, r)
            if eps:
                table(
                    ["Episode", "Peak to trough", bench, "VIX", "Book", "Largest loss", "Mapped"],
                    eps,
                    "rk-eps",
                )
            else:
                empty("No stored history reaches the episodes yet.")
        with right:
            html(f'<p class="rk-sub">Worst replayed {horizon} windows</p>')
            if rows.empty:
                empty("Not enough history to replay.")
            else:
                table(["Window ending", "Book", "Largest loss"], worst_windows(rows, v, h), "rk-ww")
        html('<p class="rk-sub">Extremes by underlying</p>')
        wings = wing_rows(v, hist, h, r)
        if wings:
            table(
                ["Underlying", "-5 SD", "-3 SD", "+3 SD", "+5 SD", "To zero", "As it rises"],
                wings,
                "rk-wing",
            )
        html(
            '<p class="rk-note">Episodes apply each series\' full peak-to-trough move at once, '
            "with every IV scaled by VIX's rise over the episode; Mapped counts positions with no "
            "history then, moved by their beta. Skew below zero means losses run longer than "
            "gains; kurtosis above zero, fatter tails than a normal distribution. SD moves use "
            "each name's implied vol over the horizon. A short call, short stock or short future "
            "loses without limit as the price rises.</p>"
        )


def positions_panel(v: pd.DataFrame, bench: str, bench_px: float) -> None:
    with theme.card("rk-positions"):
        theme.panel_head("Positions", escape(f"{len(v)} in the book"))
        show = pd.DataFrame(
            {
                "Position": v["label"],
                "Class": v["asset_class"],
                "Qty": v["qty"],
                "Price": v["price"],
                "IV": v["iv"],
                "Value": v["value_usd"],
                "Open P&L": v["pnl_usd"],
                "Delta $": v["delta_usd"],
                "Beta": v["beta"],
                f"Weighted, {bench}": v["beta_usd"] / (bench_px * BENCHMARKS[bench][1])
                if ok(bench_px) and bench_px > 0
                else math.nan,
                "Gamma 1%": v["gamma_usd"],
                "Theta/day": v["theta_usd"],
                "Vega/pt": v["vega_usd"],
                "DV01": v["dv01_usd"],
                "Inputs": v.apply(_inputs, axis=1),
                "Source": v["source"],
            }
        )
        money = st.column_config.NumberColumn(format="dollar", width=104)
        picked = st.dataframe(
            show,
            hide_index=True,
            width="stretch",
            on_select="rerun",
            selection_mode="multi-row",
            key="rk_positions",
            column_config={
                "Qty": st.column_config.NumberColumn(format="localized"),
                "Price": st.column_config.NumberColumn(format="%.2f"),
                "IV": st.column_config.NumberColumn(format="percent", width=72),
                "Beta": st.column_config.NumberColumn(format="%.2f"),
                f"Weighted, {bench}": st.column_config.NumberColumn(
                    format="%+.1f" if BENCHMARKS[bench][1] > 1 else "%+.0f",
                    help=f"Delta in {bench} units, beta-weighted",
                ),
                **dict.fromkeys(
                    ("Value", "Open P&L", "Delta $", "Gamma 1%", "Theta/day", "Vega/pt", "DV01"),
                    money,
                ),
            },
        )
        chosen = picked["selection"]["rows"] if picked else []
        c = st.columns([1.2, 1.2, 5])
        if c[0].button(
            f"Remove {len(chosen)}" if chosen else "Remove",
            disabled=not chosen,
            icon=":material/delete:",
            width="stretch",
        ):
            book.remove(USER, v.iloc[chosen]["id"].tolist(), data.config)
            st.rerun()
        c[1].download_button(
            "Export",
            v[pf.BOOK].to_csv(index=False).encode(),
            file_name="positions.csv",
            mime="text/csv",
            icon=":material/download:",
            width="stretch",
        )
        unpriced = v.loc[~v["priced"], "label"].tolist()
        if unpriced:
            html(
                f'<p class="rk-note">No price yet for {escape(", ".join(unpriced))}: left out of every figure.</p>'
            )


def _inputs(p: pd.Series) -> str:
    parts = [p["spot_src"]] if p["spot_src"] else []
    if p["iv_src"]:
        parts.append(f"IV {p['iv_src']}")
    if p["beta_src"] and p["beta_src"] != "bond":
        parts.append(f"beta {p['beta_src']}")
    return "; ".join(parts)


# --- Page -----------------------------------------------------------------------------------

st.markdown(
    """<style>
.rk-meta { margin-left: 12px; font-size: 12px; color: var(--fg-subtle); font-variant-numeric: tabular-nums; }
.rk-kpis { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 1px; background: var(--line);
  border: 1px solid var(--line); border-radius: var(--r-md); overflow: hidden; }
@media (min-width: 900px) { .rk-kpis { grid-template-columns: repeat(4, minmax(0, 1fr)); } }
@media (min-width: 1400px) { .rk-kpis { grid-template-columns: repeat(8, minmax(0, 1fr)); } }
.rk-kpis .t { background: var(--surface); padding: 12px 14px 13px; min-width: 0; }
.rk-kpis .l { font-size: 12px; color: var(--fg-subtle); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rk-kpis .v { font-size: 1.125rem; font-weight: 600; margin-top: 2px; color: var(--fg); font-variant-numeric: tabular-nums;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rk-kpis .s { font-size: 12px; color: var(--fg-muted); margin-top: 1px; min-height: 1.2em; white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; font-variant-numeric: tabular-nums; }
/* Streamlit's markdown table rules match with the same specificity and load later; these win,
   scoped to this page's markup (as on the Volatility page). */
[data-testid="stMarkdownContainer"] .rk-table { width: 100%; margin: 0; border: 0; border-collapse: collapse;
  font-size: 13px; font-variant-numeric: tabular-nums; }
[data-testid="stMarkdownContainer"] .rk-table :is(th, td) { border: 0; border-bottom: 1px solid var(--line);
  padding: 9px 12px; text-align: right; white-space: nowrap; background: none; color: var(--fg); }
[data-testid="stMarkdownContainer"] .rk-table thead th { font-size: 12px; font-weight: 500; color: var(--fg-subtle);
  border-bottom: 1px solid var(--line-strong); padding-top: 2px; vertical-align: bottom; }
[data-testid="stMarkdownContainer"] .rk-table :is(th, td).l { text-align: left; }
[data-testid="stMarkdownContainer"] .rk-table :is(th, td):first-child { padding-left: 0; }
[data-testid="stMarkdownContainer"] .rk-table :is(th, td):last-child { padding-right: 0; }
[data-testid="stMarkdownContainer"] .rk-table tbody tr:last-child td { border-bottom: 0; }
[data-testid="stMarkdownContainer"] .rk-table small { color: var(--fg-subtle); font-size: 11px; }
[data-testid="stMarkdownContainer"] .rk-table .up { color: var(--good); }
[data-testid="stMarkdownContainer"] .rk-table .down { color: var(--risk); }
[data-testid="stMarkdownContainer"] .rk-grid td:first-child { color: var(--fg-muted); }
[data-testid="stMarkdownContainer"] .rk-grid + .rk-grid { margin-top: 10px; }
[data-testid="stMarkdownContainer"] .rk-ev :is(th, td):is(:nth-child(2), :nth-child(3)) { text-align: left; }
[data-testid="stMarkdownContainer"] .rk-ev td:nth-child(2) { white-space: normal; min-width: 12rem; }
[data-testid="stMarkdownContainer"] .rk-ev td:nth-child(3) { white-space: normal; color: var(--fg-muted); min-width: 14rem; }
.rk-div { display: inline-block; position: relative; width: 88px; height: 6px; margin-right: 10px; vertical-align: 1px;
  background: var(--surface-raised); border-radius: 2px; }
.rk-div::after { content: ""; position: absolute; left: 50%; top: -3px; bottom: -3px; width: 1px; background: var(--line-strong); }
.rk-div i { position: absolute; top: 0; bottom: 0; background: var(--fg); border-radius: 2px; }
.rk-stats { display: flex; flex-wrap: wrap; gap: 6px 20px; font-size: 12px; color: var(--fg-subtle);
  font-variant-numeric: tabular-nums; }
.rk-stats b { color: var(--fg); font-weight: 600; margin-left: 4px; }
.rk-stats .up { color: var(--good); } .rk-stats .down { color: var(--risk); }
[data-testid="stMarkdownContainer"] p.rk-sub { font-size: 12px; font-weight: 600; color: var(--fg-muted); margin: 6px 0 2px; }
[data-testid="stMarkdownContainer"] .rk-oh td:nth-child(2) { white-space: normal; text-align: left; min-width: 16rem; }
[data-testid="stMarkdownContainer"] .rk-oh th:nth-child(2) { text-align: left; }
[data-testid="stMarkdownContainer"] .rk-eps td:nth-child(2) { color: var(--fg-muted); }
[data-testid="stMarkdownContainer"] .rk-eps td:nth-child(6), [data-testid="stMarkdownContainer"] .rk-ww td:nth-child(3) {
  white-space: normal; color: var(--fg-muted); }
[data-testid="stMarkdownContainer"] .rk-wing td:last-child { white-space: normal; }
.rk-tailstats { margin: 2px 0 6px; }
[data-testid="stMarkdownContainer"] p.rk-note { font-size: 12px; color: var(--fg-subtle); margin: 4px 0 0; }
[data-testid="stMarkdownContainer"] p.rk-empty { font-size: 13px; color: var(--fg-subtle); margin: 8px 0; }
[class*="st-key-rk-ctl-"] { align-items: flex-end; }
/* Side-by-side cards end level: each column stretches to the row and its card fills it. */
[data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [class*="st-key-card-rk-"]) { align-items: stretch; }
[data-testid="stColumn"]:has(> [data-testid="stVerticalBlock"] > [data-testid="stLayoutWrapper"] > [class*="st-key-card-rk-"]) > [data-testid="stVerticalBlock"] { height: 100%; }
[data-testid="stColumn"] [data-testid="stLayoutWrapper"]:has(> [class*="st-key-card-rk-"]) { height: 100%; }
[data-testid="stColumn"] [class*="st-key-card-rk-"] { height: 100%; }
</style>""",
    unsafe_allow_html=True,
)

bk = book.load(USER, data.config)
sources = sorted(set(bk["source"])) if not bk.empty else []
theme.intro(
    "Risk",
    eyebrow="Portfolio",
    tag=f"{len(bk)} positions" + (f", {', '.join(sources)}" if sources else "")
    if len(bk)
    else None,
)

if flash := st.session_state.pop("rk_flash", None):
    st.toast(flash)
for problem in st.session_state.pop("rk_problems", [])[:8]:
    st.warning(problem)

with st.container(key="rk-toolbar"):
    c_h, c_b, _, c_add, c_imp = st.columns([1.3, 1.7, 2.3, 1, 1], vertical_alignment="center")
    horizon = (
        c_h.segmented_control(
            "Horizon", list(HORIZONS), default="1W", key="rk_horizon", label_visibility="collapsed"
        )
        or "1W"
    )
    bench = c_b.selectbox(
        "Beta-weight to",
        list(BENCHMARKS),
        key="rk_bench",
        format_func=lambda b: f"Beta-weighted to {b}",
        label_visibility="collapsed",
    )
    if c_add.button("Add", icon=":material/add:", width="stretch"):
        add_dialog()
    with c_imp.popover("Import", icon=":material/upload:", width="stretch"):
        import_menu()

if bk.empty:
    with theme.card("rk-start"):
        theme.panel_head("No positions yet")
        html(
            '<p class="rk-empty">Add positions by hand, import them read-only from tastytrade, or '
            "load a CSV (stocks, ETFs, options, futures, futures options and bonds). Your book is "
            "saved to your sign-in and nobody else sees it.</p>"
        )
        if st.button("Load a sample book", icon=":material/science:"):
            _save_rows(sample_book(), [], "sample")
    st.stop()

h = HORIZONS[horizon]
now = pd.Timestamp.now(tz="UTC")
r = data.rate()
drivers = {d for k, s in zip(bk["kind"], bk["symbol"], strict=True) if (d := pf.driver(k, s))}
market = BENCHMARKS[bench][0]
wanted = drivers | {s for _, s, _ in HEDGES} | {market, "^VIX"} | set(pf.YIELD_NODES)
hist = history(tuple(sorted(wanted)))
v = pf.value(assemble(bk, hist, now, r, market), r, now)

keys = {
    key
    for k, s, c in zip(v["kind"], v["symbol"], v["asset_class"], strict=True)
    if c == "Equity" and (key := pf.lookthrough(k, s))
}
sector_map, stocks = sectors(tuple(sorted(keys))) if keys else ({}, set())
sector_groups = pf.grouping(v, "sector", sector_map)
by_sector = pf.exposure(v, sector_groups)

rows, rets = replay(v, hist, h, r)
stats = pf.tail(rows.sum(axis=1) if not rows.empty else [], LEVEL)
tail_by_id = pf.tail_share(rows, LEVEL)
excluded = [
    lbl
    for i, lbl, p in zip(v["id"], v["label"], v["priced"], strict=True)
    if p and i not in rows.columns
]
bench_px = quote_px(hist, market)
bench_iv = data.implied_vol(market, round(h * 365 / 252))[0]
if not ok(bench_iv) and market in hist and hist[market].notna().sum() > 22:
    bench_iv = float(rolling_vol(hist[market].dropna(), 21).iloc[-1]) / 100
sd = bench_iv * math.sqrt(h / 252) if ok(bench_iv) else math.nan

kpis(v, stats, horizon, bench, bench_px, by_sector)
left, right = st.columns([1.15, 1], gap="medium")
with left:
    profile_panel(v, h, horizon, r, sd, bench)
with right:
    stress_panel(v, h, horizon, r, sd, bench)
exposure_panel(v, sector_map, tail_by_id, stats["es"], bench)
left, right = st.columns([1.15, 1], gap="medium")
with left:
    hedge_panel(v, rows, rets, hist, sector_groups, horizon, stats, bench)
with right:
    distribution_panel(rows, stats, horizon, excluded)
option_hedge_panel(v, rows, rets, hist, h, horizon, r, now, bench, sd, stats)
tail_panel(v, rows, hist, h, horizon, r, bench)
events_panel(v, r, now, {display(s) for s in stocks}, bench)
positions_panel(v, bench, bench_px)

"""Headlines, the economic calendar and the earnings calendar: loaders and panels shared by the
News page and the Dashboard rail.

Write-through from collector.reference: the latest stored copy at once, a stale copy refreshed in
the background. Marks: blue for tickers, tracked names and earnings, violet for rates and key
releases, a blue rule on headlines under an hour old. docs/dashboard.md.
"""

from __future__ import annotations

from html import escape

import pandas as pd
import streamlit as st

from alphasurface.collector import reference as ref
from alphasurface.derive import earnings
from alphasurface.present import auth, data, theme, watchlist
from alphasurface.symbols import display

ET = "America/New_York"
TOPIC_STATUS = {"Rates": "violet", "Earnings": "accent"}
FRESH = pd.Timedelta(hours=1)

CSS = """<style>
.feed { font-size: 13px; }
.feed-row { padding: 11px 0; border-top: 1px solid var(--line); }
.feed-row:first-child { border-top: none; padding-top: 2px; }
.feed-row.fresh { border-left: 2px solid var(--accent); padding-left: 10px; }
.feed-row a { color: var(--fg) !important; text-decoration: none; font-weight: 500; line-height: 1.4; }
.feed-row a:hover { text-decoration: underline; }
.feed-row .m { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; color: var(--fg-subtle);
  font-size: 11.5px; margin-top: 4px; }
.feed-row.fresh .m .ago { color: var(--accent-strong); font-weight: 600; }
.feed-row .badge { font-size: 11px; padding: 0 5px; }
.cal-day { font-size: 11.5px; font-weight: 600; color: var(--fg-subtle); margin: 10px 0 2px; }
.cal-day:first-child { margin-top: 2px; }
.cal-day.today { color: var(--accent-strong); }
.cal-row { display: grid; grid-template-columns: 2.9rem 1fr; gap: 10px; padding: 8px 0;
  border-top: 1px solid var(--line); font-size: 12.5px; }
.cal-row .t { color: var(--fg-subtle); font-variant-numeric: tabular-nums; }
.cal-row .n { display: block; font-variant-numeric: tabular-nums; color: var(--fg-subtle); font-size: 11.5px; }
.cal-row .n b { color: var(--fg); font-weight: 600; }
.ern-row { display: grid; grid-template-columns: 4.2rem 1fr auto; gap: 10px; align-items: baseline;
  padding: 8px 0; border-top: 1px solid var(--line); font-size: 12.5px; }
.ern-row .s { font-weight: 600; }
.ern-row .c { color: var(--fg-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ern-row .w { color: var(--fg-subtle); font-size: 11.5px; white-space: nowrap; }
.ern-row .n { grid-column: 2 / 4; color: var(--fg-subtle); font-size: 11.5px; font-variant-numeric: tabular-nums; }
.ern-row .n b { color: var(--fg); font-weight: 600; }
.more-link { display: inline-block; margin-top: 12px; font-size: 13px; font-weight: 500; }
</style>"""


def style() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


def html(markup: str) -> None:
    st.markdown(markup, unsafe_allow_html=True)


# --- Loads ----------------------------------------------------------------------------------


@st.cache_data(ttl=60, show_spinner=False)
def news_state() -> ref.Fetched:
    """The latest pull, for its as-of; starts the background refresh when stale."""
    return ref.refresh("news", lambda: ref.fetch_news(ref.NEWS_QUERIES), config=data.config)


@st.cache_data(ttl=60, show_spinner=False)
def headlines(days: int = 7) -> pd.DataFrame:
    """Every stored story from the last `days`, deduplicated, newest first."""
    return ref.news_history(data.config, hours=24 * days)


@st.cache_data(ttl=60, show_spinner=False)
def econ_calendar() -> ref.Fetched:
    now = pd.Timestamp.now(tz="UTC")  # the Research page's window, so all pages share one pull
    return ref.refresh(
        "econ_calendar",
        lambda: ref.fetch_calendar(now - pd.Timedelta(days=3), now + pd.Timedelta(days=10)),
        config=data.config,
    )


@st.cache_data(ttl=60, show_spinner=False)
def earnings_listed() -> ref.Fetched:
    now = pd.Timestamp.now(tz="UTC")
    return ref.refresh(
        "earnings_calendar",
        lambda: ref.fetch_earnings_calendar(
            now - pd.Timedelta(days=7), now + pd.Timedelta(days=21)
        ),
        config=data.config,
    )


def tracked() -> list[str]:
    """The metrics universe and the signed-in user's watchlist, tastytrade spelling."""
    user = auth.user() or "guest"
    names = data.config.metrics_universe() + watchlist.load(user, data.config)
    return list(dict.fromkeys(s for s in names if not s.startswith(("^", "/"))))


# --- Formatting -----------------------------------------------------------------------------


def _today() -> pd.Timestamp:
    return pd.Timestamp.now(tz=ET).normalize()


def day_head(d: pd.Timestamp, today: pd.Timestamp) -> str:
    offset = (d.normalize() - today.normalize()).days
    label = {0: "Today", 1: "Tomorrow", -1: "Yesterday"}.get(offset, f"{d:%a %b %-d}")
    return f'<div class="cal-day{" today" if offset == 0 else ""}">{label}</div>'


def _num(x) -> str:
    return "" if x is None or x != x else f"{x:g}"


def _eps(x: float, label: str) -> str:
    return "" if x != x else f"{label} {x:.2f}"


def _signed_pct(x: float) -> str:
    if x != x:
        return ""
    up, down = theme.polarity()
    return f'<span style="color:{up if x >= 0 else down}">{x:+.1%}</span>'


# --- Panels ---------------------------------------------------------------------------------


def econ_panel(key: str, compact: bool = False) -> None:
    """US releases by day, times Eastern. Compact: upcoming only, 14 rows, for the Dashboard."""
    state = econ_calendar()
    theme.panel_head("Economic calendar", theme.asof("Yahoo Finance", state.asof))
    events = state.frame
    if events.empty:
        st.info("Calendar loading.")
        return
    released = False
    if compact:
        only_key = st.toggle("Key releases only", value=True, key=f"{key}_key")
    else:
        a, b = st.columns([1.2, 1], vertical_alignment="center")
        view = a.segmented_control(
            "View",
            ["Upcoming", "Released"],
            default="Upcoming",
            key=f"{key}_view",
            label_visibility="collapsed",
        )
        released = view == "Released"
        only_key = b.toggle("Key releases only", value=True, key=f"{key}_key")
    us = events[events["region"] == "US"].copy()
    if only_key:
        us = us[us["key"].astype(bool)]
    us["local"] = pd.to_datetime(us["time"], utc=True).dt.tz_convert(ET)
    now, today = pd.Timestamp.now(tz=ET), _today()
    us = (
        us[us["local"] < now].sort_values("local", ascending=False)
        if released
        else us[us["local"] >= today].sort_values("local")
    )
    if us.empty:
        st.info("No US releases in the stored window." if released else "No US releases scheduled.")
        return
    rows, day = [], None
    for _, e in us.head(14 if compact else 40).iterrows():
        d = e["local"].tz_localize(None).normalize()
        if d != day:
            rows.append(day_head(d, today.tz_localize(None)))
            day = d
        nums = [
            f"<b>act {_num(e['actual'])}</b>" if k == "act" else f"{k} {_num(e[col])}"
            for k, col in (("act", "actual"), ("exp", "expected"), ("prior", "last"))
            if _num(e[col])
        ]
        key_mark = theme.badge_html("Key", "violet") if e["key"] and not only_key else ""
        label = "" if pd.isna(e["period"]) else str(e["period"]).strip()
        period = f" ({escape(label)})" if label and label.lower() not in ("nan", "none") else ""
        rows.append(
            f'<div class="cal-row"><span class="t">{e["local"]:%H:%M}</span>'
            f"<span>{escape(str(e['event']))}{period} {key_mark}"
            f'<span class="n">{", ".join(nums)}</span></span></div>'
        )
    html("".join(rows))


def news_panel(key: str) -> None:
    """Headlines from every stored pull: the last 24 hours, or the six days before by day."""
    state = news_state()
    feed = headlines(7)
    theme.panel_head("Market news", theme.asof("Yahoo Finance", state.asof))
    if feed.empty:
        st.info("Headlines loading.")
        return
    view = (
        st.segmented_control(
            "Window",
            ["Last 24 hours", "Earlier this week"],
            default="Last 24 hours",
            key=f"{key}_window",
            label_visibility="collapsed",
        )
        or "Last 24 hours"
    )
    now = pd.Timestamp.now(tz="UTC")
    published = pd.to_datetime(feed["published"], utc=True)
    latest = view == "Last 24 hours"
    cut = now - pd.Timedelta(hours=24)
    shown = feed[published >= cut].head(40) if latest else feed[published < cut]
    if shown.empty:
        st.info("No stored headlines in this window.")
        return
    if not latest:  # at most 15 a day, so one busy day does not bury the rest
        local = published[shown.index].dt.tz_convert(ET).dt.date
        shown = shown.groupby(local, sort=False).head(15)

    def ago(ts: pd.Timestamp) -> str:
        mins = int((now - ts).total_seconds() // 60)
        if mins < 60:
            return f"{max(mins, 0)}m ago"
        return f"{mins // 60}h ago" if mins < 1440 else f"{ts.tz_convert(ET):%-I:%M %p}"

    rows, day, today = [], None, _today().tz_localize(None)
    for _, n in shown.iterrows():
        ts = pd.Timestamp(n["published"])
        ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts
        if not latest:
            d = ts.tz_convert(ET).tz_localize(None).normalize()
            if d != day:
                rows.append(day_head(d, today))
                day = d
        topic = ref.news_topic(str(n["title"]), str(n.get("query", "")))
        related = (t.strip() for t in str(n.get("related", "")).split(","))
        tickers = list(dict.fromkeys(display(t) for t in related if t))[:3]  # ES=F reads /ES
        marks = (theme.badge_html(topic, TOPIC_STATUS[topic]) if topic else "") + "".join(
            theme.badge_html(t, "accent") for t in tickers
        )
        fresh = " fresh" if now - ts < FRESH else ""
        rows.append(
            f'<div class="feed-row{fresh}"><a href="{escape(str(n["link"]))}" target="_blank" '
            f'rel="noopener">{escape(str(n["title"]))}</a>'
            f'<div class="m"><span class="ago">{ago(ts)}</span>'
            f"<span>{escape(str(n['publisher']))}</span>{marks}</div></div>"
        )
    html(f'<div class="feed">{"".join(rows)}</div>')


def earnings_panel(key: str) -> None:
    """Large-cap reports by day from Yahoo, tracked names marked and always kept, with tastytrade
    IVx and IV rank where it covers the name."""
    state = earnings_listed()
    names = tracked()
    cal = earnings.calendar(state.frame, data.metrics_table(tuple(names)), names)
    theme.panel_head("Earnings calendar", theme.asof("Yahoo Finance", state.asof))
    if cal.empty:
        st.info("Earnings calendar loading.")
        return
    a, b = st.columns([1.2, 1], vertical_alignment="center")
    view = a.segmented_control(
        "View",
        ["Upcoming", "Reported"],
        default="Upcoming",
        key=f"{key}_view",
        label_visibility="collapsed",
    )
    mine = b.toggle("Tracked names only", value=False, key=f"{key}_mine")
    upcoming = view != "Reported"
    today = _today().tz_localize(None)
    rows = earnings.window(cal, today, upcoming, days=14 if upcoming else 7, per_day=8)
    if mine:
        rows = rows[rows["tracked"]]
    if rows.empty:
        st.info("No reports in this window.")
        return
    out, day = [], None
    for r in rows.itertuples():
        if r.date != day:
            out.append(day_head(r.date, today))
            day = r.date
        sym = (
            theme.badge_html(r.symbol, "accent")
            if r.tracked
            else f'<span class="s">{escape(r.symbol)}</span>'
        )
        if upcoming:
            nums = [_eps(r.eps_estimate, "EPS est")]
        else:
            actual = _eps(r.eps_actual, "actual")
            nums = [_eps(r.eps_estimate, "est"), f"<b>{actual}</b>" if actual else ""]
            nums.append(_signed_pct(r.surprise))
        if r.ivx == r.ivx:
            rank = f", rank {r.iv_rank:.0%}" if r.iv_rank == r.iv_rank else ""
            nums.append(f"IVx {r.ivx:.0%}{rank}")
        line = ", ".join(n for n in nums if n)
        out.append(
            f'<div class="ern-row"><span>{sym}</span>'
            f'<span class="c">{escape(str(r.company or ""))}</span>'
            f'<span class="w">{escape(r.timing)}</span>'
            + (f'<span class="n">{line}</span>' if line else "")
            + "</div>"
        )
    html("".join(out))


def more_link(text: str) -> None:
    """A link to the News page, which owns "/" once signed in."""
    html(f'<a class="more-link" href="/" target="_self">{escape(text)}</a>')

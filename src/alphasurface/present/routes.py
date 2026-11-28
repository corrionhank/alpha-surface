"""App pages as (file stem, nav title). The entrypoint builds the navigation from this list and
the sign-in page uses it to send you on to the page a link asked for."""

from __future__ import annotations

APP = [
    ("news", "News"),
    ("overview", "Dashboard"),
    ("option_chain", "Options"),
    ("ndx_pricer", "NDX"),
    ("zero_dte", "0DTE"),
    ("scanner", "Screener"),
    ("chart", "Charts"),
    ("research", "Research"),
    ("vol_surface", "Volatility"),
    ("risk", "Risk"),
    ("docs_portal", "Docs"),
]
DEFAULT = "news"
STEMS = {stem for stem, _ in APP}


def page(stem: str) -> str:
    """A page script's path as st.Page and st.switch_page take it: relative to the entry script,
    alphasurface/app.py."""
    return f"present/{stem}.py"

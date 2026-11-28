"""News: market headlines, the economic calendar and the earnings calendar, past and upcoming.

The first page after sign-in. Panels come from present.feeds, which the Dashboard rail shares.
docs/dashboard.md.
"""

from __future__ import annotations

import streamlit as st

from alphasurface.present import feeds, theme

feeds.style()
theme.intro("News", eyebrow="Markets", tag="Yahoo Finance")

left, right = st.columns([1.5, 1], gap="medium")
with left, theme.card("news-feed"):
    feeds.news_panel("nw_news")
with right:
    with theme.card("news-econ"):
        feeds.econ_panel("nw_econ")
    with theme.card("news-earnings"):
        feeds.earnings_panel("nw_earn")

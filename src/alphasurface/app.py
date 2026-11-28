"""Streamlit entrypoint. Run:

    streamlit run src/alphasurface/app.py

It sits at the package root, not in present/, because Streamlit reloads only modules under the
entry script's folder: from here an edit to collector, derive, storage or clock reloads too.

Signed out, you get the landing and sign-in pages. Every app page stays registered either way,
because a URL Streamlit does not know raises its "page not found" dialog; signed out, an app page
forwards to sign-in and on to that page afterwards. Sign-in is a mock (present.auth).
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from alphasurface.present import auth, header, routes, theme

HERE = Path(__file__).parent

st.set_page_config(page_title="Alpha Surface", layout="wide", initial_sidebar_state="expanded")
theme.apply()

signed_in = auth.user() is not None

# Page scripts resolve relative to this file's directory (routes.page). The default page (News)
# owns "/" once signed in; before that the landing page does.
app = [
    st.Page(routes.page(stem), title=title, default=signed_in and stem == routes.DEFAULT)
    for stem, title in routes.APP
]
landing = st.Page(
    routes.page("landing"),
    title="Alpha Surface",
    url_path="home" if signed_in else None,
    visibility="hidden",
    default=not signed_in,
)
login = st.Page(routes.page("login"), title="Sign in", url_path="login", visibility="hidden")
# Signed out, the landing page owns "/", so a stale /home link would hit "page not found".
home_alias = (
    []
    if signed_in
    else [
        st.Page(lambda: st.switch_page(landing), title="Home", url_path="home", visibility="hidden")
    ]
)

# position="top" puts the nav in the header as a top navbar; the sidebar is left for page
# controls. Signed out there is no app to navigate, so no nav at all.
current = st.navigation(
    [*app, landing, login, *home_alias], position="top" if signed_in else "hidden"
)
on_app_page = current.url_path in {p.url_path for p in app}

if on_app_page and not signed_in:
    if st.session_state.pop("signed_out", False):
        st.switch_page(landing)
    st.switch_page(login, query_params={"next": current.url_path})

if on_app_page:
    st.logo(str(HERE / "present" / "assets" / "wordmark.svg"), size="large")
    header.bar()

current.run()

"""Smoke test for the 0DTE page: it scans on first visit, lists a mispricing, draws the board and
the contract panel, and says so when there is no same-day expiry."""

from __future__ import annotations

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from alphasurface.collector import zero_dte as zd
from alphasurface.config import REPO_ROOT

PAGE = str(REPO_ROOT / "src" / "alphasurface" / "present" / "zero_dte.py")


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    monkeypatch.setattr(zd, "AUTOSTART", False)
    monkeypatch.setattr(zd, "CONFIRM", 1)  # the page scans once on first visit
    st.cache_resource.clear()
    yield
    st.cache_resource.clear()


def _text(at) -> str:
    return " ".join(m.value for m in at.markdown)


def test_lists_a_mispricing_and_draws_the_board(same_day_chain, monkeypatch):
    chain = same_day_chain()
    hit = (chain["strike"] == 30100) & (chain["kind"] == "call")
    chain.loc[hit, ["bid", "ask"]] += 15
    monkeypatch.setattr(zd, "todays_chain", lambda source, symbol, now, store: chain)
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.run()
    assert not at.exception
    assert "Mispricings now" in _text(at) and "Session log" in _text(at)
    now = at.dataframe[0].value
    assert "30100 call" in list(now["Contracts"]) and (now["Rule"] == "Bid over fair").any()
    assert len(at.dataframe[1].value) == 41  # the board, 20 strikes either side
    assert 'panel-title">NDX ' in _text(at)  # the contract panel

    at.number_input(key="z_edge").set_value(5000.0).run()
    assert not at.exception and "None at $5,000 a contract or more" in " ".join(
        c.value for c in at.caption
    )


def test_no_same_day_expiry(monkeypatch):
    monkeypatch.setattr(zd, "todays_chain", lambda source, symbol, now, store: None)
    at = AppTest.from_file(PAGE, default_timeout=60)
    at.run()
    assert not at.exception
    assert any("No NDX expiry left today" in i.value for i in at.info)

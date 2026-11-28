"""Smoke test for the Risk page: an empty book shows how to start, the sample book renders every
panel whatever is stored (CI runs on an empty store), and the controls work."""

from __future__ import annotations

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from alphasurface.collector import reference as ref
from alphasurface.config import REPO_ROOT
from alphasurface.present import book

PAGE = str(REPO_ROOT / "src" / "alphasurface" / "present" / "risk.py")


@pytest.fixture(autouse=True)
def _private_book(tmp_path, monkeypatch):
    monkeypatch.setattr(ref, "OFFLINE", True)
    monkeypatch.setattr(book, "_path", lambda config: tmp_path / "portfolios.json")
    st.cache_data.clear()
    yield
    st.cache_data.clear()


def _text(at) -> str:
    return " ".join(m.value for m in at.markdown)


def test_empty_book_then_sample():
    at = AppTest.from_file(PAGE, default_timeout=120)
    at.run()
    assert not at.exception
    assert "No positions yet" in _text(at)
    next(b for b in at.button if b.label == "Load a sample book").click().run()
    assert not at.exception
    page = _text(at)
    for needle in ("beta-weighted to SPY", "Risk profile", "Stress grid", "Exposure", "Hedges"):
        assert needle in page
    for needle in ("Option hedges", "Tail risk", "Upcoming events", "Replayed P&amp;L"):
        assert needle in page
    assert len(at.dataframe) == 1 and len(at.dataframe[0].value) == 11

    at.selectbox(key="rk_bench").set_value("QQQ").run()
    assert not at.exception and "beta-weighted to QQQ" in _text(at)
    # The option hedge is sized off the benchmark's stored price and implied vol. On an empty store
    # (CI) the card says so instead of drawing its controls.
    if any(c.key == "rk_otenor" for c in at.segmented_control):
        at.segmented_control(key="rk_otenor").set_value("3M").run()
        assert not at.exception
    else:
        assert "Needs a price and implied vol for QQQ to size a hedge." in _text(at)

    at.segmented_control(key="rk_group").set_value("Asset class").run()
    assert not at.exception and "Fixed income" in _text(at)
    at.segmented_control(key="rk_horizon").set_value("1M").run()
    assert not at.exception and "VaR 95%, 1M" in _text(at)
    at.segmented_control(key="rk_window").set_value("3M").run()
    assert not at.exception

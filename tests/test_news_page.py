"""Smoke test: the News page renders from stored data alone, with every network fetch off."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest

from alphasurface.collector import reference as ref
from alphasurface.config import REPO_ROOT

PAGE = REPO_ROOT / "src" / "alphasurface" / "present" / "news.py"


def test_news_page_renders_offline(monkeypatch):
    monkeypatch.setattr(ref, "OFFLINE", True)
    at = AppTest.from_file(str(PAGE), default_timeout=60)
    at.run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    for needle in ("Market news", "Economic calendar", "Earnings calendar"):
        assert needle in text

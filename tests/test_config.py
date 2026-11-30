"""Credentials load from the environment and never show up in a repr."""

from __future__ import annotations

from alphasurface import config


def test_env_wins_and_repr_hides(monkeypatch):
    monkeypatch.setenv("TASTYTRADE_CLIENT_SECRET", "s3cret-value")
    monkeypatch.setenv("TASTYTRADE_REFRESH_TOKEN", "eyJhbGc.r3fresh-value.c2lnbmF0dXJl")
    monkeypatch.setenv("TASTYTRADE_SANDBOX", "true")
    tt = config.load_config().tastytrade
    assert tt.ready and tt.sandbox and tt.client_secret == "s3cret-value"
    assert "s3cret" not in repr(tt) and "r3fresh" not in repr(config.load_config())


def test_not_ready_without_both(monkeypatch):
    monkeypatch.setenv("TASTYTRADE_CLIENT_SECRET", "x")
    monkeypatch.setenv("TASTYTRADE_REFRESH_TOKEN", "")
    tt = config._tastytrade()
    assert not tt.ready and "TASTYTRADE_REFRESH_TOKEN" in tt.problem


def test_a_refresh_token_cut_short_is_caught_before_any_sign_in(monkeypatch):
    """A JWT pasted only up to its first dot is what tastytrade answers with "Invalid JWT"."""
    monkeypatch.setenv("TASTYTRADE_CLIENT_SECRET", "x")
    for cut in ("eyJhbGciOiJFZERTQSJ9", "eyJhbGc.payload", "eyJhbGc..sig"):
        monkeypatch.setenv("TASTYTRADE_REFRESH_TOKEN", cut)
        tt = config._tastytrade()
        assert not tt.ready and "incomplete" in tt.problem and cut not in tt.problem

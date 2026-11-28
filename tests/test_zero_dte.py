"""The 0DTE watcher: today's chain found or not, a mispricing confirmed over two scans and logged
when it goes, a one-scan flicker dropped, and the log stored."""

from __future__ import annotations

import pandas as pd
import pytest

from alphasurface.collector import feed
from alphasurface.collector import zero_dte as zd
from alphasurface.config import Config
from alphasurface.derive import mispricing as mp
from alphasurface.storage import reference

T0 = pd.Timestamp("2026-10-15 17:00", tz="UTC")  # 13:00 ET


@pytest.fixture(autouse=True)
def _no_thread(monkeypatch):
    monkeypatch.setattr(zd, "AUTOSTART", False)


@pytest.fixture
def chains(same_day_chain, monkeypatch):
    """Feed the watcher clean or bent chains in turn; bent pushes one call 15 points rich."""
    clean = same_day_chain()
    bent = clean.copy()
    hit = (bent["strike"] == 30100) & (bent["kind"] == "call")
    bent.loc[hit, ["bid", "ask"]] += 15
    queue: list[pd.DataFrame | None] = []
    monkeypatch.setattr(zd, "todays_chain", lambda source, symbol, now, store: queue.pop(0))
    return clean, bent, queue


def _scan(w: zd.Watcher, n: int) -> None:
    w.scan("NDX", now=T0 + pd.Timedelta(seconds=n))


def test_confirmed_mispricing_is_logged_and_stored(tmp_path, chains):
    clean, bent, queue = chains
    w = zd.Watcher("tastytrade", Config(data_dir=tmp_path))
    w.watch("NDX")
    queue += [bent, bent]
    _scan(w, 0)
    assert w.book("NDX").active() == []  # one scan is not enough
    _scan(w, 1)
    live = w.book("NDX").active()
    assert [ev.legs for ev in live if ev.rule == mp.BID_OVER_FAIR] == ["30100 call"]
    assert w.book("NDX").expiry.expiry == "2026-10-15" and w.book("NDX").prev_close == 29950

    queue.append(clean)
    _scan(w, 2)
    b = w.book("NDX")
    assert not b.active()
    rich = [ev for ev in b.log if ev.rule == mp.BID_OVER_FAIR]
    assert [ev.legs for ev in rich] == ["30100 call"]
    assert rich[0].seconds == 1.0 and rich[0].scans == 2
    # One quote 15 points high also breaks the bounds of the structures it sits in.
    assert {ev.rule for ev in b.log} >= {mp.INVERTED, mp.BUTTERFLY}

    w._flush(T0 + pd.Timedelta(seconds=3), force=True)
    stored = reference.read("mispricings", Config(data_dir=tmp_path))
    assert len(stored) == len(b.log)
    rich_row = stored[stored["rule"] == mp.BID_OVER_FAIR].iloc[0]
    assert rich_row["legs"] == "30100 call" and rich_row["peak_edge"] > 14


def test_flicker_is_dropped(tmp_path, chains):
    clean, bent, queue = chains
    w = zd.Watcher("tastytrade", Config(data_dir=tmp_path))
    queue += [bent, clean]
    _scan(w, 0)
    _scan(w, 1)
    assert w.book("NDX").log == [] and w.pending == []


def test_no_expiry_says_so(tmp_path, chains):
    _, _, queue = chains
    w = zd.Watcher("tastytrade", Config(data_dir=tmp_path))
    queue.append(None)
    _scan(w, 0)
    b = w.book("NDX")
    assert b.expiry is None and b.note == "No NDX expiry left today."


def test_todays_chain_only_before_the_close(monkeypatch):
    monkeypatch.setattr(feed, "expirations", lambda source, symbol: ["2026-10-15", "2026-10-16"])
    monkeypatch.setattr(feed, "chain", lambda source, symbol, exp, store: ("chain", exp, store))
    before = pd.Timestamp("2026-10-15 15:59", tz="America/New_York")
    assert zd.todays_chain("tastytrade", "NDX", before, True) == ("chain", ["2026-10-15"], True)
    after = pd.Timestamp("2026-10-15 16:00", tz="America/New_York")
    assert zd.todays_chain("tastytrade", "NDX", after, True) is None
    sunday = pd.Timestamp("2026-10-18 12:00", tz="America/New_York")
    assert zd.todays_chain("tastytrade", "NDX", sunday, True) is None

"""The collection universe: profiles, instruments and their checks (collector.universe)."""

from __future__ import annotations

import re

import pytest

from alphasurface.collector import universe as un
from alphasurface.config import CONFIG_DIR, REPO_ROOT, Config, _read_yaml


def shipped() -> un.Universe:
    return un.parse(_read_yaml(CONFIG_DIR / "universe.yaml"))


def test_the_shipped_universe_is_the_owners_list():
    u = shipped()
    assert len(u.instruments) == 74
    sections = {
        s: sum(i.section == s for i in u.instruments) for s in {i.section for i in u.instruments}
    }
    assert sections == {"Indexes and ETFs": 20, "Stocks": 51, "Futures": 3}
    assert {p: len(u.members(p)) for p in u.profiles} == {
        "full_ticks": 2,
        "chain_1m": 16,
        "index_only": 6,
        "underlying_only": 47,
        "futures_1m": 3,
    }
    assert [i.symbol for i in u.members("full_ticks")] == ["SPY", "QQQ"]
    assert {"MU", "NVDA", "AAPL", "MSFT", "GOOGL"} <= {i.symbol for i in u.members("chain_1m")}
    assert {"SPX", "NDX", "VIX"} <= {i.symbol for i in u.members("index_only")}
    assert u.futures == ["/ES", "/NQ", "/VX"] and len(u.underlyings) == 71
    assert len(u.option_names) == len(u.recorded) == 18
    assert u.underlying_intervals() == ("1m", "5m", "15m", "30m", "1h", "1d")
    assert u.daily_years() == 30
    assert u.get("NVDA").options_rank == 1 and "confirm" in u.get("HOOD").note
    assert u.get("/VX").description.startswith("VIX futures")
    assert "BTC" in u.deferred
    assert u.max_expiry_days == 730 and u.expiry_limit("2026-11-30") == "2028-11-29"


def test_no_option_data_past_the_expiry_limit():
    from types import SimpleNamespace

    u = un.parse({"options": {"max_days_to_expiry": 730}, "profiles": {}, "instruments": {}})
    near = SimpleNamespace(expiry="2028-11-17")
    far = SimpleNamespace(expiry="2029-01-19")
    assert u.within([near, far], "2026-11-30") == [near]
    assert un.parse({"profiles": {}, "instruments": {}}).within([near, far], "2026-11-30") == [
        near,
        far,
    ]


def test_profiles_read_as_written():
    u = shipped()
    full, chain = u.profiles["full_ticks"], u.profiles["chain_1m"]
    assert full.all_contracts and full.raw_ticks and full.records and full.band is None
    assert chain.all_contracts and chain.records and not chain.raw_ticks
    assert full.feeds == chain.feeds == ("Quote",)  # one subscription a contract
    assert full.session == chain.session == ("09:20", "16:20")
    for p in (full, chain):
        assert p.eod_snapshot and p.option_candles and p.option_metadata
    idx, fut = u.profiles["index_only"], u.profiles["futures_1m"]
    assert not idx.options and not idx.records and not idx.is_futures
    price = u.profiles["underlying_only"]
    assert not price.options and not price.records and not price.is_futures
    assert fut.is_futures and fut.future_intervals() == ("1m", "1d") and not fut.options


def test_the_collector_block_overrides_config_toml():
    raw = _read_yaml(CONFIG_DIR / "universe.yaml")
    config = Config(
        data_dir=".", collector={"rest_per_minute": 15, "backfill": {"batch": 7}}, collection=raw
    )
    section = un.settings(config)
    assert section["rest_per_minute"] == 15 and section["eod_at"] == "15:50"
    assert section["backfill"]["batch"] == 7 and section["backfill"]["contracts_per_day"] == 200000
    assert section["recorder"]["count"] == "event"


@pytest.mark.parametrize(
    "instruments, message",
    [
        ({"a": [{"symbol": "SPY", "profile": "p"}, {"symbol": "spy", "profile": "p"}]}, "twice"),
        ({"a": [{"symbol": "SPY", "profile": "nope"}]}, "unknown profile"),
        ({"a": [{"symbol": "/ES", "profile": "p"}]}, "futures profile"),
        ({"a": [{"symbol": "SPY", "type": "bond", "profile": "p"}]}, "type must be"),
        ({"a": [{"profile": "p"}]}, "needs a symbol"),
    ],
)
def test_a_bad_universe_says_what_is_wrong(instruments, message):
    raw = {
        "profiles": {"p": {"intraday_options": None, "option_candles": True}},
        "instruments": instruments,
    }
    with pytest.raises(un.UniverseError, match=message):
        un.parse(raw)


def test_feeds_default_to_all_four_and_must_include_quotes():
    every = un.profile("x", {"intraday_options": {"contracts": "all listed"}})
    assert every.feeds == un.ALL_FEEDS
    lean = un.profile(
        "x", {"intraday_options": {"contracts": "all listed", "feeds": ["trade", "quote"]}}
    )
    assert lean.feeds == ("Quote", "Trade")
    with pytest.raises(un.UniverseError, match="feeds"):
        un.profile("x", {"intraday_options": {"contracts": "all listed", "feeds": ["greeks"]}})


def test_a_bad_band_or_session_is_refused():
    with pytest.raises(un.UniverseError, match="std_devs"):
        un.profile("x", {"intraday_options": {"contracts": {"band": "std_dev"}}})
    with pytest.raises(un.UniverseError, match="session"):
        un.profile("x", {"intraday_options": {"session": "9:20 to 4", "contracts": "all"}})


def test_without_a_file_the_dashboard_names_get_the_close_snapshot(tmp_path):
    u = un.load(Config(data_dir=tmp_path, collector={"symbols": ["spy", "QQQ"]}))
    assert not u.from_file and u.symbols == ["SPY", "QQQ"]
    p = u.profile("SPY")
    assert p.eod_snapshot and p.option_candles and not p.records


def test_the_universe_doc_lists_every_instrument_under_its_profile():
    """docs/universe.md is the readable copy of config/universe.yaml; they must agree."""
    text = (REPO_ROOT / "docs" / "universe.md").read_text()
    u = shipped()
    for name in u.profiles:
        part = text.split(f"### `{name}`", 1)
        assert len(part) == 2, f"docs/universe.md has no section for {name}"
        section = re.split(r"\n### ", part[1], maxsplit=1)[0]
        listed = set(re.findall(r"`([/A-Z0-9.]+)`", section))
        assert {i.symbol for i in u.members(name)} <= listed, name

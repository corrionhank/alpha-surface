"""The collector service's schedule, its tasks and its loop (collector.service)."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from alphasurface.collector import service as sv
from alphasurface.collector import tasty
from alphasurface.collector.contracts import Contract
from alphasurface.config import Config

ET = "America/New_York"


def at(when: str) -> pd.Timestamp:
    return pd.Timestamp(when, tz=ET).tz_convert("UTC")


@pytest.fixture
def svc(tmp_path):
    config = Config(data_dir=tmp_path, collector={"symbols": ["SPY", "QQQ"]})
    return sv.Service(config)


def mark(svc, name: str, when: pd.Timestamp, ok: bool = True, **extra) -> None:
    svc.state.tasks[name] = {
        "at": when.isoformat(),
        "date": when.tz_convert(ET).strftime("%Y-%m-%d"),
        "ok": ok,
        **extra,
    }


def morning(svc, day: str = "2026-11-24") -> None:
    for name in ("plan", "metadata", "compact"):
        mark(svc, name, at(f"{day} 08:00"))


def test_chunks_keep_each_request_under_the_limit():
    assert sv.chunks({"a": 600, "b": 600, "c": 600, "d": 2000, "e": 10}, 1500) == [
        ["a", "b"],
        ["c"],
        ["d"],
        ["e"],
    ]


def test_schedule_through_a_trading_day(svc):
    assert svc.symbols == ["SPY", "QQQ"] and not svc.uni.from_file
    assert svc.due(at("2026-11-24 08:00")) == ["plan", "metadata", "compact"]
    morning(svc)
    assert svc.due(at("2026-11-24 08:00")) == []
    assert svc.backfill_open(at("2026-11-24 08:00"))
    assert not svc.backfill_open(at("2026-11-24 09:05"))  # the recorder subscribes from 09:10
    assert svc.due(at("2026-11-24 09:40")) == ["metrics"]  # every 15 minutes in the session
    assert not svc.backfill_open(at("2026-11-24 09:40"))
    mark(svc, "metrics", at("2026-11-24 09:40"))
    assert svc.due(at("2026-11-24 09:50")) == []
    assert svc.due(at("2026-11-24 09:56")) == ["metrics"]
    mark(svc, "metrics", at("2026-11-24 15:45"))
    assert svc.due(at("2026-11-24 15:51")) == ["eod"]  # the close snapshot walk from 15:50
    mark(svc, "eod", at("2026-11-24 15:51"), complete=False)  # a slice, more to walk
    assert svc.due(at("2026-11-24 15:53")) == ["eod"]
    mark(svc, "eod", at("2026-11-24 15:55"), complete=True)
    assert svc.due(at("2026-11-24 16:10")) == []
    assert svc.due(at("2026-11-24 16:31")) == ["metrics"]  # nightly, though one ran at 15:45
    svc.state.tasks["metrics_nightly"] = {"date": "2026-11-24"}
    mark(svc, "metrics", at("2026-11-24 16:31"))
    assert svc.due(at("2026-11-24 16:40")) == []
    assert svc.backfill_open(at("2026-11-24 16:40"))


def test_a_failed_nightly_pull_is_tried_again_and_nightly_only_has_no_session_pulls(tmp_path):
    config = Config(data_dir=tmp_path, collector={"symbols": ["SPY"], "metrics_minutes": 0})
    s = sv.Service(config)
    morning(s)
    assert s.due(at("2026-11-24 10:00")) == []  # metrics_minutes 0: nothing in the session
    mark(s, "metrics", at("2026-11-24 16:31"), ok=False)
    assert "metrics" not in s.due(at("2026-11-24 16:40"))
    assert "metrics" in s.due(at("2026-11-24 16:47"))


def test_early_close_moves_the_close_snapshot_and_holidays_have_none(svc):
    friday = svc.eod_time((at("2026-11-27 09:30"), at("2026-11-27 13:00")))
    assert friday == at("2026-11-27 12:50")
    assert svc.metrics_time((at("2026-11-27 09:30"), at("2026-11-27 13:00"))) == at(
        "2026-11-27 16:30"
    )
    morning(svc, "2026-11-26")
    assert svc.due(at("2026-11-26 15:55")) == []  # Thanksgiving


def test_probe_is_due_only_with_expired_months_and_not_again_for_a_month(tmp_path):
    config = Config(data_dir=tmp_path, collector={"backfill": {"expired_months": 6}})
    s = sv.Service(config)
    morning(s, "2026-11-28")
    assert s.due(at("2026-11-28 08:00")) == ["probe"]
    mark(s, "probe", at("2026-11-28 08:00"))  # ran and raised: no answer stored
    assert "probe" not in s.due(at("2026-12-10 08:00"))
    morning(s, "2026-12-29")
    assert s.due(at("2026-12-29 08:00")) == ["probe"]


def test_without_credentials_the_service_waits_and_says_why(svc, monkeypatch):
    monkeypatch.setattr(tasty, "problem", lambda: "TASTYTRADE_REFRESH_TOKEN is incomplete")
    assert svc.tick() == sv.NO_CREDENTIALS
    again = sv.Service(svc.config)
    assert again.state.service["activity"] == "waiting"
    assert "incomplete" in again.state.service["problem"]


def test_a_failing_task_is_logged_and_the_loop_goes_on(svc, monkeypatch):
    monkeypatch.setattr(tasty, "ready", lambda: True)
    svc.now = lambda: at("2026-11-24 08:00")

    def broken(now):
        raise RuntimeError("feed down")

    svc.tasks["plan"] = broken
    assert svc.tick() == 0.0
    task = sv.Service(svc.config).state.tasks["plan"]
    assert not task["ok"] and "feed down" in task["detail"]


def test_check_reads_the_heartbeat(tmp_path, monkeypatch):
    import sys

    from alphasurface.collector.history import State

    monkeypatch.setattr(sv, "load_config", lambda: Config(data_dir=tmp_path))
    monkeypatch.setattr(sys, "argv", ["service", "--check"])
    with pytest.raises(SystemExit) as never_ran:
        sv.main()
    state = State.at(Config(data_dir=tmp_path))
    state.service = {"heartbeat": pd.Timestamp.now(tz="UTC").isoformat()}
    state.save()
    with pytest.raises(SystemExit) as beating:
        sv.main()
    assert never_ran.value.code == 1 and beating.value.code == 0


def test_the_example_config_documents_the_defaults():
    import tomllib
    from dataclasses import asdict

    from alphasurface.collector.history import Settings
    from alphasurface.collector.recorder import Settings as RecorderSettings
    from alphasurface.config import CONFIG_DIR

    with (CONFIG_DIR / "config.example.toml").open("rb") as f:
        section = tomllib.load(f)["collector"]
    assert asdict(sv.Schedule.from_config(section)) == asdict(sv.Schedule())
    assert asdict(Settings.from_config(section)) == asdict(Settings())
    assert asdict(RecorderSettings.from_config(section)) == asdict(RecorderSettings())


def test_a_failed_daily_task_is_tried_again_after_a_while(svc):
    mark(svc, "plan", at("2026-11-24 09:00"), ok=False)  # e.g. credentials fixed at 10:00
    assert "plan" not in svc.due(at("2026-11-24 09:10"))
    assert "plan" in svc.due(at("2026-11-24 09:20"))
    mark(svc, "eod", at("2026-11-24 15:51"), ok=False)
    assert "eod" not in svc.due(at("2026-11-24 15:55"))
    assert "eod" in svc.due(at("2026-11-24 16:07"))


def test_the_shipped_universe_drives_the_service(tmp_path):
    from alphasurface.config import CONFIG_DIR, _read_yaml

    config = Config(data_dir=tmp_path, collection=_read_yaml(CONFIG_DIR / "universe.yaml"))
    s = sv.Service(config)
    assert len(s.symbols) == 74 and len(s.universe) == 71  # every instrument but the futures
    assert s.sched.metrics_minutes == 0 and s.sched.eod_at == "15:50"
    b = s.backfill.settings
    assert b.intraday == ("1m", "5m", "15m", "30m", "1h") and b.option_intraday == ("1m",)
    assert b.underlying_years == 30 and b.banded is False and b.future_intervals == ("1m", "1d")


def _contract(sym: str, expiry: str, k: float, kind: str = "call") -> Contract:
    root = sym
    streamer = f".{root}{pd.Timestamp(expiry):%y%m%d}{'C' if kind == 'call' else 'P'}{k:g}"
    return Contract(sym, root, expiry, k, kind, streamer, settlement="PM")


def test_the_close_snapshot_walks_every_contract_in_slices_and_skips_the_recorders(
    tmp_path, monkeypatch
):
    from alphasurface.collector import chains, feed

    config = Config(data_dir=tmp_path, collector={"symbols": ["SPY"], "chunk_contracts": 4})
    s = sv.Service(config)
    listed = [
        _contract("SPY", e, k, kind)
        for e in ("2026-11-30", "2026-12-18")
        for k in (100.0, 105.0, 110.0)
        for kind in ("call", "put")
    ]  # 12 contracts
    monkeypatch.setattr(s, "_contracts_today", lambda now: {"SPY": listed})
    held = listed[0].streamer
    folder = tmp_path / "collector"
    folder.mkdir()
    beat = pd.Timestamp("2026-11-30 15:50", tz=ET).tz_convert("UTC").isoformat()
    (folder / "recorder.json").write_text(json.dumps({"service": {"heartbeat": beat}}))
    (folder / "recorder-held.txt").write_text(f"date=2026-11-30\n{held}\n")
    quoted, stored = [], []
    monkeypatch.setattr(chains.TastytradeChains, "quote", lambda self, sym: (105.0, 104.0))

    def quote_contracts(self, symbol, contracts, spot, prev, wait=4.0):
        quoted.append([c[3] for c in contracts])
        return pd.DataFrame({"strike": [c[1] for c in contracts]})

    monkeypatch.setattr(chains.TastytradeChains, "quote_contracts", quote_contracts)
    monkeypatch.setattr(
        feed, "store_chain", lambda frame, source, config=None: stored.append(len(frame))
    )
    monkeypatch.setattr(sv, "EOD_SLICE", 0.0)  # one chunk a run
    # While the recorder holds the DXLink sessions the rest waits until 16:25.
    s.run("eod", at("2026-11-30 15:51"))
    assert not quoted and "after 16:25" in s.state.tasks["eod"]["detail"]
    assert "eod" not in s.due(at("2026-11-30 16:10")) and "eod" in s.due(at("2026-11-30 16:26"))
    s.run("eod", at("2026-11-30 16:26"))
    first = s.state.tasks["eod"]
    assert first["ok"] and not first["complete"] and len(quoted) == 1
    # A restart picks the walk up from its file.
    s2 = sv.Service(config)
    monkeypatch.setattr(s2, "_contracts_today", lambda now: {"SPY": listed})
    s2.run("eod", at("2026-11-30 16:28"))
    s2.run("eod", at("2026-11-30 16:30"))
    walk = json.loads((folder / "eod-walk.json").read_text())
    assert s2.state.tasks["eod"]["complete"] and walk["held_by_recorder"] == 1
    assert walk["contracts"] == 11 and sum(stored) == 11
    assert held not in {sym for chunk in quoted for sym in chunk}
    assert all(len(chunk) <= 4 for chunk in quoted)
    assert "eod" not in s2.due(at("2026-11-30 16:40"))


def test_a_silent_recorder_leaves_its_contracts_to_the_walk(tmp_path):
    folder = tmp_path / "collector"
    folder.mkdir()
    old = pd.Timestamp("2026-11-30 11:00", tz=ET).tz_convert("UTC").isoformat()
    (folder / "recorder.json").write_text(json.dumps({"service": {"heartbeat": old}}))
    (folder / "recorder-held.txt").write_text("date=2026-11-30\n.SPY261218C700\n")
    config = Config(data_dir=tmp_path)
    assert sv.held_by_recorder(config, "2026-11-30", at("2026-11-30 11:02")) == {".SPY261218C700"}
    assert sv.held_by_recorder(config, "2026-11-30", at("2026-11-30 15:50")) == set()
    assert sv.held_by_recorder(config, "2026-12-01", at("2026-11-30 11:02")) == set()


def test_futures_task_lists_contracts_and_queues_their_candles(tmp_path, monkeypatch):
    from alphasurface.storage import reference

    config = Config(
        data_dir=tmp_path,
        collection={
            "profiles": {
                "futures_1m": {"candles": ["1m", "1d"], "collection_time": "17:15 ET"},
                "index_only": {"intraday_options": None},
            },
            "instruments": {
                "futures": [{"symbol": "/ES", "type": "future", "profile": "futures_1m"}],
                "vol": [{"symbol": "VIX9D", "type": "index", "profile": "index_only"}],
            },
        },
    )
    s = sv.Service(config)
    assert s.due(at("2026-11-28 12:00"))[0] == "futures"  # first run: list them at once
    items = [
        {
            "symbol": "/ESZ6",
            "product-code": "ES",
            "streamer-symbol": "/ESZ26:XCME",
            "expiration-date": "2026-12-18",
            "notional-multiplier": "50.0",
            "tick-size": "0.25",
        },
        {
            "symbol": "/ESH7",
            "product-code": "ES",
            "streamer-symbol": "/ESH27:XCME",
            "expiration-date": "2027-03-19",
        },
    ]
    monkeypatch.setattr(tasty, "futures_raw", lambda roots: items)
    s.run("futures", at("2026-11-28 12:00"))
    jobs = {k: j for k, j in s.state.jobs.items() if j.kind == "future"}
    assert set(jobs) == {
        "/ES|1m|/ESZ26:XCME",
        "/ES|1d|/ESZ26:XCME",
        "/ES|1m|/ESH27:XCME",
        "/ES|1d|/ESH27:XCME",
    }
    meta = reference.read("future_contracts", config)
    assert len(meta) == 2 and meta["multiplier"].iloc[0] == 50.0 and meta["raw"].notna().all()
    assert "futures" not in s.due(at("2026-11-30 17:00"))  # waits for the session to end
    assert s.due(at("2026-11-30 17:16"))[0] == "futures"


def test_metadata_snapshots_every_instrument_and_the_membership(tmp_path, monkeypatch):
    from alphasurface.storage import reference

    config = Config(
        data_dir=tmp_path,
        collection={
            "as_of": "2026-11-28",
            "profiles": {
                "banded_1m": {
                    "intraday_options": {
                        "contracts": {"band": "std_dev", "std_devs": 2.1, "max_dte": 60}
                    },
                    "eod_full_chain_snapshot": True,
                },
                "index_only": {"intraday_options": None},
            },
            "instruments": {
                "tech": [{"symbol": "AAPL", "profile": "banded_1m"}],
                "vol": [{"symbol": "VIX9D", "type": "index", "profile": "index_only"}],
            },
        },
    )
    s = sv.Service(config)
    monkeypatch.setattr(
        tasty, "equities_raw", lambda syms: [{"symbol": "AAPL", "description": "Apple Inc."}]
    )
    s.run("metadata", at("2026-11-28 12:00"))
    assert "no record for VIX9D" in s.state.tasks["metadata"]["detail"]
    inst = reference.read("instruments", config).set_index("symbol")
    assert inst.loc["AAPL", "source"] == "tastytrade" and inst.loc["VIX9D", "source"] == "built-in"
    members = reference.read("universe_membership", config)
    assert list(members["symbol"]) == ["AAPL", "VIX9D"] and set(members["date"]) == {"2026-11-28"}
    assert set(members["profile"]) == {"banded_1m", "index_only"}


def test_the_collector_stays_off_dxlink_while_the_recorder_runs(svc, monkeypatch):
    closed = []
    monkeypatch.setattr(tasty, "ready", lambda: True)
    monkeypatch.setattr(tasty, "close_stream", lambda: closed.append(True) or True)
    morning(svc, "2026-11-30")
    assert svc.backfill_open(at("2026-11-30 08:59"))
    assert not svc.backfill_open(at("2026-11-30 09:00"))  # the recorder subscribes from 09:07
    assert not svc.backfill_open(at("2026-11-30 16:24"))
    assert svc.backfill_open(at("2026-11-30 16:25"))
    svc.now = lambda: at("2026-11-30 10:00")
    svc.tick()
    assert closed
    closed.clear()
    svc.now = lambda: at("2026-11-30 20:00")
    svc.tick()
    assert not closed

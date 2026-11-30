"""The inventory: per-instrument cells from the store, the jobs and the recorder (api.inventory),
and the recorder's and collector's session tables in the store (storage.writer)."""

from __future__ import annotations

import json

import pandas as pd
from fastapi.testclient import TestClient

from alphasurface.api import app as api
from alphasurface.api import data
from alphasurface.api import inventory as inv
from alphasurface.collector.history import Job, State
from alphasurface.config import Config
from alphasurface.storage import reference, schema, writer

UNIVERSE = {
    "as_of": "2026-11-28",
    "profiles": {
        "full_ticks": {
            "description": "Full chains",
            "intraday_options": {
                "session": "09:20-16:20 ET",
                "contracts": "all listed strikes and expirations",
                "one_minute_rows": True,
                "raw_ticks": True,
            },
            "eod_full_chain_snapshot": True,
            "option_contracts_metadata": "daily",
            "option_candles": "nightly",
        },
        "index_only": {"description": "Index values only", "intraday_options": None},
        "underlying_only": {"description": "Price data only", "intraday_options": None},
        "futures_1m": {
            "description": "Futures",
            "candles": ["1m", "1d"],
            "collection_time": "17:15 ET",
        },
    },
    "instruments": {
        "broad": [{"symbol": "SPY", "type": "etf", "profile": "full_ticks"}],
        "vol": [{"symbol": "VIX9D", "type": "index", "profile": "index_only"}],
        "semis": [{"symbol": "AMD", "profile": "underlying_only"}],
        "futures": [{"symbol": "/ES", "type": "future", "profile": "futures_1m"}],
    },
    "deferred": ["BTC"],
}


def candles(
    underlying: str, interval: str, days: list[str], symbol: str | None = None, **meta
) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ts": pd.to_datetime(days).tz_localize("America/New_York").tz_convert("UTC"),
            "symbol": symbol or underlying,
            "underlying": underlying,
            "expiry": meta.get("expiry"),
            "strike": meta.get("strike"),
            "kind": meta.get("kind"),
            "interval": interval,
            "open": 1.0,
            "high": 1.0,
            "low": 1.0,
            "close": 1.0,
            "volume": 1.0,
            "vwap": 1.0,
            "imp_volatility": 0.2,
            "open_interest": 1.0,
            "collected_at": pd.Timestamp("2026-11-28", tz="UTC"),
            "source": "tastytrade",
        }
    )


def store(tmp_path) -> Config:
    config = Config(data_dir=tmp_path, collection=UNIVERSE)
    writer.append_candles(candles("SPY", "1d", ["1995-02-13", "2026-11-27"]), config)
    writer.append_candles(candles("AAPL", "1d", ["2020-01-02"]), config)  # left the universe
    writer.append_candles(  # option data from before AMD moved to price data only
        candles(
            "AMD",
            "1d",
            ["2026-11-27"],
            ".AMD261218C200",
            expiry="2026-12-18",
            strike=200.0,
            kind="call",
        ),
        config,
    )
    writer.append_candles(
        candles(
            "SPY",
            "1d",
            ["2026-11-27"],
            ".SPY261218C700",
            expiry="2026-12-18",
            strike=700.0,
            kind="call",
        ),
        config,
    )
    writer.append_candles(
        candles(
            "/ES", "1m", ["2026-11-27 10:00"], "/ESZ26:XCME", expiry="2026-12-18", kind="future"
        ),
        config,
    )
    state = State.at(config)
    state.jobs = {
        "SPY|1d|underlying": Job(
            "SPY|1d|underlying", "SPY", "underlying", status="done", through="2026-11-27", rows=2
        ),
        "SPY|1m|underlying": Job("SPY|1m|underlying", "SPY", "underlying"),
        "SPY|1d|2026-12-18": Job(
            "SPY|1d|2026-12-18",
            "SPY",
            "listed",
            expiry="2026-12-18",
            status="done",
            through="2026-11-27",
        ),
        "SPY|1d|2027-01-15": Job("SPY|1d|2027-01-15", "SPY", "listed", expiry="2027-01-15"),
    }
    state.tasks = {"unserved": {"metrics": ["VIX9D"], "metadata": ["VIX9D"]}}
    state.save()
    (tmp_path / "collector" / "recorder.json").write_text(
        json.dumps(
            {
                "service": {"activity": "waiting until 09:10 ET"},
                "settings": {
                    "sessions": 3,
                    "subscriptions_per_session": 24000,
                    "count": "event",
                    "capacity": 72000,
                    "reserve": 0.1,
                },
                "plan": {
                    "for": "2026-11-30",
                    "listed": 12776,
                    "tiers": {"full_ticks_core": 5000, "full_ticks_rest": 7776},
                    "event": {
                        "capacity_contracts": 18000,
                        "held": 5000,
                        "by_tier": {"full_ticks_core": 5000},
                        "short": {},
                        "ramp_minutes": 10,
                    },
                    "symbol": {
                        "capacity_contracts": 72000,
                        "held": 12776,
                        "by_tier": {},
                        "short": {},
                        "ramp_minutes": 34,
                    },
                },
            }
        )
    )
    return config


def test_cells_say_what_is_stored_still_to_collect_or_not_served(tmp_path):
    config = store(tmp_path)
    out = inv.inventory(config)
    rows = {r["symbol"]: r["cells"] for r in out["instruments"]}
    spy, vix9d, es = rows["SPY"], rows["VIX9D"], rows["/ES"]
    assert spy["1d"]["status"] == "collected" and spy["1d"]["label"] == "1995"
    assert spy["1m"]["status"] == "pending"
    assert (
        spy["option_candles"]["status"] == "partial"
        and "1 of 2 expiry jobs" in spy["option_candles"]["detail"]
    )
    assert spy["quotes_1m"]["status"] == spy["ticks"]["status"] == "pending"
    assert vix9d["metrics"]["status"] == "unserved" and vix9d["option_candles"]["status"] == "na"
    assert vix9d["metadata"]["status"] == "unserved"
    assert (
        es["1m"]["status"] == "collected"
        and es["5m"]["status"] == "na"
        and es["1d"]["status"] == "pending"
    )
    amd = rows["AMD"]
    assert (
        amd["option_candles"]["status"] == "kept"
        and "no longer collected" in amd["option_candles"]["detail"]
    )
    assert amd["eod"]["status"] == amd["quotes_1m"]["status"] == "na"
    assert out["counts"]["instruments"] == 4 and out["counts"]["by_profile"]["full_ticks"] == 1
    assert [f["symbol"] for f in out["former"]] == ["AAPL"]
    assert out["recorder"]["plan"]["event"]["held"] == 5000
    assert {p["name"] for p in out["profiles"]} == {
        "full_ticks",
        "index_only",
        "underlying_only",
        "futures_1m",
    }
    assert out["statuses"]["1d"] == {"collected": 1, "pending": 3}
    spans = {(s["symbol"], s["dataset"]): s for s in out["spans"]}
    assert spans[("SPY", "1d")]["first"].startswith("1995-02-13")
    assert spans[("SPY", "option_1d")]["contracts"] == 1
    assert spans[("/ES", "1m")]["contracts"] == 1  # futures count their contracts
    assert ("AAPL", "1d") not in spans  # left the universe: under former, not on the timeline
    assert [d["key"] for d in out["span_datasets"]][:2] == ["1d", "1h"]
    # Implied vol and Greeks: the name's own on its candles, each contract's on the option
    # candles, the recorder's Greeks from its minute rows.
    assert spy["iv"]["status"] == "collected" and spy["iv"]["label"] == "1995"
    assert spy["option_iv"]["status"] == "partial" and "1 contracts" in spy["option_iv"]["detail"]
    assert spy["greeks"]["status"] == "pending"
    assert amd["option_iv"]["status"] == "kept" and amd["greeks"]["status"] == "na"
    assert es["iv"]["status"] == es["option_iv"]["status"] == "na"
    assert spans[("SPY", "option_iv_1d")]["contracts"] == 1 and ("SPY", "greeks_1m") not in spans
    groups = {d["key"]: d["group"] for d in out["span_datasets"]}
    assert groups["greeks_1m"] == groups["option_iv_1d"] == "Implied vol and Greeks"
    sources = {g["key"]: g for g in out["greek_sources"]}
    assert sources["option_iv_1d"]["rows"] == 2 and sources["option_iv_1d"]["names"] == 2
    assert sources["iv_1d"]["first"].startswith("1995-02-13") and "rows" not in sources["greeks_1m"]
    tables = {t["table"]: t for t in out["tables"]}
    assert tables["candles"]["rows"] == 6 and tables["option_quotes_1m"]["files"] == 0
    assert out["statuses"]["option_candles"] == {"partial": 1, "na": 2, "kept": 1}


def test_the_route_serves_the_inventory(tmp_path, monkeypatch):
    config = store(tmp_path)
    monkeypatch.setattr(data, "config", config)
    inv._cache.clear()
    body = TestClient(api.app).get("/api/inventory").json()
    assert body["as_of"] == "2026-11-28" and len(body["instruments"]) == 4
    assert body["datasets"][0]["key"] == "1d"


def test_session_tables_are_written_per_name_and_day_and_merged_once_the_day_is_over(tmp_path):
    config = Config(data_dir=tmp_path)
    for minute in ("10:00", "10:01"):
        frame = pd.DataFrame(
            {
                "ts": [
                    pd.Timestamp(f"2026-11-30 {minute}", tz="America/New_York").tz_convert("UTC")
                ],
                "underlying": ["SPY"],
                "symbol": [".SPY261218C700"],
                "bid": [1.0],
            }
        ).reindex(columns=schema.QUOTE_1M_COLUMNS)
        writer.append_session(frame, "option_quotes_1m", config, "SPY", "2026-11-30")
    folder = writer.session_folder(config, "option_quotes_1m", "SPY", "2026-11-30")
    assert len(list(folder.glob("*.parquet"))) == 2
    cov = inv.session_coverage(config, "option_quotes_1m")
    assert cov["SPY"]["rows"] == 2 and cov["SPY"]["days"] == 1
    # Greeks: rows whose iv is set, read from the footers. One more minute with them solved.
    solved = frame.assign(iv=0.25, delta=0.5, greeks_from="quotes")
    solved["ts"] = pd.Timestamp("2026-11-30 10:02", tz="America/New_York").tz_convert("UTC")
    writer.append_session(solved, "option_quotes_1m", config, "SPY", "2026-11-30")
    cov = inv.session_coverage(config, "option_quotes_1m", filled="iv")
    assert cov["SPY"]["rows"] == 3 and cov["SPY"]["filled"] == {
        "rows": 1,
        "days": 1,
        "first": "2026-11-30",
        "last": "2026-11-30",
    }
    conn = schema.connect(config, persistent=False)
    assert conn.sql("SELECT count(*) FROM option_quotes_1m").fetchone()[0] == 3
    assert conn.sql("SELECT count(*) FROM option_ticks").fetchone()[0] == 0  # typed and empty
    done = writer.compact(config, pd.Timestamp("2026-11-30").date())  # still today: left alone
    assert done["option_quotes_1m"] == 0
    done = writer.compact(config, pd.Timestamp("2026-12-01").date())
    assert done["option_quotes_1m"] == 3 and len(list(folder.glob("*.parquet"))) == 1
    assert (
        schema.connect(config, persistent=False)
        .sql("SELECT count(*) FROM option_quotes_1m")
        .fetchone()[0]
        == 3
    )
    merged = inv.session_coverage(config, "option_quotes_1m", filled="iv")
    assert merged["SPY"]["filled"]["rows"] == 1  # the count survives the merge


def test_contract_lists_are_reference_tables(tmp_path):
    from alphasurface.collector.contracts import Contract, frame

    config = Config(data_dir=tmp_path)
    at = pd.Timestamp("2026-11-30 05:05", tz="UTC")
    listed = [
        Contract("SPX", r, "2026-12-18", 7000.0, "call", f".{r}261218C7000")
        for r in ("SPX", "SPXW")
    ]
    reference.append(frame(listed, at), "option_contracts", config)
    assert inv.latest_counts(config, "option_contracts", "underlying") == {"SPX": 2}

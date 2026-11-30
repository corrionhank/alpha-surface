"""The HTTP API, on a temporary store with no provider reachable (api.app, api.data)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from alphasurface.api import app as api
from alphasurface.api import data
from alphasurface.collector import feed, tasty
from alphasurface.collector.chains import SyntheticChains
from alphasurface.collector.history import Job, State
from alphasurface.config import Config
from alphasurface.storage import reference, writer

CACHED = (
    "closes",
    "bars",
    "quotes",
    "metrics",
    "term",
    "iv_history",
    "_rate",
    "expiries",
    "chain",
    "store_stats",
)


def bars(symbol: str, level: float, vol: float, n: int = 400) -> pd.DataFrame:
    rng = np.random.default_rng(len(symbol))
    days = pd.bdate_range(end=pd.Timestamp.now(tz="America/New_York").normalize(), periods=n)
    close = level * np.exp(np.cumsum(rng.normal(0, vol / math.sqrt(252), n)))
    return pd.DataFrame(
        {
            "ts": days.tz_convert("UTC"),
            "symbol": symbol,
            "interval": "1d",
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": 1,
        }
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    config = Config(data_dir=tmp_path, symbols={"indices": {"equities": ["SPY"]}})
    monkeypatch.setattr(data, "config", config)
    monkeypatch.setattr(data, "_conn", None)
    for name in CACHED:
        getattr(data, name).cache_clear()
    writer.write_ohlcv(pd.concat([bars("SPY", 600, 0.15), bars("AAPL", 230, 0.25)]), config)
    writer.write_ohlcv(bars("^VIX", 18, 0.8), config)
    now = pd.Timestamp.now(tz="UTC")
    reference.append(
        pd.DataFrame(
            [
                {
                    "collected_at": now,
                    "source": "tastytrade",
                    "symbol": "AAPL",
                    "ivx": 0.40,
                    "iv30": 0.40,
                    "iv_rank": 0.85,
                    "iv_percentile": 0.9,
                    "hv30": 0.2,
                    "earnings_date": pd.Timestamp.now(tz="America/New_York")
                    .normalize()
                    .tz_localize(None)
                    + pd.Timedelta(days=20),  # the app counts days from New York's date
                }
            ]
        ),
        "market_metrics",
        config,
    )
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    reference.append(
        pd.DataFrame(
            {
                "collected_at": now,
                "source": "tastytrade",
                "symbol": "AAPL",
                "expiry": [
                    (today + pd.Timedelta(days=d)).strftime("%Y-%m-%d") for d in (7, 21, 35, 90)
                ],
                "iv": [0.45, 0.55, 0.47, 0.36],
            }
        ),
        "iv_term",
        config,
    )
    monkeypatch.setattr(data, "source", lambda: "synthetic")
    yield TestClient(api.app)


def test_health_and_status(client, monkeypatch):
    assert client.get("/healthz").text == "ok\n"
    monkeypatch.setattr(tasty, "problem", lambda: "TASTYTRADE_REFRESH_TOKEN is incomplete")
    s = client.get("/api/status").json()
    assert s["tastytrade"]["problem"].startswith("TASTYTRADE_REFRESH_TOKEN")
    assert not s["tastytrade"]["connected"] and s["chain_source"] == "synthetic"


def test_screen_reads_metrics_or_the_vol_index(client):
    r = client.get("/api/screen?symbols=SPY,AAPL,ZZZZ")
    assert r.status_code == 200
    rows = {row["symbol"]: row for row in json.loads(r.text)["rows"]}
    assert rows["SPY"]["iv_source"].startswith("VIX close") and rows["SPY"]["iv"] > 0
    assert rows["SPY"]["iv_front"] is None or rows["SPY"]["iv_front"] > 0
    aapl = rows["AAPL"]
    assert aapl["iv_source"] == "tastytrade IVx" and aapl["iv"] == 0.40
    assert aapl["verdict"] in ("Expensive", "Leaning rich") and aapl["earnings_days"] == 20
    assert [s["key"] for s in aapl["signals"]] == ["iv_rank", "vrp", "move", "term"]
    assert rows["ZZZZ"]["known"] == 0 and rows["ZZZZ"]["iv"] is None


def test_the_screen_reads_at_one_week_30_days_or_90_days(client):
    week = client.get("/api/screen?symbols=AAPL&tenor=7").json()
    assert (week["tenor"], week["sessions"], week["term_days"]) == (7, 5, [7, 30])
    aapl = week["rows"][0]
    # The fixture's curve lists 7 days out at 45%: the week's IV is read off it, not IVx.
    assert aapl["iv"] == pytest.approx(0.45) and aapl["iv_source"] == (
        "tastytrade term, 7-day interpolated"
    )
    assert aapl["iv_rank"] == 0.85  # the 30-day 52-week rank: the only year-long one
    assert aapl["tenor"] == 7 and aapl["sessions"] == 5
    quarter = client.get("/api/screen?symbols=AAPL&tenor=90").json()["rows"][0]
    assert quarter["iv"] == pytest.approx(0.36) and quarter["term_days"] == [90, 180]
    assert client.get("/api/screen?symbols=AAPL").json()["rows"][0]["iv"] == 0.40
    assert client.get("/api/screen?tenor=5").status_code == 400


def test_symbol_page_term_and_history(client):
    d = client.get("/api/symbol/aapl").json()
    assert d["symbol"] == "AAPL" and len(d["term"]) == 4
    assert [t["flag"] for t in d["term"]] == ["", "rich", "", ""]
    assert d["history"][-1]["rv"] > 0 and d["history"][-1]["iv"] == 0.40
    assert client.get("/api/symbol/not a symbol!!").status_code == 400


def test_history_serves_every_stored_bar_on_one_schema(client):
    d = client.get("/api/history/aapl").json()
    assert d["symbol"] == "AAPL" and d["interval"] == "1d"
    assert d["count"] == len(d["rows"]) >= 200
    assert set(d["rows"][-1]) == {"date", "open", "high", "low", "close", "volume", "rv", "iv"}
    assert d["rows"][0]["rv"] is None and d["rows"][-1]["rv"] > 0 and d["rows"][-1]["iv"] == 0.40
    assert d["first"] == d["rows"][0]["date"] < d["last"] == d["rows"][-1]["date"]
    assert client.get("/api/history/NOPE").status_code == 404
    spy = client.get("/api/history/spy", headers={"Accept-Encoding": "gzip"})
    assert spy.headers.get("content-encoding") == "gzip" and len(spy.json()["rows"]) >= 300


def test_chain_flags_contracts_live_then_from_the_store(client, monkeypatch):
    expiry = SyntheticChains().expirations("SPY")[2]
    d = client.get(f"/api/symbol/SPY/chain?expiry={expiry}").json()
    assert d["source"] == "synthetic" and not d["stored"]
    assert d["summary"]["fitted"] and d["summary"]["atm_iv"] > 0 and d["summary"]["straddle"] > 0
    row = next(r for r in d["rows"] if r["call"] and r["put"])
    assert {"iv", "fit_iv", "vs_smile", "vs_rv", "flag", "otm"} <= set(row["call"])

    stored = SyntheticChains().chain("SPY", [expiry])
    writer.append_chain(stored, "tastytrade", data.config)
    data.chain.cache_clear()
    data._conn = None
    monkeypatch.setattr(feed, "chain", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    d = client.get(f"/api/symbol/SPY/chain?expiry={expiry}").json()
    assert d["stored"] and d["source"] == "tastytrade" and len(d["rows"]) > 20
    assert client.get("/api/symbol/SPY/chain?expiry=2020-01-17").status_code == 404
    assert client.get("/api/symbol/SPY/chain?expiry=soon").status_code == 422


def test_collector_reports_jobs_and_the_store(client):
    state = State.at(data.config)
    state.jobs["SPY|1d|underlying"] = Job(
        "SPY|1d|underlying", "SPY", "underlying", status="done", through="2026-11-25", rows=5000
    )
    state.jobs["SPY|1d|2026-12-18"] = Job(
        "SPY|1d|2026-12-18", "SPY", "listed", expiry="2026-12-18", error="TimeoutError"
    )
    state.service = {"activity": "backfill"}
    state.save()
    d = client.get("/api/collector").json()
    assert d["state"]["summary"]["jobs"] == 2 and d["state"]["symbols"]["SPY"]["finished"] == 1
    assert d["state"]["failed"][0]["key"] == "SPY|1d|2026-12-18"
    tables = {t["table"]: t for t in d["store"]}
    # Sizes only: the page polls every 15 s; rows and spans are the Inventory's, cached.
    assert tables["market_metrics"]["files"] == 1 and tables["candles"]["files"] == 0
    assert "rows" not in tables["market_metrics"]
    groups = {g["label"]: g for g in d["state"]["jobs"]}
    assert (
        groups["Option daily candles"]["pending"] == groups["Option daily candles"]["retrying"] == 1
    )
    assert groups["Underlying candles, 1m to 1d"]["done"] == 1


def test_the_built_dashboard_is_served_with_a_client_side_fallback(client, tmp_path, monkeypatch):
    monkeypatch.setattr(api, "WEB", tmp_path / "missing")
    assert client.get("/screen").status_code == 503
    web = tmp_path / "dist"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<html>app</html>")
    (web / "assets" / "app.js").write_text("js")
    monkeypatch.setattr(api, "WEB", web)
    assert client.get("/symbol/SPY").text == "<html>app</html>"
    assert client.get("/assets/app.js").text == "js"
    assert client.get("/../../etc/passwd").text == "<html>app</html>"
    assert client.get("/api/nothing").status_code == 404


def test_old_tastytrade_numbers_are_set_aside_not_scored(client):
    """tastytrade down for weeks: its last IVx must not read as today's."""
    old = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=20)
    today = pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
    for sym in ("SPY", "MSFT"):
        reference.append(
            pd.DataFrame(
                [
                    {
                        "collected_at": old,
                        "source": "tastytrade",
                        "symbol": sym,
                        "ivx": 0.5,
                        "iv_rank": 0.9,
                        "hv30": 0.3,
                    }
                ]
            ),
            "market_metrics",
            data.config,
        )
        reference.append(
            pd.DataFrame(
                {
                    "collected_at": old,
                    "source": "tastytrade",
                    "symbol": sym,
                    "expiry": [
                        (today + pd.Timedelta(days=d)).strftime("%Y-%m-%d") for d in (10, 40)
                    ],
                    "iv": [0.6, 0.4],
                }
            ),
            "iv_term",
            data.config,
        )
    writer.write_ohlcv(bars("MSFT", 500, 0.2), data.config)
    rows = {r["symbol"]: r for r in client.get("/api/screen?symbols=SPY,MSFT").json()["rows"]}
    assert rows["SPY"]["iv_source"].startswith("VIX close")  # the fresh index stands in
    assert rows["MSFT"]["iv"] is None and rows["MSFT"]["iv_rank"] is None
    assert "stale since" in rows["MSFT"]["iv_source"] and rows["MSFT"]["hv30"] is None
    assert rows["MSFT"]["iv_front"] is None  # its old per-expiry IV is not the term structure
    assert rows["MSFT"]["known"] == 0


def test_the_collection_day_follows_the_new_york_calendar(tmp_path, monkeypatch):
    import yaml

    raw = yaml.safe_load((Path(__file__).parents[1] / "config" / "universe.yaml").read_text())
    monkeypatch.setattr(data, "config", Config(data_dir=tmp_path, collection=raw))

    def utc(s: str) -> pd.Timestamp:
        return pd.Timestamp(s, tz="UTC")

    d = data.day_schedule(utc("2026-11-30 12:00"))  # a Monday, before the open
    assert d["date"] == "2026-11-30" and d["today"]
    assert (d["open"], d["close"]) == (utc("2026-11-30 14:30"), utc("2026-11-30 21:00"))
    assert (d["record_start"], d["record_end"]) == (
        utc("2026-11-30 14:20"),
        utc("2026-11-30 21:20"),
    )
    assert d["ramp"] < d["record_start"] and d["eod"] == utc("2026-11-30 20:50")
    assert d["metrics"] == utc("2026-11-30 21:30") and d["futures"] == utc("2026-11-30 22:15")
    assert d["collector_off"] == [utc("2026-11-30 14:00"), utc("2026-11-30 21:25")]
    assert d["backfill"] == [
        [utc("2026-11-30 05:00"), utc("2026-11-30 14:00")],
        [utc("2026-11-30 21:25"), utc("2026-12-01 05:00")],
    ]
    sunday = data.day_schedule(utc("2026-11-29 12:00"))
    assert sunday["date"] == "2026-11-30" and not sunday["today"]
    early = data.day_schedule(utc("2026-11-27 12:00"))  # the day after Thanksgiving, out at 13:00
    assert early["close"] == utc("2026-11-27 18:00")
    assert early["record_end"] == utc("2026-11-27 18:20") and early["eod"] == utc(
        "2026-11-27 17:50"
    )

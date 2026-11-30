"""One name's archive for the Charts page (api.archive): the catalog, candles with the latest
copy of each winning, a day's chain from candles, snapshot or minute rows, implied vol, and the
routes' input checks."""

from __future__ import annotations

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from alphasurface.api import app as api
from alphasurface.api import archive, data
from alphasurface.config import Config
from alphasurface.storage import reference, schema, writer

NY = "America/New_York"


def bar(ts, symbol="SPY", interval="1d", close=100.0, collected="2026-11-28", **meta):
    return {
        "ts": pd.Timestamp(ts, tz=NY).tz_convert("UTC"),
        "symbol": symbol,
        "underlying": "SPY",
        "expiry": meta.get("expiry"),
        "strike": meta.get("strike"),
        "kind": meta.get("kind"),
        "interval": interval,
        "open": close - 1,
        "high": close + 1,
        "low": close - 2,
        "close": close,
        "volume": meta.get("volume", 1000.0),
        "vwap": close,
        "imp_volatility": meta.get("iv", 0.2),
        "open_interest": meta.get("oi"),
        "collected_at": pd.Timestamp(collected, tz="UTC"),
        "source": "tastytrade",
    }


@pytest.fixture
def store(tmp_path):
    config = Config(data_dir=tmp_path)
    call = {"expiry": "2026-12-18", "strike": 700.0, "kind": "call", "oi": 1500.0, "iv": 0.25}
    put = {"expiry": "2026-12-18", "strike": 700.0, "kind": "put", "oi": 900.0, "iv": 0.27}
    near = {"expiry": "2026-11-30", "strike": 690.0, "kind": "call", "oi": 10.0, "iv": 0.3}
    writer.append_candles(
        pd.DataFrame(
            [
                bar("2026-11-25", close=700.0),
                bar("2026-11-27", close=710.0),
                bar("2026-11-27 10:00", interval="1m", close=709.0),
                bar("2026-11-27", symbol=".SPY261218C700", close=12.0, **call),
                bar("2026-11-27", symbol=".SPY261218P700", close=3.0, **put),
                bar("2026-11-27", symbol=".SPY261130C690", close=20.0, **near),
                bar("2026-11-27 10:00", symbol=".SPY261218C700", interval="1m", close=11.5, **call),
            ]
        ),
        config,
    )
    # A top-up stores the 27th again with the session's final close: the later copy wins.
    writer.append_candles(
        pd.DataFrame([bar("2026-11-27", close=728.32, collected="2026-11-29")]), config
    )
    at = pd.Timestamp("2026-11-27 15:50", tz=NY).tz_convert("UTC")
    writer.append_chain(
        pd.DataFrame(
            {
                "ts": at,
                "symbol": "SPY",
                "expiry": "2026-12-18",
                "strike": [700.0, 700.0],
                "kind": ["call", "put"],
                "bid": [11.9, 2.9],
                "ask": [12.1, 3.1],
                "last": [12.0, 3.0],
                "volume": [100.0, 50.0],
                "open_interest": [1500.0, 900.0],
                "underlying": 709.5,
            }
        ),
        "tastytrade",
        config,
    )
    night = pd.Timestamp("2026-11-27 21:30", tz="UTC")
    reference.append(
        pd.DataFrame(
            [
                {
                    "collected_at": night,
                    "source": "tastytrade",
                    "symbol": "SPY",
                    "ivx": 0.237,
                    "iv_rank": 0.53,
                    "iv_percentile": 0.9,
                    "hv30": 0.31,
                }
            ]
        ),
        "market_metrics",
        config,
    )
    reference.append(
        pd.DataFrame(
            {
                "collected_at": night,
                "source": "tastytrade",
                "symbol": "SPY",
                "expiry": ["2026-12-18", "2027-03-19"],
                "iv": [0.24, 0.22],
            }
        ),
        "iv_term",
        config,
    )
    rows = []
    for minute, bid in (("10:00", 11.0), ("10:01", 11.2)):
        rows.append(
            {
                "ts": pd.Timestamp(f"2026-11-30 {minute}", tz=NY).tz_convert("UTC"),
                "underlying": "SPY",
                "symbol": ".SPY261218C700",
                "expiry": "2026-12-18",
                "strike": 700.0,
                "kind": "call",
                "bid": bid,
                "ask": bid + 0.2,
                "iv": 0.25,
                "delta": 0.52,
                "underlying_price": 712.0,
                "greeks_from": "quotes",
            }
        )
    writer.append_session(
        pd.DataFrame(rows).reindex(columns=schema.QUOTE_1M_COLUMNS),
        "option_quotes_1m",
        config,
        "SPY",
        "2026-11-30",
    )
    archive._cache.clear()
    return config


def test_the_catalog_lists_every_dataset_with_its_reach(store):
    c = archive.catalog(store, "SPY")
    prices = {p["interval"]: p for p in c["prices"]}
    assert prices["1d"]["rows"] == 2  # the 27th stored twice counts once
    assert prices["1d"]["first"].startswith("2026-11-25") and prices["1m"]["rows"] == 1
    options = {o["interval"]: o for o in c["options"]}
    assert options["1d"]["contracts"] == 3 and options["1m"]["contracts"] == 1
    assert [e["expiry"] for e in c["expiries"]] == ["2026-11-30", "2026-12-18"]
    assert c["iv"][0]["interval"] == "1d" and c["iv"][0]["rows"] == 2
    assert c["snapshots"]["days"] == 1 and c["minutes"]["rows"] == 2
    assert c["metrics"]["days"] == 1 and c["term"]["rows"] == 2 and not c["empty"]
    assert archive.catalog(store, "NOPE")["empty"]


def test_candles_keep_the_latest_copy_and_read_a_window_or_a_contract(store):
    daily = archive.candles(store, "SPY", "1d")
    assert [r["c"] for r in daily["rows"]] == [700.0, 728.32]
    one = archive.candles(store, "SPY", "1d", start="2026-11-27", end="2026-11-27")
    assert [r["c"] for r in one["rows"]] == [728.32]
    c = archive.candles(store, "SPY", "1d", contract=".SPY261218C700")
    assert c["kind"] == "call" and c["strike"] == 700.0 and c["rows"][0]["oi"] == 1500.0
    assert c["rows"][0]["iv"] == pytest.approx(0.25)
    with pytest.raises(ValueError):
        archive.candles(store, "SPY", "2m")


def test_a_days_chain_from_candles_the_snapshot_or_the_minute_rows(store):
    ch = archive.chain(store, "SPY")
    assert ch["date"] == "2026-11-27" and ch["expiry"] == "2026-11-30"  # nearest from the day
    assert [e["expiry"] for e in ch["expiries"]] == ["2026-11-30", "2026-12-18"]
    assert ch["spot"] == 728.32  # the day's close, latest copy
    dec = archive.chain(store, "SPY", "2026-11-27", "2026-12-18")
    row = dec["rows"][0]
    assert row["strike"] == 700.0 and row["call"]["close"] == 12.0 and row["put"]["oi"] == 900.0
    assert row["call"]["symbol"] == ".SPY261218C700"
    snap = archive.chain(store, "SPY", source="snapshot")
    assert snap["date"] == "2026-11-27" and snap["spot"] == 709.5
    assert snap["rows"][0]["call"]["bid"] == 11.9
    minute = archive.chain(store, "SPY", source="minute", minute="10:00")
    assert minute["date"] == "2026-11-30" and minute["minute"] == "10:00"
    assert minute["rows"][0]["call"]["bid"] == 11.0 and minute["rows"][0]["call"]["delta"] == 0.52
    later = archive.chain(store, "SPY", source="minute", minute="15:00")
    assert later["rows"][0]["call"]["bid"] == 11.2  # the last row before the minute asked
    assert ch["dates"]["candles"] == ["2026-11-27"] and ch["dates"]["minute"] == ["2026-11-30"]


def test_implied_vol_metrics_and_the_term(store):
    v = archive.vol(store, "SPY")
    by = {r["date"]: r for r in v["rows"]}
    assert by["2026-11-27"]["iv"] == pytest.approx(0.2) and by["2026-11-27"]["ivx"] == 0.237
    assert by["2026-11-27"]["iv_rank"] == 0.53
    assert v["term"]["date"] == "2026-11-27" and [p["dte"] for p in v["term"]["points"]] == [
        21,
        112,
    ]


def test_minute_rows_of_one_contract(store):
    m = archive.minutes(store, "SPY", "2026-11-30", ".SPY261218C700")
    assert [r["bid"] for r in m["rows"]] == [11.0, 11.2] and m["rows"][0]["greeks_from"] == "quotes"
    assert archive.minutes(store, "SPY", "2026-12-01", ".SPY261218C700")["rows"] == []


def test_the_routes_check_their_inputs(store, monkeypatch):
    monkeypatch.setattr(data, "config", store)
    client = TestClient(api.app)
    assert client.get("/api/archive/spy").json()["prices"][0]["interval"] == "1d"
    assert len(client.get("/api/archive/SPY/candles?interval=1m").json()["rows"]) == 1
    assert client.get("/api/archive/SPY/chain?expiry=2026-12-18").json()["rows"]
    assert client.get("/api/archive/SPY/vol").json()["term"]["points"]
    assert client.get("/api/archive/SPY/minutes?date=2026-11-30&contract=.SPY261218C700").json()[
        "rows"
    ]
    assert client.get("/api/archive/SPY/candles?interval=2m").status_code == 400
    assert client.get("/api/archive/SPY/candles?contract=x;drop").status_code == 400
    assert client.get("/api/archive/SPY/chain?date=yesterday").status_code == 400
    assert client.get("/api/archive/SPY/chain?source=rumor").status_code == 400
    assert client.get("/api/archive/SPY/candles?start=notatime").status_code == 400


def test_a_futures_root_travels_with_an_underscore(tmp_path, monkeypatch):
    config = Config(data_dir=tmp_path)
    row = bar("2026-11-27", symbol="/ESZ26:XCME", close=6800.0, expiry="2026-12-18", kind="future")
    row["underlying"] = "/ES"
    writer.append_candles(pd.DataFrame([row]), config)
    archive._cache.clear()
    monkeypatch.setattr(data, "config", config)
    body = TestClient(api.app).get("/api/archive/_ES").json()
    assert body["symbol"] == "/ES" and body["futures"][0]["symbol"] == "/ESZ26:XCME"
    bars = TestClient(api.app).get("/api/archive/_ES/candles?contract=/ESZ26:XCME").json()
    assert bars["rows"][0]["c"] == 6800.0

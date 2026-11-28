"""Position books: symbols parse to the right instrument, broker files and tastytrade positions
become clean rows, bad rows are reported rather than stored, and no account number survives."""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from alphasurface.config import load_config
from alphasurface.present import book


def test_symbols_imply_the_instrument():
    occ = book.parse_symbol("AAPL  261120C00252500")
    assert occ | {} == {
        "kind": "option",
        "symbol": "AAPL",
        "expiry": "2026-11-20",
        "right": "call",
        "strike": 252.5,
        "contract": "AAPL  261120C00252500",
    }
    assert book.parse_symbol(".SPY261218P560")["strike"] == 560.0
    assert book.parse_symbol("/ESZ6") == {"kind": "future", "symbol": "/ES", "contract": "/ESZ6"}
    fo = book.parse_symbol("./ESZ6 EW4X6 261120P5800")
    assert (fo["kind"], fo["symbol"], fo["expiry"], fo["strike"]) == (
        "future_option",
        "/ES",
        "2026-11-20",
        5800.0,
    )
    assert book.parse_symbol("btc/usd") == {"symbol": "BTC-USD"}


def test_csv_with_broker_headers():
    text = (
        "Symbol,Type,Quantity,Exp Date,Strike Price,Call/Put,Avg Price\n"
        "MSFT,Equity,50,,,,400\n"
        "SPY,Equity Option,-2,12/18/2026,560,P,4.10\n"
        "AAPL  261120C00250000,,3,,,,\n"
        "/MESZ6,,1,,,,\n"
        "QQQ,Equity Option,1,,,,\n"
    )
    frame, problems = book.parse_csv(text)
    assert list(frame["kind"]) == ["stock", "option", "option", "future"]
    spy = frame.iloc[1]
    assert (spy["qty"], spy["expiry"], spy["right"], spy["multiplier"]) == (
        -2,
        "2026-12-18",
        "put",
        100,
    )
    assert frame.iloc[3]["multiplier"] == 5 and frame.iloc[3]["symbol"] == "/MES"
    assert len(problems) == 1 and "QQQ" in problems[0]
    assert set(frame["source"]) == {"csv"}


def test_bonds_take_percent_or_decimal():
    frame, problems = book.normalize(
        [
            {
                "kind": "bond",
                "symbol": "UST",
                "qty": 10000,
                "coupon": 4.25,
                "maturity": "2034-11-15",
                "mark": 98.5,
            }
        ]
    )
    assert not problems and frame.iloc[0]["coupon"] == pytest.approx(0.0425)
    _, problems = book.normalize([{"kind": "bond", "qty": 10000, "maturity": "2034-11-15"}])
    assert "a yield or a price" in problems[0]


def _position(symbol, itype, qty, direction="Long", **kw):
    return SimpleNamespace(
        account_number="5WT00001",
        symbol=symbol,
        instrument_type=SimpleNamespace(value=itype),
        underlying_symbol=kw.get("underlying", symbol),
        quantity=Decimal(qty),
        quantity_direction=direction,
        multiplier=Decimal(kw.get("multiplier", 1)),
        average_open_price=Decimal("1.5"),
        mark_price=Decimal("2.0"),
        close_price=Decimal("1.9"),
        expires_at=None,
    )


def test_tastytrade_positions_keep_no_account_number():
    items = [
        _position("AAPL", "Equity", 100),
        _position("SPY   261218P00560000", "Equity Option", 2, "Short", multiplier=100),
        _position("/ESZ6", "Future", 1, multiplier=50, underlying="/ES"),
        _position("BTC/USD", "Cryptocurrency", "0.5"),
        _position("XYZ", "Warrant", 1),
    ]
    frame, problems = book.from_tastytrade(items)
    assert list(frame["kind"]) == ["stock", "option", "future", "stock"]
    assert frame.iloc[1]["qty"] == -2 and frame.iloc[1]["strike"] == 560
    assert frame.iloc[2]["symbol"] == "/ES" and frame.iloc[2]["multiplier"] == 50
    assert frame.iloc[3]["symbol"] == "BTC-USD"
    assert "XYZ" in problems[0]
    assert "5WT00001" not in frame.to_csv()


def test_save_load_and_reimport(tmp_path):
    cfg = dataclasses.replace(load_config(), data_dir=tmp_path)
    first, _ = book.normalize([{"symbol": "AAPL", "qty": 10, "source": "tastytrade"}])
    book.append("u@x", first, cfg)
    manual, _ = book.normalize([{"symbol": "MSFT", "qty": 5}])
    book.append("u@x", manual, cfg)
    again, _ = book.normalize([{"symbol": "NVDA", "qty": 1, "source": "tastytrade"}])
    saved = book.append("u@x", again, cfg, replace_source="tastytrade")
    assert sorted(saved["symbol"]) == ["MSFT", "NVDA"]
    assert book.load("someone@else", cfg).empty
    left = book.remove("u@x", [saved.iloc[0]["id"]], cfg)
    assert len(left) == 1


def test_streamer_symbols():
    row = {
        "kind": "option",
        "symbol": "SPY",
        "expiry": "2026-12-18",
        "strike": 562.5,
        "right": "put",
    }
    assert book.streamer_symbol(row) == ".SPY261218P562.5"
    assert book.streamer_symbol(row | {"contract": "SPXW  261218C06000000"}) == ".SPXW261218C6000"
    assert book.streamer_symbol({"kind": "stock", "symbol": "SPY"}) is None


def test_sample_book_is_complete():
    frame = book.sample({"SPY": 600.0, "NVDA": 180.0}, 0.045, pd.Timestamp("2026-10-12"))
    assert set(frame["kind"]) == {"stock", "option", "future", "bond"}
    assert frame["id"].is_unique

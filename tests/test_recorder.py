"""The intraday recorder: bands, what fits the streaming budget, the event book and the rows it
writes (collector.bands, collector.contracts, collector.recorder). No network: DXLink's compact
rows are built by hand in the SDK's field order."""

from __future__ import annotations

import math
from types import SimpleNamespace

import pandas as pd
import pytest

from alphasurface.collector import bands
from alphasurface.collector import recorder as rc
from alphasurface.collector import universe as un
from alphasurface.collector.contracts import Contract, frame, from_chains, from_frame

ET = "America/New_York"


def at(when: str) -> pd.Timestamp:
    return pd.Timestamp(when, tz=ET).tz_convert("UTC")


def chain(sym: str, expiry: str, strikes: list[float], root: str | None = None) -> list[Contract]:
    root = root or sym
    out = []
    for k in strikes:
        for kind in ("call", "put"):
            streamer = f".{root}{pd.Timestamp(expiry):%y%m%d}{'C' if kind == 'call' else 'P'}{k:g}"
            out.append(Contract(sym, root, expiry, k, kind, streamer, settlement="PM"))
    return out


# --- Bands --------------------------------------------------------------------------------


def test_time_to_expiry_is_calendar_days_or_the_rest_of_the_session():
    now = at("2026-11-30 09:20")
    assert bands.years("2026-12-30", now) == pytest.approx(30 / 365)
    left = bands.years("2026-11-30", now, at("2026-11-30 16:00"))  # 6 h 40 min of session
    assert left == pytest.approx((6 * 3600 + 40 * 60) / bands.YEAR_SECONDS)
    assert bands.years("2026-11-30", at("2026-11-30 16:30"), at("2026-11-30 16:00")) > 0


def test_the_band_takes_every_strike_inside_and_a_floor_each_side():
    lo, hi = bands.edges(100.0, 0.2, 30 / 365, 2.1)
    width = 2.1 * 0.2 * math.sqrt(30 / 365)
    assert lo == pytest.approx(100 * math.exp(-width)) and hi == pytest.approx(
        100 * math.exp(width)
    )
    strikes = [float(k) for k in range(80, 121)]
    assert bands.pick_strikes(strikes, 100.0, 99.5, 100.5, 0) == {100.0}
    assert bands.pick_strikes(strikes, 100.0, 99.5, 100.5, 3) == {
        97.0,
        98.0,
        99.0,
        100.0,
        101.0,
        102.0,
    }


def test_select_keeps_the_band_out_to_max_dte():
    now = at("2026-11-30 09:20")
    listed = (
        chain("SPY", "2026-11-30", [90.0, 99.0, 100.0, 101.0, 110.0])
        + chain("SPY", "2026-12-18", [80.0, 95.0, 100.0, 105.0, 120.0])
        + chain("SPY", "2027-06-18", [100.0])
    )
    band = un.Band(2.1, 60, 1)
    ivs = {"2026-11-30": 0.1, "2026-12-18": 0.2}
    picked = bands.select(listed, 100.0, ivs, band, now, at("2026-11-30 16:00"))
    by_expiry = {}
    for c in picked:
        by_expiry.setdefault(c.expiry, set()).add(c.strike)
    # 0DTE: a tight band, then the floor of one strike each side; Dec: +-2.1 sd of 18 days at 20%.
    assert by_expiry["2026-11-30"] == {99.0, 100.0}
    assert by_expiry["2026-12-18"] == {95.0, 100.0, 105.0}
    assert "2027-06-18" not in by_expiry  # past max_dte
    assert bands.select(listed, math.nan, {}, band, now) == []  # no price, no band
    # Without a vol for the expiry, the 60% guess: a wider band.
    wide = bands.select(listed, 100.0, {}, band, now, at("2026-11-30 16:00"))
    assert {c.strike for c in wide if c.expiry == "2026-11-30"} == {99.0, 100.0, 101.0}


def test_atm_iv_is_the_mean_at_the_strike_nearest_the_price():
    obs = [
        ("A", 99.0, 0.30),
        ("A", 100.0, 0.20),
        ("A", 100.0, 0.22),
        ("B", 120.0, 0.5),
        ("B", 90.0, 0.4),
    ]
    assert bands.atm_iv(obs, 100.4) == {"A": pytest.approx(0.21), "B": pytest.approx(0.4)}


# --- Contracts ----------------------------------------------------------------------------


def test_every_root_of_a_chain_is_listed_and_survives_the_store():
    strike = SimpleNamespace(
        strike_price="7000",
        call=".occ c",
        put=".occ p",
        call_streamer_symbol=".SPXW261218C7000",
        put_streamer_symbol=".SPXW261218P7000",
    )
    am = SimpleNamespace(
        strike_price="7000",
        call="",
        put="",
        call_streamer_symbol=".SPX261218C7000",
        put_streamer_symbol=".SPX261218P7000",
    )
    exp = lambda strikes, settle: SimpleNamespace(  # noqa: E731
        expiration_date=pd.Timestamp("2026-12-18").date(),
        settlement_type=settle,
        expiration_type="Regular",
        strikes=strikes,
    )
    chains = [
        SimpleNamespace(
            root_symbol="SPXW", shares_per_contract=100, expirations=[exp([strike], "PM")]
        ),
        SimpleNamespace(root_symbol="SPX", shares_per_contract=100, expirations=[exp([am], "AM")]),
    ]
    listed = from_chains("SPX", chains)
    assert len(listed) == 4 and {c.root for c in listed} == {"SPX", "SPXW"}
    assert {c.settlement for c in listed if c.root == "SPX"} == {"AM"}
    back = from_frame(frame(listed, pd.Timestamp("2026-11-28", tz="UTC")))
    assert back == listed


# --- What fits ----------------------------------------------------------------------------


def universe() -> un.Universe:
    raw = {
        "profiles": {
            "full_ticks": {
                "intraday_options": {
                    "session": "09:20-16:20 ET",
                    "contracts": "all listed",
                    "one_minute_rows": True,
                    "raw_ticks": True,
                },
                "eod_full_chain_snapshot": True,
            },
            "banded_1m": {
                "intraday_options": {
                    "session": "09:20-16:20 ET",
                    "contracts": {
                        "band": "std_dev",
                        "std_devs": 2.1,
                        "max_dte": 60,
                        "min_strikes_each_side": 1,
                    },
                    "one_minute_rows": True,
                },
            },
            "narrow_1m": {
                "intraday_options": {
                    "session": "09:20-16:20 ET",
                    "contracts": {
                        "band": "std_dev",
                        "std_devs": 1.1,
                        "max_dte": 30,
                        "min_strikes_each_side": 1,
                    },
                    "one_minute_rows": True,
                },
                "budget_priority": "lowest",
            },
        },
        "instruments": {
            "a": [{"symbol": "SPY", "type": "etf", "profile": "full_ticks"}],
            "b": [{"symbol": "AAPL", "profile": "banded_1m"}],
            "c": [{"symbol": "SMCI", "profile": "narrow_1m"}],
        },
    }
    return un.parse(raw)


def chains_for_test() -> dict[str, list[Contract]]:
    strikes = [float(k) for k in range(70, 131, 5)]
    return {
        "SPY": chain("SPY", "2026-12-04", strikes) + chain("SPY", "2027-12-17", strikes),
        "AAPL": chain("AAPL", "2026-12-04", strikes),
        "SMCI": chain("SMCI", "2026-12-04", strikes),
    }


def test_tiers_and_the_budget_cut_narrow_before_banded():
    u = universe()
    now = at("2026-11-30 09:12")
    spots = {"SPY": 100.0, "AAPL": 100.0, "SMCI": 100.0}
    ivs = {n: {"2026-12-04": 0.3} for n in spots}
    st = rc.Settings(sessions=1, subscriptions_per_session=40, count="event")
    tiers = rc.wanted(u, chains_for_test(), spots, ivs, now, at("2026-11-30 16:00"), st)
    assert set(tiers) == {"full_ticks_core", "full_ticks_rest", "banded_1m", "narrow_1m"}
    core = tiers["full_ticks_core"]
    assert all(w.ticks for w in core) and len(tiers["full_ticks_rest"]) == 2 * 13 * 2 - len(core)
    # The nearest expiry first, the money first inside it.
    assert core[0].contract.strike == 100.0 and core[0].contract.expiry == "2026-12-04"
    # 40 subscriptions at four event types a contract: ten contracts.
    picks, short = rc.choose(tiers, st, set(), 0, 40)
    assert len(picks) == 10 and {w.tier for w in picks} <= {"full_ticks_core", "banded_1m"}
    assert short["narrow_1m"] == len(tiers["narrow_1m"]) and short["full_ticks_rest"]
    # Counted per symbol, the same budget holds forty.
    wide = rc.Settings(sessions=1, subscriptions_per_session=40, count="symbol")
    picks, _ = rc.choose(tiers, wide, set(), 0, 40)
    assert len(picks) == 40 and any(w.tier == "narrow_1m" for w in picks)


def test_settings_ramp_and_window():
    st = rc.Settings.from_config(
        {
            "recorder": {
                "count": "event",
                "core_band": {"std_devs": 1.5, "max_dte": 7},
                "order": ["banded_1m"],
            }
        }
    )
    assert st.core_band == un.Band(1.5, 7, 0) and st.order == ("banded_1m",)
    assert st.ramp_minutes() == 10  # 72,000 subscriptions at 9,000 a minute, and two to settle
    assert rc.Settings(count="symbol").ramp_minutes() == 34
    with pytest.raises(ValueError):
        rc.Settings.from_config({"recorder": {"count": "sometimes"}})
    u = universe()
    win = rc.window(u, st, {"eod_at": "15:50"}, at("2026-11-30 08:00"))
    assert (win.ramp, win.start, win.end, win.eod) == (
        at("2026-11-30 09:10"),
        at("2026-11-30 09:20"),
        at("2026-11-30 16:20"),
        at("2026-11-30 15:50"),
    )
    early = rc.window(u, st, {"eod_at": "15:50"}, at("2026-11-27 08:00"))
    assert early.end == at("2026-11-27 13:20") and early.eod == at("2026-11-27 12:50")
    assert rc.window(u, st, {}, at("2026-11-26 10:00")) is None  # Thanksgiving


# --- The book and its rows ----------------------------------------------------------------

LAYOUT = {
    "Quote": [
        "event_symbol",
        "event_time",
        "sequence",
        "time_nano_part",
        "bid_time",
        "bid_exchange_code",
        "ask_time",
        "ask_exchange_code",
        "bid_price",
        "ask_price",
        "bid_size",
        "ask_size",
    ],
    "Greeks": [
        "event_symbol",
        "event_time",
        "event_flags",
        "index",
        "time",
        "sequence",
        "price",
        "volatility",
        "delta",
        "gamma",
        "theta",
        "rho",
        "vega",
    ],
    "Trade": [
        "event_symbol",
        "event_time",
        "time",
        "time_nano_part",
        "sequence",
        "exchange_code",
        "day_id",
        "tick_direction",
        "extended_trading_hours",
        "price",
        "change",
        "size",
        "day_volume",
        "day_turnover",
    ],
    "Summary": [
        "event_symbol",
        "event_time",
        "day_id",
        "day_close_price_type",
        "prev_day_id",
        "prev_day_close_price_type",
        "open_interest",
        "day_open_price",
        "day_high_price",
        "day_low_price",
        "day_close_price",
        "prev_day_close_price",
        "prev_day_volume",
    ],
}
T0 = int(at("2026-11-30 10:00").timestamp() * 1000)


def event(kind: str, sym: str, **values) -> list:
    return [values.get(f, sym if f == "event_symbol" else 0) for f in LAYOUT[kind]]


def test_the_layout_matches_the_sdk():
    assert rc.layout() == LAYOUT


def test_compact_rows_become_one_minute_rows_ticks_and_the_close_snapshot():
    book = rc.Book(LAYOUT)
    c = chain("SPY", "2026-12-04", [100.0])[0]
    w = rc.Want(c, "full_ticks", "full_ticks_core", True)
    book.tick_of[c.streamer] = "SPY"
    # Two quotes in one message, as DXLink batches them; NaN arrives as a string.
    book.feed(
        "Quote",
        event(
            "Quote",
            c.streamer,
            bid_price=1.0,
            ask_price=1.2,
            bid_size=5,
            ask_size=7,
            bid_time=T0,
            ask_time=T0 + 5,
        )
        + event(
            "Quote",
            c.streamer,
            bid_price=1.1,
            ask_price=1.3,
            bid_size=4,
            ask_size=6,
            bid_time=T0 + 9,
            ask_time=T0 + 8,
        ),
    )
    book.feed(
        "Greeks",
        event(
            "Greeks",
            c.streamer,
            time=T0,
            price=1.2,
            volatility=0.25,
            delta=0.5,
            gamma=0.1,
            theta=-0.2,
            rho=0.01,
            vega="NaN",
        ),
    )
    book.feed(
        "Trade",
        event("Trade", c.streamer, time=T0 + 1, price=1.15, change=0.05, size=3, day_volume=1200),
    )
    book.feed("Summary", event("Summary", c.streamer, open_interest=5000, prev_day_close_price=1.0))
    book.feed("Quote", event("Quote", "SPY", bid_price=99.9, ask_price=100.1))
    book.feed("Summary", event("Summary", "SPY", prev_day_close_price=99.0))
    assert book.counts["Quote"] == 3 and book.price("SPY") == pytest.approx(100.0)

    rows = rc.minute_rows(book, [(c.streamer, w)], at("2026-11-30 10:01"), {"SPY": 100.0})
    r = rows.iloc[0]
    assert (r.bid, r.ask, r.bid_size, r.ask_size, r.last, r.volume, r.open_interest) == (
        1.1,
        1.3,
        4,
        6,
        1.15,
        1200,
        5000,
    )
    assert r.iv == 0.25 and r.delta == 0.5 and math.isnan(r.vega) and r.underlying_price == 100.0
    assert r.quote_time == pd.Timestamp(T0 + 9, unit="ms", tz="UTC") and r.tier == "full_ticks_core"
    assert list(rows.columns) == rc.schema.QUOTE_1M_COLUMNS

    ticks = rc.tick_frame(book, "SPY", book.take_ticks()["SPY"])
    assert list(ticks["event"]) == ["Quote", "Quote", "Greeks", "Trade", "Summary"]
    assert ticks.loc[ticks.event == "Quote", "time"].iloc[0] == pd.Timestamp(
        T0 + 5, unit="ms", tz="UTC"
    )
    assert ticks.loc[ticks.event == "Trade", "day_volume"].iloc[0] == 1200
    assert ticks.loc[ticks.event == "Summary", "open_interest"].iloc[0] == 5000
    assert list(ticks.columns) == rc.schema.TICK_COLUMNS and book.take_ticks() == {}

    snap = rc.eod_chain(book, [(c.streamer, w)], {"SPY": 100.0}, {"SPY": "SPY"})["SPY"].iloc[0]
    assert (snap.bid, snap.ask, snap.last, snap.underlying, snap.underlying_prev) == (
        1.1,
        1.3,
        1.15,
        100.0,
        99.0,
    )
    assert snap.settlement == "PM"


def test_a_contract_without_events_writes_no_row():
    book = rc.Book(LAYOUT)
    c = chain("SPY", "2026-12-04", [100.0])[0]
    rows = rc.minute_rows(
        book,
        [(c.streamer, rc.Want(c, "full_ticks", "full_ticks_core", True))],
        at("2026-11-30 10:01"),
        {},
    )
    assert rows.empty and list(rows.columns) == rc.schema.QUOTE_1M_COLUMNS


def test_quote_only_contracts_cost_one_subscription_and_get_greeks_from_their_quotes(tmp_path):
    from alphasurface.derive import black_scholes as bs

    c = chain("SPY", "2026-12-18", [700.0])[0]
    w = rc.Want(c, "chain_1m", "chain_1m_core", False, ("Quote",))
    st = rc.Settings(sessions=1, subscriptions_per_session=10, count="event")
    picks, _ = rc.choose({"chain_1m_core": [w]}, st, set(), 9, 10)
    assert picks == [w]  # one subscription fits where four would not
    four = rc.Want(c, "banded_1m", "banded_1m", False)
    assert rc.choose({"banded_1m": [four]}, st, set(), 9, 10)[0] == []

    book = rc.Book(LAYOUT)
    ts = at("2026-11-30 10:00")
    years = (rc.expiry_time("2026-12-18", "PM") - ts).total_seconds() / (365 * 86400)
    price = bs.price(720.0, 700.0, years, 0.04, 0.2, 0.01, "call")
    book.feed(
        "Quote",
        event(
            "Quote",
            c.streamer,
            bid_price=price - 0.05,
            ask_price=price + 0.05,
            bid_time=T0,
            ask_time=T0,
        ),
    )
    carry = rc.Carry(rate=0.04, dividends={"SPY": 0.01}, open_interest={c.streamer: 1234.0})
    rows = rc.minute_rows(book, [(c.streamer, w)], ts, {"SPY": 720.0}, carry)
    r = rows.iloc[0]
    assert r.greeks_from == "quotes" and r.iv == pytest.approx(0.2, abs=1e-3)
    ref = bs.greeks(720.0, 700.0, years, 0.04, 0.2, 0.01, "call")
    assert r.delta == pytest.approx(ref.delta, abs=1e-3) and r.theta == pytest.approx(
        ref.theta / 365, rel=1e-2
    )
    assert r.vega == pytest.approx(ref.vega / 100, rel=1e-2) and r.open_interest == 1234.0
    assert math.isnan(r["last"])  # no trades stream; they come as nightly 1-minute candles


def test_the_live_snapshot_feeds_the_dashboard_when_it_may_not_stream(tmp_path, monkeypatch):
    from alphasurface.collector import chains, feed, live, tasty
    from alphasurface.config import Config

    config = Config(data_dir=tmp_path)
    now = pd.Timestamp.now(tz="UTC").floor("min")
    live.write_underlyings(
        config,
        [
            {
                "symbol": "SPY",
                "bid": 99.9,
                "ask": 100.1,
                "last": 100.0,
                "mark": 100.0,
                "prev_close": 99.0,
                "day_close": math.nan,
                "at": now,
            }
        ],
    )
    rows = pd.DataFrame(
        {
            "ts": [now],
            "underlying": ["SPY"],
            "symbol": [".SPY261218C700"],
            "expiry": ["2026-12-18"],
            "strike": [700.0],
            "kind": ["call"],
            "bid": [1.0],
            "ask": [1.2],
            "last": [math.nan],
            "volume": [math.nan],
            "open_interest": [5.0],
            "underlying_price": [100.0],
            "iv": [0.2],
            "trade_time": [pd.NaT],
            "settlement": ["PM"],
            "underlying_prev": [99.0],
        }
    )
    live.write_options(config, "SPY", rows)
    monkeypatch.setenv("ALPHASURFACE_STREAMING", "off")
    monkeypatch.setattr(tasty, "ready", lambda: True)
    monkeypatch.setattr("alphasurface.collector.feed.load_config", lambda: config)
    monkeypatch.setattr("alphasurface.config.load_config", lambda: config)
    assert not tasty.streaming_allowed()
    q = feed.quotes(["SPY"])["SPY"]
    assert q["last"] == 100.0 and q["prev"] == 99.0 and q["source"].startswith("recorder")
    frame = chains.TastytradeChains().chain("SPY", ["2026-12-18"])
    assert list(frame["strike"]) == [700.0] and frame["bid"].iloc[0] == 1.0
    assert chains.TastytradeChains().quote("SPY") == (100.0, 99.0)
    with pytest.raises(chains.ChainUnavailable):
        chains.TastytradeChains().chain("QQQ", ["2026-12-18"])  # nothing recorded for it
    stale = now - pd.Timedelta(minutes=30)
    live.write_underlyings(config, [{"symbol": "SPY", "mark": 100.0, "at": stale}])
    assert feed.quotes(["SPY"]) == {}  # an old snapshot is no snapshot

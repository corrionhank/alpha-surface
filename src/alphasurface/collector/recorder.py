"""The intraday option recorder: one long-running process (python -m alphasurface.collector.recorder,
the Docker `recorder` service) that streams option contracts through each session and stores
what they did, minute by minute (config/universe.yaml, the profiles with intraday_options).

    09:20-16:20 ET   one-minute rows for every contract held (option_quotes_1m): bid, ask,
                     sizes, last, day volume, open interest, implied vol, delta, gamma, theta,
                     vega, rho, theo, the underlying's price and the source's own event times
                     raw ticks for full_ticks names (option_ticks): every Quote, Greeks, Trade
                     and Summary event as DXLink delivers it
    every 30 min     bands recomputed from live prices and vols; strikes that entered are
                     added, none is dropped, so a contract's day stays continuous
    15:50            the held contracts' state as the close snapshot (option_chain); the
                     collector walks the rest of every listed chain (collector.service)

Bands (collector.bands): S * exp(+-n * sigma * sqrt(T)) per expiration. At the start sigma is
the expiration's at-the-money vol from the last session's 15:50 rows, else tastytrade's
per-expiry IV, else its IV index; from the first recompute on it is the live Greeks' vol.

What it holds is bounded by DXLink: 25,000 subscriptions a session, 5 sessions a login (the
dashboard and the collector hold one each), 10,000 subscription changes a minute. Contracts are
taken tier by tier (settings `order`) until the budget is full, keeping `reserve` for the day's
additions, and subscribing starts early enough to finish by 09:20 at `changes_per_minute`.
Events are read from DXLink's compact rows directly rather than through the SDK's models,
which cannot keep up with full chains.

Its own process: one sign-in and its own sessions, so a day of ticks never slows the collector.
A failed sign-in is never retried; the recorder waits and says why. Read-only throughout.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import signal
import threading
import time
from collections import Counter
from dataclasses import dataclass, field, fields

import pandas as pd

from alphasurface import clock
from alphasurface.collector import bands
from alphasurface.collector.contracts import Contract, from_frame, moneyness
from alphasurface.collector.universe import Band, Universe
from alphasurface.collector.universe import load as load_universe
from alphasurface.collector.universe import settings as merged_settings
from alphasurface.config import Config, load_config
from alphasurface.storage import schema, writer

log = logging.getLogger(__name__)

NY = clock.NY
EVENTS = ("Quote", "Greeks", "Trade", "Summary")
UNDERLYING_EVENTS = ("Quote", "Trade", "Summary")
BATCH = 500  # symbols per subscription message
SAVE_EVERY = 30.0
IDLE = 30.0
NO_CREDENTIALS = 300.0
HEALTHY_WITHIN = pd.Timedelta(minutes=15)
MAX_RAMP_MINUTES = 45
KEEP_DAYS = 30  # day summaries kept in the state file
MAX_RECONNECTS = 3


@dataclass
class Settings:
    """[collector.recorder]; config/universe.yaml and config.example.toml document each key."""

    sessions: int = 3
    subscriptions_per_session: int = 24_000
    count: str = "event"  # event: each (symbol, event type) counts; symbol: each symbol does
    changes_per_minute: int = 9_000  # across the recorder's sessions
    reserve: float = 0.1
    recompute_minutes: int = 30
    flush_minutes: int = 5
    tick_flush_seconds: int = 30
    tick_aggregation: float = 0.1  # seconds DXLink may conflate events over, tick sessions
    row_aggregation: float = 1.0  # the same for sessions that only feed one-minute rows
    core_band: Band = field(default_factory=lambda: Band(2.1, 60, 10))
    order: tuple[str, ...] = ("full_ticks_core", "banded_1m", "narrow_1m", "full_ticks_rest")

    @classmethod
    def from_config(cls, section: dict) -> Settings:
        raw = dict((section or {}).get("recorder") or {})
        names = {f.name for f in fields(cls)}
        picked = {k: v for k, v in raw.items() if k in names}
        if isinstance(picked.get("core_band"), dict):
            picked["core_band"] = Band.read(picked["core_band"], "recorder.core_band")
        if isinstance(picked.get("order"), list):
            picked["order"] = tuple(str(t) for t in picked["order"])
        out = cls(**picked)
        if out.count not in ("event", "symbol"):
            raise ValueError(f"recorder.count must be event or symbol, not {out.count!r}")
        return out

    def cost(self, events: int) -> int:
        """Subscriptions one symbol with this many event types takes."""
        return events if self.count == "event" else 1

    @property
    def capacity(self) -> int:
        return self.sessions * self.subscriptions_per_session

    def ramp_minutes(self) -> int:
        """Minutes to subscribe a full budget at changes_per_minute, plus two to settle."""
        per = len(EVENTS) if self.count == "symbol" else 1
        items = self.capacity * per
        return min(MAX_RAMP_MINUTES, math.ceil(items / max(self.changes_per_minute, 1)) + 2)


@dataclass(frozen=True)
class Want:
    contract: Contract
    profile: str
    tier: str
    ticks: bool
    events: tuple[str, ...] = EVENTS  # the DXLink feeds it streams, each a subscription


@dataclass(frozen=True)
class Window:
    day: str
    ramp: pd.Timestamp  # subscribing starts
    start: pd.Timestamp  # the first minute row
    end: pd.Timestamp  # the last minute row
    eod: pd.Timestamp  # the close snapshot; no additions after it
    close: pd.Timestamp  # the session's close


def _hhmm(day: pd.Timestamp, text: str) -> pd.Timestamp:
    hh, mm = (int(x) for x in text.split(":"))
    return day + pd.Timedelta(hours=hh, minutes=mm)


def window(uni: Universe, settings: Settings, section: dict, now: pd.Timestamp) -> Window | None:
    """Today's recording window, or None on a day with no session or nothing to record. An early
    close moves the end to 20 minutes after it and the close snapshot to 10 before."""
    s = clock.session(now)
    if s is None or not uni.recorded:
        return None
    _, close = s
    start_txt, end_txt = uni.profile(uni.recorded[0]).session or ("09:20", "16:20")
    day = close.tz_convert(NY).normalize()
    start = _hhmm(day, start_txt).tz_convert("UTC")
    end = min(_hhmm(day, end_txt).tz_convert("UTC"), close + pd.Timedelta(minutes=20))
    eod = min(
        _hhmm(day, str(section.get("eod_at", "15:50"))).tz_convert("UTC"),
        close - pd.Timedelta(minutes=10),
    )
    ramp = start - pd.Timedelta(minutes=settings.ramp_minutes())
    return Window(day.strftime("%Y-%m-%d"), ramp, start, end, eod, close)


# --- What to hold -------------------------------------------------------------------------


def wanted(
    uni: Universe,
    chains: dict[str, list[Contract]],
    spots: dict[str, float],
    ivs: dict[str, dict[str, float]],
    now: pd.Timestamp,
    close: pd.Timestamp | None,
    settings: Settings,
    fallback: dict[str, float] | None = None,
) -> dict[str, list[Want]]:
    """Every contract each recorded name's profile asks for, by tier, each tier in the order it
    is cut when the budget is short: nearest expiry first, then nearest the money in standard
    deviations. A profile streaming every listed contract splits into its core (inside
    core_band) and the rest. fallback is each name's vol for an expiry ivs has none for."""
    today = pd.Timestamp(now).tz_convert(NY).date()
    fallback = fallback or {}
    tiers: dict[str, list[Want]] = {}
    for name in uni.recorded:
        prof = uni.profile(name)
        listed = [c for c in chains.get(name, []) if c.days(today) >= 0]
        spot, iv = spots.get(name, math.nan), ivs.get(name, {})
        guess = fallback.get(name) or bands.FALLBACK_IV
        if prof.all_contracts:
            core = bands.select(listed, spot, iv, settings.core_band, now, close, guess)
            inside = {c.streamer for c in core}
            groups = [
                (f"{prof.name}_core", core),
                (f"{prof.name}_rest", [c for c in listed if c.streamer not in inside]),
            ]
        else:
            groups = [(prof.name, bands.select(listed, spot, iv, prof.band, now, close, guess))]
        for tier, items in groups:
            tiers.setdefault(tier, []).extend(
                Want(c, prof.name, tier, prof.raw_ticks, prof.feeds) for c in items
            )

    def rank(w: Want):
        c = w.contract
        spot = spots.get(c.underlying, math.nan)
        vol = (
            ivs.get(c.underlying, {}).get(c.expiry)
            or fallback.get(c.underlying)
            or bands.FALLBACK_IV
        )
        t = bands.years(c.expiry, now, close)
        z = moneyness(c, spot) / (vol * math.sqrt(t)) if t > 0 and vol > 0 else math.inf
        return (c.days(today), z, c.underlying, c.strike, c.kind, c.root)

    for items in tiers.values():
        items.sort(key=rank)
    return tiers


def choose(
    tiers: dict[str, list[Want]], settings: Settings, held: set[str], used: int, limit: int
) -> tuple[list[Want], Counter]:
    """Wants not held yet, tier by tier in settings.order (tiers it does not name last), while
    the budget lasts. Returns what fits and how many of each tier did not."""
    order = list(settings.order) + sorted(t for t in tiers if t not in settings.order)
    out: list[Want] = []
    short: Counter = Counter()
    taken = set(held)
    for tier in order:
        for w in tiers.get(tier, []):
            sym = w.contract.streamer
            if sym in taken:
                continue
            cost = settings.cost(len(w.events))
            if used + cost > limit:
                short[tier] += 1
                continue
            out.append(w)
            taken.add(sym)
            used += cost
    return out, short


# --- Events -------------------------------------------------------------------------------


def layout() -> dict[str, list[str]]:
    """Field names per event type in the order DXLink's compact rows carry them: the order the
    SDK asks for (its models' fields)."""
    from tastytrade.streamer import MAP_EVENTS

    return {name: list(cls.model_fields) for name, cls in MAP_EVENTS.items() if name in EVENTS}


def _num(v) -> float:
    if v is None:
        return math.nan
    try:
        x = float(v)
    except (TypeError, ValueError):
        return math.nan
    return x if math.isfinite(x) else math.nan


class Book:
    """The latest event of each type per symbol, fed from DXLink's compact rows, and the raw
    events of tick symbols waiting to be written."""

    def __init__(self, fields_by_event: dict[str, list[str]]):
        self.width = {k: len(v) for k, v in fields_by_event.items()}
        self.at = {k: {f: i for i, f in enumerate(v)} for k, v in fields_by_event.items()}
        self.state: dict[str, dict[str, list]] = {}
        self.ticks: dict[str, list] = {}  # underlying -> [(received ns, event, values)]
        self.tick_of: dict[str, str] = {}  # streamer symbol -> underlying, tick symbols only
        self.counts: Counter = Counter()

    def feed(self, event: str, data: list) -> None:
        n = self.width.get(event)
        if not n or not data:
            return
        state, tick_of = self.state, self.tick_of
        now = time.time_ns()
        got = 0
        for i in range(0, len(data) - n + 1, n):
            vals = data[i : i + n]
            sym = vals[0]
            d = state.get(sym)
            if d is None:
                d = state[sym] = {}
            d[event] = vals
            u = tick_of.get(sym)
            if u is not None:
                self.ticks.setdefault(u, []).append((now, event, vals))
            got += 1
        self.counts[event] += got

    def get(self, sym: str, event: str, name: str) -> float:
        vals = self.state.get(sym, {}).get(event)
        if vals is None:
            return math.nan
        return _num(vals[self.at[event][name]])

    def price(self, sym: str) -> float:
        """An underlying's price: the mid of a two-sided quote, else the last trade, else the
        prior close."""
        bid, ask = self.get(sym, "Quote", "bid_price"), self.get(sym, "Quote", "ask_price")
        if bid > 0 and ask >= bid:
            return (bid + ask) / 2
        for event, name in (("Trade", "price"), ("Summary", "prev_day_close_price")):
            v = self.get(sym, event, name)
            if v > 0:
                return v
        return math.nan

    def take_ticks(self) -> dict[str, list]:
        out, self.ticks = self.ticks, {}
        return out


def _times(values: list) -> pd.Series:
    """Epoch milliseconds to UTC timestamps; 0 and missing are NaT."""
    s = pd.to_numeric(pd.Series(values, dtype="object"), errors="coerce")
    s = s.where(s > 0)
    return pd.to_datetime(s, unit="ms", utc=True)


@dataclass
class Carry:
    """What solving Greeks from quotes needs: the rate, each name's dividend yield, and each
    contract's open interest from its latest daily candle (for contracts streaming no Summary)."""

    rate: float = 0.04
    dividends: dict[str, float] = field(default_factory=dict)
    open_interest: dict[str, float] = field(default_factory=dict)


def expiry_time(expiry: str, settlement: str) -> pd.Timestamp:
    """When a contract stops: 09:30 New York on its date for AM settlement, else 16:00."""
    hour, minute = (9, 30) if settlement == "AM" else (16, 0)
    return pd.Timestamp(expiry, tz=NY) + pd.Timedelta(hours=hour, minutes=minute)


def solve_greeks(df: pd.DataFrame, carry: Carry, settlements: dict[str, str]) -> pd.DataFrame:
    """Implied vol and Greeks from the quotes' mid for rows without a Greeks event, in place;
    greeks_from says which rows came from where. One model for every contract: Black-Scholes-
    Merton on the underlying's price, the rate and the name's dividend yield."""
    import numpy as np

    from alphasurface.derive.black_scholes import greeks_many, implied_vol_many

    if df.empty:
        return df
    df["greeks_from"] = np.where(df["iv"].notna(), "tastytrade", None)
    need = df["iv"].isna().to_numpy()
    bid, ask = df["bid"].to_numpy(float), df["ask"].to_numpy(float)
    spot = df["underlying_price"].to_numpy(float)
    ok = need & (bid > 0) & (ask >= bid) & (spot > 0)
    if not ok.any():
        return df
    sub = df.loc[ok]
    ends = pd.to_datetime(
        [
            expiry_time(e, settlements.get(sym, "PM"))
            for e, sym in zip(sub["expiry"], sub["symbol"], strict=True)
        ],
        utc=True,
    )
    left = (pd.Series(ends, index=sub.index) - sub["ts"]).dt.total_seconds().to_numpy()
    years = np.maximum(left, 60.0) / (365 * 86400)
    q = sub["underlying"].map(carry.dividends).fillna(0.0).to_numpy(float)
    calls = (sub["kind"] == "call").to_numpy()
    mid = (sub["bid"].to_numpy(float) + sub["ask"].to_numpy(float)) / 2
    strike, s = sub["strike"].to_numpy(float), sub["underlying_price"].to_numpy(float)
    iv = implied_vol_many(mid, s, strike, years, carry.rate, q, calls)
    g = greeks_many(s, strike, years, carry.rate, q, iv, calls)
    idx = df.index[ok]
    df.loc[idx, "iv"] = iv
    for name in ("delta", "gamma", "theta", "vega", "rho"):
        df.loc[idx, name] = g[name]
    df.loc[idx, "greeks_from"] = np.where(np.isfinite(iv), "quotes", None)
    return df


def minute_rows(
    book: Book,
    held: list[tuple[str, Want]],
    ts: pd.Timestamp,
    prices: dict[str, float],
    carry: Carry | None = None,
) -> pd.DataFrame:
    """One row per held contract that has any event, as of ts. Without a Greeks event the
    Greeks are solved from the quotes; without a Summary, open interest is the latest daily
    candle's."""
    q, g, t, m = (book.at[e] for e in EVENTS)
    cols: dict[str, list] = {c: [] for c in schema.QUOTE_1M_COLUMNS}
    for sym, w in held:
        d = book.state.get(sym)
        if not d:
            continue
        qv, gv, tv, sv = d.get("Quote"), d.get("Greeks"), d.get("Trade"), d.get("Summary")
        c = w.contract
        cols["ts"].append(ts)
        cols["underlying"].append(c.underlying)
        cols["symbol"].append(sym)
        cols["root"].append(c.root)
        cols["expiry"].append(c.expiry)
        cols["strike"].append(c.strike)
        cols["kind"].append(c.kind)
        cols["profile"].append(w.profile)
        cols["tier"].append(w.tier)
        cols["bid"].append(_num(qv[q["bid_price"]]) if qv else math.nan)
        cols["ask"].append(_num(qv[q["ask_price"]]) if qv else math.nan)
        cols["bid_size"].append(_num(qv[q["bid_size"]]) if qv else math.nan)
        cols["ask_size"].append(_num(qv[q["ask_size"]]) if qv else math.nan)
        cols["last"].append(_num(tv[t["price"]]) if tv else math.nan)
        cols["last_size"].append(_num(tv[t["size"]]) if tv else math.nan)
        cols["volume"].append(_num(tv[t["day_volume"]]) if tv else math.nan)
        cols["open_interest"].append(
            _num(sv[m["open_interest"]])
            if sv
            else (carry.open_interest.get(sym, math.nan) if carry else math.nan)
        )
        cols["iv"].append(_num(gv[g["volatility"]]) if gv else math.nan)
        cols["delta"].append(_num(gv[g["delta"]]) if gv else math.nan)
        cols["gamma"].append(_num(gv[g["gamma"]]) if gv else math.nan)
        cols["theta"].append(_num(gv[g["theta"]]) if gv else math.nan)
        cols["vega"].append(_num(gv[g["vega"]]) if gv else math.nan)
        cols["rho"].append(_num(gv[g["rho"]]) if gv else math.nan)
        cols["theo"].append(_num(gv[g["price"]]) if gv else math.nan)
        cols["underlying_price"].append(prices.get(c.underlying, math.nan))
        quote_time = max(_num(qv[q["bid_time"]]), _num(qv[q["ask_time"]])) if qv else math.nan
        cols["quote_time"].append(quote_time)
        cols["trade_time"].append(_num(tv[t["time"]]) if tv else math.nan)
        cols["greeks_time"].append(_num(gv[g["time"]]) if gv else math.nan)
        cols["greeks_from"].append("tastytrade" if gv else None)
    df = pd.DataFrame(cols, columns=schema.QUOTE_1M_COLUMNS)
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    for col in ("quote_time", "trade_time", "greeks_time"):
        df[col] = _times(df[col].tolist())
    if carry is not None:
        settlements = {sym: w.contract.settlement for sym, w in held}
        solve_greeks(df, carry, settlements)
    return df


# Tick columns per event type: (tick column, event field).
TICK_FIELDS = {
    "Quote": [
        ("sequence", "sequence"),
        ("bid", "bid_price"),
        ("ask", "ask_price"),
        ("bid_size", "bid_size"),
        ("ask_size", "ask_size"),
        ("bid_time", "bid_time"),
        ("ask_time", "ask_time"),
    ],
    "Greeks": [
        ("time", "time"),
        ("sequence", "sequence"),
        ("theo", "price"),
        ("iv", "volatility"),
        ("delta", "delta"),
        ("gamma", "gamma"),
        ("theta", "theta"),
        ("rho", "rho"),
        ("vega", "vega"),
    ],
    "Trade": [
        ("time", "time"),
        ("sequence", "sequence"),
        ("price", "price"),
        ("size", "size"),
        ("change", "change"),
        ("day_volume", "day_volume"),
        ("day_turnover", "day_turnover"),
    ],
    "Summary": [
        ("open_interest", "open_interest"),
        ("day_open", "day_open_price"),
        ("day_high", "day_high_price"),
        ("day_low", "day_low_price"),
        ("day_close", "day_close_price"),
        ("prev_close", "prev_day_close_price"),
        ("prev_volume", "prev_day_volume"),
    ],
}
TICK_TIMES = ("time", "bid_time", "ask_time")


def tick_frame(book: Book, underlying: str, items: list) -> pd.DataFrame:
    """Raw events as option_ticks rows, the fields each event type carries filled."""
    parts = []
    by_event: dict[str, list] = {}
    for item in items:
        by_event.setdefault(item[1], []).append(item)
    for event, group in by_event.items():
        at = book.at[event]
        cols: dict[str, list] = {
            "received_at": [g[0] for g in group],
            "symbol": [g[2][0] for g in group],
        }
        for col, name in TICK_FIELDS.get(event, []):
            i = at[name]
            cols[col] = [g[2][i] for g in group]
        part = pd.DataFrame(cols)
        part["event"] = event
        if event == "Quote":
            bid_t = pd.to_numeric(part["bid_time"], errors="coerce")
            ask_t = pd.to_numeric(part["ask_time"], errors="coerce")
            part["time"] = pd.concat([bid_t, ask_t], axis=1).max(axis=1)
        parts.append(part)
    if not parts:
        return pd.DataFrame(columns=schema.TICK_COLUMNS)
    df = pd.concat(parts, ignore_index=True).reindex(columns=schema.TICK_COLUMNS)
    df["underlying"] = underlying
    df["received_at"] = pd.to_datetime(df["received_at"], unit="ns", utc=True)
    for col in TICK_TIMES:
        df[col] = _times(df[col].tolist())
    for col in schema.TICK_COLUMNS:
        if schema.TICK_TYPES[col] == "DOUBLE":
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    return df.sort_values("received_at", kind="stable").reset_index(drop=True)


def eod_chain(
    book: Book, held: list[tuple[str, Want]], prices: dict[str, float], under: dict[str, str]
) -> dict[str, pd.DataFrame]:
    """The held contracts' state as close-snapshot rows (collector.chains columns), per name."""
    rows: dict[str, list[dict]] = {}
    for sym, w in held:
        d = book.state.get(sym)
        if not d or "Quote" not in d:
            continue
        c = w.contract
        last = book.get(sym, "Trade", "price")
        trade_t = book.get(sym, "Trade", "time")
        rows.setdefault(c.underlying, []).append(
            {
                "symbol": c.underlying,
                "expiry": c.expiry,
                "strike": c.strike,
                "kind": c.kind,
                "bid": book.get(sym, "Quote", "bid_price"),
                "ask": book.get(sym, "Quote", "ask_price"),
                "last": last,
                "volume": book.get(sym, "Trade", "day_volume"),
                "open_interest": book.get(sym, "Summary", "open_interest"),
                "underlying": prices.get(c.underlying, math.nan),
                "underlying_prev": book.get(
                    under.get(c.underlying, ""), "Summary", "prev_day_close_price"
                ),
                "change": book.get(sym, "Trade", "change"),
                "last_trade": pd.Timestamp(trade_t, unit="ms", tz="UTC") if trade_t > 0 else pd.NaT,
                "settlement": c.settlement or None,
            }
        )
    return {name: pd.DataFrame(r) for name, r in rows.items()}


# --- Pacing and connections -----------------------------------------------------------------


class Pace:
    """An async token bucket: per_minute tokens a minute, at most per_minute banked."""

    def __init__(self, per_minute: float):
        self.rate = per_minute / 60.0
        self.capacity = float(per_minute)
        self.tokens = self.capacity
        self.at = time.monotonic()
        self.spent = 0
        self._lock = asyncio.Lock()

    async def take(self, n: float) -> None:
        need = min(float(n), self.capacity)
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.at) * self.rate)
                self.at = now
                if self.tokens >= need:
                    self.tokens -= need
                    self.spent += int(n)
                    return
                await asyncio.sleep((need - self.tokens) / self.rate)


class Conn:
    """One DXLink session: what it holds and how its channels aggregate."""

    def __init__(self, idx: int, capacity: int):
        self.idx, self.capacity = idx, capacity
        self.aggregation: float | None = None  # fixed by the first subscription
        self.symbols: dict[str, tuple[str, ...]] = {}  # in subscription order
        self.used = 0
        self.streamer = None
        self.ready = asyncio.Event()
        self.dead = False
        self.error = ""
        self.reconnects = 0
        self.shed = 0

    def view(self) -> dict:
        return {
            "symbols": len(self.symbols),
            "used": self.used,
            "capacity": self.capacity,
            "aggregation": self.aggregation,
            "up": self.streamer is not None,
            "dead": self.dead,
            "error": self.error,
            "reconnects": self.reconnects,
            "shed": self.shed,
        }


def _raw_streamer():
    """The SDK's streamer, reading compact rows straight into a Book."""
    from tastytrade import DXLinkStreamer

    class RawStreamer(DXLinkStreamer):
        def _map_message(self, message) -> None:
            head = message[0]
            event = head if isinstance(head, str) else head[0]
            self.book.feed(event, message[1])

    return RawStreamer


def _event_classes() -> dict[str, type]:
    from tastytrade.dxfeed import Greeks, Quote, Summary, Trade

    return {"Quote": Quote, "Greeks": Greeks, "Trade": Trade, "Summary": Summary}


# --- The recorder -------------------------------------------------------------------------


@dataclass
class Day:
    """One session's working state, owned by the event loop."""

    win: Window
    book: Book
    pace: Pace
    conns: list[Conn]
    under: dict[str, str]  # name -> its streamer symbol
    sess: dict  # the state file's session block
    held: dict[str, Want] = field(default_factory=dict)
    ivs: dict[str, dict[str, float]] = field(default_factory=dict)  # morning, per expiry
    fallback: dict[str, float] = field(default_factory=dict)  # per name, when an expiry has none
    carry: Carry = field(default_factory=Carry)  # for Greeks solved from quotes
    stop: asyncio.Event = field(default_factory=asyncio.Event)

    def used(self) -> int:
        return sum(cn.used for cn in self.conns)


class Recorder:
    def __init__(self, config: Config, now=None):
        self.config = config
        self.uni = load_universe(config)
        self.section = merged_settings(config, self.uni)
        self.settings = Settings.from_config(self.section)
        self.path = config.data_dir / "collector" / "recorder.json"
        self.held_path = config.data_dir / "collector" / "recorder-held.txt"
        self.state = self._load()
        self.now = now or (lambda: pd.Timestamp.now(tz="UTC"))
        self.stopping = threading.Event()
        self.day: Day | None = None
        self.failures: Counter = Counter()  # per session date
        self._saved = 0.0

    # --- State ------------------------------------------------------------------------

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text()) if self.path.exists() else {}
        except (OSError, ValueError):
            return {}

    def save(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._saved < SAVE_EVERY:
            return
        self.state.setdefault("service", {}).update(
            {"pid": os.getpid(), "heartbeat": self.now().isoformat()}
        )
        settings = {
            k: (list(v) if isinstance(v, tuple) else v) for k, v in vars(self.settings).items()
        }
        settings["core_band"] = vars(self.settings.core_band)
        settings["capacity"] = self.settings.capacity
        self.state["settings"] = settings
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with writer.locked(self.path.with_suffix(".lock")):
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, indent=1, default=str))
            tmp.replace(self.path)
        self._saved = time.monotonic()

    def activity(self, text: str, problem: str = "") -> None:
        self.state.setdefault("service", {}).update({"activity": text, "problem": problem})

    def finished(self, day: str) -> bool:
        s = self.state.get("session") or {}
        return s.get("date") == day and bool(s.get("complete"))

    # --- Inputs -----------------------------------------------------------------------

    def stored_contracts(self, day: str, latest: bool = False) -> dict[str, list[Contract]]:
        """Today's option_contracts snapshot (the collector's plan writes it after midnight), or
        with latest the most recent one there is."""
        ts = pd.Timestamp(day)
        root = self.config.parquet_dir / "option_contracts"
        folder = root / f"year={ts.year}" / f"month={ts.month}" / f"day={ts.day}"
        if latest and not (folder.exists() and any(folder.glob("*.parquet"))):
            days = sorted(
                root.glob("year=*/month=*/day=*"),
                key=lambda p: tuple(int(part.split("=")[1]) for part in p.parts[-3:]),
            )
            folder = days[-1] if days else folder
        files = sorted(folder.glob("*.parquet")) if folder.exists() else []
        if not files:
            return {}
        df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
        df = df[df["underlying"].isin(self.uni.recorded)]
        if df.empty:
            return {}
        latest = df.groupby("underlying")["collected_at"].transform("max")
        df = df[df["collected_at"] == latest]
        return {
            str(u): self.uni.within(from_frame(part), day) for u, part in df.groupby("underlying")
        }

    def contracts(self, day: str) -> dict[str, list[Contract]]:
        """Every listed contract per recorded name: today's stored snapshot, else the nested
        chain (REST, paced at the collector's rate, cached an hour)."""
        from alphasurface.collector import contracts as cs
        from alphasurface.collector.pacing import Bucket

        out = self.stored_contracts(day)
        rest = Bucket(float(self.section.get("rest_per_minute", 20)))
        for name in self.uni.recorded:
            if out.get(name):
                continue
            rest.take(1)
            try:
                out[name] = cs.listed(name)
            except Exception as exc:
                log.warning("no chain for %s: %s", name, exc)
                out[name] = []
        return {n: self.uni.within(v, day) for n, v in out.items()}

    def stored_atm(self, day: str) -> dict[str, dict[str, float]]:
        """Each name's at-the-money vol per expiry at the last session's close snapshot minute,
        from its one-minute rows."""
        import duckdb

        out: dict[str, dict[str, float]] = {}
        root = self.config.parquet_dir / "option_quotes_1m"
        eod_at = str(self.section.get("eod_at", "15:50"))
        for name in self.uni.recorded:
            folder = root / f"underlying={name.replace('/', '_')}"
            days = sorted(p.name.split("=", 1)[1] for p in folder.glob("date=*") if p.is_dir())
            days = [d for d in days if d < day]
            if not days:
                continue
            glob = str(folder / f"date={days[-1]}" / "*.parquet").replace("'", "''")
            try:
                with duckdb.connect() as conn:
                    conn.execute("SET TimeZone='UTC'")
                    rows = conn.execute(
                        f"""
                        WITH r AS (SELECT * FROM read_parquet('{glob}', union_by_name=true)),
                        last AS (
                            SELECT max(ts) AS ts FROM r
                            WHERE strftime(ts AT TIME ZONE 'America/New_York', '%H:%M') <= ?
                        )
                        SELECT expiry, strike, iv, underlying_price
                        FROM r WHERE ts = (SELECT ts FROM last) AND iv > 0
                        """,
                        [eod_at],
                    ).fetchall()
            except Exception:
                log.warning("could not read %s's last one-minute rows", name, exc_info=True)
                continue
            if rows:
                spot = next((r[3] for r in rows if r[3] and r[3] > 0), math.nan)
                out[name] = bands.atm_iv(((r[0], r[1], r[2]) for r in rows), spot)
        return out

    def metric_ivs(self) -> tuple[dict[str, dict[str, float]], dict[str, float]]:
        """tastytrade's per-expiry IV and IV index per name, pulled now (and stored)."""
        from alphasurface.collector import feed

        try:
            frame, term = feed.metrics(self.uni.recorded, config=self.config)
        except Exception:
            log.warning("metrics unavailable for the bands", exc_info=True)
            return {}, {}
        per: dict[str, dict[str, float]] = {}
        if not term.empty:
            for r in term.itertuples(index=False):
                if r.iv == r.iv and r.iv > 0:
                    per.setdefault(str(r.symbol), {})[str(r.expiry)] = float(r.iv)
        ivx: dict[str, float] = {}
        if not frame.empty and "ivx" in frame:
            ivx = {str(r.symbol): float(r.ivx) for r in frame.itertuples() if r.ivx == r.ivx}
        return per, ivx

    def ivs(self, day: str) -> tuple[dict[str, dict[str, float]], dict[str, float], dict[str, str]]:
        """Per-expiry vol for the morning bands (the last close snapshot's at-the-money vol,
        else tastytrade's per-expiry IV), each name's IV index for expiries without one, and
        where each name's came from."""
        atm = self.stored_atm(day)
        term, ivx = self.metric_ivs()
        per, source = {}, {}
        for name in self.uni.recorded:
            merged = dict(term.get(name, {}))
            merged.update(atm.get(name, {}))
            per[name] = merged
            source[name] = (
                "last close snapshot"
                if atm.get(name)
                else "tastytrade per-expiry IV"
                if term.get(name)
                else "tastytrade IV index"
                if name in ivx
                else "a 60% guess"
            )
        return per, ivx, source

    def carry(self) -> Carry:
        """The rate, each streamed name's dividend yield and every contract's latest daily open
        interest, for the Greeks and open interest of contracts streaming quotes only."""
        import duckdb

        from alphasurface.collector import feed

        try:
            rate, _ = feed.risk_free_rate(config=self.config)
        except Exception:
            log.warning("no risk-free rate; 4%% assumed", exc_info=True)
            rate = 0.04
        dividends = {}
        for name in self.uni.recorded:
            try:
                dividends[name] = float(feed.dividend_yield(name, config=self.config))
            except Exception:
                dividends[name] = 0.0
        globs = [
            str(
                self.config.parquet_dir
                / "candles"
                / f"underlying={n.replace('/', '_')}"
                / "*.parquet"
            )
            for n in self.uni.recorded
            if any(
                (self.config.parquet_dir / "candles" / f"underlying={n.replace('/', '_')}").glob(
                    "*.parquet"
                )
            )
        ]
        oi: dict[str, float] = {}
        if globs:
            files = ", ".join("'" + g.replace("'", "''") + "'" for g in globs)
            try:
                with duckdb.connect() as conn:
                    rows = conn.execute(
                        f"""
                        SELECT symbol, arg_max(open_interest, ts)
                        FROM read_parquet([{files}], union_by_name=true)
                        WHERE interval = '1d' AND kind IN ('call', 'put')
                          AND open_interest IS NOT NULL
                        GROUP BY symbol
                        """
                    ).fetchall()
                oi = {str(sym): float(v) for sym, v in rows if v is not None}
            except Exception:
                log.warning("could not read stored open interest", exc_info=True)
        return Carry(rate=rate if rate == rate else 0.04, dividends=dividends, open_interest=oi)

    def stored_spot(self, name: str) -> float:
        """The latest stored daily close, for a name the streamer has no price for yet."""
        import duckdb

        folder = self.config.parquet_dir / "candles" / f"underlying={name.replace('/', '_')}"
        if not folder.exists() or not any(folder.glob("*.parquet")):
            return math.nan
        glob = str(folder / "*.parquet").replace("'", "''")
        with duckdb.connect() as conn:
            row = conn.execute(
                f"SELECT close FROM read_parquet('{glob}', union_by_name=true) "
                "WHERE interval = '1d' AND kind IS NULL ORDER BY ts DESC LIMIT 1"
            ).fetchone()
        return float(row[0]) if row and row[0] else math.nan

    # --- The service loop -------------------------------------------------------------

    def run_forever(self) -> None:
        from alphasurface.collector import tasty

        self.state["service"] = {"started": self.now().isoformat()}
        while not self.stopping.is_set():
            now = self.now()
            win = window(self.uni, self.settings, self.section, now)
            if not tasty.ready():
                self.activity("waiting", tasty.problem())
                self.save(force=True)
                self.stopping.wait(NO_CREDENTIALS)
                continue
            due = win and win.ramp <= now < win.end and not self.finished(win.day)
            if due and self.failures[win.day] < MAX_RECONNECTS:
                try:
                    self.run_day(win)
                except Exception as exc:  # a bad day must not end the service
                    self.failures[win.day] += 1
                    log.exception("recording failed")
                    self.state.setdefault("session", {})["error"] = f"{type(exc).__name__}: {exc}"[
                        :300
                    ]
                    self.save(force=True)
                    self.stopping.wait(IDLE)
                continue
            nxt = win.ramp if win and now < win.ramp else None
            self.activity(f"waiting until {nxt.tz_convert(NY):%H:%M} ET" if nxt else "idle")
            self._estimate(now)
            self.save()
            self.stopping.wait(IDLE)
        self.activity("stopped")
        self.save(force=True)

    def _estimate(self, now: pd.Timestamp) -> None:
        """Once a day while idle: what the next session would hold, from the stored contract
        lists, for the Inventory page. Skipped until a contract list is stored."""
        opens = clock.next_open(now)
        nxt = opens.tz_convert(NY).strftime("%Y-%m-%d") if opens is not None else ""
        last = self.state.get("plan") or {}
        # Once a day; again hourly while some name has no stored close to center its band on.
        recent = bool(last.get("at")) and now - pd.Timestamp(last["at"]) < pd.Timedelta(hours=1)
        if last.get("for") == nxt and (not last.get("no_price") or recent):
            return
        if not any((self.config.parquet_dir / "option_contracts").glob("year=*/month=*/day=*")):
            return
        win = window(self.uni, self.settings, self.section, opens) if opens is not None else None
        try:
            plan = self.plan(stored_only=True, at=win.ramp if win else None)
        except Exception:
            log.warning("could not estimate the next session", exc_info=True)
            return
        self.state["plan"] = {"for": nxt, **plan}

    def run_day(self, win: Window) -> None:
        from alphasurface.collector import tasty

        c = tasty.client()
        fut = asyncio.run_coroutine_threadsafe(self._day(win, c._session), c._loop)
        while True:
            try:
                fut.result(timeout=5)
                return
            except TimeoutError:
                if self.stopping.is_set() and self.day is not None:
                    c._loop.call_soon_threadsafe(self.day.stop.set)

    async def _day(self, win: Window, session) -> None:
        from alphasurface.symbols import to_streamer

        st = self.settings
        sess: dict = {
            "date": win.day,
            "window": {k: getattr(win, k).isoformat() for k in ("ramp", "start", "end", "eod")},
            "count": st.count,
            "capacity": st.capacity,
            "held": 0,
            "events": {},
            "rows": 0,
            "ticks": 0,
            "minutes": 0,
            "additions": [],
            "errors": [],
            "complete": False,
        }
        self.state["session"] = sess
        names = self.uni.recorded
        day = Day(
            win=win,
            book=Book(layout()),
            pace=Pace(st.changes_per_minute),
            conns=[Conn(i, st.subscriptions_per_session) for i in range(st.sessions)],
            under={n: to_streamer(n) or n for n in self.uni.underlyings},
            sess=sess,
        )
        self.day = day
        self.activity("connecting")
        self.save(force=True)
        tasks = [asyncio.create_task(self._run_conn(cn, session)) for cn in day.conns]
        try:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*(cn.ready.wait() for cn in day.conns)), timeout=60
                )
            except TimeoutError:
                sess["errors"].append("not every DXLink session opened within a minute")
            live = [cn for cn in day.conns if cn.streamer is not None]
            if not live:
                raise RuntimeError("no DXLink session opened")
            # Underlyings first: their prices center the bands.
            live[0].aggregation = st.tick_aggregation
            await self._subscribe(live[0], list(day.under.values()), UNDERLYING_EVENTS)
            self.activity("choosing contracts")
            chains = await asyncio.to_thread(self.contracts, win.day)
            day.ivs, day.fallback, iv_source = await asyncio.to_thread(self.ivs, win.day)
            day.carry = await asyncio.to_thread(self.carry)
            await asyncio.sleep(3)
            spots = {}
            for n in names:
                p = day.book.price(day.under[n])
                spots[n] = p if p > 0 else await asyncio.to_thread(self.stored_spot, n)
            now = pd.Timestamp.now(tz="UTC")
            tiers = wanted(self.uni, chains, spots, day.ivs, now, win.close, st, day.fallback)
            limit = int(st.capacity * (1 - st.reserve))
            picks, short = choose(tiers, st, set(), day.used(), limit)
            sess["names"] = {
                n: {
                    "profile": self.uni.get(n).profile,
                    "listed": len(chains.get(n, [])),
                    "spot": spots.get(n),
                    "iv_source": iv_source.get(n),
                }
                for n in names
            }
            self.activity("subscribing")
            await self._place(picks)
            self._tally(tiers, short)
            self._write_held()
            self.activity("recording")
            self.save(force=True)
            await self._session_loop(chains)
        finally:
            day.stop.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            sess["connections"] = [cn.view() for cn in day.conns]
            sess["events"] = dict(day.book.counts)
            sess["complete"] = not self.stopping.is_set() and pd.Timestamp.now(tz="UTC") >= win.end
            days = [d for d in self.state.get("days", []) if d.get("date") != win.day]
            keep = ("date", "held", "rows", "ticks", "minutes", "count", "capacity", "tiers")
            days.append(
                {k: sess.get(k) for k in keep}
                | {
                    "complete": sess["complete"],
                    "eod_rows": (sess.get("eod") or {}).get("rows"),
                    "errors": len(sess.get("errors") or []),
                    "quoted": sess.get("quoted"),
                }
            )
            self.state["days"] = days[-KEEP_DAYS:]
            self.activity("day finished" if sess["complete"] else "stopped mid-session")
            self.save(force=True)
            self.day = None

    async def _run_conn(self, cn: Conn, session) -> None:
        """Hold one DXLink session for the day, reconnecting after a drop with the same
        subscriptions; after a refusal from DXLink, with the top three quarters of them."""
        raw = _raw_streamer()
        day = self.day
        while not day.stop.is_set():
            try:
                s = raw(session)
                s.book = day.book
                async with s:
                    cn.streamer, cn.error = s, ""
                    if cn.symbols:  # back after a drop
                        held = list(cn.symbols.items())
                        cn.symbols, cn.used = {}, 0
                        groups: dict[tuple, list[str]] = {}
                        for sym, evs in held:
                            groups.setdefault(evs, []).append(sym)
                        for evs, syms in groups.items():
                            await self._subscribe(cn, syms, evs)
                    cn.ready.set()
                    await day.stop.wait()
                return
            except Exception as exc:
                cn.streamer = None
                cn.error = f"{type(exc).__name__}: {exc}"[:300]
                day.sess["errors"].append(f"session {cn.idx}: {cn.error}")
                log.warning("DXLink session %d dropped: %s", cn.idx, cn.error)
                cn.reconnects += 1
                if cn.reconnects > MAX_RECONNECTS or day.stop.is_set():
                    self._release(cn, list(cn.symbols))
                    cn.dead = True
                    cn.ready.set()
                    return
                if "streamer error" in str(exc).lower() and len(cn.symbols) > 1:
                    items = list(cn.symbols)
                    keep = items[: len(items) * 3 // 4]
                    self._release(cn, items[len(keep) :])
                    cn.shed += len(items) - len(keep)
                await asyncio.sleep(min(30.0, 5.0 * cn.reconnects))

    def _release(self, cn: Conn, symbols: list[str]) -> None:
        """Contracts a session can no longer hold leave the day's set, so no stale rows follow."""
        day = self.day
        for sym in symbols:
            cn.symbols.pop(sym, None)
            day.held.pop(sym, None)
            day.book.tick_of.pop(sym, None)
        cn.used = sum(self.settings.cost(len(evs)) for evs in cn.symbols.values())

    async def _subscribe(self, cn: Conn, symbols: list[str], events: tuple[str, ...]) -> None:
        classes = _event_classes()
        if cn.aggregation is None:
            cn.aggregation = self.settings.row_aggregation
        for i in range(0, len(symbols), BATCH):
            part = [s for s in symbols[i : i + BATCH] if s not in cn.symbols]
            if not part or cn.streamer is None:
                continue
            for ev in events:
                await self.day.pace.take(len(part))
                await cn.streamer.subscribe(classes[ev], part, refresh_interval=cn.aggregation)
            for s in part:
                cn.symbols[s] = events
            cn.used += len(part) * self.settings.cost(len(events))

    async def _place(self, picks: list[Want]) -> int:
        """Subscribe wants in their order, filling each session before the next. A session's
        channels take tick aggregation if the first contracts it gets carry ticks."""
        day = self.day
        room = {cn.idx: cn.capacity - cn.used for cn in day.conns if cn.streamer is not None}
        by_conn: dict[int, list[Want]] = {}
        for w in picks:
            cost = self.settings.cost(len(w.events))
            target = next((i for i, r in room.items() if r >= cost), None)
            if target is None:
                break
            room[target] -= cost
            by_conn.setdefault(target, []).append(w)
        placed = 0
        for cn in day.conns:
            wants = by_conn.get(cn.idx, [])
            if not wants:
                continue
            if cn.aggregation is None:
                st = self.settings
                cn.aggregation = st.tick_aggregation if wants[0].ticks else st.row_aggregation
            for w in wants:  # ticks are kept from the first event on
                if w.ticks:
                    day.book.tick_of[w.contract.streamer] = w.contract.underlying
            groups: dict[tuple[str, ...], list[str]] = {}
            for w in wants:
                groups.setdefault(w.events, []).append(w.contract.streamer)
            for events, syms in groups.items():
                await self._subscribe(cn, syms, events)
            for w in wants:
                sym = w.contract.streamer
                if sym in cn.symbols:
                    day.held[sym] = w
                    placed += 1
                else:
                    day.book.tick_of.pop(sym, None)
            day.sess["held"] = len(day.held)
            self.save()
        return placed

    def _tally(self, tiers: dict[str, list[Want]], short: Counter) -> None:
        day = self.day
        sess = day.sess
        by_tier: Counter = Counter(w.tier for w in day.held.values())
        by_name: Counter = Counter(w.contract.underlying for w in day.held.values())
        sess["held"] = len(day.held)
        sess["tiers"] = {
            t: {"wanted": len(items), "held": by_tier.get(t, 0), "short": short.get(t, 0)}
            for t, items in tiers.items()
        }
        wanted_by_name: Counter = Counter(
            w.contract.underlying for items in tiers.values() for w in items
        )
        for n, info in sess.get("names", {}).items():
            info["wanted"] = wanted_by_name.get(n, 0)
            info["held"] = by_name.get(n, 0)
        sess["connections"] = [cn.view() for cn in day.conns]

    def _write_held(self) -> None:
        """The streamer symbols held today, for the collector's close-snapshot walk to skip."""
        day = self.day
        self.held_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.held_path.with_suffix(".tmp")
        tmp.write_text(f"date={day.win.day}\n" + "\n".join(sorted(day.held)) + "\n")
        tmp.replace(self.held_path)

    async def _session_loop(self, chains: dict[str, list[Contract]]) -> None:
        day = self.day
        win, book, sess, st = day.win, day.book, day.sess, self.settings
        rows: dict[str, list[pd.DataFrame]] = {}
        minute = max(win.start, pd.Timestamp.now(tz="UTC").floor("min") + pd.Timedelta(minutes=1))
        next_tick = time.monotonic() + st.tick_flush_seconds
        next_recompute = win.start + pd.Timedelta(minutes=st.recompute_minutes)
        while next_recompute <= minute:
            next_recompute += pd.Timedelta(minutes=st.recompute_minutes)
        eod_done = False
        while not day.stop.is_set() and minute <= win.end:
            wait = min(
                (minute - pd.Timestamp.now(tz="UTC")).total_seconds(),
                next_tick - time.monotonic(),
            )
            if wait > 0:
                try:
                    await asyncio.wait_for(day.stop.wait(), timeout=wait)
                    break
                except TimeoutError:
                    pass
            if time.monotonic() >= next_tick:
                await self._flush_ticks()
                next_tick = time.monotonic() + st.tick_flush_seconds
            if pd.Timestamp.now(tz="UTC") < minute:
                continue
            # A minute boundary: capture, and on schedule snapshot, recompute and flush.
            prices = {n: book.price(s) for n, s in day.under.items()}
            snapshot = list(day.held.items())
            frame = await asyncio.to_thread(minute_rows, book, snapshot, minute, prices, day.carry)
            await asyncio.to_thread(self._write_live, frame, minute)
            if not frame.empty:
                for name, part in frame.groupby("underlying", sort=False):
                    rows.setdefault(str(name), []).append(part)
            sess["rows"] += len(frame)
            sess["minutes"] += 1
            sess["last_minute"] = minute.isoformat()
            sess["quoted"] = len(frame)  # held contracts with a quote this minute
            sess["solved"] = int(frame["iv"].notna().sum()) if not frame.empty else 0
            sess["events"] = dict(book.counts)
            sess["connections"] = [cn.view() for cn in day.conns]
            if minute >= win.eod and not eod_done:
                await asyncio.to_thread(self._eod, snapshot, prices, minute)
                eod_done = True
            elif win.eod > minute >= next_recompute:
                await self._recompute(chains, prices, minute)
                next_recompute += pd.Timedelta(minutes=st.recompute_minutes)
            if sess["minutes"] % st.flush_minutes == 0:
                await asyncio.to_thread(self._flush_rows, rows)
                rows = {}
            self.save()
            minute += pd.Timedelta(minutes=1)
        await asyncio.to_thread(self._flush_rows, rows)
        await self._flush_ticks()

    def _write_live(self, frame: pd.DataFrame, minute: pd.Timestamp) -> None:
        """The minute's latest prices and contract rows, for the dashboard (collector.live)."""
        from alphasurface.collector import live

        day = self.day
        book = day.book
        rows = []
        for name, sym in day.under.items():
            rows.append(
                {
                    "symbol": name,
                    "bid": book.get(sym, "Quote", "bid_price"),
                    "ask": book.get(sym, "Quote", "ask_price"),
                    "last": book.get(sym, "Trade", "price"),
                    "mark": book.price(sym),
                    "prev_close": book.get(sym, "Summary", "prev_day_close_price"),
                    "day_close": book.get(sym, "Summary", "day_close_price"),
                    "at": minute,
                }
            )
        try:
            live.write_underlyings(self.config, rows)
            if not frame.empty:
                settle = {w.contract.streamer: w.contract.settlement for w in day.held.values()}
                prev = {r["symbol"]: r["prev_close"] for r in rows}
                frame = frame.assign(
                    settlement=frame["symbol"].map(settle),
                    underlying_prev=frame["underlying"].map(prev),
                )
                for name, part in frame.groupby("underlying", sort=False):
                    live.write_options(self.config, str(name), part)
        except Exception:
            log.warning("could not write the live snapshot", exc_info=True)

    def _flush_rows(self, rows: dict[str, list[pd.DataFrame]]) -> None:
        for name, parts in rows.items():
            try:
                frame = pd.concat(parts, ignore_index=True)
                writer.append_session(
                    frame, "option_quotes_1m", self.config, name, self.day.win.day
                )
            except Exception:
                log.warning("could not store %s one-minute rows", name, exc_info=True)

    async def _flush_ticks(self) -> None:
        day = self.day
        pending = day.book.take_ticks()
        if not pending:
            return

        def write() -> int:
            n = 0
            for name, items in pending.items():
                try:
                    df = tick_frame(day.book, name, items)
                    writer.append_session(df, "option_ticks", self.config, name, day.win.day)
                    n += len(df)
                except Exception:
                    log.warning("could not store %s ticks", name, exc_info=True)
            return n

        day.sess["ticks"] += await asyncio.to_thread(write)

    def _eod(self, snapshot: list[tuple[str, Want]], prices: dict[str, float], minute) -> None:
        from alphasurface.collector import feed

        n = 0
        for frame in eod_chain(self.day.book, snapshot, prices, self.day.under).values():
            frame.insert(0, "ts", minute)
            feed.store_chain(frame, "tastytrade", self.config)
            n += len(frame)
        self.day.sess["eod"] = {"at": minute.isoformat(), "rows": n}

    async def _recompute(self, chains: dict[str, list[Contract]], prices, minute) -> None:
        """Bands from live prices and live at-the-money vols (the morning's where an expiry has
        no Greeks yet); add what entered, drop nothing."""
        day = self.day
        live: dict[str, list[tuple[str, float, float]]] = {}
        for sym, w in day.held.items():
            iv = day.book.get(sym, "Greeks", "volatility")
            if iv > 0:
                live.setdefault(w.contract.underlying, []).append(
                    (w.contract.expiry, w.contract.strike, iv)
                )
        ivs = {n: dict(v) for n, v in day.ivs.items()}
        for n, obs in live.items():
            ivs.setdefault(n, {}).update(bands.atm_iv(obs, prices.get(n, math.nan)))
        spots = {
            n: p if p > 0 else day.sess.get("names", {}).get(n, {}).get("spot", math.nan)
            for n, p in prices.items()
        }
        tiers = wanted(
            self.uni, chains, spots, ivs, minute, day.win.close, self.settings, day.fallback
        )
        picks, short = choose(
            tiers, self.settings, set(day.held), day.used(), self.settings.capacity
        )
        if picks:
            await self._place(picks)
            self._write_held()
        day.sess["additions"].append(
            {"at": minute.isoformat(), "added": len(picks), "short": sum(short.values())}
        )
        self._tally(tiers, short)

    # --- Dry run ----------------------------------------------------------------------

    def plan(
        self,
        spots: dict[str, float] | None = None,
        stored_only: bool = False,
        at: pd.Timestamp | None = None,
    ) -> dict:
        """What a session's selection would hold, without subscribing: listed contracts, wants
        per tier and what the budget fits under both ways of counting subscriptions. With
        stored_only, from the latest stored contract lists and closes (no chain requests); at
        is when the selection is made (default now), which sets each expiry's days left."""
        now = at or self.now()
        day = now.tz_convert(NY).strftime("%Y-%m-%d")
        chains = self.stored_contracts(day, latest=True) if stored_only else self.contracts(day)
        ivs, fallback, source = self.ivs(day)
        if spots is None:
            spots = {n: self.stored_spot(n) for n in self.uni.recorded}
        s = clock.session(now)
        close = s[1] if s else None
        tiers = wanted(self.uni, chains, spots, ivs, now, close, self.settings, fallback)
        out: dict = {
            "at": now.isoformat(),
            "listed": sum(len(v) for v in chains.values()),
            "tiers": {t: len(v) for t, v in tiers.items()},
            "iv_source": dict(Counter(source.values())),
            "no_price": [n for n in self.uni.recorded if not spots.get(n, 0) > 0],
        }
        for count in ("event", "symbol"):
            st = Settings(**{**vars(self.settings), "count": count})
            under = len(self.uni.underlyings) * st.cost(len(UNDERLYING_EVENTS))
            limit = int(st.capacity * (1 - st.reserve))
            picks, short = choose(tiers, st, set(), under, limit)
            out[count] = {
                "capacity": limit,
                "used": under + sum(st.cost(len(w.events)) for w in picks),
                "held": len(picks),
                "by_tier": dict(Counter(w.tier for w in picks)),
                "short": dict(short),
                "ramp_minutes": st.ramp_minutes(),
            }
        return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Alpha Surface intraday option recorder.")
    parser.add_argument("--status", action="store_true", help="print the state file")
    parser.add_argument(
        "--check", action="store_true", help="exit 1 unless the recorder wrote a heartbeat lately"
    )
    parser.add_argument(
        "--plan", action="store_true", help="what today's selection would hold; no streaming"
    )
    args = parser.parse_args()
    config = load_config()
    if args.check:
        path = config.data_dir / "collector" / "recorder.json"
        try:
            beat = json.loads(path.read_text()).get("service", {}).get("heartbeat")
        except (OSError, ValueError):
            beat = None
        age = pd.Timestamp.now(tz="UTC") - pd.Timestamp(beat) if beat else None
        raise SystemExit(0 if age is not None and age < HEALTHY_WITHIN else 1)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    rec = Recorder(config)
    if args.status:
        print(json.dumps(rec.state, indent=1, default=str))
        return
    if args.plan:
        print(json.dumps(rec.plan(), indent=1, default=str))
        return

    def stop(*_):
        rec.stopping.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    rec.run_forever()


if __name__ == "__main__":
    main()

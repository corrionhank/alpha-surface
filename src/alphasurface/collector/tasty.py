"""tastytrade connection: one session per process, read-only calls only.

The SDK is async; Streamlit and the CLI are not. One daemon thread owns an event loop and the
Session, and callers hand it work. One process means one session and one token refresh every
~15 minutes, which is what the API asks for.

Quotes come from the DXLink streamer, not REST: one connection per process, kept open, with a
live cache of the latest Quote, Trade and Summary per symbol. A request subscribes only to what
is not cached yet, waits briefly for the first events, and reads the cache. (The REST snapshot,
/market-data/by-type, answers 403 for this account.) Candles ride the same connection: a request
subscribes from an explicit start time, collects until the stream goes quiet, and unsubscribes.

Limits this respects (developer.tastytrade.com, rate limits and backoff):
  - No published REST quota; bursts get 429 with no headers. At most CONCURRENCY requests in
    flight, and 429 / 5xx / network errors back off exponentially with jitter, MAX_TRIES at most.
  - Too many failed logins block the IP for about 8 hours. A failed token refresh is never
    retried: the client stops and reports it until the process restarts.
  - DXLink: 5 sessions per credential set (this uses one per process), 25,000 subscriptions per
    session (capped at MAX_SYMBOLS x 3 event types here, oldest dropped first), 10,000
    subscription changes a minute (sent in batches of SUB_BATCH).

Read endpoints only. Nothing here imports or calls order entry (Development principle 3).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import random
import re
import threading
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import datetime
from typing import Any

import httpx

from alphasurface.config import Tastytrade, load_config

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)


def _quiet_sdk() -> None:
    """Keep the SDK's logger at WARNING. Importing the SDK sets it to DEBUG, which logs every
    streamer frame in full: megabytes a minute during a backfill."""
    logging.getLogger("tastytrade").setLevel(logging.WARNING)


_quiet_sdk()

CONCURRENCY = 4
MAX_TRIES = 4
MAX_SYMBOLS = 6000  # x3 event types stays under DXLink's 25,000 per session; a 1Y surface fits
SUB_BATCH = 500  # symbols per subscription message, so no message is "too long"


class NotConfigured(RuntimeError):
    """No credentials in .env, or the last sign-in failed."""


class _Retry(Exception):
    def __init__(self, status: int, url: str):
        super().__init__(f"HTTP {status} from {url}")
        self.status = status


async def _check(response: httpx.Response) -> None:
    """httpx response hook: turn throttling and server errors into a retryable exception before
    the SDK tries to parse them."""
    if response.status_code == 429 or response.status_code >= 500:
        raise _Retry(response.status_code, response.request.url.path)


class _Client:
    def __init__(self, creds: Tastytrade):
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True, name="tastytrade").start()
        self._sem: asyncio.Semaphore | None = None
        self._session = self.run(self._open(creds))
        self.stream = _Stream(self)

    async def _open(self, creds: Tastytrade):
        from tastytrade import Session

        _quiet_sdk()  # the SDK is first imported here or just before, and its import sets DEBUG
        self._sem = asyncio.Semaphore(CONCURRENCY)
        session = Session(
            creds.client_secret,
            creds.refresh_token,
            is_test=creds.sandbox,
            timeout=20,
            event_hooks={"response": [_check]},
        )
        await session.refresh()  # fail here, once, rather than inside every later call
        return session

    def run(self, coro: Awaitable[Any], timeout: float = 90) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    async def call(self, fn: Callable[..., Awaitable[Any]], *args: Any, **kwargs: Any) -> Any:
        """fn(session, *args) under the concurrency cap, with backoff on throttling."""
        assert self._sem is not None
        for attempt in range(1, MAX_TRIES + 1):
            try:
                async with self._sem:
                    return await fn(self._session, *args, **kwargs)
            except (_Retry, httpx.TransportError) as exc:
                if attempt == MAX_TRIES:
                    raise
                wait = min(8.0, 0.5 * 2 ** (attempt - 1)) * (0.5 + random.random())
                log.warning("tastytrade %s, retry %d in %.1fs", exc, attempt, wait)
                await asyncio.sleep(wait)
        raise AssertionError("unreachable")


_lock = threading.Lock()
_client: _Client | None = None
_failed: str | None = None


def streaming_allowed() -> bool:
    """Whether this process may open a DXLink connection. The dashboard runs with
    ALPHASURFACE_STREAMING=off: during the session the recorder holds every DXLink session a
    login allows, and the dashboard reads its snapshot from the store (collector.live)."""
    return os.environ.get("ALPHASURFACE_STREAMING", "on").strip().lower() not in (
        "off",
        "0",
        "false",
        "no",
    )


def close_stream() -> bool:
    """Close this process's DXLink connection, freeing its session for the recorder. Returns
    whether one was open. The next quote or candle request opens it again."""
    c = _client
    if c is None or c.stream.task is None:
        return False
    c.run(c.stream.close(), timeout=30)
    return True


def ready() -> bool:
    """Credentials present and well formed, and no failed sign-in so far in this process."""
    return load_config().tastytrade.ready and _failed is None


def problem() -> str:
    """Why tastytrade is unavailable in this process, "" when it is usable or not tried yet."""
    if _failed is not None:
        return f"tastytrade sign-in failed, not retrying until restart: {_failed}"
    return load_config().tastytrade.problem


def connected() -> bool:
    return _client is not None


def client() -> _Client:
    global _client, _failed
    if _client is not None:
        return _client
    with _lock:
        if _client is not None:
            return _client
        if _failed is not None:
            raise NotConfigured(f"tastytrade sign-in failed earlier, not retrying: {_failed}")
        creds = load_config().tastytrade
        if creds.problem:  # caught here, before a sign-in attempt counts against the IP
            raise NotConfigured(creds.problem)
        try:
            _client = _Client(creds)
        except Exception as exc:  # do not retry a refresh grant: repeated failures block the IP
            _failed = f"{type(exc).__name__}: {exc}"[:200]
            raise NotConfigured(f"tastytrade sign-in failed: {_failed}") from exc
    return _client


def _gather(calls: list[Awaitable[Any]]) -> list[Any]:
    async def go():
        return await asyncio.gather(*calls)

    return client().run(go())


def metrics(symbols: list[str]) -> list:
    """Market metrics (IV rank and percentile, IVx, HV, per-expiry IV) for the symbols."""
    from tastytrade.metrics import get_market_metrics

    c = client()
    chunks = [symbols[i : i + 50] for i in range(0, len(symbols), 50)]
    return [m for part in _gather([c.call(get_market_metrics, ch) for ch in chunks]) for m in part]


def metrics_raw(symbols: list[str]) -> list[dict]:
    """Market metrics as tastytrade returns them, every field, one dict per symbol it knows.
    A symbol it has no metrics for is simply absent."""
    c = client()

    async def fetch(session, chunk: list[str]) -> list[dict]:
        data = await session._get("/market-metrics", params={"symbols": ",".join(chunk)})
        return list(data.get("items", []))

    chunks = [symbols[i : i + 50] for i in range(0, len(symbols), 50)]
    return [m for part in _gather([c.call(fetch, ch) for ch in chunks]) for m in part]


def equities_raw(symbols: list[str]) -> list[dict]:
    """Instrument records for equities, ETFs and indexes, every field as returned. Some indexes
    (VIX9D, VIX3M, VVIX) have none."""
    c = client()

    async def fetch(session, chunk: list[str]) -> list[dict]:
        data = await session._get(
            "/instruments/equities", params={"symbol[]": chunk, "per-page": 250}
        )
        return list(data.get("items", []))

    chunks = [symbols[i : i + 100] for i in range(0, len(symbols), 100)]
    return [e for part in _gather([c.call(fetch, ch) for ch in chunks]) for e in part]


def futures_raw(product_codes: list[str]) -> list[dict]:
    """Every listed contract of these futures products (ES, NQ, VX), every field as returned:
    expiration, last trade and first notice dates, multiplier, tick size, streamer symbol."""
    c = client()

    async def fetch(session) -> list[dict]:
        data = await session._get(
            "/instruments/futures",
            params={"product-code[]": [p.lstrip("/") for p in product_codes], "per-page": 250},
        )
        return list(data.get("items", []))

    return c.run(c.call(fetch))


CHAIN_TTL = 3600  # listed expiries and strikes change a few times a day at most
_chains: dict[str, tuple[float, list]] = {}
_chains_lock = threading.Lock()


def nested_chain(symbol: str) -> list:
    """Every listed expiry and strike, with option symbols. Definitions, not quotes, so one
    fetch per symbol an hour serves every page, scan and collector run in this process."""
    from tastytrade.instruments import NestedOptionChain

    with _chains_lock:
        hit = _chains.get(symbol)
        if hit and time.monotonic() - hit[0] < CHAIN_TTL:
            return hit[1]
    c = client()
    chains = c.run(c.call(NestedOptionChain.get, symbol))
    with _chains_lock:
        _chains[symbol] = (time.monotonic(), chains)
    return chains


def front_month(product_code: str) -> str | None:
    """Streamer symbol of a futures product's active month (ES -> /ESZ26:XCME), or None."""
    from tastytrade.instruments import Future

    c = client()
    listed = c.run(c.call(Future.get, product_codes=[product_code]))
    active = [f for f in listed if f.active_month and f.streamer_symbol]
    if not active:
        active = sorted((f for f in listed if f.streamer_symbol), key=lambda f: f.expiration_date)
    return active[0].streamer_symbol if active else None


def risk_free_rate() -> float:
    """tastytrade's published risk-free rate, as it reports it (see alphasurface.collector.feed for units)."""
    from tastytrade.metrics import get_risk_free_rate

    c = client()
    return float(c.run(c.call(get_risk_free_rate)))


def search(phrase: str) -> list[tuple[str, str]]:
    """(symbol, description) matches for a search phrase. The SDK returns nothing on an HTTP
    error rather than raising, so an empty list can also mean the search failed."""
    from tastytrade.search import symbol_search

    c = client()
    return [(r.symbol, r.description) for r in c.run(c.call(symbol_search, phrase))]


def positions() -> list:
    """Open positions in every account this login can see, with marks. Read-only. Each comes
    back carrying its account number; callers keep instrument fields only (present.book)."""
    from tastytrade import Account

    c = client()

    async def fetch(session):
        accounts = await Account.get(session)
        found = []
        for account in accounts if isinstance(accounts, list) else [accounts]:
            found += await account.get_positions(session, include_marks=True)
        return found

    return c.run(c.call(fetch))


def equity_description(symbol: str) -> str:
    from tastytrade.instruments import Equity

    c = client()
    return str(c.run(c.call(Equity.get, symbol)).description or "")


def level() -> str:
    """Market-data level the quote token carries, e.g. 'demo' or real-time. Cached per process."""
    global _level
    if _level is None:
        c = client()

        async def fetch(session):
            return (await session._get("/api-quote-tokens")).get("level", "unknown")

        _level = str(c.run(c.call(fetch)))
    return _level


_level: str | None = None
_status: dict | None = None


def feed_status() -> dict:
    """Whether this account's quotes are delayed, and the quote token level. Cached per process.

    Delayed comes from the customer record's has-delayed-quotes flag. That record also holds
    personal details, so only the flag and is-professional are read from it, and nothing from
    it is logged or stored. delayed is None when the record cannot be read.
    """
    global _status
    if _status is None:
        c = client()

        async def fetch(session):
            data = await session._get("/customers/me")
            return data.get("has-delayed-quotes", data.get("has_delayed_quotes"))

        try:
            flag = c.run(c.call(fetch))
            delayed = None if flag is None else bool(flag)
        except Exception as exc:
            log.warning("tastytrade feed status unavailable: %s", type(exc).__name__)
            delayed = None
        try:
            lvl = level()
        except Exception:
            lvl = ""
        _status = {"delayed": delayed, "level": lvl}
    return _status


def stream_quotes(
    symbols: list[str], wait: float = 3.0, retry_missing: bool = False
) -> dict[str, dict]:
    """Latest bid, ask, last, day volume, open interest and prior close per streamer symbol.

    Symbols are dxfeed streamer symbols: SPY, VIX, or .SPY261016C700 for an option (the nested
    chain lists them). Waits up to `wait` seconds for symbols seen for the first time; anything
    still silent after that is left out. retry_missing=True also waits for symbols subscribed
    earlier that have not quoted yet (a chain's second pass); left False, a symbol the feed
    never carries does not slow every later call.
    """
    c = client()
    return c.run(
        c.stream.snapshot(list(dict.fromkeys(symbols)), wait, retry_missing), timeout=wait + 60
    )


def candles(
    symbol: str, interval: str, start: datetime, timeout: float = 15.0, quiet: float = 1.0
) -> list:
    """Candle events for one streamer symbol from `start`, aligned to the session: intraday
    candles cover the regular session (so 1h bars open at 09:30, as Yahoo's do) and daily ones
    are the official bars. start is required: dxfeed's default is 2001, a full-history pull.
    Collects until the snapshot ends or nothing new arrives for `quiet` seconds, then
    unsubscribes."""
    return candles_many([symbol], interval, start, timeout, quiet)[symbol]


def candles_many(
    symbols: list[str], interval: str, start: datetime, timeout: float = 60.0, quiet: float = 2.0
) -> dict[str, list]:
    """candles() for several streamer symbols in one subscription message, keyed by symbol. A
    symbol the feed has nothing for comes back as an empty list. Callers pace these requests
    (collector.pacing): each symbol is two subscription changes."""
    if start is None:
        raise ValueError("candles need an explicit start time")
    c = client()
    wanted = list(dict.fromkeys(symbols))
    return c.run(c.stream.candles(wanted, interval, start, timeout, quiet), timeout=timeout + 30)


def _f(x) -> float:
    return math.nan if x is None else float(x)


class _Stream:
    """One DXLink connection and a cache of the latest event of each kind per symbol."""

    def __init__(self, owner: _Client):
        self.owner = owner
        self.cache: dict[str, dict[str, Any]] = {}
        self.order: dict[str, None] = {}  # subscribed symbols, oldest first
        self.streamer = None
        self.task: asyncio.Task | None = None
        self.up: asyncio.Event | None = None
        self.fails = 0
        self.bars: dict[
            tuple[str, str], dict[int, Any]
        ] = {}  # open candle requests by (symbol, period)
        self.bars_done: set[tuple[str, str]] = set()
        self.bar_locks: dict[tuple[str, str], asyncio.Lock] = {}

    async def _run(self) -> None:
        from tastytrade import DXLinkStreamer
        from tastytrade.dxfeed import Candle, Quote, Summary, Trade

        try:
            async with DXLinkStreamer(self.owner._session) as streamer:
                self.streamer, self.fails = streamer, 0
                if self.order:  # resubscribe after a reconnect
                    await self._subscribe(list(self.order))
                self.up.set()
                await asyncio.gather(
                    *(self._pump(streamer, cls) for cls in (Quote, Trade, Summary)),
                    self._pump_candles(streamer, Candle),
                )
        except Exception as exc:  # dropped connection: the next snapshot reconnects, backed off
            self.fails += 1
            log.warning("tastytrade streamer stopped: %s", exc)
        finally:
            self.streamer = None
            self.up = None

    async def _pump(self, streamer, cls) -> None:
        name = cls.__name__
        async for event in streamer.listen(cls):
            self.cache.setdefault(event.event_symbol, {})[name] = event

    async def _pump_candles(self, streamer, cls) -> None:
        async for event in streamer.listen(cls):
            key = candle_key(event.event_symbol)
            buf = self.bars.get(key)
            if buf is None:
                continue  # a request that already finished
            if event.remove:
                buf.pop(event.time, None)
            else:
                buf[event.time] = event
            if event.snapshot_end or event.snapshot_snip:
                self.bars_done.add(key)

    async def candles(
        self, symbols: list[str], interval: str, start: datetime, timeout: float, quiet: float
    ) -> dict[str, list]:
        keys = sorted((sym, candle_period(interval)) for sym in symbols)
        async with AsyncExitStack() as held:  # one request per key at a time, locked in order
            for key in keys:
                await held.enter_async_context(self.bar_locks.setdefault(key, asyncio.Lock()))
            return await self._candles(symbols, interval, start, timeout, quiet)

    async def _candles(
        self, symbols: list[str], interval: str, start: datetime, timeout: float, quiet: float
    ) -> dict[str, list]:
        await self._ensure_up()
        unit = candle_period(interval)  # asked for as the feed echoes it, or no event matches
        # Session-aligned, and without the SDK's regular-hours flag (tho=true). Alignment
        # already keeps intraday candles to the regular session. The flag only harms daily
        # ones: they come back rebuilt from intraday trades, with about 40% of the day's
        # volume, some days missing and nothing before late 2022 (docs/probe-results.md).
        period = f"{unit},a=s"
        keys = [(sym, unit) for sym in symbols]
        for key in keys:
            self.bars[key] = {}
            self.bars_done.discard(key)
        loop = asyncio.get_running_loop()
        bufs: dict[tuple[str, str], dict[int, Any]] = {}
        try:
            await self.streamer.subscribe_candle(
                symbols, period, start_time=start, extended_trading_hours=True
            )
            deadline, seen, changed = loop.time() + timeout, -1, loop.time()
            while loop.time() < deadline:
                await asyncio.sleep(0.2)
                count = sum(len(self.bars[k]) for k in keys)
                if count != seen:
                    seen, changed = count, loop.time()
                elif all(k in self.bars_done for k in keys) or (
                    count and loop.time() - changed > quiet
                ):
                    break
        finally:
            for key in keys:
                bufs[key] = self.bars.pop(key, {})
                self.bars_done.discard(key)
                if self.streamer is not None:
                    await self.streamer.unsubscribe_candle(
                        key[0], period, extended_trading_hours=True
                    )
        cutoff = start.timestamp() * 1000
        return {
            sym: [e for t, e in sorted(bufs[(sym, unit)].items()) if t >= cutoff and e.close]
            for sym in symbols
        }

    async def _subscribe(self, symbols: list[str]) -> None:
        from tastytrade.dxfeed import Quote, Summary, Trade

        for i in range(0, len(symbols), SUB_BATCH):
            part = symbols[i : i + SUB_BATCH]
            for cls in (Quote, Trade, Summary):
                await self.streamer.subscribe(cls, part, refresh_interval=0.5)

    async def _trim(self) -> None:
        from tastytrade.dxfeed import Quote, Summary, Trade

        extra = len(self.order) - MAX_SYMBOLS
        if extra <= 0:
            return
        drop = list(self.order)[:extra]
        for cls in (Quote, Trade, Summary):
            await self.streamer.unsubscribe(cls, drop)
        for sym in drop:
            self.order.pop(sym, None)
            self.cache.pop(sym, None)

    async def close(self) -> None:
        task, self.task = self.task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        self.streamer, self.up = None, None
        self.cache.clear()
        self.order.clear()

    async def _ensure_up(self) -> None:
        if self.streamer is not None:
            return
        if not streaming_allowed():
            raise NotConfigured(
                "this process does not stream: the recorder holds the DXLink sessions"
            )
        if self.task is None or self.task.done():
            if self.fails:
                await asyncio.sleep(min(30.0, 2.0**self.fails))
            self.up = asyncio.Event()
            self.task = asyncio.create_task(self._run())
        await asyncio.wait_for(self.up.wait(), timeout=20)

    async def snapshot(
        self, symbols: list[str], wait: float, retry_missing: bool = False
    ) -> dict[str, dict]:
        await self._ensure_up()
        new = [s for s in symbols if s not in self.order]
        for sym in symbols:  # most recently used goes to the back
            self.order.pop(sym, None)
            self.order[sym] = None
        if new:
            await self._subscribe(new)
        waiting = (
            [s for s in symbols if "Quote" not in self.cache.get(s, {})] if retry_missing else new
        )
        if waiting:
            deadline = asyncio.get_running_loop().time() + wait
            while asyncio.get_running_loop().time() < deadline:
                if all("Quote" in self.cache.get(s, {}) for s in waiting):
                    break
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.3)  # let Trade and Summary land behind the Quote
        if new:
            await self._trim()
        return {s: _row(self.cache[s]) for s in symbols if s in self.cache}


_PERIOD = re.compile(r"(\d+(?:\.\d+)?)?([A-Za-z]+)")


def candle_period(period: str) -> str:
    """A candle period as dxfeed writes it: a single unit carries no count, so 1d is d and 1h is
    h, while 5m stays 5m. The feed echoes this form in event symbols whatever was asked for."""
    m = _PERIOD.fullmatch(period.strip())
    if m is None:
        return period
    count, unit = m.groups()
    return unit if count is None or float(count) == 1 else f"{count}{unit}"


def candle_key(event_symbol: str) -> tuple[str, str]:
    """(symbol, period) of a candle event symbol: SPY{=5m,a=s} -> (SPY, 5m), and
    SPY{=d,a=s,tho=true} -> (SPY, d). dxfeed may reorder the attributes, so they are parsed
    rather than matched as a string, and the period is read through candle_period."""
    base, _, attrs = event_symbol.partition("{")
    period = next((a[1:] for a in attrs.rstrip("}").split(",") if a.startswith("=")), "")
    return base, candle_period(period)


def mark(row: dict) -> float:
    """Mid of a two-sided market; else the last trade, the session close, the prior close."""
    bid, ask = row["bid"], row["ask"]
    if bid == bid and ask == ask and bid > 0 and ask >= bid:
        return (bid + ask) / 2
    for x in (row["last"], row["day_close"], row["prev_close"]):
        if x == x and x > 0:
            return x
    return math.nan


def _row(events: dict[str, Any]) -> dict:
    q, t, m = events.get("Quote"), events.get("Trade"), events.get("Summary")
    return {
        "bid": _f(q.bid_price) if q else math.nan,
        "ask": _f(q.ask_price) if q else math.nan,
        "last": _f(t.price) if t else math.nan,
        "volume": _f(t.day_volume) if t and t.day_volume is not None else 0.0,
        "last_time": t.time if t else None,
        "open_interest": float(m.open_interest) if m and m.open_interest is not None else 0.0,
        "prev_close": _f(m.prev_day_close_price) if m else math.nan,
        "day_close": _f(m.day_close_price) if m else math.nan,
    }

"""Same-day expiry watcher: a background thread that re-prices today's index chains every second
and keeps a book of the mispricings they show (derive.mispricing).

The DXLink streamer (collector.tasty) keeps every subscribed quote current, so after the first
pull a chain is a cache read of about 20 ms and a scan costs the pricing, about 0.1 s. The thread
scans each watched root during the regular session and idles outside it, so the scan goes on while
another page is open. A mispricing counts once it shows on CONFIRM scans in a row, which drops a
quote that flickers through one bad print; when it goes away it moves to the session log, and the
logged ones are appended to the mispricings table every FLUSH_EVERY. A chain pull is stored at most
every STORE_EVERY per root, like the pages' pulls. Read-only: nothing here can place an order.
"""

from __future__ import annotations

import copy
import logging
import math
import threading
import time
from dataclasses import dataclass, field

import pandas as pd

from alphasurface import clock
from alphasurface.collector import feed
from alphasurface.config import Config, load_config
from alphasurface.derive import fair_value as fv
from alphasurface.derive import mispricing as mp
from alphasurface.derive import vol_surface as vs
from alphasurface.storage import reference

log = logging.getLogger(__name__)

ET = "America/New_York"
# Roots with a same-day expiry every session, and the stored index whose bars give realized vol.
# RUT lists dailies too, but the feed carries no RUT index price to build a chain around.
ROOTS = {"NDX": "^NDX", "SPX": "^GSPC", "XSP": "^GSPC"}
TICK = {"XSP": 0.01}  # smallest edge worth a signal, points; 0.05 elsewhere
INTERVAL = 1.0  # seconds between scans of every watched root
CONFIRM = 2  # scans in a row before a mispricing counts
STORE_EVERY = pd.Timedelta(minutes=5)
FLUSH_EVERY = pd.Timedelta(minutes=5)
RATE_EVERY = pd.Timedelta(hours=1)
LOG_MAX = 500
AUTOSTART = True  # tests turn the thread off and call scan() themselves


@dataclass
class Book:
    """The latest scan of one root and the mispricings it carries."""

    symbol: str
    expiry: fv.Expiry | None = None
    prev_close: float = math.nan
    coverage: float = math.nan
    scanned: pd.Timestamp | None = None
    took: float = math.nan  # seconds the last scan took
    note: str = ""  # why there is no expiry to show
    open: dict[tuple, mp.Event] = field(default_factory=dict)
    log: list[mp.Event] = field(default_factory=list)  # closed and confirmed, newest first

    def active(self) -> list[mp.Event]:
        """Open mispricings past confirmation, largest edge first."""
        live = [ev for ev in self.open.values() if ev.scans >= CONFIRM]
        return sorted(live, key=lambda ev: ev.edge, reverse=True)


def todays_chain(source: str, symbol: str, now: pd.Timestamp, store: bool) -> pd.DataFrame | None:
    """Today's chain for a root, None when it lists no same-day expiry or that one has settled."""
    today = now.tz_convert(ET).strftime("%Y-%m-%d")
    if vs.settlement_time(today, "PM") <= now or today not in feed.expirations(source, symbol):
        return None
    return feed.chain(source, symbol, [today], store=store)


class Watcher:
    def __init__(self, source: str, config: Config | None = None):
        self.source, self.config = source, config or load_config()
        self.books: dict[str, Book] = {}
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.stored: dict[str, pd.Timestamp] = {}
        self.pending: list[tuple[str, mp.Event]] = []
        self.flushed = pd.Timestamp.now(tz="UTC")
        self._rate: tuple[float, pd.Timestamp] | None = None

    def watch(self, symbol: str) -> None:
        """Add a root to the scan; the thread starts with the first one."""
        with self.lock:
            self.books.setdefault(symbol, Book(symbol))
        if AUTOSTART and (self.thread is None or not self.thread.is_alive()):
            self.thread = threading.Thread(target=self._loop, name="zero-dte", daemon=True)
            self.thread.start()

    def book(self, symbol: str) -> Book:
        """A copy of a root's book, safe to read while the thread scans."""
        with self.lock:
            b = self.books.get(symbol) or Book(symbol)
            out = copy.copy(b)
            out.open = {k: copy.copy(ev) for k, ev in b.open.items()}
            out.log = list(b.log)
            return out

    def rate(self, now: pd.Timestamp) -> float:
        if self._rate is None or now - self._rate[1] >= RATE_EVERY:
            self._rate = (feed.risk_free_rate(config=self.config)[0], now)
        return self._rate[0]

    def scan(self, symbol: str, now: pd.Timestamp | None = None) -> None:
        """Pull, price and check one root once."""
        now = now or pd.Timestamp.now(tz="UTC")
        start = time.monotonic()
        try:
            last = self.stored.get(symbol)
            store = last is None or now - last >= STORE_EVERY
            chain = todays_chain(self.source, symbol, now, store)
            if store and chain is not None:
                self.stored[symbol] = now
            ex = fv.price(chain, self.rate(now)) if chain is not None and len(chain) else None
            if ex is None:
                note = f"No {symbol} expiry left today."
            elif ex.smile is None:
                note = "Too few two-sided quotes to fit a smile."
            else:
                note = ""
            signals = mp.detect(ex, TICK.get(symbol, 0.05)) if ex and not note else mp.empty()
        except Exception as exc:  # the next scan tries again; the page says why it is stale
            log.warning("0DTE scan of %s failed", symbol, exc_info=True)
            with self.lock:
                self.books.setdefault(symbol, Book(symbol)).note = f"Scan failed: {exc}"
            return

        with self.lock:
            b = self.books.setdefault(symbol, Book(symbol))
            b.open, closed = mp.track(b.open, signals, ex.expiry if ex else "", now)
            self._close(symbol, b, closed)
            b.expiry, b.scanned, b.note = ex, now, note
            b.took = time.monotonic() - start
            if chain is not None and len(chain):
                prev = chain.get("underlying_prev")
                b.prev_close = float(prev.iloc[0]) if prev is not None else math.nan
                b.coverage = float(chain.attrs.get("coverage", math.nan))
        self._flush(now)

    def _close(self, symbol: str, b: Book, closed: list[mp.Event]) -> None:
        kept = [ev for ev in closed if ev.scans >= CONFIRM]
        b.log = (sorted(kept, key=lambda ev: ev.first_seen, reverse=True) + b.log)[:LOG_MAX]
        self.pending += [(symbol, ev) for ev in kept]

    def _flush(self, now: pd.Timestamp, force: bool = False) -> None:
        if not self.pending or (not force and now - self.flushed < FLUSH_EVERY):
            return
        with self.lock:
            pending, self.pending, self.flushed = self.pending, [], now
        if self.source in feed.NOT_STORED:
            return
        rows = pd.DataFrame(
            [
                {
                    "collected_at": now,
                    "source": self.source,
                    "symbol": symbol,
                    "expiry": ev.expiry,
                    "rule": ev.rule,
                    "basis": ev.basis,
                    "legs": ev.legs,
                    "first_seen": ev.first_seen,
                    "last_seen": ev.last_seen,
                    "scans": ev.scans,
                    "peak_edge": ev.peak,
                    "last_edge": ev.edge,
                    "quote": ev.quote,
                    "bound": ev.bound,
                }
                for symbol, ev in pending
            ]
        )
        try:
            reference.append(rows, "mispricings", self.config)
        except Exception:
            log.warning("could not store %d mispricings", len(rows), exc_info=True)

    def _loop(self) -> None:
        while True:
            try:
                now = pd.Timestamp.now(tz="UTC")
                if not clock.is_open(now):
                    with self.lock:  # whatever is open ended with the session
                        for symbol, b in self.books.items():
                            b.open, closed = mp.track(b.open, mp.empty(), "", now)
                            self._close(symbol, b, closed)
                    self._flush(now, force=True)
                    time.sleep(30)
                    continue
                start = time.monotonic()
                for symbol in list(self.books):
                    self.scan(symbol)
                time.sleep(max(INTERVAL - (time.monotonic() - start), 0.05))
            except Exception:  # never let the thread die; back off and go again
                log.warning("0DTE watcher loop error", exc_info=True)
                time.sleep(5)

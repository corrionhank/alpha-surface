"""Request budgets for the long-running collector, so years of collection never burst.

tastytrade publishes two limits that matter here (collector.tasty): DXLink allows 10,000
subscription changes a minute per session, and REST has no published quota but answers bursts
with 429. The collector spends well under both: a token bucket per budget, refilled per minute,
and a daily cap on how many contracts the history backfill may request. Waiting is the only
response to an empty bucket; nothing is dropped.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable


class Bucket:
    """Token bucket: `per_minute` tokens a minute, at most `per_minute` banked. take(n) blocks
    until n are available; a request larger than the bucket waits for a full one and runs, so a
    big chain still goes through, just alone."""

    def __init__(
        self,
        per_minute: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if per_minute <= 0:
            raise ValueError("a budget needs a positive rate")
        self.rate = per_minute / 60.0
        self.capacity = float(per_minute)
        self.tokens = self.capacity
        self.clock, self.sleep = clock, sleep
        self.at = clock()
        self.spent = 0.0
        self.waited = 0.0
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.at) * self.rate)
        self.at = now

    def take(self, n: float = 1.0) -> float:
        """Spend n tokens, waiting as long as needed. Returns the seconds waited."""
        need = min(float(n), self.capacity)
        waited = 0.0
        with self._lock:
            self._refill()
            while self.tokens < need:
                pause = (need - self.tokens) / self.rate
                self.sleep(pause)
                waited += pause
                self._refill()
            self.tokens -= need
            self.spent += n
            self.waited += waited
        return waited


class DailyCap:
    """At most `limit` units per New York calendar day; the count resets at midnight."""

    def __init__(self, limit: int, used: int = 0, day: str = ""):
        self.limit, self.used, self.day = int(limit), int(used), day

    def _roll(self, today: str) -> None:
        if today != self.day:
            self.day, self.used = today, 0

    def left(self, today: str) -> int:
        self._roll(today)
        return max(self.limit - self.used, 0)

    def spend(self, n: int, today: str) -> None:
        self._roll(today)
        self.used += int(n)

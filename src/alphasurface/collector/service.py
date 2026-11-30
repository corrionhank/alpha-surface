"""The collector service: one long-running process that builds the dataset over years, for the
universe in config/universe.yaml (collector.universe; the readable version is docs/universe.md).

    python -m alphasurface.collector.service                 # run until stopped
    python -m alphasurface.collector.service --once eod      # one task now, then exit
    python -m alphasurface.collector.service --status        # what the state file holds

On a trading day, New York time:

    eod         from eod_at (15:50, or 10 minutes before an early close): the close snapshot of
                every listed contract of every name with options, walked a chunk at a time;
                contracts the recorder holds are skipped, since it writes their 15:50 state
    metrics     at metrics_at (16:30), every field tastytrade returns for every instrument;
                with metrics_minutes > 0, also every that many minutes in the session
    futures     at futures_at (17:15), after the futures session: every listed contract of each
                root, its metadata, and its 1m and 1d candles queued for the backfill
    metadata    once a day: instrument metadata and the universe's membership record
    plan        once a day: the option contract lists (option_contracts) and the backfill's jobs
    compact     once a day outside the session: finished days and months of small files merged
    probe       with backfill.expired_months set: whether expired contracts are still served
    backfill    whenever nothing above is due and the session is closed (collector.history)

The one-minute option rows and ticks come from the recorder, its own process
(collector.recorder). Every request here spends from a budget (collector.pacing): subscription
changes a minute, REST calls a minute, contracts of history a day. A failed sign-in is never
retried in this process; the service stays up, reports it in the state file, and does nothing
until restarted with new credentials, so a restart loop cannot get the IP blocked. Read-only.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, fields

import pandas as pd

from alphasurface import clock
from alphasurface.collector import universe as un
from alphasurface.collector.history import Backfill, Settings, State
from alphasurface.collector.pacing import Bucket
from alphasurface.config import Config, load_config

log = logging.getLogger(__name__)

NY = clock.NY
SAVE_EVERY = 30.0  # seconds between heartbeat saves of the state file
IDLE = 30.0  # seconds to sleep with nothing to do
NO_CREDENTIALS = 300.0
HEALTHY_WITHIN = pd.Timedelta(minutes=15)  # --check: the longest a live service goes quiet
RETRY_AFTER = pd.Timedelta(minutes=15)  # a failed daily task is tried again after
EOD_SLICE = 60.0  # seconds of close-snapshot walk per run, so other tasks interleave
PRE_OPEN = pd.Timedelta(minutes=30)  # no DXLink from this long before the open: the recorder's
POST_CLOSE = pd.Timedelta(minutes=25)  # ...until this long after the close (it stops at +20)


@dataclass
class Schedule:
    """[collector] in config/config.toml; config.example.toml documents every key."""

    symbols: list[str] = field(default_factory=list)  # no universe file: these, else the scan
    metrics_minutes: int = 15  # in-session metrics every this many minutes; 0 for nightly only
    metrics_at: str = "16:30"
    eod_at: str = "15:50"
    futures_at: str = "17:15"
    chunk_contracts: int = 1500  # contracts per chain request
    subscriptions_per_minute: int = 6000  # DXLink allows 10,000
    rest_per_minute: int = 20
    backfill_in_session: bool = False

    @classmethod
    def from_config(cls, section: dict) -> Schedule:
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (section or {}).items() if k in names})


def chunks(counts: dict[str, int], limit: int) -> list[list[str]]:
    """Expiries grouped in order so each group holds at most `limit` contracts; an expiry larger
    than the limit goes alone."""
    out: list[list[str]] = []
    size = 0
    for expiry, n in counts.items():
        if out and size + n <= limit:
            out[-1].append(expiry)
            size += n
        else:
            out.append([expiry])
            size = n
    return out


def held_by_recorder(config: Config, day: str, now: pd.Timestamp | None = None) -> set[str]:
    """Streamer symbols the recorder holds today and will write the close snapshot of: none
    unless its heartbeat is recent, so a recorder that died mid-session leaves its contracts to
    the walk."""
    folder = config.data_dir / "collector"
    now = now or pd.Timestamp.now(tz="UTC")
    try:
        beat = (
            json.loads((folder / "recorder.json").read_text()).get("service", {}).get("heartbeat")
        )
        lines = (folder / "recorder-held.txt").read_text().splitlines()
    except (OSError, ValueError):
        return set()
    if not beat or now - pd.Timestamp(beat) > pd.Timedelta(minutes=5):
        return set()
    if not lines or lines[0].strip() != f"date={day}":
        return set()
    return {s.strip() for s in lines[1:] if s.strip()}


def _at(day: pd.Timestamp, hhmm: str) -> pd.Timestamp:
    hh, mm = (int(x) for x in hhmm.split(":"))
    return (day + pd.Timedelta(hours=hh, minutes=mm)).tz_convert("UTC")


class Service:
    def __init__(
        self,
        config: Config,
        clock_now: Callable[[], pd.Timestamp] | None = None,
        backfill: Backfill | None = None,
    ):
        self.config = config
        self.uni = un.load(config)
        section = un.settings(config, self.uni)
        self.sched = Schedule.from_config(section)
        settings = Settings.from_config(section)
        if self.uni.from_file:  # the universe file says what every instrument gets
            daily = self.uni.underlying_intervals()
            settings.intraday = tuple(i for i in daily if i != settings.interval)
            settings.underlying_years = self.uni.daily_years()
            fut = [
                self.uni.profiles[p] for p in self.uni.profiles if self.uni.profiles[p].is_futures
            ]
            if fut:
                settings.future_intervals = fut[0].future_intervals()
        self.symbols = self.uni.symbols  # metrics and metadata: every instrument
        self.universe = self.uni.underlyings  # underlying candles, in order
        self.state = State.at(config)
        self.subs = Bucket(self.sched.subscriptions_per_minute)
        self.rest = Bucket(self.sched.rest_per_minute)
        self.backfill = backfill or Backfill(
            config,
            self.state,
            settings,
            self.subs,
            etfs={i.symbol for i in self.uni.instruments if i.type in ("etf", "index")},
        )
        self.backfill.rank = {s: i for i, s in enumerate(self.uni.symbols)}
        self.now = clock_now or (lambda: pd.Timestamp.now(tz="UTC"))
        self.stopping = threading.Event()
        self._saved = 0.0
        self._walk: dict | None = None  # today's close-snapshot walk, loaded from its file
        self._eod_complete = False
        self._eod_after: pd.Timestamp | None = None  # walk deferred until the recorder is done
        self.tasks: dict[str, Callable[[pd.Timestamp], str]] = {
            "metrics": self.metrics,
            "eod": self.eod,
            "futures": self.futures,
            "metadata": self.metadata,
            "plan": self.plan,
            "probe": self.probe,
            "compact": self.compact,
        }

    # --- When -----------------------------------------------------------------------------

    def _last(self, name: str) -> pd.Timestamp | None:
        at = self.state.tasks.get(name, {}).get("at")
        return pd.Timestamp(at) if at else None

    def _settled_today(self, name: str, now: pd.Timestamp) -> bool:
        """A once-a-day task ran today and worked, or failed less than RETRY_AFTER ago."""
        t = self.state.tasks.get(name, {})
        if t.get("date") != now.tz_convert(NY).strftime("%Y-%m-%d"):
            return False
        return bool(t.get("ok")) or now - pd.Timestamp(t["at"]) < RETRY_AFTER

    def eod_time(self, session: tuple[pd.Timestamp, pd.Timestamp]) -> pd.Timestamp:
        """eod_at on the session's day, or 10 minutes before an early close."""
        close = session[1]
        day = close.tz_convert(NY).normalize()
        return min(_at(day, self.sched.eod_at), close - pd.Timedelta(minutes=10))

    def metrics_time(self, session: tuple[pd.Timestamp, pd.Timestamp]) -> pd.Timestamp:
        """metrics_at on the session's day, and never before 5 minutes after the close."""
        day = session[1].tz_convert(NY).normalize()
        return max(_at(day, self.sched.metrics_at), session[1] + pd.Timedelta(minutes=5))

    def _eod_finished(self, now: pd.Timestamp) -> bool:
        t = self.state.tasks.get("eod", {})
        today = now.tz_convert(NY).strftime("%Y-%m-%d")
        if t.get("date") != today:
            return False
        if t.get("complete"):
            return True
        return not t.get("ok") and now - pd.Timestamp(t["at"]) < RETRY_AFTER

    def due(self, now: pd.Timestamp) -> list[str]:
        """Tasks due now: the quick timed ones first, so the close-snapshot walk never holds
        them up."""
        out = []
        session = clock.session(now)
        today = now.tz_convert(NY).normalize()
        futures_day = clock.session(now, "future")
        if futures_day is not None and now >= _at(today, self.sched.futures_at):
            if self.uni.futures and not self._settled_today("futures", now):
                out.append("futures")
        elif self.uni.futures and not self.state.tasks.get("futures"):
            out.append("futures")  # the first run lists the contracts at once
        if session is not None:
            open_, close = session
            at = self.metrics_time(session)
            last = self._last("metrics")
            if now >= at:
                nightly = self.state.tasks.get("metrics_nightly", {})
                done = nightly.get("date") == today.strftime("%Y-%m-%d")
                tried = last is not None and last >= at and now - last < RETRY_AFTER
                if not done and not tried:  # a failed nightly pull is tried again later
                    out.append("metrics")
            elif self.sched.metrics_minutes > 0 and open_ <= now < close:
                every = pd.Timedelta(minutes=self.sched.metrics_minutes)
                if last is None or now - last >= every:
                    out.append("metrics")
            walk_due = self.uni.option_names and now >= self.eod_time(session)
            waiting = self._eod_after is not None and now < self._eod_after
            if walk_due and not waiting and not self._eod_finished(now):
                out.append("eod")
        if not self._settled_today("plan", now):
            out.append("plan")
        if not clock.is_open(now) and not self._settled_today("metadata", now):
            out.append("metadata")
        if not clock.is_open(now) and not self._settled_today("compact", now):
            out.append("compact")
        last = self._last("probe")
        if (
            self.backfill.settings.expired_months > 0
            and not self.state.probe.get("served")
            and (last is None or now - last > pd.Timedelta(days=30))
        ):
            out.append("probe")
        return out

    def recorder_window(self, now: pd.Timestamp) -> bool:
        """Whether the recorder holds its DXLink sessions now: from half an hour before the open
        to 25 minutes after the close. The collector stays off DXLink then."""
        session = clock.session(now)
        return session is not None and session[0] - PRE_OPEN <= now < session[1] + POST_CLOSE

    def backfill_open(self, now: pd.Timestamp) -> bool:
        return self.sched.backfill_in_session or not self.recorder_window(now)

    # --- Tasks ----------------------------------------------------------------------------

    def metrics(self, now: pd.Timestamp) -> str:
        from alphasurface.collector import feed

        self.rest.take(math.ceil(len(self.symbols) / 50))
        frame, term = feed.metrics(self.symbols, config=self.config)
        session = clock.session(now)
        if session is not None and now >= self.metrics_time(session):
            self.state.tasks["metrics_nightly"] = {"date": now.tz_convert(NY).strftime("%Y-%m-%d")}
        got = set(frame["symbol"]) if not frame.empty else set()
        missing = [s for s in self.symbols if s not in got]
        self.state.tasks.setdefault("unserved", {})["metrics"] = missing
        return f"{len(frame)} symbols, {len(term)} expiries" + (
            f"; none for {', '.join(missing)}" if missing else ""
        )

    def _expiries(self, symbol: str, now: pd.Timestamp, max_dte: int | None = None) -> list[str]:
        from alphasurface.collector import feed

        self.rest.take(1)  # the nested chain, cached an hour (collector.tasty)
        today = now.tz_convert(NY).strftime("%Y-%m-%d")
        out = [e for e in feed.expirations("tastytrade", symbol) if e >= today]
        if max_dte is not None:
            last = (now.tz_convert(NY) + pd.Timedelta(days=max_dte)).strftime("%Y-%m-%d")
            out = [e for e in out if e <= last]
        return out

    # The close snapshot: every listed contract, walked a chunk at a time.

    def _walk_path(self):
        return self.config.data_dir / "collector" / "eod-walk.json"

    def _contracts_today(self, now: pd.Timestamp) -> dict[str, list]:
        """Every listed contract per name with options: the plan's stored snapshot of today,
        else the nested chains."""
        from alphasurface.collector import contracts as cs
        from alphasurface.storage import reference

        day = now.tz_convert(NY).strftime("%Y-%m-%d")
        start = pd.Timestamp(day, tz=NY).tz_convert("UTC")
        stored: dict[str, list] = {}
        try:
            df = reference.latest(
                "option_contracts",
                self.config,
                by="underlying",
                where="WHERE collected_at >= ?",
                params=[start],
            )
            for u, part in df.groupby("underlying") if not df.empty else []:
                stored[str(u)] = cs.from_frame(part)
        except Exception:
            log.warning("no stored option_contracts for today", exc_info=True)
        for name in self.uni.option_names:
            if not stored.get(name):
                self.rest.take(1)
                stored[name] = cs.listed(name)
        return {n: self.uni.within(v, day) for n, v in stored.items()}

    def _new_walk(self, now: pd.Timestamp) -> dict:
        day = now.tz_convert(NY).strftime("%Y-%m-%d")
        skip = held_by_recorder(self.config, day, now)
        listed = self._contracts_today(now)
        chunks_out, total, skipped = [], 0, 0
        for name in self.uni.option_names:
            todo = [c for c in listed.get(name, []) if c.expiry >= day and c.streamer not in skip]
            skipped += sum(1 for c in listed.get(name, []) if c.streamer in skip)
            for i in range(0, len(todo), self.sched.chunk_contracts):
                part = todo[i : i + self.sched.chunk_contracts]
                chunks_out.append(
                    [name, [[c.expiry, c.strike, c.kind, c.streamer, c.settlement] for c in part]]
                )
                total += len(part)
        walk = {
            "date": day,
            "chunks": chunks_out,
            "next": 0,
            "contracts": total,
            "done": 0,
            "rows": 0,
            "held_by_recorder": skipped,
            "started": now.isoformat(),
        }
        self._save_walk(walk)
        return walk

    def _save_walk(self, walk: dict) -> None:
        path = self._walk_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(walk))
        tmp.replace(path)

    def _load_walk(self, day: str) -> dict | None:
        if self._walk and self._walk.get("date") == day:
            return self._walk
        try:
            walk = json.loads(self._walk_path().read_text())
        except (OSError, ValueError):
            return None
        return walk if walk.get("date") == day else None

    def eod(self, now: pd.Timestamp) -> str:
        """The next slice of today's close-snapshot walk: chunks of at most chunk_contracts,
        quoted through the streamer and stored, until EOD_SLICE seconds have passed."""
        from alphasurface.collector import feed
        from alphasurface.collector.chains import TastytradeChains

        day = now.tz_convert(NY).strftime("%Y-%m-%d")
        walk = self._load_walk(day) or self._new_walk(now)
        self._walk = walk
        session = clock.session(now)
        if walk["next"] < len(walk["chunks"]) and self.recorder_window(now) and session:
            # Contracts the recorder does not hold: quote them once its sessions are free.
            self._eod_after = session[1] + POST_CLOSE
            left = walk["contracts"] - walk["done"]
            return f"{left:,} contracts to walk after {self._eod_after.tz_convert(NY):%H:%M}"
        provider = TastytradeChains()
        spots: dict[str, tuple[float, float]] = {}
        started = time.monotonic()
        while walk["next"] < len(walk["chunks"]):  # at least one chunk a run
            name, part = walk["chunks"][walk["next"]]
            if name not in spots:
                spots[name] = provider.quote(name)
            spot, prev = spots[name]
            self.subs.take(6 * len(part))
            frame = provider.quote_contracts(name, [tuple(c) for c in part], spot, prev, wait=4.0)
            feed.store_chain(frame, "tastytrade", self.config)
            walk["next"] += 1
            walk["done"] += len(part)
            walk["rows"] += len(frame)
            self._save_walk(walk)
            if self.stopping.is_set() or time.monotonic() - started >= EOD_SLICE:
                break
        complete = walk["next"] >= len(walk["chunks"])
        if complete:
            walk["finished"] = now.isoformat()
            self._save_walk(walk)
        self._eod_complete = complete
        return (
            f"{walk['done']:,} of {walk['contracts']:,} contracts, {walk['rows']:,} quoted"
            + (
                f"; {walk['held_by_recorder']:,} from the recorder"
                if walk["held_by_recorder"]
                else ""
            )
            + ("" if complete else "; continuing")
        )

    def futures(self, now: pd.Timestamp) -> str:
        """Every listed contract of each futures root: metadata to future_contracts, and the
        backfill's 1m and 1d jobs reopened for the session that just ended."""
        from alphasurface.collector import tasty
        from alphasurface.storage import reference

        self.rest.take(1)
        raw = tasty.futures_raw(self.uni.futures)
        stamp = pd.Timestamp.now(tz="UTC")
        rows, listed = [], []
        for item in raw:
            root = "/" + str(item.get("product-code", "")).lstrip("/")
            streamer = str(item.get("streamer-symbol", "") or "")
            expiry = str(item.get("expiration-date", "") or "")
            rows.append(
                {
                    "collected_at": stamp,
                    "source": "tastytrade",
                    "root": root,
                    "symbol": str(item.get("symbol", "")),
                    "streamer": streamer,
                    "expiry": expiry,
                    "last_trade": str(item.get("last-trade-date", "") or ""),
                    "first_notice": str(item.get("first-notice-date", "") or ""),
                    "multiplier": _num(item.get("notional-multiplier")),
                    "tick_size": _num(item.get("tick-size")),
                    "exchange": str(item.get("exchange", "") or ""),
                    "active_month": bool(item.get("active-month", False)),
                    "raw": json.dumps(item, default=str),
                }
            )
            listed.append({"root": root, "streamer": streamer, "expiry": expiry})
        if rows:
            reference.append(pd.DataFrame(rows), "future_contracts", self.config)
        n = self.backfill.plan_futures(listed, now)
        roots = sorted({r["root"] for r in rows})
        return f"{n} contracts listed for {', '.join(roots) or 'no root'}"

    def metadata(self, now: pd.Timestamp) -> str:
        """Instrument metadata, every field tastytrade returns, and the membership record."""
        from alphasurface import symbols as sy
        from alphasurface.collector import tasty
        from alphasurface.storage import reference

        stamp = pd.Timestamp.now(tz="UTC")
        wanted = [i for i in self.uni.instruments if i.type != "future"]
        self.rest.take(1)
        raw = {
            str(e.get("symbol", "")).upper(): e
            for e in tasty.equities_raw([i.symbol for i in wanted])
        }
        rows, missing = [], []
        for inst in wanted:
            item = raw.get(inst.symbol)
            if item is None:
                missing.append(inst.symbol)
            rows.append(
                {
                    "collected_at": stamp,
                    "source": "tastytrade" if item else "built-in",
                    "symbol": inst.symbol,
                    "description": str(item.get("description", ""))
                    if item
                    else sy.describe(inst.symbol),
                    "kind": "index" if inst.type == "index" else "equity",
                    "type": inst.type,
                    "listed_market": str(item.get("listed-market", "") or "") if item else "",
                    "active": bool(item.get("active", False)) if item else None,
                    "raw": json.dumps(item, default=str) if item else None,
                }
            )
        for inst in self.uni.instruments:
            if inst.type == "future":
                rows.append(
                    {
                        "collected_at": stamp,
                        "source": "built-in",
                        "symbol": inst.symbol,
                        "description": inst.description or sy.describe(inst.symbol),
                        "kind": "future",
                        "type": "future",
                        "listed_market": "",
                        "active": None,
                        "raw": None,
                    }
                )
        reference.append(pd.DataFrame(rows), "instruments", self.config)
        members = pd.DataFrame(self.uni.membership())
        members.insert(0, "date", now.tz_convert(NY).strftime("%Y-%m-%d"))
        members.insert(0, "collected_at", stamp)
        reference.append(members, "universe_membership", self.config)
        self.state.tasks.setdefault("unserved", {})["metadata"] = missing
        return f"{len(rows)} instruments, {len(members)} members" + (
            f"; no record for {', '.join(missing)}" if missing else ""
        )

    def plan(self, now: pd.Timestamp) -> str:
        """Today's contract lists into option_contracts, then the backfill's job list."""
        from alphasurface.collector import contracts as cs
        from alphasurface.storage import reference

        stamp = pd.Timestamp.now(tz="UTC")
        frames, expiries = [], {}
        today = now.tz_convert(NY).strftime("%Y-%m-%d")
        for name in self.uni.option_names:
            self.rest.take(1)
            try:
                listed = self.uni.within(cs.listed(name), today)
            except Exception as exc:
                log.warning("no chain for %s: %s", name, exc)
                listed = []
            frames.append(cs.frame(listed, stamp))
            today = now.tz_convert(NY).strftime("%Y-%m-%d")
            expiries[name] = sorted({c.expiry for c in listed if c.expiry >= today})
        if frames:
            df = pd.concat([f for f in frames if not f.empty] or frames, ignore_index=True)
            if not df.empty:
                reference.append(df, "option_contracts", self.config)
        self.backfill.plan(
            self.universe,
            lambda s: expiries.get(s, []),
            now,
            options=self.uni.option_names,
            prune=self.uni.from_file,
            max_expiry=self.uni.expiry_limit(today),
        )
        s = self.state.summary()
        listed_n = sum(len(f) for f in frames)
        return f"{listed_n:,} contracts listed; {s['jobs']:,} jobs"

    def compact(self, now: pd.Timestamp) -> str:
        """Merge finished days and months of small files (storage.writer.compact)."""
        from alphasurface.storage import writer

        merged = writer.compact(self.config, now.tz_convert(NY).date())
        return ", ".join(f"{t} {n}" for t, n in merged.items() if n) or "nothing to merge"

    def probe(self, now: pd.Timestamp) -> str:
        result = self.backfill.probe(self.universe[0], now)
        return "expired contracts served" if result["served"] else "expired contracts not served"

    # --- The loop -------------------------------------------------------------------------

    def run(self, name: str, now: pd.Timestamp) -> None:
        start = time.monotonic()
        day = now.tz_convert(NY).strftime("%Y-%m-%d")
        self.state.service["activity"] = name
        self.save(force=True)  # the page shows what is running, not the task before it
        self._eod_complete = False
        try:
            detail, ok = self.tasks[name](now), True
        except Exception as exc:
            detail, ok = f"{type(exc).__name__}: {exc}"[:300], False
            log.warning("collector task %s failed: %s", name, detail)
        entry = {
            "at": now.isoformat(),
            "date": day,
            "ok": ok,
            "detail": detail,
            "seconds": round(time.monotonic() - start, 1),
        }
        if name == "eod":
            previous = self.state.tasks.get("eod", {})
            same_day = previous.get("date") == day
            entry["complete"] = ok and self._eod_complete
            entry["seconds"] = round(
                (previous.get("seconds", 0) if same_day else 0) + entry["seconds"], 1
            )
        self.state.tasks[name] = entry
        log.info("%s: %s", name, detail)
        self.save(force=True)

    def save(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._saved < SAVE_EVERY:
            return
        self.state.service |= {
            "pid": os.getpid(),
            "heartbeat": self.now().isoformat(),
            "budgets": {
                "subscriptions_per_minute": self.sched.subscriptions_per_minute,
                "subscriptions_spent": round(self.subs.spent),
                "subscriptions_waited_s": round(self.subs.waited, 1),
                "rest_per_minute": self.sched.rest_per_minute,
                "rest_spent": round(self.rest.spent),
                "contracts_per_day": self.backfill.cap.limit,
                "contracts_today": self.backfill.cap.used,
            },
        }
        self.state.save()
        self._saved = time.monotonic()

    def tick(self) -> float:
        """Do the next thing. Returns how long to sleep before the next tick."""
        from alphasurface.collector import tasty

        now = self.now()
        if not tasty.ready():
            self.state.service |= {"activity": "waiting", "problem": tasty.problem()}
            self.save(force=True)
            return NO_CREDENTIALS
        self.state.service["problem"] = ""
        if self.recorder_window(now) and tasty.close_stream():
            log.info(
                "DXLink connection closed: the recorder holds the sessions until after the close"
            )
        due = self.due(now)
        if due:
            if self.backfill.buffered:
                self.backfill.flush(now)
            self.run(due[0], now)
            return 0.0
        if self.backfill_open(now):
            self.state.service["activity"] = "backfill"
            result = self.backfill.step(now)
            self.save()
            if result == "batch":
                return 0.0
            self.backfill.flush(now)
            self.state.service["activity"] = f"backfill {result}"
            return IDLE if result != "error" else 5.0
        if self.backfill.buffered:
            self.backfill.flush(now)
        self.state.service["activity"] = "idle"
        self.save()
        return IDLE

    def run_forever(self) -> None:
        self.state.service = {"started": self.now().isoformat()}
        while not self.stopping.is_set():
            try:
                pause = self.tick()
            except Exception:
                log.exception("collector tick failed")
                pause = IDLE
            if pause:
                self.stopping.wait(pause)
        self.backfill.flush(self.now())
        self.state.service["activity"] = "stopped"
        self.save(force=True)


def _num(x) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return math.nan
    return v if math.isfinite(v) else math.nan


TASKS = ["metrics", "eod", "futures", "metadata", "plan", "probe", "compact", "backfill"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Alpha Surface collector service.")
    parser.add_argument("--once", choices=TASKS, help="run one task now and exit")
    parser.add_argument("--batches", type=int, default=50, help="with --once backfill")
    parser.add_argument("--status", action="store_true", help="print the state summary")
    parser.add_argument(
        "--check", action="store_true", help="exit 1 unless the service wrote a heartbeat lately"
    )
    args = parser.parse_args()
    if args.check:
        beat = State.at(load_config()).service.get("heartbeat")
        age = pd.Timestamp.now(tz="UTC") - pd.Timestamp(beat) if beat else None
        raise SystemExit(0 if age is not None and age < HEALTHY_WITHIN else 1)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    config = load_config()
    service = Service(config)
    if args.status:
        s = service.state
        print(
            json.dumps(
                {"service": s.service, "tasks": s.tasks, **s.summary()}, indent=1, default=str
            )
        )
        return
    if args.once == "backfill":
        now = service.now()
        if not service.state.jobs:
            service.run("plan", now)
        for _ in range(args.batches):
            if service.backfill.step(service.now()) != "batch":
                break
        print(f"stored {service.backfill.flush(service.now())} candles")
        return
    if args.once:
        service.run(args.once, service.now())
        print(json.dumps(service.state.tasks[args.once], indent=1))
        return

    def stop(*_):
        service.stopping.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    service.run_forever()


if __name__ == "__main__":
    main()

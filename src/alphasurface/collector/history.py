"""History backfill: candles for the universe's underlyings, option contracts and futures from
the DXLink history feed, collected a batch at a time, never in one burst.

tastytrade has no historical chain endpoint, so this is how far back its data reaches:

    underlyings          1m to 1d candles; daily back `underlying_years` (30), intraday as far
                         as the feed keeps them (about 20 sessions at 1m)
    listed contracts     every listed contract (or the chain's band, with `banded`), daily
                         candles from when it began trading, topped up every night
    futures contracts    every listed contract of each root, 1m (the newest 8,000, about six
                         sessions) and 1d (the contract's life), after each session
    expired contracts    only if the feed still serves them. probe() tests one recent monthly;
                         with expired_months > 0 and a probe that answered, past monthlies are
                         backfilled on a strike grid around the spot they traded at

Each candle carries OHLC, volume, VWAP, implied vol and open interest. Forward from today, the
scheduled chain snapshots (collector.service) add bid, ask and every intraday pull on top.

Jobs, one per underlying and one per (underlying, expiry), live in data/collector/state.json.
A job remembers the last session it holds (`through`) and, mid-pass, the last contract stored
(`cursor`), so a restart picks up where it stopped and a finished job only tops up the last few
sessions. Rows are buffered and written in large files (storage.writer.append_candles); a job's
progress is saved only after its rows are on disk, so a crash can repeat work but never skip it.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import numpy as np
import pandas as pd

from alphasurface import clock
from alphasurface.collector.pacing import Bucket, DailyCap
from alphasurface.config import Config
from alphasurface.storage import schema, writer

log = logging.getLogger(__name__)

SOURCE = "tastytrade"
NY = clock.NY
OVERLAP_DAYS = 5  # a top-up re-fetches this many calendar days before `through`
OPTION_OVERLAP_DAYS = 2  # nightly option top-ups: enough for a late open-interest update
FUTURE_YEARS = 10  # no listed futures contract has traded longer than this
OPTION_LOOKBACK_YEARS = 4  # no listed equity option has traded longer than this
FLUSH_ROWS = 200_000
MAX_ATTEMPTS = 5
# A listed job gets one more pass after its expiry, from the contracts already stored: the feed
# serves an expired contract's daily candles for good and its 1-minute ones for about six weeks.
FINAL_PASS_DAYS = 30
# What a daily candle is. Until 2026-11-28 daily candles were asked for regular hours only and
# came back with part of the day's volume, days missing and nothing before late 2022; a state
# file from then has every daily job fetched once more, from the start.
DAILY_BARS = "official"
PRIORITY = {"underlying": 0, "future": 0, "listed": 1, "expired": 2}
# The feed keeps less history the finer the candle (docs/probe-results.md), so finer goes first.
PERISHABLE = {"1m": 0, "5m": 1, "15m": 2, "30m": 3, "1h": 4, "1d": 5}


class NoCandles(RuntimeError):
    """An underlying came back with no candles at all."""


@dataclass
class Job:
    key: str
    symbol: str  # underlying or futures root, stored spelling
    kind: str  # underlying | listed | expired | future
    expiry: str = ""
    interval: str = "1d"
    status: str = "pending"  # pending | done | closed | failed | missed
    through: str = ""  # last New York session date held
    cursor: str = ""  # last streamer symbol stored in the current pass
    rows: int = 0
    contracts: int = 0
    attempts: int = 0
    error: str = ""
    updated: str = ""
    retry_at: str = ""
    strikes: list[float] = field(default_factory=list)  # expired jobs: the strike grid
    contract: str = ""  # future jobs: the contract's streamer symbol, /ESZ26:XCME

    @classmethod
    def load(cls, raw: dict) -> Job:
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in names})


class State:
    """data/collector/state.json: the jobs, the daily cap, the probe and the service's task log.
    Written whole through a temp file and a rename, so a reader (the API) never sees half."""

    def __init__(self, path: Path):
        self.path = path
        raw = json.loads(path.read_text()) if path.exists() else {}
        self.jobs: dict[str, Job] = {k: Job.load(v) for k, v in raw.get("jobs", {}).items()}
        self.cap: dict = raw.get("cap", {})
        self.probe: dict = raw.get("probe", {})
        self.planned: str = raw.get("planned", "")
        self.daily: str = raw.get("daily", "")  # DAILY_BARS once the daily jobs hold that kind
        self.tasks: dict = raw.get("tasks", {})
        self.service: dict = raw.get("service", {})

    @classmethod
    def at(cls, config: Config) -> State:
        return cls(config.data_dir / "collector" / "state.json")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "jobs": {k: asdict(j) for k, j in self.jobs.items()},
            "cap": self.cap,
            "probe": self.probe,
            "planned": self.planned,
            "daily": self.daily,
            "tasks": self.tasks,
            "service": self.service,
        }
        with writer.locked(self.path.with_suffix(".lock")):
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, default=str))
            tmp.replace(self.path)

    def summary(self) -> dict:
        """Job counts by status and kind, and the rows stored, for the status page."""
        by: dict[str, dict[str, int]] = {}
        for j in self.jobs.values():
            by.setdefault(j.kind, {}).setdefault(j.status, 0)
            by[j.kind][j.status] += 1
        return {
            "jobs": len(self.jobs),
            "by_kind": by,
            "rows": sum(j.rows for j in self.jobs.values()),
            "contracts": sum(j.contracts for j in self.jobs.values()),
        }


def option_symbol(root: str, expiry: str, kind: str, strike: float) -> str:
    """dxfeed streamer symbol of an equity option: .SPY270115C600, .AAPL261218P232.5."""
    return f".{root}{pd.Timestamp(expiry):%y%m%d}{'C' if kind == 'call' else 'P'}{strike:g}"


def strike_step(price: float, etf: bool) -> float:
    """Listed strike spacing near the money, as a grid for expired contracts. Index ETFs list
    $1 strikes; single names list $0.50 under $25, $2.50 under $200, $5 above."""
    if etf:
        return 1.0
    return 0.5 if price < 25 else 2.5 if price < 200 else 5.0


def monthly_expiries(today: pd.Timestamp, months: int) -> list[str]:
    """Standard monthly expiries (third Friday, or the session before it on a holiday) in the
    `months` before today, oldest first."""
    out = []
    today = pd.Timestamp(today)
    first = (today.tz_localize(None) if today.tzinfo else today).normalize().replace(day=1)
    for i in range(months, 0, -1):
        month = first - pd.DateOffset(months=i)
        friday = pd.date_range(month, month + pd.offsets.MonthEnd(0), freq="W-FRI")[2]
        day = friday
        while clock.session(pd.Timestamp(day).tz_localize(NY)) is None:
            day -= pd.Timedelta(days=1)
        out.append(day.strftime("%Y-%m-%d"))
    return out


def candle_frame(
    events: dict[str, list], meta: dict[str, tuple], interval: str, at: pd.Timestamp
) -> pd.DataFrame:
    """Candle events per streamer symbol as candles rows; meta maps a symbol to (underlying,
    expiry, strike, kind), empty strings and NaN for an underlying. Daily candles are stamped
    with their New York session date, as ohlcv's daily bars are."""
    rows = []
    for sym, evs in events.items():
        underlying, expiry, strike, kind = meta[sym]
        for e in evs:
            rows.append(
                {
                    "ts": pd.Timestamp(e.time, unit="ms", tz="UTC"),
                    "symbol": sym,
                    "underlying": underlying,
                    "expiry": expiry or None,
                    "strike": strike,
                    "kind": kind or None,
                    "interval": interval,
                    "open": _f(e.open),
                    "high": _f(e.high),
                    "low": _f(e.low),
                    "close": _f(e.close),
                    "volume": _f(e.volume),
                    "vwap": _f(e.vwap) or math.nan,  # old daily candles carry 0 for none
                    "imp_volatility": _f(e.imp_volatility),
                    "open_interest": _f(e.open_interest),
                    "collected_at": at,
                    "source": SOURCE,
                }
            )
    df = pd.DataFrame(rows, columns=schema.CANDLE_COLUMNS)
    if interval == "1d" and not df.empty:
        df["ts"] = schema.session_dates(df["ts"])
    return df


def _f(x) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return math.nan
    return v if math.isfinite(v) else math.nan


@dataclass
class Settings:
    """[collector] backfill settings in config/config.toml; config.example.toml documents them."""

    interval: str = "1d"
    intraday: tuple[str, ...] = ()  # more underlying intervals, e.g. 1m 5m 15m 30m 1h
    option_intraday: tuple[str, ...] = ()  # more option intervals, e.g. 1m
    option_topup_sessions: int = 1  # a finished option job is topped up once this far behind
    future_intervals: tuple[str, ...] = ("1m", "1d")
    batch: int = 20  # contracts per candle request
    contracts_per_day: int = 40_000
    underlying_years: int = 30  # daily capped at 30 years; the feed serves at most 8,000 candles
    expired_months: int = 0  # past monthlies to try, only if the probe found expired candles
    expired_band: float = 0.15  # strike grid half-width around the spot 30 sessions before
    banded: bool = True  # listed strikes inside the chain's band only (collector.chains)

    @classmethod
    def from_config(cls, section: dict) -> Settings:
        """[collector.backfill]. option_intervals (the universe file's spelling) sets the option
        intervals beside the daily one."""
        names = {f.name for f in fields(cls)}
        raw = dict(section.get("backfill", {}) if isinstance(section, dict) else {})
        if "option_intervals" in raw:
            base = raw.get("interval", cls.interval)
            raw["option_intraday"] = [i for i in raw.pop("option_intervals") if i != base]
        picked = {k: tuple(v) if isinstance(v, list) else v for k, v in raw.items() if k in names}
        return cls(**picked)


Fetch = Callable[[list[str], str, "pd.Timestamp"], dict[str, list]]


class Backfill:
    """Plans and runs the jobs. fetch(symbols, interval, start) returns candle events per
    symbol (collector.tasty.candles_many); listing(symbol, expiry, spot, banded) the contracts as
    (expiry, strike, kind, streamer symbol); spot(symbol) a live price; closes(symbol) daily
    closes; stored(symbol, expiry) the contracts the store holds candles for, as (streamer
    symbol, strike, kind). Defaults reach tastytrade and the store; tests pass fakes."""

    def __init__(
        self,
        config: Config,
        state: State,
        settings: Settings,
        subs: Bucket,
        etfs: Iterable[str] = (),
        fetch: Fetch | None = None,
        listing: Callable | None = None,
        spot: Callable[[str], float] | None = None,
        closes: Callable[[str], pd.Series] | None = None,
        stored: Callable[[str, str], list[tuple[str, float, str]]] | None = None,
    ):
        self.config, self.state, self.settings, self.subs = config, state, settings, subs
        self.etfs = set(etfs)
        self.fetch = fetch or _tasty_fetch
        self.listing = listing or _tasty_listing
        self.spot = spot or _tasty_spot
        self.closes = closes or _stored_closes(config)
        self.stored = stored or _stored_contracts(config)
        cap = state.cap
        self.cap = DailyCap(settings.contracts_per_day, cap.get("used", 0), cap.get("day", ""))
        self.buffer: list[pd.DataFrame] = []
        self.buffered = 0
        self.progress: dict[str, dict] = {}  # job key -> fields to commit at the next flush
        self._spots: dict[str, float] = {}  # for the strike band; cleared by each day's plan
        self._final: dict[str, list] = {}  # an expired job's stored contracts, for its last pass
        self._listed: dict[str, list] = {}  # a listed job's contracts, listed once a plan
        self.rank: dict[str, int] = {}  # a name's place in the universe: lower is collected first

    # --- Planning -----------------------------------------------------------------------

    def plan(
        self,
        symbols: list[str],
        expiries: Callable[[str], list[str]],
        now: pd.Timestamp,
        options: list[str] | None = None,
        prune: bool = False,
        max_expiry: str | None = None,
    ):
        """Add a job for every underlying and, for the names in `options` (all of them when
        None), every listed expiry; give jobs whose expiry has passed their last pass and close
        them, and reopen finished jobs that are behind. With prune, jobs for names or intervals
        no longer collected, or expiring after max_expiry, are dropped from the list (their rows
        stay stored). Once a day."""
        today = _ny_date(now)
        held = clock.last_close(now).strftime("%Y-%m-%d")
        jobs = self.state.jobs
        self._spots.clear()
        self._final.clear()
        self._listed.clear()
        self.rank = {s: i for i, s in enumerate(symbols)}
        with_options = set(symbols if options is None else options)
        if prune:
            self._prune(symbols, with_options, max_expiry)
        if self.state.daily != DAILY_BARS:
            for job in jobs.values():
                started = job.through or job.cursor
                if job.interval == "1d" and started and job.status in ("pending", "done", "failed"):
                    job.status, job.through, job.cursor = "pending", "", ""
                    job.rows = job.contracts = job.attempts = 0
            self.state.daily = DAILY_BARS
        for sym in symbols:
            for interval in (self.settings.interval, *self.settings.intraday):
                key = f"{sym}|{interval}|underlying"
                jobs.setdefault(key, Job(key, sym, "underlying", interval=interval))
            if sym not in with_options:
                continue
            try:
                listed = expiries(sym)
            except Exception as exc:
                log.warning("no expiries for %s: %s", sym, exc)
                listed = []
            for exp in listed:
                if exp < today or (max_expiry and exp > max_expiry):
                    continue
                for interval in (self.settings.interval, *self.settings.option_intraday):
                    key = f"{sym}|{interval}|{exp}"
                    jobs.setdefault(key, Job(key, sym, "listed", expiry=exp, interval=interval))
        if self.settings.expired_months > 0 and self.state.probe.get("served"):
            self._plan_expired(symbols, now)
        for job in jobs.values():
            if job.kind == "future":
                continue  # plan_futures owns these
            if job.kind == "listed" and job.expiry < today:
                # The plan runs before the session, so no pass made while the expiry was
                # listed holds its last day: fetch it now, from the contracts in the store.
                age = (pd.Timestamp(today) - pd.Timestamp(job.expiry)).days
                if job.through >= job.expiry:
                    job.status = "closed"
                elif job.status in ("closed", "missed"):
                    pass
                elif age > FINAL_PASS_DAYS:
                    job.status = "missed"
                else:
                    if job.status == "failed":
                        job.attempts, job.retry_at = 0, ""
                    job.status = "pending"
                continue
            if job.kind == "expired" and job.through >= job.expiry:
                job.status = "closed"
                continue
            if job.kind == "underlying" and job.status == "done" and not job.rows:
                job.status, job.through = "pending", ""  # holds nothing: fetch it from the start
            if job.status == "done" and job.through < held:
                behind = int(np.busday_count(job.through, held))
                if job.kind == "underlying" or behind >= self.settings.option_topup_sessions:
                    job.status = "pending"  # top-up
            if job.status == "failed":
                job.status, job.attempts, job.retry_at = "pending", 0, ""
        self.state.planned = today

    def _prune(
        self, symbols: list[str], with_options: set[str], max_expiry: str | None = None
    ) -> None:
        names = set(symbols)
        under = {self.settings.interval, *self.settings.intraday}
        option = {self.settings.interval, *self.settings.option_intraday}
        for key, job in list(self.state.jobs.items()):
            if job.kind == "future":
                continue
            if job.kind == "underlying":
                keep = job.symbol in names and job.interval in under
            else:
                keep = job.symbol in with_options and job.interval in option
                keep = keep and not (max_expiry and job.expiry > max_expiry)
            if not keep:
                del self.state.jobs[key]

    def plan_futures(self, listed: list[dict], now: pd.Timestamp) -> int:
        """Jobs for every listed futures contract at each of future_intervals, given the
        contracts as (root, streamer symbol, expiration date) dicts; finished ones are reopened,
        since a new session has closed. A contract no longer listed gets a pass once more and
        closes. Run after each futures session. Returns the contracts listed."""
        jobs = self.state.jobs
        current = set()
        for c in listed:
            root, sym, exp = c["root"], c["streamer"], c["expiry"]
            if not sym:
                continue
            for interval in self.settings.future_intervals:
                key = f"{root}|{interval}|{sym}"
                current.add(key)
                job = jobs.setdefault(
                    key, Job(key, root, "future", expiry=exp, interval=interval, contract=sym)
                )
                if job.status in ("done", "failed"):
                    job.status, job.attempts, job.retry_at = "pending", 0, ""
        for key, job in jobs.items():
            if job.kind != "future" or key in current or job.status == "closed":
                continue
            job.status = "closed" if job.through >= job.expiry else "pending"
        self.rank.update({c["root"]: len(self.rank) for c in listed if c["root"] not in self.rank})
        return len({c["streamer"] for c in listed if c["streamer"]})

    def _plan_expired(self, symbols: list[str], now: pd.Timestamp) -> None:
        for exp in monthly_expiries(_ny_ts(now), self.settings.expired_months):
            for sym in symbols:
                key = f"{sym}|{self.settings.interval}|{exp}"
                if key in self.state.jobs:
                    continue
                closes = self.closes(sym)
                before = closes[closes.index <= pd.Timestamp(exp).date()]
                if len(before) < 31:
                    continue
                ref = float(before.iloc[-31])
                step = strike_step(ref, sym in self.etfs)
                band = self.settings.expired_band
                lo = math.ceil(ref * (1 - band) / step - 1e-9)  # 1e-9: 100 * 1.15 is 114.999...
                hi = math.floor(ref * (1 + band) / step + 1e-9)
                strikes = [round(i * step, 2) for i in range(lo, hi + 1)]
                self.state.jobs[key] = Job(
                    key,
                    sym,
                    "expired",
                    expiry=exp,
                    interval=self.settings.interval,
                    strikes=strikes,
                )

    # --- Running ------------------------------------------------------------------------

    def next_job(self, now: pd.Timestamp) -> Job | None:
        finished = {k for k, p in self.progress.items() if p.get("status") in ("done", "missed")}
        ready = [
            j
            for j in self.state.jobs.values()
            if j.status == "pending"
            and j.key not in finished
            and (not j.retry_at or pd.Timestamp(j.retry_at) <= now)
        ]
        if not ready:
            return None
        # Underlyings first, then top-ups (newest data), then first passes: the interval the
        # feed forgets soonest, the name highest in the universe, the nearest expiry.
        last = len(self.rank)
        return min(
            ready,
            key=lambda j: (
                PRIORITY[j.kind],
                not j.through,
                PERISHABLE.get(j.interval, len(PERISHABLE)),
                self.rank.get(j.symbol, last),
                j.expiry,
                j.symbol,
            ),
        )

    def step(self, now: pd.Timestamp) -> str:
        """One candle request for the next job: 'batch' when it ran, 'idle' with nothing to do,
        'capped' once today's contract budget is spent, 'error' when the request failed."""
        job = self.next_job(now)
        if job is None:
            return "idle"
        today = _ny_date(now)
        if self.cap.left(today) <= 0:
            return "capped"
        try:
            if job.kind == "underlying":
                self._underlying(job, now)
            elif job.kind == "future":
                self._future(job, now)
            else:
                self._options(job, now)
        except Exception as exc:
            job.attempts += 1
            job.error = f"{type(exc).__name__}: {exc}"[:300]
            wait = pd.Timedelta(minutes=min(2**job.attempts, 120))
            job.retry_at = (now + wait).isoformat()
            if job.attempts >= MAX_ATTEMPTS:
                # A symbol the feed never had a candle for is not asked again; anything else
                # is reopened by the next day's plan.
                never = isinstance(exc, NoCandles) and not job.rows
                job.status = "unsupported" if never else "failed"
            job.updated = now.isoformat()
            log.warning("backfill %s: %s", job.key, job.error)
            return "error"
        self.state.cap = {"day": self.cap.day, "used": self.cap.used}
        if self.buffered >= FLUSH_ROWS:
            self.flush(now)
        return "batch"

    def _start(self, job: Job, now: pd.Timestamp, years: float) -> pd.Timestamp:
        if job.through:
            if job.interval != "1d":
                overlap = 1  # intraday rows are many
            elif job.kind in ("listed", "expired"):
                overlap = OPTION_OVERLAP_DAYS
            else:
                overlap = OVERLAP_DAYS
            return pd.Timestamp(job.through).tz_localize(NY) - pd.Timedelta(days=overlap)
        return (_ny_ts(now) - pd.DateOffset(years=years)).normalize()

    def _held(self, job: Job, now: pd.Timestamp) -> str:
        market = "future" if job.kind == "future" else "equity"
        held = clock.last_close(now, market).strftime("%Y-%m-%d")
        return min(held, job.expiry) if job.expiry else held

    def _future(self, job: Job, now: pd.Timestamp) -> None:
        """One futures contract at one interval. A far-dated contract with no trades yet has no
        candles; that is a finished pass, not a failure."""
        self.subs.take(2)
        self.cap.spend(1, _ny_date(now))
        start = self._start(job, now, FUTURE_YEARS)
        if not job.through and job.interval != "1d":
            start = _ny_ts(now) - pd.Timedelta(days=45)  # the newest 8,000 come back anyway
        events = self.fetch([job.contract], job.interval, start)
        frame = candle_frame(
            {job.contract: events.get(job.contract, [])},
            {job.contract: (job.symbol, job.expiry, math.nan, "future")},
            job.interval,
            pd.Timestamp.now(tz="UTC"),
        )
        self._buffer(frame)
        self.progress[job.key] = {
            "status": "done",
            "through": self._held(job, now),
            "rows": job.rows + len(frame),
            "contracts": 1 if len(frame) else job.contracts,
        }
        job.attempts, job.error, job.retry_at = 0, "", ""

    def _underlying(self, job: Job, now: pd.Timestamp) -> None:
        from alphasurface.symbols import to_streamer

        sym = to_streamer(job.symbol) or job.symbol
        self.subs.take(2)
        self.cap.spend(1, _ny_date(now))
        events = self.fetch(
            [sym], job.interval, self._start(job, now, self.settings.underlying_years)
        )
        frame = candle_frame(
            {sym: events.get(sym, [])},
            {sym: (job.symbol, "", math.nan, "")},
            job.interval,
            pd.Timestamp.now(tz="UTC"),
        )
        if frame.empty:  # an underlying always has candles: retry, never call this done
            raise NoCandles(f"no candles came back for {sym}")
        self._buffer(frame)
        self.progress[job.key] = {
            "status": "done",
            "through": self._held(job, now),
            "rows": job.rows + len(frame),
            "contracts": 1,
        }
        job.attempts, job.error, job.retry_at = 0, "", ""

    def _contracts(self, job: Job, now: pd.Timestamp) -> list[tuple[str, float, str]]:
        """(streamer symbol, strike, kind) for the job, sorted by symbol."""
        if job.kind == "expired":
            out = [
                (option_symbol(job.symbol, job.expiry, kind, k), k, kind)
                for k in job.strikes
                for kind in ("call", "put")
            ]
        elif job.expiry < _ny_date(now):  # off the chain: the contracts the store knows
            if job.key not in self._final:
                self._final[job.key] = list(self.stored(job.symbol, job.expiry))
            out = self._final[job.key]
        elif job.key in self._listed:
            out = self._listed[job.key]
        else:
            spot = 0.0  # only the strike band needs a price
            if self.settings.banded:
                spot = self._spots.get(job.symbol)
                if spot is None:
                    spot = self._spots[job.symbol] = float(self.spot(job.symbol))
                if not spot > 0:
                    raise RuntimeError(f"no live price for {job.symbol}, so no strike band")
            out = [
                (sym, k, kind)
                for _, k, kind, sym in self.listing(
                    job.symbol, job.expiry, spot, self.settings.banded
                )
                if sym
            ]
            self._listed[job.key] = out = sorted(out)
        return sorted(out)

    def _options(self, job: Job, now: pd.Timestamp) -> None:
        pending = self.progress.get(job.key, {})
        cursor = pending.get("cursor", job.cursor)
        listed = self._contracts(job, now)
        contracts = [c for c in listed if c[0] > cursor]
        rows = pending.get("rows", job.rows)
        if not listed and job.kind == "listed" and job.expiry < _ny_date(now):
            # Expired before any pass stored a contract: nothing names its strikes any more.
            self.progress[job.key] = {"status": "missed", "cursor": ""}
            return
        if not contracts:  # the pass is complete
            self.progress[job.key] = {
                "status": "done",
                "cursor": "",
                "through": self._held(job, now),
                "rows": rows,
                "contracts": pending.get("contracts", job.contracts),
            }
            return
        batch = contracts[: min(self.settings.batch, self.cap.left(_ny_date(now)))]
        symbols = [c[0] for c in batch]
        self.subs.take(2 * len(symbols))
        self.cap.spend(len(symbols), _ny_date(now))
        events = self.fetch(symbols, job.interval, self._start(job, now, OPTION_LOOKBACK_YEARS))
        meta = {sym: (job.symbol, job.expiry, k, kind) for sym, k, kind in batch}
        frame = candle_frame(
            {s: events.get(s, []) for s in symbols}, meta, job.interval, pd.Timestamp.now(tz="UTC")
        )
        self._buffer(frame)
        seen = pending.get("contracts", 0 if not cursor else job.contracts)
        self.progress[job.key] = {
            "status": "pending",
            "cursor": symbols[-1],
            "rows": rows + len(frame),
            "contracts": seen + sum(bool(events.get(s)) for s in symbols),
        }
        job.attempts, job.error, job.retry_at = 0, "", ""

    def _buffer(self, frame: pd.DataFrame) -> None:
        if not frame.empty:
            self.buffer.append(frame)
            self.buffered += len(frame)

    def flush(self, now: pd.Timestamp) -> int:
        """Write the buffered candles, then commit every job's progress and save the state.
        Returns rows written."""
        written = 0
        if self.buffer:
            frame = pd.concat(self.buffer, ignore_index=True)
            writer.append_candles(frame, self.config)
            written = len(frame)
        for key, change in self.progress.items():
            job = self.state.jobs.get(key)
            if job is None:
                continue
            for name, value in change.items():
                setattr(job, name, value)
            job.updated = now.isoformat()
        self.buffer, self.buffered, self.progress = [], 0, {}
        self.state.cap = {"day": self.cap.day, "used": self.cap.used}
        self.state.save()
        return written

    # --- Probe --------------------------------------------------------------------------

    def probe(self, symbol: str, now: pd.Timestamp) -> dict:
        """Whether the feed still serves candles for an expired contract: five strikes around
        the spot of the latest monthly that has expired. The answer is kept in the state."""
        exp = monthly_expiries(_ny_ts(now), 1)[0]
        closes = self.closes(symbol)
        before = closes[closes.index <= pd.Timestamp(exp).date()]
        result = {"at": now.isoformat(), "symbol": symbol, "expiry": exp, "served": False}
        if before.empty:
            result["detail"] = "no stored closes to place strikes"
        else:
            ref = float(before.iloc[-1])
            step = strike_step(ref, symbol in self.etfs)
            base = round(ref / step) * step
            syms = [option_symbol(symbol, exp, "call", base + i * step) for i in range(-2, 3)]
            self.subs.take(2 * len(syms))
            events = self.fetch(syms, "1d", (_ny_ts(now) - pd.DateOffset(years=1)).normalize())
            got = {s: len(events.get(s, [])) for s in syms}
            result |= {"served": any(got.values()), "candles": got}
        self.state.probe = result
        return result


def _ny_ts(now: pd.Timestamp) -> pd.Timestamp:
    t = pd.Timestamp(now)
    return (t.tz_localize("UTC") if t.tzinfo is None else t).tz_convert(NY)


def _ny_date(now: pd.Timestamp) -> str:
    return _ny_ts(now).strftime("%Y-%m-%d")


def _tasty_fetch(symbols: list[str], interval: str, start: pd.Timestamp) -> dict[str, list]:
    from alphasurface.collector import tasty

    return tasty.candles_many(symbols, interval, pd.Timestamp(start).to_pydatetime())


def _tasty_listing(symbol: str, expiry: str, spot: float, banded: bool) -> list:
    """(expiry, strike, kind, streamer symbol) for one expiry: every listed contract of every
    root (SPX and SPXW alike), or with banded the chain's band around spot (one root a date)."""
    if banded:
        from alphasurface.collector.chains import TastytradeChains

        return TastytradeChains().contracts(symbol, [expiry], spot, banded=True)[0]
    from alphasurface.collector import contracts

    return [
        (c.expiry, c.strike, c.kind, c.streamer)
        for c in contracts.listed(symbol)
        if c.expiry == expiry
    ]


def _tasty_spot(symbol: str) -> float:
    from alphasurface.collector.chains import TastytradeChains

    return TastytradeChains().spot(symbol)


def _stored_contracts(config: Config) -> Callable[[str, str], list[tuple[str, float, str]]]:
    def contracts(symbol: str, expiry: str) -> list[tuple[str, float, str]]:
        conn = schema.connect(config, persistent=False)
        try:
            rows = conn.execute(
                "SELECT DISTINCT symbol, strike, kind FROM candles "
                "WHERE underlying = ? AND expiry = ? AND kind IN ('call', 'put')",
                [symbol, expiry],
            ).fetchall()
        finally:
            conn.close()
        return [(sym, float(k), kind) for sym, k, kind in rows]

    return contracts


def _stored_closes(config: Config) -> Callable[[str], pd.Series]:
    def closes(symbol: str) -> pd.Series:
        from alphasurface.collector import feed

        df = feed.daily(symbol, config=config)
        if df.empty:
            return pd.Series(dtype=float)
        return pd.Series(df["close"].to_numpy(), index=df["ts"].dt.tz_convert(NY).dt.date)

    return closes

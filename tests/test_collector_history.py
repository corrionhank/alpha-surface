"""History backfill: planning, paced batches, crash-safe commits, top-ups (collector.history)."""

from __future__ import annotations

import math
from types import SimpleNamespace

import pandas as pd
import pytest

from alphasurface.collector import history as hs
from alphasurface.collector.pacing import Bucket, DailyCap
from alphasurface.config import Config
from alphasurface.storage import schema

NOW = pd.Timestamp("2026-11-25 22:00", tz="UTC")  # Wednesday, after the close


def candle(day: str, close: float = 1.0) -> SimpleNamespace:
    t = pd.Timestamp(day, tz="America/New_York") + pd.Timedelta(hours=9, minutes=30)
    return SimpleNamespace(
        time=int(t.timestamp() * 1000),
        open=close,
        high=close,
        low=close,
        close=close,
        volume=10,
        vwap=close,
        imp_volatility=0.2,
        open_interest=100,
    )


class Feed:
    """Daily candles from `start` to the last close for every symbol except those in `dark`."""

    def __init__(self, dark: set[str] = frozenset(), fail: bool = False):
        self.calls: list[tuple[list[str], pd.Timestamp]] = []
        self.dark, self.fail = set(dark), fail

    def __call__(self, symbols, interval, start):
        self.calls.append((list(symbols), pd.Timestamp(start)))
        if self.fail:
            raise TimeoutError("feed quiet")
        days = pd.bdate_range(pd.Timestamp(start).tz_localize(None).normalize(), "2026-11-25")
        return {
            s: [] if s in self.dark else [candle(d.strftime("%Y-%m-%d")) for d in days[-30:]]
            for s in symbols
        }


def listing(symbol, expiry, spot, banded):
    return [
        (expiry, k, kind, hs.option_symbol(symbol, expiry, kind, k))
        for k in (95.0, 100.0, 105.0)
        for kind in ("call", "put")
    ]


def make(tmp_path, feed=None, **settings) -> hs.Backfill:
    config = Config(data_dir=tmp_path)
    return hs.Backfill(
        config,
        hs.State.at(config),
        hs.Settings(**({"batch": 4} | settings)),
        Bucket(10_000),
        etfs={"SPY"},
        fetch=feed or Feed(),
        listing=listing,
        spot=lambda s: 100.0,
        closes=lambda s: pd.Series(100.0, index=pd.bdate_range("2025-01-01", "2026-11-25").date),
    )


def run(bf: hs.Backfill, now=NOW, limit: int = 100) -> list[str]:
    out = []
    for _ in range(limit):
        r = bf.step(now)
        out.append(r)
        if r != "batch":
            break
    return out


def test_option_symbols_and_monthlies():
    assert hs.option_symbol("SPY", "2027-01-15", "call", 600.0) == ".SPY270115C600"
    assert hs.option_symbol("AAPL", "2026-12-18", "put", 232.5) == ".AAPL261218P232.5"
    months = hs.monthly_expiries(pd.Timestamp("2025-06-02"), 3)
    assert months == ["2025-03-21", "2025-04-17", "2025-05-16"]  # Apr 18 was Good Friday
    assert hs.strike_step(550, etf=True) == 1.0 and hs.strike_step(230, etf=False) == 5.0


def test_bucket_paces_and_cap_rolls_over():
    t = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        t[0] += s

    b = Bucket(60, clock=lambda: t[0], sleep=sleep)
    assert b.take(60) == 0
    assert b.take(30) == pytest.approx(30)
    assert b.take(500) == pytest.approx(60)  # larger than the bucket: waits for a full one
    cap = DailyCap(10)
    cap.spend(8, "2026-11-25")
    assert cap.left("2026-11-25") == 2 and cap.left("2026-11-26") == 10


def test_plan_runs_every_job_and_tops_up_the_next_day(tmp_path):
    feed = Feed()
    bf = make(tmp_path, feed)
    bf.plan(["SPY"], lambda s: ["2026-11-20", "2026-12-18", "2027-01-15"], NOW)
    assert set(bf.state.jobs) == {"SPY|1d|underlying", "SPY|1d|2026-12-18", "SPY|1d|2027-01-15"}
    steps = run(bf)
    # The underlying, then per expiry two batches of the 6 contracts and the step that closes it.
    assert steps[-1] == "idle" and steps.count("batch") == 1 + 2 * 3
    assert bf.flush(NOW) > 0
    jobs = bf.state.jobs
    assert {j.status for j in jobs.values()} == {"done"} and jobs[
        "SPY|1d|underlying"
    ].contracts == 1
    assert jobs["SPY|1d|2026-12-18"].through == "2026-11-25"
    assert jobs["SPY|1d|2026-12-18"].contracts == 6
    first = feed.calls[0][1]
    assert first.year == 1996  # 30 years asked for (the universe caps daily history there)

    # Two evenings later (Thanksgiving between) only the last few sessions are asked for again.
    later = NOW + pd.Timedelta(days=2)
    bf2 = make(tmp_path, feed)
    bf2.plan(["SPY"], lambda s: ["2026-12-18", "2027-01-15"], later)
    assert {j.status for j in bf2.state.jobs.values()} == {"pending"}
    feed.calls.clear()
    run(bf2, later)
    assert all(
        start >= pd.Timestamp("2026-11-20", tz="America/New_York") for _, start in feed.calls
    )


def test_progress_is_committed_only_once_the_rows_are_on_disk(tmp_path):
    bf = make(tmp_path)
    bf.plan(["SPY"], lambda s: ["2026-12-18"], NOW)
    bf.step(NOW)  # underlying
    bf.step(NOW)  # first options batch
    bf.state.save()  # a heartbeat save in between must not record unflushed progress
    again = make(tmp_path)
    assert again.state.jobs["SPY|1d|2026-12-18"].cursor == ""
    assert again.state.jobs["SPY|1d|underlying"].status == "pending"
    bf.flush(NOW)
    again = make(tmp_path)
    assert again.state.jobs["SPY|1d|2026-12-18"].cursor.startswith(".SPY261218")
    assert again.state.jobs["SPY|1d|underlying"].status == "done"


def test_the_view_keeps_the_latest_copy_of_each_candle(tmp_path):
    bf = make(tmp_path)
    bf.plan(["SPY"], lambda s: [], NOW)
    run(bf)
    bf.flush(NOW)
    friday = NOW + pd.Timedelta(days=2)
    bf.plan(["SPY"], lambda s: [], friday)
    run(bf, friday)
    bf.flush(friday)
    conn = schema.connect(Config(data_dir=tmp_path), persistent=False)
    n, distinct, iv = conn.execute(
        "SELECT count(*), count(DISTINCT ts), max(imp_volatility) FROM candles WHERE symbol='SPY'"
    ).fetchone()
    assert n == distinct == 30 and iv == 0.2
    files = list((tmp_path / "parquet" / "candles" / "underlying=SPY").glob("*.parquet"))
    assert len(files) == 2


def test_daily_cap_and_failures(tmp_path):
    bf = make(tmp_path, contracts_per_day=3)
    bf.plan(["SPY"], lambda s: ["2026-12-18"], NOW)
    assert run(bf)[-1] == "capped"
    assert bf.cap.used == 3

    broken = make(tmp_path / "b", Feed(fail=True))
    broken.plan(["SPY"], lambda s: [], NOW)
    t = NOW
    for _ in range(hs.MAX_ATTEMPTS):
        assert broken.step(t) == "error"
        t += pd.Timedelta(hours=3)
    job = broken.state.jobs["SPY|1d|underlying"]
    assert job.status == "failed" and "feed quiet" in job.error
    broken.plan(["SPY"], lambda s: [], t + pd.Timedelta(days=1))
    assert job.status == "pending" and job.attempts == 0


def test_expired_months_need_a_probe_that_answered(tmp_path):
    feed = Feed(dark={hs.option_symbol("SPY", "2026-10-16", "call", 100.0)})
    bf = make(tmp_path, feed, expired_months=2)
    bf.plan(["SPY"], lambda s: [], NOW)
    assert not any(j.kind == "expired" for j in bf.state.jobs.values())
    assert bf.probe("SPY", NOW)["served"]
    bf.plan(["SPY"], lambda s: [], NOW)
    expired = [j for j in bf.state.jobs.values() if j.kind == "expired"]
    assert [j.expiry for j in expired] == ["2026-09-18", "2026-10-16"]
    assert expired[0].strikes[0] == 85.0 and expired[0].strikes[-1] == 115.0
    run(bf)
    bf.flush(NOW)
    assert all(j.through == j.expiry for j in expired)
    bf.plan(["SPY"], lambda s: [], NOW)
    assert all(j.status == "closed" for j in expired)


def test_a_listed_job_tops_up_on_its_expiry_evening_and_closes(tmp_path):
    bf = make(tmp_path)
    bf.plan(["SPY"], lambda s: ["2026-11-27"], NOW)
    run(bf)
    bf.flush(NOW)
    friday = NOW + pd.Timedelta(days=2)  # the 11-27 expiry's own evening
    bf.plan(["SPY"], lambda s: ["2026-11-27"], friday)
    run(bf, friday)
    bf.flush(friday)
    assert bf.state.jobs["SPY|1d|2026-11-27"].through == "2026-11-27"
    bf.plan(["SPY"], lambda s: [], pd.Timestamp("2026-12-08 22:00", tz="UTC"))
    assert bf.state.jobs["SPY|1d|2026-11-27"].status == "closed"


def test_a_listed_job_gets_a_last_pass_after_its_expiry_from_the_stored_contracts(tmp_path):
    feed = Feed()
    bf = make(tmp_path, feed, option_topup_sessions=10)
    bf.plan(["SPY"], lambda s: ["2026-11-27"], NOW)
    run(bf)
    bf.flush(NOW)
    job = bf.state.jobs["SPY|1d|2026-11-27"]
    assert (job.status, job.through) == ("done", "2026-11-25")

    def off_the_chain(symbol, expiry, spot, banded):
        raise AssertionError("an expired expiry is no longer listed")

    bf.listing = off_the_chain
    saturday = pd.Timestamp("2026-11-28 06:00", tz="UTC")
    bf.plan(["SPY"], lambda s: [], saturday)
    assert job.status == "pending"  # however far apart the top-ups are
    feed.calls.clear()
    assert "error" not in run(bf, saturday)
    bf.flush(saturday)
    asked = sorted(s for symbols, _ in feed.calls for s in symbols if s.startswith("."))
    assert asked == sorted(
        hs.option_symbol("SPY", "2026-11-27", kind, k)
        for k in (95.0, 100.0, 105.0)
        for kind in ("call", "put")
    )
    assert job.through == "2026-11-27"
    bf.plan(["SPY"], lambda s: [], saturday + pd.Timedelta(days=1))
    assert job.status == "closed"


def test_an_expiry_with_nothing_stored_or_long_past_is_missed(tmp_path):
    bf = make(tmp_path)
    bf.plan(["SPY"], lambda s: ["2026-11-27", "2026-12-18"], NOW)  # planned, never run
    saturday = pd.Timestamp("2026-11-28 06:00", tz="UTC")
    bf.plan(["SPY"], lambda s: ["2026-12-18"], saturday)
    gone = bf.state.jobs["SPY|1d|2026-11-27"]
    assert gone.status == "pending"
    assert "error" not in run(bf, saturday)
    bf.flush(saturday)
    assert gone.status == "missed"  # no pass ever stored a contract to name its strikes
    kept = bf.state.jobs["SPY|1d|2026-12-18"]
    assert (kept.status, kept.through) == ("done", "2026-11-27")
    bf.plan(["SPY"], lambda s: [], pd.Timestamp("2027-02-01 06:00", tz="UTC"))
    assert kept.status == "missed"  # too long after the expiry for a last pass
    assert gone.status == "missed"


def test_daily_jobs_from_before_the_official_bars_are_fetched_again_once(tmp_path):
    feed = Feed()
    bf = make(tmp_path, feed, intraday=("1m",))
    bf.plan(["SPY"], lambda s: ["2026-12-18"], NOW)
    run(bf)
    bf.flush(NOW)
    daily = [j for j in bf.state.jobs.values() if j.interval == "1d"]
    minute = bf.state.jobs["SPY|1m|underlying"]
    assert daily and all(j.status == "done" and j.through for j in [*daily, minute])
    assert bf.state.daily == hs.DAILY_BARS

    bf.state.daily = ""  # a state file written while daily candles were regular hours only
    bf.plan(["SPY"], lambda s: ["2026-12-18"], NOW)
    assert all((j.status, j.through, j.rows) == ("pending", "", 0) for j in daily)
    assert minute.status == "done"  # intraday candles were never affected
    feed.calls.clear()
    run(bf)
    bf.flush(NOW)
    starts = {tuple(symbols): start for symbols, start in feed.calls}
    assert starts[("SPY",)].year == NOW.year - bf.settings.underlying_years  # from the start
    assert all(j.status == "done" for j in daily)
    bf.plan(["SPY"], lambda s: ["2026-12-18"], NOW)
    assert all(j.status == "done" for j in daily)  # once only


def test_candle_frame_stamps_daily_candles_by_session():
    df = hs.candle_frame(
        {".SPY261218C100": [candle("2026-11-24")]},
        {".SPY261218C100": ("SPY", "2026-12-18", 100.0, "call")},
        "1d",
        NOW,
    )
    assert df.loc[0, "ts"] == pd.Timestamp("2026-11-24", tz="America/New_York").tz_convert("UTC")
    assert df.loc[0, "kind"] == "call" and math.isclose(df.loc[0, "imp_volatility"], 0.2)
    old = candle("1995-02-13")
    old.vwap = 0  # how the feed writes "no VWAP" on a candle from before it kept one
    df = hs.candle_frame({"AAPL": [old]}, {"AAPL": ("AAPL", "", math.nan, "")}, "1d", NOW)
    assert math.isnan(df.loc[0, "vwap"]) and df.loc[0, "close"] == 1.0


def test_an_underlying_with_no_candles_is_retried_and_never_called_done(tmp_path):
    bf = make(tmp_path, Feed(dark={"SPY"}))
    bf.plan(["SPY"], lambda s: [], NOW)
    assert bf.step(NOW) == "error"
    bf.flush(NOW)
    job = bf.state.jobs["SPY|1d|underlying"]
    assert job.status == "pending" and job.rows == 0 and "no candles" in job.error
    assert bf.step(NOW) == "idle"  # backing off, not hammering the feed


def test_plan_reopens_an_underlying_that_finished_without_a_row(tmp_path):
    bf = make(tmp_path)
    bf.plan(["SPY"], lambda s: [], NOW)
    job = bf.state.jobs["SPY|1d|underlying"]
    job.status, job.through, job.rows = "done", "2026-11-25", 0  # as an older build left it
    bf.plan(["SPY"], lambda s: [], NOW)
    assert job.status == "pending" and job.through == ""
    assert run(bf)[0] == "batch" and bf.flush(NOW) > 0
    assert job.status == "done" and job.rows > 0


def test_finer_intervals_go_first_and_names_in_universe_order(tmp_path):
    bf = make(tmp_path, intraday=("1m",), option_intraday=("1m",))
    bf.plan(["QQQ", "SPY"], lambda s: ["2026-12-18"], NOW)
    order: list[str] = []
    for _ in range(60):
        job = bf.next_job(NOW)
        if job is None:
            break
        if job.key not in order:
            order.append(job.key)
        assert bf.step(NOW) == "batch"
    assert order == [
        "QQQ|1m|underlying",
        "SPY|1m|underlying",
        "QQQ|1d|underlying",
        "SPY|1d|underlying",
        "QQQ|1m|2026-12-18",
        "SPY|1m|2026-12-18",
        "QQQ|1d|2026-12-18",
        "SPY|1d|2026-12-18",
    ]
    assert bf.flush(NOW) > 0
    stored = (
        schema.connect(bf.config, persistent=False)
        .sql("SELECT interval, count(*) FROM candles GROUP BY 1 ORDER BY 1")
        .fetchall()
    )
    assert [i for i, _ in stored] == ["1d", "1m"]


def test_a_symbol_the_feed_never_had_is_marked_unsupported_and_left_alone(tmp_path):
    bf = make(tmp_path, Feed(dark={"SPY"}))
    bf.plan(["SPY"], lambda s: [], NOW)
    t = NOW
    for _ in range(hs.MAX_ATTEMPTS):
        assert bf.step(t) == "error"
        t += pd.Timedelta(hours=3)
    job = bf.state.jobs["SPY|1d|underlying"]
    assert job.status == "unsupported"
    bf.plan(["SPY"], lambda s: [], t + pd.Timedelta(days=1))
    assert job.status == "unsupported" and bf.step(t + pd.Timedelta(days=1)) == "idle"


def test_option_jobs_can_top_up_weekly_while_underlyings_stay_nightly(tmp_path):
    bf = make(tmp_path, option_topup_sessions=5)
    bf.plan(["SPY"], lambda s: ["2026-12-18"], NOW)
    run(bf)
    bf.flush(NOW)
    later = pd.Timestamp("2026-12-01 23:00", tz="UTC")  # four sessions on
    bf.plan(["SPY"], lambda s: ["2026-12-18"], later)
    assert bf.state.jobs["SPY|1d|underlying"].status == "pending"
    assert bf.state.jobs["SPY|1d|2026-12-18"].status == "done"
    bf.plan(["SPY"], lambda s: ["2026-12-18"], later + pd.Timedelta(days=1))
    assert bf.state.jobs["SPY|1d|2026-12-18"].status == "pending"


def test_every_strike_needs_no_live_price(tmp_path):
    def no_price(symbol):
        raise RuntimeError("no quote on a weekend")

    bf = make(tmp_path, banded=False)
    bf.spot = no_price
    bf.plan(["SPY"], lambda s: ["2026-12-18"], NOW)
    assert "error" not in run(bf)


def test_futures_contracts_get_jobs_reopened_each_session_and_closed_when_delisted(tmp_path):
    feed = Feed(dark={"/ESH32:XCME"})
    bf = make(tmp_path, feed)
    listed = [
        {"root": "/ES", "streamer": "/ESZ26:XCME", "expiry": "2026-12-18"},
        {"root": "/ES", "streamer": "/ESH32:XCME", "expiry": "2032-03-19"},  # no trades yet
    ]
    assert bf.plan_futures(listed, NOW) == 2
    assert set(bf.state.jobs) == {
        "/ES|1m|/ESZ26:XCME",
        "/ES|1d|/ESZ26:XCME",
        "/ES|1m|/ESH32:XCME",
        "/ES|1d|/ESH32:XCME",
    }
    steps = run(bf)
    assert steps.count("batch") == 4 and steps[-1] == "idle"
    bf.flush(NOW)
    jobs = bf.state.jobs
    assert {j.status for j in jobs.values()} == {
        "done"
    }  # no candles is a finished pass, not a failure
    assert jobs["/ES|1d|/ESZ26:XCME"].rows > 0 and jobs["/ES|1d|/ESH32:XCME"].rows == 0
    rows = (
        schema.connect(bf.config, persistent=False)
        .sql("SELECT DISTINCT underlying, kind, expiry FROM candles")
        .fetchall()
    )
    assert rows == [("/ES", "future", "2026-12-18")]
    # The next evening every contract is reopened; one no longer listed gets a pass and closes.
    bf.plan_futures(listed[1:], NOW + pd.Timedelta(days=1))
    assert jobs["/ES|1d|/ESH32:XCME"].status == "pending"
    assert jobs["/ES|1d|/ESZ26:XCME"].status == "pending"  # through < expiry: one more pass
    jobs["/ES|1d|/ESZ26:XCME"].through = "2026-12-18"
    bf.plan_futures(listed[1:], NOW + pd.Timedelta(days=30))
    assert jobs["/ES|1d|/ESZ26:XCME"].status == "closed"


def test_plan_prunes_names_and_intervals_no_longer_collected(tmp_path):
    bf = make(tmp_path, intraday=("1m",), option_intraday=("1m",))
    bf.plan(["SPY", "AAPL"], lambda s: ["2026-12-18"], NOW)
    assert "AAPL|1m|2026-12-18" in bf.state.jobs
    bf.settings.option_intraday = ()
    bf.plan(["SPY", "TLT"], lambda s: ["2026-12-18"], NOW, options=["SPY"], prune=True)
    keys = set(bf.state.jobs)
    assert not any(k.startswith("AAPL|") for k in keys)  # left the universe
    assert "SPY|1m|2026-12-18" not in keys and "SPY|1d|2026-12-18" in keys  # 1m options dropped
    assert "TLT|1d|underlying" in keys and not any(k.startswith("TLT|1d|20") for k in keys)
    assert "SPY|1m|underlying" in keys


def test_option_intervals_spelling_from_the_universe_file():
    s = hs.Settings.from_config({"backfill": {"option_intervals": ["1d", "1m"]}})
    assert s.option_intraday == ("1m",)
    assert hs.Settings.from_config({"backfill": {"option_intervals": ["1d"]}}).option_intraday == ()


def test_plan_drops_option_jobs_past_the_expiry_limit(tmp_path):
    bf = make(tmp_path)
    bf.plan(["SPY"], lambda s: ["2026-12-18", "2029-01-19"], NOW)
    assert "SPY|1d|2029-01-19" in bf.state.jobs
    bf.plan(
        ["SPY"], lambda s: ["2026-12-18", "2029-01-19"], NOW, prune=True, max_expiry="2028-11-24"
    )
    assert "SPY|1d|2029-01-19" not in bf.state.jobs and "SPY|1d|2026-12-18" in bf.state.jobs

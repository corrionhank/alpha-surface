# Collector

Two long-running processes build the dataset for studies and backtests and keep building it for
as long as they run. Both are read-only: they read market data and nothing else.

| Process | Command | Docker service | Does |
|---|---|---|---|
| Collector | `python -m alphasurface.collector.service` (`make collector`) | `collector` | candles, close snapshots, metrics, metadata, contract lists, on a New York schedule |
| Recorder | `python -m alphasurface.collector.recorder` | `recorder` | every option contract within two years, minute by minute through each session, and quote ticks for SPY and QQQ |

What each instrument gets is set by its collection profile in `config/universe.yaml`, the
readable version of which is [universe.md](universe.md). The Inventory page shows, per
instrument and dataset, what is stored and what is still to collect.

Code: the schedule in `collector.service`, the universe and its profiles in
`collector.universe`, the backfill in `collector.history`, the recorder in `collector.recorder`
with its ordering bands in `collector.bands`, contract lists in `collector.contracts`, its
minute snapshot for the dashboard in `collector.live`, the budgets in
`collector.pacing`, the streamer in `collector.tasty`. Settings: the universe file's `collector`
block, laid over `[collector]` in `config/config.toml` (every key and its default in
`config/config.example.toml`).

## What they store

| Table | What | From |
|---|---|---|
| `candles` | OHLC, volume, VWAP, implied vol and open interest: underlyings at 1m to 1d, every listed option contract within two years at 1d and 1m, every listed futures contract at 1m and 1d | DXLink candle history: the backfill and its nightly top-ups |
| `option_quotes_1m` | every option contract within two years, each minute 09:20 to 16:20: bid, ask, sizes, open interest, implied vol and Greeks solved from the quotes, the underlying's price and the quote's time | the recorder |
| `option_ticks` | every Quote event of SPY's and QQQ's contracts | the recorder |
| `option_chain` | bid, ask and open interest per contract with spot: the close snapshot of every listed contract at 15:50 | the recorder; the collector walks any contract the recorder did not hold, after 16:25 |
| `option_contracts` | every listed contract of every root, daily | the collector's plan, from the nested chains |
| `future_contracts` | every listed futures contract with its dates, multiplier and tick size, daily | the collector, after each futures session |
| `market_metrics`, `iv_term` | every metrics field tastytrade returns (whole in `raw`), and IV per listed expiry | tastytrade REST, nightly |
| `instruments` | instrument metadata, every field returned (whole in `raw`), daily | tastytrade REST |
| `universe_membership` | the universe file's instruments, groups and profiles, daily | the collector |

Columns: `docs/schema.md`. All of it is Parquet under `data/parquet/`, read through DuckDB. Every
pull lands as its own file; the nightly `compact` task merges finished days, months and recorder
sessions, so years of collection stay a few files per day.

## How far back it reaches

tastytrade has no historical chain endpoint, so a past day's chain with bids and asks cannot be
downloaded later: `option_chain`, `option_quotes_1m` and `option_ticks` build forward from the
day collection starts. History comes from DXLink candles. What the feed serves was measured on
2026-11-28 (`docs/probe-results.md`):

- A request returns the newest candles back to its start time, never more than 8,000, and never
  past a floor that depends on the period: about 20 sessions at 1 minute, 90 days from 5 to 30
  minutes, 285 days at one hour. Intraday history that is not collected in time is gone.
- Daily candles are the official bars and reach back 8,000 sessions; the collector asks for 30
  years. They match Yahoo's except on the session before a split or an ex-dividend date, where
  the feed's close is off (`docs/probe-results.md`, "Flaws in the daily history"). Intraday
  candles of stocks cover the regular session, 09:30 to 16:00, so they leave out the closing
  auction and extended hours; futures candles cover the whole session. Every candle is asked for
  session-aligned and without dxfeed's regular-hours flag, which would cut a daily candle to 40%
  of its volume and drop days.
- Option contracts: every listed contract of every root (SPX lists SPX, SPXW and SPXO) expiring
  within two years (`options.max_days_to_expiry` in the universe file), daily candles from the
  day it began trading, topped up nightly. Nothing past two years is listed, streamed,
  snapshotted or backfilled. Candles are built from trades, so a
  contract that never traded has none.
- Futures: every listed contract, 1m candles (the newest 8,000, about six sessions) and 1d
  candles for the contract's life.
- Expired contracts are served: daily candles for a contract's whole life, back to at least
  2020. With `backfill.expired_months` set, the service probes five strikes of the latest
  expired monthly and then backfills past monthlies on a strike grid of `expired_band` around
  the spot 30 sessions before each expiry.

## Schedule

The collector, New York time, regular sessions only (`clock`, holidays and early closes honored):

| Task | When | Does |
|---|---|---|
| `eod` | from 15:50, or 10 min before an early close, until done | the close snapshot of every listed contract the recorder did not hold (normally none: it holds them all and stores their 15:50 state), quoted after 16:25 once the recorder's sessions are free, in requests of at most 1,500 contracts |
| `metrics` | 16:30 | every field tastytrade returns for every instrument, one request per 50 |
| `futures` | 17:15, after the futures session | every listed contract of each root into `future_contracts`, and its 1m and 1d candle jobs reopened |
| `metadata` | once a day, outside the session | instrument metadata and the membership record |
| `plan` | once a day, after midnight | every name's contract list into `option_contracts`, and the backfill's jobs |
| `compact` | once a day, outside the session | finished days, months and recorder sessions merged |
| `probe` | with `expired_months` set | whether expired contracts are served |
| backfill | whenever nothing above is due, outside 09:00 to 16:25, when the recorder holds its DXLink sessions; the collector closes its own connection for that window | one candle request at a time |

The recorder, on every trading day:

| When | Does |
|---|---|
| from 09:07 (as early as its subscriptions need, at 9,000 changes a minute) | opens 4 DXLink sessions, subscribes every instrument's price, then every option contract within two years on quotes, nearest the money and expiry first |
| 09:20 to 16:20, every minute | one row per contract in `option_quotes_1m`, implied vol and Greeks solved from the quotes; SPY's and QQQ's quote events in `option_ticks`; every price and contract's latest minute in the live snapshot the dashboard can read (`live/`) |
| every 30 minutes until 15:50 | adds any contract listed since the open or left out at it; never drops one |
| 15:50 | the held contracts' state into `option_chain` as their close snapshot |
| 16:20 (20 min after an early close) | the last rows; sessions closed |

Outside the session it waits, and once a day estimates what the next session will hold, for the
Inventory page.

## Pacing

Every request spends from a budget and waits when it is empty. Nothing is dropped and nothing
bursts.

| Budget | Setting | Limit it respects |
|---|---|---|
| collector subscription changes | 9,000 a minute | DXLink: 10,000 a minute |
| recorder subscription changes | 9,000 a minute across its sessions | the same |
| recorder subscriptions | 4 sessions of 24,000, 2% held back | DXLink: 25,000 a session, 5 sessions a login (the dashboard holds the fifth; the collector none from 09:00 to 16:25) |
| REST calls | 20 a minute in each process | none published; bursts get 429 |
| history contracts | 200,000 a day | none published; every listed contract within two years at 1d and 1m, nightly (92,342 contracts on 2026-11-30) |

A candle request asks for 20 contracts at once and counts two changes each. A close-snapshot
request counts six a contract: three event types on, and off again when the streamer trims its
oldest symbols.

The recorder's budget is DXLink's, not its own. Every feed of every contract counts as a
subscription, so the recorder streams quotes only: one subscription a contract, which fits
every contract within two years (92,342 and 213 for the instruments' own prices, 92,555 of the
94,080 at the open on 2026-11-30). Implied vol and Greeks are solved from the quotes; trades
come as 1-minute candles each night; open interest from the daily candles.
[universe.md](universe.md) has the numbers.

## Jobs

One backfill job per underlying and interval, one per (name, expiry, interval) for options and
one per futures contract and interval, in `data/collector/state.json`:

- `pending` jobs run in order: underlyings and futures first, then top-ups (the newest data),
  then first passes: the finest interval first (the feed forgets it soonest), then the name
  highest in the universe, then the nearest expiry.
- A job remembers `through`, the last session it holds, and mid-pass `cursor`, the last contract
  stored. A restart resumes at the cursor; a finished job fetches the last few days again once a
  new session has closed (five for underlyings, two for options, one for intraday).
- Candles are buffered and written in files of about 200,000 rows, one per underlying, and
  whatever is buffered when the backfill pauses. A job's progress is saved only after its rows
  are on disk, so a crash can repeat work but never skip it. The `candles` view keeps the latest
  copy of each candle.
- A failed request backs off 2, 4, 8 and 16 minutes and fails the job on the fifth try; the next
  day's plan reopens it. An underlying that comes back with no candles counts as failed, never
  as finished; after five tries with nothing ever stored it is marked `unsupported`.
- The day after an expiry its jobs get one more pass for the contracts the store already holds
  candles for, then close; a job with nothing stored, or still open 30 days after its expiry, is
  `missed`. A futures contract that is no longer listed gets one more pass and closes.
- The plan drops jobs for names or intervals the universe no longer collects. Their rows stay
  stored; the Inventory page lists them under "Stored, no longer collected".

## Running it

```bash
make collector                                               # run until stopped
python -m alphasurface.collector.service --status            # the state file, summarized
python -m alphasurface.collector.service --once eod          # one task: metrics, eod, futures, metadata, plan, probe, compact
python -m alphasurface.collector.service --once backfill --batches 200
python -m alphasurface.collector.service --check             # exit 1 without a recent heartbeat (Docker health)
python -m alphasurface.collector.recorder                    # the recorder, until stopped
python -m alphasurface.collector.recorder --plan             # what today's selection would hold; no streaming
python -m alphasurface.collector.recorder --status           # its state file
```

Without credentials, or after a failed sign-in, both stay up, do nothing and report why
(Collector page, `--status`). Neither retries a failed sign-in by itself: repeated failures block
the IP for about 8 hours. Fix `.env`, then start them once more. Under Docker that is
`docker compose up -d` (Start in the homebase panel), which recreates the containers with the
new `.env`; `docker compose restart` (Restart) keeps the environment they were created with.

## Reading it

```python
from alphasurface.config import load_config
from alphasurface.storage import schema

conn = schema.connect(load_config(), persistent=False)
conn.sql("""
    SELECT ts::DATE AS day, expiry, strike, kind, close, imp_volatility, open_interest
    FROM candles WHERE underlying = 'SPY' AND kind = 'put' AND interval = '1d'
    ORDER BY day, expiry, strike
""").df()
conn.sql("""
    SELECT ts, expiry, strike, kind, bid, ask, iv, delta, underlying_price
    FROM option_quotes_1m WHERE underlying = 'SPX' AND ts::DATE = DATE '2026-12-01'
""").df()
conn.sql("""
    SELECT symbol, expiry, ts, close, volume, open_interest
    FROM candles WHERE underlying = '/ES' AND kind = 'future' AND interval = '1m'
""").df()  # one row per contract; roll them into a continuous series at query time
```

*2026-11-28: the collector service, its budgets and the candle backfill. 2026-11-29: collection
profiles, the recorder, futures, metadata and the close-snapshot walk.*

# Decisions

One entry per architectural decision: the question, what was decided, and when. Newest last.
Add an entry when a decision changes how data is collected, stored or shown.

## Streamlit for the interface

- Context: Jupyter, a terminal UI and a browser app were all candidates for the first view.
- Decision: a multipage Streamlit app, reachable on the LAN. The terminal snapshot was later
  removed; notebooks were never needed.
- Date: 2026-07-11.

## Own implied vol, not the vendor's

- Context: vendors publish IV from their own model and assumptions; Yahoo reports near-zero IV
  for illiquid contracts.
- Decision: providers return raw quotes only. IV and Greeks are solved in `derive` from the mark
  with the rate and dividend shown on the page, at read time, so stored quotes stay raw.
- Date: 2026-07-11.

## Point-in-time storage

- Context: overwrite the latest snapshot, or keep every pull with the time it was collected.
- Decision: append-only with `collected_at` for chains, metrics and reference data, deduplicated
  at read time. Bars are upserted, since a closed bar does not change.
- Date: 2026-10-07.

## Write-through gateway

- Context: analyze on the spot for the user, or store first and analyze from the store.
- Decision: both, in one step. Every pull goes through `collector.feed`, which returns the frame
  to the caller and appends it to the store.
- Date: 2026-10-07.

## Bars as one file per series

- Context: day partitions left `ohlcv` at 6,348 files and about 0.9 s per query.
- Decision: one Parquet file per symbol and interval, rewritten under a lock. The same six-series
  read takes about 0.03 s.
- Date: 2026-10-07.

## Mock sign-in

- Context: the product needs a signed-in experience; real accounts are out of scope.
- Decision: a session-only mock. Nothing is verified or stored; the app is not exposed publicly.
  Real authentication would replace `alphasurface.present.auth` alone.
- Date: 2026-10-07.

## Universe

- Context: which names beyond the index core to track.
- Decision: the core in `config/symbols.toml` (SPY, QQQ, IWM, DIA, the VIX family, TLT, IEF,
  HYG, GLD), seven liquid single names for tastytrade metrics (AAPL, NVDA, MSFT, AMZN, META, TSLA,
  GOOGL), and any symbol a user opens or adds to a watchlist, fetched and stored on demand.
- Date: 2026-10-08.

## Quotes from the DXLink streamer

- Context: tastytrade's REST quote snapshot returns 403 for this account.
- Decision: one DXLink streamer per process with a quote cache; REST only for metrics, chains and
  metadata.
- Date: 2026-10-08.

## Host and scheduling

- Context: the planned Linux server is not available.
- Decision: run on the Mac with launchd; keep systemd units for Linux and a Docker image for
  either (`deploy/`).
- Date: 2026-10-08.

## Name and package

- Context: generic top-level packages (`config`, `collector`, ...) risked import collisions.
- Decision: the project is Alpha Surface, one package `alphasurface` under `src/`.
- Date: 2026-10-08.

## Scenarios page withdrawn

- Context: the Scenarios page (Monte Carlo paths, position P&L, sizing, replay) is set aside for now.
- Decision: removed until later. The simulation engine stays because the Screener's
  options-or-underlying comparison uses it.
- Date: 2026-10-08.

## Pricer and pot odds as tools

- Context: both are calculators used alongside a contract, not destinations.
- Decision: dialogs opened from the Tools menu in the market bar and from the selected contract
  on the Options page, prefilled from it.
- Date: 2026-10-08.

## Positions stay out of the market store

- Context: the Risk page needs the user's positions, which a tastytrade import can read.
- Decision: positions are not market data. They live in the user's book (`data/portfolios.json`)
  and nowhere else; the import is read-only, drops the account number, and is not offered on the
  demo account. Prices and metrics fetched to value them go through the gateway as usual.
- Date: 2026-10-12.

## 0DTE watcher as a background thread

- Context: a same-day expiry reprices by the second, and a mispricing that lasts a few seconds is
  gone before a page refresh on demand would see it.
- Decision: one daemon thread per app process (`collector.zero_dte`) re-prices today's NDX, SPX
  or XSP chain every second from the streamer's live cache during the session, whichever page is
  open, and keeps the open mispricings and a session log; the 0DTE page draws its state every 2
  seconds. Closed mispricings are stored, chain pulls at most every 5 minutes as elsewhere.
- Date: 2026-10-15.

## Open: historical options seed

- Context: Databento offers a one-time historical OPRA pull on free credit. Broad pulls burn
  credit fast.
- Decision: not yet. Revisit once the scheduled collector has run cleanly for a few weeks, and
  keep any pull narrow (SPY or SPX, a bounded window around known stress episodes).

## React and FastAPI in place of Streamlit

- Context: Streamlit reran whole scripts per interaction, tied the pages to its widgets, and could
  not be shaped into a focused dashboard.
- Decision: a React app (`web/`, Vite and TypeScript, no UI or chart library) on a FastAPI API
  (`alphasurface.api`) that also serves the built app; one image, one port. The derive, storage
  and collector layers are unchanged underneath. The mock sign-in went with Streamlit: the app is
  reachable on the tailnet only.
- Date: 2026-11-28.

## Essentials only

- Context: twelve pages had grown around the one question the app exists for.
- Decision: three pages: the vol screen (IV rank, IV against realized, the expected move, the
  term structure, a rich-or-cheap verdict), one page per name with its chain flagged by contract,
  and the collector. News, Dashboard, Options, NDX, 0DTE, Charts, Research, Volatility, Risk,
  Screener and Docs are removed with the code only they used (the 0DTE watcher, fund and
  calendar collectors, position books, simulation, the vol surface). The screener CLI, its
  alerts and the studies stay.
- Date: 2026-11-28.

## Rich or cheap, read four ways

- Context: one number (IV rank alone, or IV over HV) calls options expensive in a regime where
  realized vol has risen to meet them.
- Decision: four readings scored +1, -1 or 0 and summed (formulas section 12): IV rank, IV over
  21-session realized, how often the priced 30-day move was actually beaten over the last year,
  and the 90 against 30-day IV. Each shows its sentence and thresholds. A contract is judged
  against what its neighboring strikes imply, out of the money only, and flagged only when its
  bid or ask, not just its mid, is off that curve: a curve fitted through a whole expiry flagged
  its own misfit in the wings.
- Date: 2026-11-28.

## The collector as a service with budgets

- Context: hourly timers stored a few chains; years of data need steady collection that never
  bursts against tastytrade's limits, and tastytrade has no historical chain endpoint.
- Decision: one long-running service (`collector.service`) on a New York schedule: metrics, intraday
  and close snapshots, and a backfill of daily candles from the DXLink history feed (underlyings
  as far back as the feed serves, every listed contract from its listing). Every request spends from a token
  bucket (subscription changes and REST calls a minute) and the backfill from a daily contract
  cap, outside market hours. Jobs resume from a cursor and commit only after their rows are on
  disk. Expired contracts are backfilled only if a probe finds the feed still serves them.
- Date: 2026-11-28.

## Check credentials before signing in

- Context: a refresh token pasted short (its first part only) failed with "Invalid JWT", and each
  failed sign-in counts toward tastytrade's IP block.
- Decision: a refresh token must be three dot-separated parts before any sign-in is attempted;
  otherwise the app and the collector say what is wrong and never call tastytrade. A real failed
  sign-in is still never retried in the same process.
- Date: 2026-11-28.

## 2026-11-28: The warehouse plan stops at its probe until the terms are settled

The market data warehouse plan (a 200-name universe, every option contract, an intraday
recorder) starts with a probe of what tastytrade serves and permits. The probe found the data
(`docs/probe-results.md`) and a clause against it: the API terms do not permit "subscribing to
large cross-sections of the market for data collection purposes". So the collector gained what
the plan needs first (a ranked universe file, several candle intervals, finest first) but
collects only the 11-name watchlist; the plan's universe is parked in `config/universe.yaml`
until tastytrade answers in writing. The recorder, the new storage layout and the backups wait
on that answer and on a drive to hold them.

## 2026-11-28: The universe is the top 100 of the S&P 500 and the top 50 of the Nasdaq-100

The owner chose the list: the 100 largest holdings of the S&P 500 and the 50 largest of the
Nasdaq-100 by index weight, with the four index ETFs the dashboard reads. 119 names and 174,220
option contracts inside the strike band, each at daily and 1-minute candles. It fits the
published limits many times over (about 25,000 contract requests a day against 10,000
subscription changes a minute). The terms question in the entry above is still open and is the
owner's risk to carry; `config/universe.yaml` says so at its top. Chain snapshots and metrics
stay on the dashboard's names.

## 2026-11-28: Candles are asked for without the regular-hours flag

The tastytrade SDK adds dxfeed's `tho=true` to a candle subscription by default. Measured
(`docs/probe-results.md`): session alignment already keeps intraday candles to the regular
session, and the flag turns a daily candle into a rebuild from intraday trades, with 39% of the
official volume, days missing and no history before late 2022. Without it a daily candle is the
official bar, back 8,000 sessions, matching Yahoo's except on the session before a split or an
ex-dividend date. So every candle request is session-aligned and unflagged, and the plan
re-fetches every daily job once. The dashboard keeps reading prices from Yahoo's bars until the
flawed closes are flagged. Extended hours and the closing
auction are not in the intraday candles; a second, unaligned series would hold them (`TODO.md`).

## 2026-11-29: Collection profiles replace the single universe list

The owner replaced the 119-name list with 74 instruments, each in one collection profile
(`config/universe.yaml`, `docs/universe.md`): `full_ticks` streams every listed contract of SPX,
NDX, SPY and QQQ with raw ticks, `banded_1m` and `narrow_1m` stream one-minute rows inside a
standard-deviation band, `index_only` keeps index values, `futures_1m` every listed futures
contract at 1m and 1d. Every instrument gets underlying candles, nightly metrics with every
field, a daily metadata snapshot and a daily membership record; every name with options gets a
close snapshot of every listed contract and nightly daily candles of every listed contract.

- The one-minute rows and ticks come from a second process, the recorder, on its own three
  DXLink sessions, so a day of ticks never slows the collector's snapshot or backfill, and it
  reads DXLink's compact rows directly because the SDK's models cannot keep up with full chains.
- All listed `full_ticks` contracts do not fit DXLink's subscriptions (72,630 contracts at four
  event types against 75,000 subscriptions on three sessions), so the budget fills in tiers:
  the `full_ticks` core within the `banded_1m` band first, then `banded_1m`, then `narrow_1m`
  (first to drop, as its profile says), then the `full_ticks` wings. How DXLink counts decides
  how far down that goes; the strict reading stays until tastytrade answers.
- The close snapshot cannot be a picture at 15:50: 251,456 contracts at six subscription changes
  each take about two and a half hours at the published rate. The recorder writes its contracts'
  15:50 state; the collector walks the rest from 15:50, a minute at a time, each row stamped
  with when it was taken.
- Metrics move from every 15 minutes to nightly, as the profile says; the dashboard still pulls
  its own when its copy is stale. The candles of names that left the list stay stored.

## 2026-11-29: The option list trimmed to what fits the streaming budget

Counting every feed of every contract as a subscription, the profiles asked for 426,588
subscriptions against the recorder's 64,800. The owner first kept option data for 28 names: SPY
and QQQ streamed near the money with raw ticks, MU within 2 standard deviations, and TLT, GLD,
SMH, USO, SLV, NVDA, TSLA, AAPL, AMZN, MSFT, META, COST, UNH, PYPL, WMT, SNDK, SPCX, GME, CRWV,
ORCL, GOOGL, NFLX, MSTR, PLTR and TSM within 1. SPX, NDX and VIX (the same indexes as SPY and QQQ, or
vol only) became `index_only`; the other sector ETFs, HYG, IWM and the other stocks became
`underlying_only`: candles, metrics and metadata, no option data. Every band fits (63,452
subscriptions), the close snapshot and the nightly candles shrink by about half, and what was
already collected for the dropped names stays stored. NVDA, TSLA, AAPL, AMZN, MSFT and META at
2 standard deviations would need 13,360 more subscriptions than there are.

The same day the owner moved NVDA, AAPL, MSFT and GOOGL to 2 standard deviations and SLV,
PYPL, GME, CRWV, ORCL and TSM to price data only: 22 names with option data. The bands then
want 65,882 subscriptions, 1,082 more than the open's 64,800 with a tenth held back, so the
share held back for the day's additions went from 10% to 8%.
UNH and SNDK then moved to price data only as well: 20 names with option data, the bands at
63,692 subscriptions, and the share held back restored to 10%.
COST and NFLX then moved to price data only (18 names with option data), and option data of
every kind was capped at two years to expiration: no contract expiring later is listed,
streamed, snapshotted or backfilled.

## 2026-11-29: Every option contract minute by minute, on quotes

The owner wants the same minute granularity for every contract collected, not minute data near
the money and expiry with daily data beyond. tastytrade allows any contract at any granularity;
what it limits is how many subscriptions are open at once, and every feed of every contract is
one. So the 18 option names stream every listed contract within two years (92,342) on quotes
alone, one subscription each, with implied vol and Greeks solved from the quotes' mid by one
model, trades as 1-minute candles each night and open interest from the daily candles. The
recorder takes four of the login's five DXLink sessions during the market, the dashboard keeps
one, and the collector closes its own from 09:00 to 16:25 and streams only at night; the close
snapshot comes from the recorder, which holds every contract at 15:50. The band profiles
(banded_1m, narrow_1m) are gone. tastytrade's own Greeks events and per-minute trades are what
was given up. Dividend yields turned out to be decimals in tastytrade's metrics; the old check
against the per-share dividend (paid quarterly or monthly) had read SPY's 1.05% as 0.01%.


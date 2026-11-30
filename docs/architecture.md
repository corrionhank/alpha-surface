# Architecture

Alpha Surface reads what the options market has priced (implied vol, expected moves, term
structure, each contract's place on its smile) and sets it against what the market has done
(realized vol, actual moves) to say whether options are priced rich or cheap. It informs a
decision; it never makes one.

## Principles

- Inform, do not predict. Every number is descriptive and shown in context (its own year, its
  thresholds, the sentence behind it), never as a buy or sell signal.
- Implied against realized is the core comparison: on the vol screen by name, on the symbol page
  by expiry and by contract.
- Read-only. The tastytrade connection is a live brokerage account. The OAuth app has the read
  scope and no code path places, cancels or changes an order.
- Data thrift. Rate limits are finite: every collector request spends from a budget, and history
  is collected a batch at a time over days.
- Seed history from day one. Point-in-time chains cannot be downloaded later, so every pull is
  stored, append-only, with the time it was collected.
- About $0 a month: tastytrade data is free for a funded account, Yahoo is free.

## Layers

```
provider APIs -> collector.feed (gateway) -> caller, at once
                                          -> storage (Parquet + DuckDB), append-only
collector.service (schedule, backfill) ----^
collector.recorder (one-minute rows, ticks) ^
derive (pure functions) <- api (FastAPI) <- web (React)
```

| Package | Role |
|---|---|
| `alphasurface.config` | Settings and secrets: `.env`, `config/config.toml`, `ALPHASURFACE_DATA_DIR` |
| `alphasurface.collector` | `tasty` (session, DXLink streamer, candle history), `chains` (chain providers), `feed` (write-through gateway), `service` (the long-running collector), `universe` (the collection profiles), `history` (the candle backfill and its jobs), `recorder` (the intraday option recorder) with `bands` and `contracts`, `pacing` (request budgets), `scan` and `alerts` (screener CLI), the one-shot CLIs |
| `alphasurface.storage` | `writer` (bars, chains, candles), `reference` (metrics tables), `schema` (DuckDB views), `reader` |
| `alphasurface.derive` | Black-Scholes and implied vol, the parity forward and Black-76, realized vol and percentiles, the rich-or-cheap readings (`richness`), screener rules |
| `alphasurface.api` | the HTTP API and the built dashboard: `app` (routes), `data` (reads and short caches), `inventory` (what is stored and still to collect) |
| `web/` | the React dashboard (Vite, TypeScript, no UI or chart library) |

## Data flow

Every pull goes through `collector.feed`. The caller gets the frame back immediately and analyzes
it in memory; the same frame is appended to the store, so history builds up as a side effect of
using the app. A failed write is logged and never breaks the caller. Synthetic chains are never
stored.

- Bars: `feed.bars` reads the stored series and tops it up from Yahoo (a month for daily bars when
  the series is recent, the full history once for a new symbol), then writes the new bars back.
- Quotes: `feed.quotes` reads the tastytrade streamer's cache.
- Chains: `feed.chain` calls the provider and appends to `option_chain`. The API stores a chain a
  page views at most every 5 minutes per expiry.
- Metrics: `feed.metrics` pulls tastytrade market metrics and stores `market_metrics` and
  `iv_term`. The API repulls when its copy is older than 15 minutes.
- Collection: `collector.service` runs on its own New York schedule (the close snapshot,
  metrics, futures, metadata, contract lists, the backfill) and `collector.recorder` streams
  option contracts through each session into one-minute rows and ticks, so history accrues
  whether or not anyone has the dashboard open (`docs/collector.md`, `docs/universe.md`).

## Data sources

| Source | Data | Notes |
|---|---|---|
| tastytrade API (`tastytrade` SDK) | market metrics (IVx, IV rank and percentile, HV, earnings), per-expiry IV, option chains, live quotes and candle history over DXLink | Free real-time for funded accounts. Unofficial SDK, no vendor SLA. The REST quote snapshot returns 403 for this account, so quotes use the streamer. |
| Yahoo Finance (`yfinance`) | daily bars, the Cboe vol indices, delayed chains | Unofficial and rate limited. Stands in for implied vol (index ETFs) and chains when tastytrade is unavailable. |
| ntfy (optional) | screener alerts to a phone | Only with `[notify] ntfy_url`. |

Considered and not used: Massive (formerly Polygon) and Tradier, paid and redundant with
tastytrade. A narrow Databento historical options pull remains an option (`docs/decisions.md`).

## Storage

Parquet under `data/parquet/`, queried through DuckDB; `data/market.duckdb` holds the views.
Tables and columns: `docs/schema.md`.

- `ohlcv`: one file per series, `ohlcv/<interval>/<symbol>.parquet`, upserted under a file lock
  and replaced by an atomic rename.
- `option_chain`, `market_metrics`, `iv_term`, `instruments`: append-only, one new file per pull
  in a `year=/month=/day=` partition, named by time and a random id. Writers never share a file;
  duplicates from a retry are dropped at read time.
- `candles`: append-only, one file per underlying per flush, `candles/underlying=<U>/`, so a study
  of one name opens only its files; the view keeps the latest copy of each candle.
- Compaction: once a day the collector merges each finished day of the per-pull tables and each
  finished month of candles into one file, so years of collection stay cheap to scan.
- `data/collector/state.json` (the collector's jobs, schedule and heartbeat) and
  `data/alerts/state.json` (screener alert cooldowns): small JSON files written whole through a
  temp file and a rename.

## Caching and concurrency

- tastytrade: one session per process on a daemon thread that owns an asyncio loop; callers hand
  it work. At most 4 requests in flight; 429, 5xx and network errors back off exponentially with
  jitter, 4 tries at most. Credentials are checked for shape before any sign-in (a refresh token
  is three dot-separated parts), and a failed sign-in is never retried until the process
  restarts, since repeated failures block the IP for about 8 hours.
- DXLink: one streamer per process with a cache of the latest Quote, Trade and Summary per
  symbol, capped at 6,000 symbols (DXLink allows 5 sessions and 25,000 subscriptions). Candle
  history requests take many symbols in one subscription message.
- Three processes, one tastytrade session each. DXLink allows five streaming sessions a login:
  during the market (09:00 to 16:25) the recorder holds four and the dashboard one, and the
  collector none (it closes its connection; it streams candles at night). With
  `ALPHASURFACE_STREAMING=off` the dashboard streams nothing and reads the recorder's minute
  snapshot, so the recorder could hold all five.
- Option chains from tastytrade subscribe only strikes inside a band around spot that widens with
  time to expiry (`TastytradeChains.band`: about 2.5 sigma at 35% vol, 8% to 60%).
- API: short per-argument caches (quotes 15 s, metrics and chains 60 s, closes 5 min). DuckDB
  reads use one in-memory connection whose views re-glob the Parquet at most every 30 s, so a
  running collector never holds a lock the API needs.

## Testing

`pytest` with no network: `tests/conftest.py` blocks tastytrade and Yahoo for every test. The API
is exercised with FastAPI's test client on a temporary store; the collector with fake candle feeds
and a fake clock. The dashboard has a type check and `vitest` unit tests (`make web-test`). Tests
that need stored bars skip on an empty store, which is how CI runs.

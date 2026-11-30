# Data schema

Everything lives under the data directory (`ALPHASURFACE_DATA_DIR`, else `[storage] data_dir`,
else `./data`). Parquet under `parquet/<table>/`, DuckDB views in `market.duckdb`. All timestamps
are UTC. Every pull goes through `alphasurface.collector.feed` or the collector's backfill
(`alphasurface.collector.history`) and is stored as it was returned (`docs/architecture.md`, data
flow).

| Table | Source | Layout | Write | Read |
|---|---|---|---|---|
| `ohlcv` | Yahoo | `ohlcv/<interval>/<symbol>.parquet` | upsert, locked | DuckDB view |
| `option_chain` | tastytrade, Yahoo | day partitions, one file per pull | append | DuckDB view, deduplicated |
| `market_metrics` | tastytrade | day partitions, one file per pull | append | `storage.reference` |
| `iv_term` | tastytrade | day partitions, one file per pull | append | `storage.reference` |
| `instruments` | tastytrade | day partitions, one file per pull | append | `storage.reference` |
| `option_contracts`, `future_contracts`, `universe_membership` | tastytrade, the universe file | day partitions, one file per snapshot | append | `storage.reference` |
| `candles` | tastytrade (DXLink) | `candles/underlying=<U>/`, one file per flush | append | DuckDB view, latest copy |
| `option_quotes_1m`, `option_ticks` | tastytrade (DXLink), the recorder | `<table>/underlying=<U>/date=<D>/`, one ZSTD file per flush | append | DuckDB view |

Day partitions are `year=Y/month=M/day=D/`; files are named `<HHMMSSffffff>-<random id>.parquet`
and written to a temp name, then renamed, so a reader never sees half a file and two writers
never share one. A retried pull can leave the same rows twice; reads keep one per key. Once a
day the collector merges each finished day partition into one file (`000000000000-<id>`) and each
underlying's candles from a finished month into one, keeping the latest copy of each candle,
and each finished recorder session into one file per name, streamed through DuckDB
(`storage.writer.compact`); the originals are deleted only after the merged file holds all
their rows.

## `ohlcv`

Daily (`1d`), hourly (`1h`) and 5-minute (`5m`) bars. Intraday bars come from tastytrade candles
first (at most 5 sessions of `5m` and 30 of `1h` per pull), Yahoo otherwise; daily history is
Yahoo, topped up live. Indices keep Yahoo's caret (`^VIX`, `^GSPC`); `alphasurface.symbols` maps
every other spelling to this one.

| Column | Type | Notes |
|---|---|---|
| `ts` | TIMESTAMPTZ | bar open |
| `symbol` | VARCHAR | Yahoo symbol |
| `interval` | VARCHAR | `1d`, `1h` or `5m` |
| `open`, `high`, `low`, `close` | DOUBLE | |
| `volume` | BIGINT | |

Key `(ts, symbol, interval)`. Each series is one file, merged under `ohlcv/.lock` and replaced by
an atomic rename (`storage.writer.write_ohlcv`). A daily bar's `ts` is 00:00 New York on its
session date, whatever timezone the provider stamped it in, and reads keep one daily bar per
session, so a series can never hold the same day twice.

## `option_chain`

One row per contract per pull, raw quotes only. IV and Greeks are solved at read time from the
stored quote (`derive.option_metrics`, `derive.scan`), so they carry the page's rate and dividend.

| Column | Type | Notes |
|---|---|---|
| `collected_at` | TIMESTAMPTZ | when the quote was captured |
| `source` | VARCHAR | `tastytrade` or `yfinance`; synthetic chains are never stored |
| `symbol`, `expiry`, `strike`, `kind` | | `expiry` is `YYYY-MM-DD`, `kind` is `call` or `put` |
| `bid`, `ask`, `last` | DOUBLE | Yahoo reads 0 bid and ask outside market hours |
| `volume`, `open_interest` | DOUBLE | |
| `underlying` | DOUBLE | spot at capture |
| `underlying_prev` | DOUBLE | the underlying's prior close, when the provider gives it |
| `change` | DOUBLE | the option's last print minus its prior close, vendor-reported |
| `last_trade` | TIMESTAMPTZ | the option's last trade, when given |

Key `(collected_at, source, symbol, expiry, strike, kind)`. The view keeps one row per key:

```sql
CREATE VIEW option_chain AS
SELECT ... FROM read_parquet('.../option_chain/**/*.parquet', hive_partitioning=true, union_by_name=true)
QUALIFY row_number() OVER (PARTITION BY collected_at, source, symbol, expiry, strike, kind) = 1;
```

`storage.reader.previous_chain` returns the latest stored quote of each contract before a time,
which the Screener compares against. A full SPY or QQQ expiry is about 450 rows, 25 KB per pull.

The close snapshot (`docs/collector.md`) is the rows collected from 15:50 New York: the
recorder's 15:50 state of the contracts it streams, and the collector's walk of every other
listed contract, which runs past the close and so holds closing quotes for the far strikes.

## `market_metrics`

tastytrade `/market-metrics`, one row per symbol per pull: nightly from the collector for every
instrument, from the recorder each morning for the names it streams, and from the API when its
copy is older than 15 minutes. `raw` holds the item as tastytrade sent it, every field, as JSON.

| Column | Unit | From tastytrade |
|---|---|---|
| `collected_at`, `source`, `symbol` | | |
| `ivx` | decimal | `implied-volatility-index`, 30-day constant-maturity IV |
| `ivx_5d_change` | decimal | `implied-volatility-index-5-day-change` |
| `iv_rank` | 0 to 1 | `implied-volatility-index-rank`, the primary rank; `iv_rank_source` says whose |
| `iv_rank_tw`, `iv_rank_tos` | 0 to 1 | the two published ranks |
| `iv_percentile` | 0 to 1 | `implied-volatility-percentile` |
| `iv30`, `hv30`, `hv60`, `hv90` | decimal | published in percent, divided by 100 on write |
| `iv_hv_diff` | vol points | `iv-hv-30-day-difference`, as published |
| `liquidity_rating`, `beta`, `corr_spy_3m` | | |
| `earnings_date`, `earnings_time` | date, BMO or AMC | `earnings.expected-report-date` |
| `dividend_ex_date`, `dividend_next_date`, `updated_at` | | |
| `dividend_yield`, `dividend_rate_per_share` | as published | read through `feed.as_fraction` |
| `market_cap`, `price_earnings_ratio`, `earnings_per_share` | | |
| `borrow_rate` | as published | |
| `liquidity_rank`, `iv_updated_at` | | |
| `liquidity_value`, `liquidity_running_state`, `dividend_pay_date`, `listed_market`, `lendability` | | |
| `raw` | JSON | the whole item, so no field tastytrade adds is lost |

Every vol and rank is stored as a decimal (`tests/test_tastytrade.py`). SPY's `ivx` matched VIX
on 2026-10-08 (15.4% against 15.41).

## `iv_term`

Same pull as `market_metrics`, one row per symbol and listed expiry from
`option-expiration-implied-volatilities`: `collected_at`, `source`, `symbol`, `expiry`
(`YYYY-MM-DD`), `settlement` (AM or PM), `chain_type`, `iv` (decimal). The per-name IV term
structure the term reading and the symbol page use; a week-old pull gives the curve a week ago.

## `candles`

Candles from the DXLink history feed (`collector.history`, `docs/collector.md`): every listed
option contract of every root from when it began trading (daily, topped up nightly), the
underlyings at `1m` to `1d` (daily back 30 years), every listed futures contract at `1m` and
`1d`, and expired monthlies once the probe found them served. Daily candles are the official
bars; intraday candles of stocks and indexes cover the regular session, futures candles the
whole session.

| Column | Type | Notes |
|---|---|---|
| `ts` | TIMESTAMPTZ | `1d`: 00:00 New York on the session date, as `ohlcv`'s daily bars. Intraday: the candle's open |
| `symbol` | VARCHAR | dxfeed streamer symbol: `.SPY270115C600`, `/ESZ26:XCME`, or `SPY` for the underlying |
| `underlying` | VARCHAR | the name, stored spelling (`/ES` for a futures root); the file partition |
| `expiry`, `strike`, `kind` | | `kind` is `call`, `put` or `future` (with its expiry, no strike); empty on an underlying's candles |
| `interval` | VARCHAR | `1d`, `1h`, `30m`, `15m`, `5m`, `1m` |
| `open`, `high`, `low`, `close` | DOUBLE | |
| `volume`, `vwap` | DOUBLE | split-adjusted on an underlying; `vwap` missing on daily candles from before the feed kept one |
| `imp_volatility` | DOUBLE | as dxfeed sends it, a decimal; on an underlying, its implied vol |
| `open_interest` | DOUBLE | as dxfeed sends it |
| `collected_at`, `source` | | when the candle was fetched; `tastytrade` |

Key `(symbol, interval, ts)`. A top-up fetches the last few sessions again (five for an
underlying, two for an option, one intraday), and a session's candle changes until it closes, so
the view keeps the copy collected last:

```sql
CREATE VIEW candles AS
SELECT ... FROM read_parquet('.../candles/**/*.parquet', union_by_name=true)
QUALIFY row_number() OVER (PARTITION BY symbol, interval, ts ORDER BY collected_at DESC) = 1;
```

## `option_quotes_1m`

The recorder's one-minute rows (`collector.recorder`): one row per streamed contract per minute
from 09:20 to 16:20 New York, the latest event of each type as of that minute. A contract with
no event yet has no row.

| Column | Type | Notes |
|---|---|---|
| `ts` | TIMESTAMPTZ | the minute |
| `underlying`, `symbol`, `root`, `expiry`, `strike`, `kind` | | `symbol` is the streamer symbol, `root` SPX or SPXW and so on |
| `profile`, `tier` | VARCHAR | the collection profile, and the budget tier it was held under (`docs/universe.md`) |
| `bid`, `ask`, `bid_size`, `ask_size` | DOUBLE | the latest Quote |
| `last`, `last_size`, `volume` | DOUBLE | the latest Trade; `volume` is the day's so far |
| `open_interest` | DOUBLE | the Summary |
| `iv`, `delta`, `gamma`, `theta`, `vega`, `rho` | DOUBLE | solved from the quote's mid (Black-Scholes-Merton on the underlying's price, tastytrade's rate and the name's dividend yield) when the contract streams no Greeks event, which is every contract since 2026-11-29. Delta per share, gamma per 1.00 of the underlying, theta per calendar day, vega and rho per point of vol and rate |
| `theo` | DOUBLE | dxfeed's model price, only with a Greeks event |
| `underlying_price` | DOUBLE | the mid of the underlying's quote, else its last trade |
| `quote_time`, `trade_time`, `greeks_time` | TIMESTAMPTZ | the source's own times, to judge staleness |
| `greeks_from` | VARCHAR | `quotes` (solved from the mid) or `tastytrade` (its Greeks event) |

`last`, `last_size` and `volume` stay empty for contracts that stream quotes only: their trades
are the 1-minute candles in `candles`. `open_interest` is the latest daily candle's.

Unique as written; the view reads the files directly.

## `option_ticks`

Every Quote, Greeks, Trade and Summary event of the `full_ticks` contracts the recorder streams,
as DXLink delivers them (it may conflate a symbol's events over `tick_aggregation`, 0.1 s). One
row per event, the fields of its type filled and the rest empty: `received_at`, `underlying`,
`symbol`, `event`, `time` (the source's), `sequence`; Quote `bid`, `ask`, `bid_size`,
`ask_size`, `bid_time`, `ask_time`; Trade `price`, `size`, `change`, `day_volume`,
`day_turnover`; Greeks `theo`, `iv`, `delta`, `gamma`, `theta`, `rho`, `vega`; Summary
`open_interest`, `day_open`, `day_high`, `day_low`, `day_close`, `prev_close`, `prev_volume`.

## Reference tables

Every row also carries `collected_at` and `source`. Read with `storage.reference` (`latest` for
the newest snapshot per key).

| Table | Columns | Written | Key at read |
|---|---|---|---|
| `instruments` | `symbol`, `description`, `kind` (equity, index, future), `type`, `listed_market`, `active`, `raw` (every field, JSON) | daily by the collector; when a name is first looked up | `symbol` |
| `option_contracts` | `underlying`, `root`, `expiry`, `strike`, `kind`, `streamer`, `symbol` (OCC), `settlement`, `expiration_type`, `shares` | daily by the plan: every listed contract of every root | `underlying` |
| `future_contracts` | `root`, `symbol`, `streamer`, `expiry`, `last_trade`, `first_notice`, `multiplier`, `tick_size`, `exchange`, `active_month`, `raw` | after each futures session | `root` |
| `universe_membership` | `date`, `symbol`, `type`, `section`, `group`, `profile`, `as_of` | daily | `date` |

## Local state

| File | Contents |
|---|---|
| `collector/state.json` | the collector's backfill jobs (status, the last session held, the cursor mid-pass, rows), the daily contract count, the expired-contract probe, each task's last run, the symbols tastytrade had no metrics or record for, and the service's heartbeat and budgets (`docs/collector.md`) |
| `collector/eod-walk.json` | today's close-snapshot walk: its chunks and how far it has come, so a restart resumes it |
| `collector/recorder.json` | the recorder's heartbeat, today's session (window, contracts held per tier and name, rows, ticks, events, sessions, errors), the last 30 days, and its estimate of the next session |
| `collector/recorder-held.txt` | the streamer symbols the recorder holds today, which the walk skips |
| `live/underlyings.parquet`, `live/options/<name>.parquet` | the recorder's latest minute: every instrument's price and every streamed contract's latest row, rewritten each minute of the session (`collector.live`); the dashboard reads it when it may not stream |
| `alerts/state.json` | Screener alert history: when each hit last notified, each preset's last hit set |

Each is written whole through a temp file and a rename. Each process is the only writer of its
own files; the API reads them for the Collector and Inventory pages.

*2026-10-07: market-data gateway; `option_chain` append-only with read-time dedup; `ohlcv` one file per series, locked.*
*2026-10-08: `market_metrics` and `iv_term` from tastytrade; tastytrade chains stored.*
*2026-10-08: rewritten to the implemented tables; planned tables that were never built removed.*
*2026-11-28: `candles` and `collector/state.json`; the fund, news, calendar, fundamentals, macro and mispricing tables, the watchlists and the position books went with their pages (files already stored stay on disk, unread).*
*2026-11-29: `option_quotes_1m`, `option_ticks`, `option_contracts`, `future_contracts`, `universe_membership`; futures candles; every metrics and instrument field in `raw`.*

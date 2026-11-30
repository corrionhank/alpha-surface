# Universe

The instruments the collector follows and what it collects for each: the readable copy of
[`config/universe.yaml`](../config/universe.yaml), which the collector, the recorder and the
Inventory page read. The owner's list of 2026-11-28, trimmed and reshaped by the owner on
2026-11-29. Edit the file, then restart the collector and the recorder; no rebuild. A test checks
that every instrument below is in the file under the same profile.

74 instruments: 20 indexes and ETFs, 51 stocks and 3 futures, each in exactly one collection
profile. 18 have option data: every listed contract expiring within two years, 92,342 on
2026-11-30, all at the same granularity.

tastytrade's API terms, section 8(3): the agreement "does not permit for subscribing to large
cross-sections of the market for data collection purposes". Where this list stands against that
is tastytrade's to say; it is collected by the owner's choice (`docs/probe-results.md`).

## Option data: the same for every contract

Every contract of the 18 names, every strike and every expiration out to two years, gets:

| Granularity | What | From |
|---|---|---|
| every minute, 09:20 to 16:20 | bid, ask, sizes, the underlying's price; implied vol, delta, gamma, theta, vega and rho solved from the quotes' mid | the recorder, streaming quotes (`option_quotes_1m`) |
| every minute | trade bars: open, high, low, close, volume, for the minutes it traded | 1-minute candles, pulled each night (`candles`) |
| every quote change, SPY and QQQ | each Quote event as DXLink delivers it | the recorder (`option_ticks`) |
| daily | the 15:50 close snapshot; the daily candle with volume, implied vol and open interest | the recorder at 15:50 (`option_chain`), the nightly candles |
| daily | the listed contract itself: root, settlement, expiration type | the collector's plan (`option_contracts`) |

The minute stream carries quotes only so that every contract fits: tastytrade allows 25,000
subscriptions a DXLink session, and each feed of each contract (quotes, trades, Greeks, open
interest) is a subscription. Implied vol and Greeks are Black-Scholes-Merton on the underlying's
price, tastytrade's risk-free rate and the name's dividend yield: one model for every contract
and every day (`derive.black_scholes`). Delta per share, gamma per 1.00 of the underlying,
theta per calendar day, vega and rho per point of vol and rate.

Nothing past two years to expiration is collected (`options.max_days_to_expiry: 730`): a
contract is picked up once it comes within two years, and its daily candles from its listing
are fetched then.

## Every instrument

On top of its profile, every instrument gets:

- **Underlying candles** at 1m, 5m, 15m, 30m, 1h and 1d, topped up nightly and backfilled as far
  as tastytrade serves them: daily back 30 years (the feed's 8,000-candle cap is about 31),
  intraday only inside the feed's windows (about 20 sessions at 1m, 90 days at 5m to 30m, 285
  days at 1h). The plan is to stop storing 5m to 1h once aggregating them from 1m is verified.
- **Its price every minute of the session** from the recorder, for the dashboard
  (`live/underlyings.parquet`).
- **Market metrics** nightly, every field tastytrade returns (IV rank and percentile, IV index,
  liquidity, earnings, dividends, borrow rate), normalized in `market_metrics` and whole in its
  `raw` column. tastytrade has none for VIX9D, VIX3M, VVIX or /VX.
- **Instrument metadata**, a daily snapshot (`instruments`). tastytrade has no instrument record
  for VIX9D, VIX3M or VVIX; their names are built in.
- **Universe membership**, a daily record of this list (`universe_membership`).

## Profiles

| Profile | Instruments | Option data |
|---|---|---|
| `full_ticks` | 2 | every contract within two years, every minute, and every quote tick |
| `chain_1m` | 16 | every contract within two years, every minute |
| `index_only` | 6 | none |
| `underlying_only` | 47 | none: price data only (candles, metrics, metadata) |
| `futures_1m` | 3 | none; every listed futures contract at 1m and 1d instead |

### The streaming budget

DXLink allows 5 sessions a login. During the session (09:00 to 16:25 New York) the recorder
holds 4, the dashboard 1 and the collector none: it streams only at night, for candles, and
its 15:50 walk is empty because the recorder holds every contract.

| | Subscriptions |
|---|---|
| Recorder: 4 sessions × 24,000 (DXLink allows 25,000) | 96,000 |
| Held back for contracts listed during the day (2%) | 1,920 |
| **Available at the open** | **94,080** |
| Every contract within two years, one subscription each | 92,342 |
| Every instrument's own price (quote, trade, summary) | 213 |
| **Used** | **92,555**, 1,525 spare |

If it ever runs short, as when a new expiration comes within two years, contracts are taken
nearest the money and nearest expiry first, and the farthest expirations are left out.
Handing the dashboard's session to the recorder too (the dashboard then reads the recorder's
minute snapshot instead of streaming) would raise the budget to 120,000.

## Instruments

### `full_ticks`

| Instrument | Type | Group | Contracts within two years | Expirations | Note |
|---|---|---|---|---|---|
| `SPY` | etf | broad market | 11,894 | 32 |  |
| `QQQ` | etf | broad market | 11,004 | 31 |  |
| **Total** | | | **22,898** | | |

### `chain_1m`

| Instrument | Type | Group | Contracts within two years | Expirations | Note |
|---|---|---|---|---|---|
| `TLT` | etf | rates credit commodities | 2,486 | 27 |  |
| `GLD` | etf | rates credit commodities | 6,920 | 26 |  |
| `USO` | etf | rates credit commodities | 5,026 | 20 |  |
| `SMH` | etf | sectors | 6,158 | 21 |  |
| `AAPL` | stock | mega cap platforms | 3,120 | 22 | #3 in options volume |
| `AMZN` | stock | mega cap platforms | 2,310 | 22 | #4 in options volume |
| `META` | stock | mega cap platforms | 6,342 | 21 | #9 in options volume |
| `GOOGL` | stock | mega cap platforms | 4,084 | 22 | #13 in options volume |
| `TSLA` | stock | mega cap platforms | 4,588 | 21 | #2 in options volume |
| `NVDA` | stock | semiconductors | 4,338 | 23 | #1 in options volume |
| `MU` | stock | semiconductors | 10,632 | 24 | #7 in options volume |
| `MSFT` | stock | software and data | 4,202 | 24 | #5 in options volume |
| `PLTR` | stock | software and data | 2,008 | 16 | #8 in options volume |
| `MSTR` | stock | crypto and fintech | 2,454 | 15 | #10 in options volume |
| `WMT` | stock | consumer | 1,084 | 13 | #43 in options volume |
| `SPCX` | stock | space drones defense | 3,692 | 24 | #18 in options volume |
| **Total** | | | **69,444** | | |

### `index_only`

| Instrument | Type | Group | Note |
|---|---|---|---|
| `SPX` | index | broad market |  |
| `NDX` | index | broad market |  |
| `VIX` | index | volatility |  |
| `VIX9D` | index | volatility |  |
| `VIX3M` | index | volatility |  |
| `VVIX` | index | volatility |  |

SPX, NDX and VIX had option data until 2026-11-29; SPY and QQQ cover the same indexes. Daily
candles from tastytrade: SPX and VIX from 1995, NDX from 2011, VIX9D from 2018-06-08, VIX3M from
2017-09-18, VVIX from 2012-03-15. VIX9D, VIX3M and VVIX have no metrics and no instrument record.

### `underlying_only`

| Instrument | Type | Group | Note |
|---|---|---|---|
| `IWM` | etf | broad market |  |
| `HYG` | etf | rates credit commodities |  |
| `SLV` | etf | rates credit commodities |  |
| `XLF` | etf | sectors |  |
| `XLE` | etf | sectors |  |
| `XLK` | etf | sectors |  |
| `XLV` | etf | sectors |  |
| `XLI` | etf | sectors |  |
| `NFLX` | stock | mega cap platforms | #12 in options volume |
| `INTC` | stock | semiconductors | #6 in options volume |
| `AMD` | stock | semiconductors | #11 in options volume |
| `AVGO` | stock | semiconductors | #20 in options volume |
| `MRVL` | stock | semiconductors | #32 in options volume |
| `ORCL` | stock | software and data | #19 in options volume |
| `NOW` | stock | software and data | #37 in options volume |
| `CRM` | stock | software and data | #64 in options volume |
| `HOOD` | stock | crypto and fintech | #21 in options volume; confirm top-100 S&P 500 by market cap |
| `COIN` | stock | crypto and fintech | #23 in options volume; confirm top-100 S&P 500 by market cap |
| `PYPL` | stock | crypto and fintech | #50 in options volume |
| `BAC` | stock | banks | #38 in options volume |
| `JPM` | stock | banks | #80 in options volume |
| `PFE` | stock | health care | #48 in options volume |
| `UNH` | stock | health care | #56 in options volume |
| `LLY` | stock | health care | #138 in options volume |
| `XOM` | stock | energy | #60 in options volume |
| `COST` | stock | consumer | #132 in options volume |
| `BA` | stock | industrials and transport | #69 in options volume |
| `UBER` | stock | industrials and transport | #63 in options volume |
| `SMCI` | stock | ai infrastructure and semis | #14 in options volume |
| `NBIS` | stock | ai infrastructure and semis | #25 in options volume |
| `CRWV` | stock | ai infrastructure and semis | #26 in options volume |
| `TSM` | stock | ai infrastructure and semis | #28 in options volume |
| `SNDK` | stock | ai infrastructure and semis | #31 in options volume |
| `AI` | stock | ai infrastructure and semis | #47 in options volume |
| `ONDS` | stock | space drones defense | #27 in options volume |
| `MARA` | stock | crypto | #16 in options volume |
| `NKE` | stock | consumer and autos | #44 in options volume |
| `F` | stock | consumer and autos | #45 in options volume |
| `RIVN` | stock | consumer and autos | #41 in options volume |
| `GME` | stock | consumer and autos | #33 in options volume |
| `SOFI` | stock | fintech health other | #15 in options volume |
| `HIMS` | stock | fintech health other | #35 in options volume |
| `MRNA` | stock | fintech health other | #42 in options volume |
| `OPEN` | stock | fintech health other | #40 in options volume |
| `NOK` | stock | fintech health other | #22 in options volume |
| `BABA` | stock | fintech health other | #30 in options volume |
| `AAL` | stock | fintech health other | #49 in options volume |

Price data only: their option data stopped on 2026-11-29 (what was collected stays stored).
They keep their 1m to 1d candles, nightly metrics and daily metadata.

### `futures_1m`

| Instrument | Type | Group | Note |
|---|---|---|---|
| `/ES` | future | futures | E-mini S&P 500, quarterly contracts |
| `/NQ` | future | futures | E-mini Nasdaq-100, quarterly contracts |
| `/VX` | future | futures | VIX futures, monthly contracts (full term structure) |

Every listed contract, stored separately (`candles` with `kind = 'future'`), collected at 17:15
after each session: 1m candles (the newest 8,000, about six sessions of the nearly 24-hour
session) and 1d candles (the contract's life), with volume and open interest where the feed has
them. Continuous series are built at query time. Contract metadata (expiration, last trade and
first notice dates, multiplier, tick size) is snapshotted daily in `future_contracts`. On
2026-11-28 tastytrade listed 42 contracts: 22 of /ES out to 2032, 12 of /NQ, 8 monthlies of /VX.

## Not collected yet

Deferred until there is a research need: futures RTY, YM, ZT, ZN, ZB, CL, NG, GC, SI, 6E and
6J; options on futures; BTC and ETH.

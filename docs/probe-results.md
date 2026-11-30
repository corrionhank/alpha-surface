# Probe results

Phase 1 of the market data warehouse plan: what tastytrade's feed serves, what its limits are and
what its terms say. Measured on 2026-11-28 (a Saturday, market closed) on the production account
with the read scope, through DXLink candle subscriptions, one symbol at a time. What needs a live
session is listed at the end.

## Terms

Read before building further. These are quotes, not a legal reading.

- API Terms of Service, section 8(3) (last updated 2023-05-17): "You agree your use of Data is
  limited to trading and where applicable any watchlist activity relating to entering into
  Transactions. You also agree this Agreement does not permit for subscribing to large
  cross-sections of the market for data collection purposes."
  <https://assets.tastyworks.com/production/documents/open_api_terms_and_conditions.pdf>
- Section 8(13): "we reserve the right to introduce, change or amend any rules regarding your
  storage of Data (including the length, amount and format of storage permitted) and you agree to
  promptly and carefully delete any Data held on your system that does not comply with such
  storage rules." No storage rules are published, and storing is not prohibited outright.
- Section 2(9): "you will not request material amounts of information from us ... that is likely
  to result in straining or overloading of our systems."
- Sections 8(4) and 8(11): no copying, distributing or publishing of data to any third party.
- CME subscriber agreement, section 10.3: on termination, delete "any and all Market Data
  received under the Agreement, including without limitation any stored historical Market Data."
- A tastytrade engineer on the official SDK repository (2023): API users who abuse the quote
  streamer "will be flagged and put on delayed quotes."

A warehouse of 200 names with every option contract is what section 8(3) describes. A watchlist
kept for trading decisions is the use the section allows. Where the line sits is tastytrade's to
say: ask <api.support@tastytrade.com> in writing. On 2026-11-28 the owner set the universe to
the 100 largest S&P 500 holdings and the 50 largest of the Nasdaq-100, and later that night
replaced it with 74 instruments in five collection profiles, full option chains streamed for
four of them (`config/universe.yaml`, `docs/universe.md`), with that question still open.

## Published limits

From <https://developer.tastytrade.com/docs/guides/rate-limits-and-backoff> and the streaming
guide.

| Limit | Value |
|---|---|
| Concurrent streamer sessions per set of credentials | 5 |
| Subscriptions per session | 25,000 |
| Candle subscriptions open at once | 100 ("will still fail at the 101st `Candle`") |
| Subscription changes | 10,000 a minute |
| Past a limit | "fails rather than throttles" |
| Streamer token | expires after 24 hours |
| Keepalive | every 30 s; the connection closes after 60 s without one |
| REST | "reasonable thresholds", `429` with no rate-limit headers; failed logins block the IP |

Not documented: whether a (symbol, event type) pair or a symbol counts as one subscription, and
whether an open socket survives its token's expiry.

## Candle history

A candle request has a start time and nothing else: no end time, no paging. The feed sends the
newest candles back to the start, to a floor that depends on the period, and never more than
8,000. Asking from 2001 and asking from last month return the same 1-minute candles.

With the regular-hours flag (`tho=true`, what the collector asked for until 2026-11-28), asked
from 2001-01-01. Each cell is candles returned and the first one's date.

| | 1m | 5m | 15m | 30m | 1h | 1d |
|---|---|---|---|---|---|---|
| Stock, AAPL | 8,000, Oct 29 | 4,878, Aug 31 | 1,626, Aug 31 | 813, Aug 31 | 1,383, Feb 17 | 982, 2022-12-29 |
| ETF, SPY | 8,000, Oct 29 | 4,878, Aug 31 | 1,626, Aug 31 | 813, Aug 31 | 1,383, Feb 17 | 982, 2022-12-29 |
| Index, SPX | 8,000, Oct 30 | 5,194, Aug 31 | 1,753, Aug 31 | 877, Aug 31 | 1,581, Feb 17 | 2,171, 2018-04-02 |
| Vol index, VIX | 8,000, Nov 12 | 8,000, Sep 15 | 3,264, Aug 31 | 1,695, Aug 31 | 2,769, Feb 17 | 2,173, 2018-04-02 |
| Future, /ESZ26 | 8,000, Nov 19 | 8,000, Oct 19 | 5,899, Aug 31 | 2,961, Aug 31 | 3,150, Mar 3 | 189, 2025-09-10 |
| Crypto, BTC/USD | 8,000, Nov 23 | 8,000, Nov 1 | 8,000, Sep 6 | 4,323, Aug 31 | 6,825, Feb 17 | 2,123, 2020-12-22 |

Without the flag, and without session alignment (`a=s`), so every hour is included:

| | Candles | First |
|---|---|---|
| AAPL 1m | 8,000 | Nov 18 (7 sessions, against 20 of the regular session) |
| AAPL 5m | 8,000 | Oct 19 |
| AAPL 1h | 4,743 | Feb 17 |
| AAPL, SPY, IBM, SPX, VIX 1d, asked from 2001 | 6,514 | 2001-01-02 |
| AAPL 1d, asked from 1990 | 8,000 | 1995-02-13 |
| AAPL 1w, 1mo, asked from 2001 | 1,352 and 311 | 2001-01-01 |

What that adds up to:

- **The cap is 8,000 candles a request**, newest kept. At one minute that is about 20 regular
  sessions of a stock, 7 with every hour included, and 6 days of a future.
- **Floors by period**: about 43 days at 1 minute, 90 days from 5 to 30 minutes, 285 days at one
  hour. They match dxFeed's documented defaults.
- **Daily candles reach back about 31 years** (8,000 candles) when asked for without the
  regular-hours flag, which is how the collector asks. With it, stocks start on 2022-12-29 and
  indexes on 2018-04-02.
- **Intraday history cannot be backfilled.** It exists only as far back as the floors above and
  has to be collected forward. One-minute data not collected within about 20 sessions is gone.
- Stock and index candles carry a 30-day implied vol at every interval. On AAPL's daily candles
  it goes back to 2016-11-14.

### What the regular-hours flag does

Measured on AAPL and on two option contracts (`.SPY261218C730`, `.AAPL261218C360`).

- **Intraday candles do not need it.** Session alignment (`a=s`) already keeps them to the
  regular session: with and without the flag, 2026-11-25 has the same 390 one-minute candles,
  09:30 to 15:59, the same prices and the same volume (19,751,252). Hourly candles open at 09:30
  either way.
- **It ruins daily candles.** With the flag a daily candle is rebuilt from the regular
  session's intraday trades: its volume is the sum of those 390 minutes, a median 39% of the
  official volume over 981 days; its close is the last trade before 16:00, not the official
  close; some days are missing (AAPL has no candle for the half day of 2026-11-27); and
  nothing exists before 2022-12-29.
- **Without the flag a daily candle is the official bar.** Over the 2,548 days AAPL has in
  both (from 2016-10-10), the close matches Yahoo's daily bar on all but 14 and the volume to
  within 0.1%. History is 8,000 candles deep: AAPL from 1995-02-13, BRK/B from its listing on
  1996-05-09. Prices and volume are split-adjusted.
- **Option contracts lose days with the flag.** `.SPY261218C730` has 448 daily candles with it
  and 468 without, and the missing 20 days have trades and open interest. Implied vol is on 420
  of them with the flag and on all 468 without. Volume on the shared days is the same.
- The closing auction prints at 16:00 (9.9 million of AAPL's shares on 2026-11-25), after the
  regular session's last minute candle: it is in the official daily volume and in no
  regular-session intraday candle. Intraday candles also count fewer trades than the official
  volume does (30.3 million across every hour of that day, against 54.3 million).

So the collector asks for every candle session-aligned and without the flag.

### Flaws in the daily history

Counted over the 783,000 daily candles stored for the 119 names on 2026-11-28. 1,143 (0.15%)
have a close outside their own low and high:

| Flaw | Candles | Example |
|---|---|---|
| The session before a split keeps its unadjusted close beside an adjusted open, high and low | 157 | AAPL 2020-08-28: close 499.23, high 126.44 |
| The session before an ex-dividend date closes at the official close less the dividend | 830 below the low; more sit inside the range and cannot be seen from the candle | AAPL 2026-11-11: 355.36, against Yahoo's 355.63 |
| Close above the high by less than half | 63 | |
| Open, high and low of zero | 93, all on 2023-01-04 or 2023-04-21 | AAPL 2023-01-04 |

Also:

- History follows the ticker, not the company. A renamed ticker may start at the rename
  (WELL 2018-02-28, CB 2016-01-15) or carry on through it (META from 2012-05-18). A reused
  ticker carries the earlier company's candles: PLTR has 1,060 from 2014 to 2019 before its
  2020 listing, and CRWD, APP and MRNA a few each.
- 64 of the 119 names have the full 8,000 candles; 43 start after 2000.
- Daily candles from before the feed kept a VWAP carry 0 for it (stored as missing).
- Nine candles have zero volume.

Yahoo's daily bars have none of the close flaws, so the dashboard still reads its prices from
them.

## Option candles

Built from trades: a contract that has not traded has no candles (the at-the-money SPXW call
for Dec 29 returned none at any interval). Listed contracts return daily candles from their
listing and intraday candles inside the floors above.

Expired contracts are served.

| Contract | Expired | 1d candles | From | 1m candles |
|---|---|---|---|---|
| `.SPY261120C730` | 8 days before | 121 | 2026-05-12 | 2,151, from Oct 19 |
| `.SPY261120P700` | 8 days before | 131 | 2026-05-12 | 5,497, from Oct 19 |
| `.SPXW261120C7300` | 8 days before | 37 | 2026-06-23 | 1,699, from Oct 22 |
| `.SPY260918C700` | 10 weeks before | 310 | 2025-06-17 | none |
| `.SPY260116C650` | 10 months before | 472 | 2023-09-11 | none |
| `.SPY250117C500` | 22 months before | 558 | 2022-09-13 | not asked |
| `.SPY240119C450` | 34 months before | 578 | 2021-09-13 | not asked |
| `.SPY230120C400` | 46 months before | 576 | 2020-09-14 | not asked |

- Daily candles cover each contract's whole life, back to at least 2020. Older expiries were not
  tried. They carry open interest throughout and implied vol on most candles from late 2022 on.
- One-minute candles of an expired contract stay available for about six weeks after their date.
- The contract's symbol has to be known: there is no listing of expired strikes, so a backfill
  walks a strike grid around the spot of the time (`collector.history` does this for monthlies).

Chain sizes on the day: SPY 34 expirations and 12,776 contracts, SPX 39 expirations and 21,584.

## Throughput

The daily-candle backfill ran at about 28 contracts a second, 20 to a request, for 32,500
contract requests in a day with no throttling. The first 11 names' in-band chains came to 33,559
contracts with candles and 2.0 million daily candles.

Listed chains of the first universe the owner chose, 119 names, counted on 2026-11-28 (one
chain request per name; the list that replaced it is measured below):

| | Names | Listed contracts | Inside the strike band | Of those, within 400 days |
|---|---|---|---|---|
| Index ETFs (SPY, QQQ, IWM, DIA) | 4 | 33,410 | 25,692 | 21,380 |
| S&P 500 top 100 and Nasdaq-100 top 50 | 115 | 246,030 | 148,528 | 115,910 |
| All | 119 | 279,440 | 174,220 | 137,290 |

The median stock chain is 1,630 contracts, 1,024 in band; the largest is MU at 11,942. About 80%
of in-band contracts have traded and so have candles. At two intervals a contract, a first pass
is 348,000 contract requests: six days at 60,000 a day, or about three and a half hours of
streaming at the measured rate.

## What this means for the plan

- **Thirty years** is available for daily candles of stocks, ETFs and indexes, and nowhere else.
  Every intraday interval is forward-only from its floor.
- **The intraday recorder cannot hold full chains.** SPX, SPY and QQQ together are over 40,000
  contracts. A session holds 25,000 subscriptions: 6,250 contracts with Quote, Greeks, Trade and
  Summary each, if a pair counts as one. Five sessions (two are in use by the dashboard and the
  collector) make full core chains with ticks impossible, so the bands the plan allows for are
  required from the start.
- **Expired-contract history is real** and worth a backfill of its own for the watchlist.
- **Storage**: the server has one 468 GB drive with 313 GB free and no `/srv/hub-data`. The plan
  asks for a dedicated drive of 2 TB or more and a larger backup drive.
- **Scope**: the terms above decide how wide any of this may go.

## The 74-instrument universe

Measured on 2026-11-28 (Saturday night) for the list in `config/universe.yaml`, one paced chain
request per name, read-only. Per-name counts are in `docs/universe.md`.

| Profile | Names | Listed contracts | In its band |
|---|---|---|---|
| `full_ticks` (SPX, NDX, SPY, QQQ) | 4 | 72,630 | 27,118 within ±2.1 sd and 60 days |
| `banded_1m` | 44 | 142,728 | 32,124 |
| `narrow_1m` | 20 | 36,098 | 3,090 |
| All with options | 68 | 251,456 | 62,332 |

- SPX lists three roots (SPXW 21,584 contracts, SPX 9,392, SPXO 862), NDX two (NDXP 12,410,
  NDX 3,924), VIX two (VIX 1,130, VIXW 400). BA and BABA carry an adjusted root each (BA1,
  BABA2). The collector lists and stores every root.
- Bands were sized from tastytrade's per-expiry IV and the last price, with a same-day expiry at
  09:20 counted as its remaining six hours and forty minutes.

### How DXLink counts subscriptions

One session subscribed 6,500 SPX contracts to Quote, Greeks, Trade and Summary: 26,000 (symbol,
event type) pairs, paced at 9,000 a minute (170 seconds), then held for a minute. No error came
back, and events arrived for 6,468 symbols of each type (6,440 for Summary), including those
subscribed after the 25,000th pair. So the 25,000 is not a cap on (symbol, event type) pairs at
that number; it may count symbols. A session of 24,000 contracts at four event types (96,000
pairs) and a burst past 10,000 changes a minute were not run: the tool that runs commands here
refused both as load tests past a published limit. The recorder keeps the strict reading (`count:
event`, 18,000 contracts on three sessions) until tastytrade answers.

### Instruments, metrics and futures

- `Equity.get` has records for 68 of the 71 equities, ETFs and indexes; none for VIX9D, VIX3M or
  VVIX. SPX, NDX and VIX come back with `is-index` true and `active` false.
- Market metrics exist for the same 68, and for /ES and /NQ; none for VIX9D, VIX3M, VVIX or /VX.
- Futures: 42 listed contracts. /ES 22 quarterlies out to March 2032, /NQ 12 out to December
  2031, /VX 8 monthlies from December 2026 to July 2027, no weeklies. CME (XCME) and Cboe Futures
  (XCBF) both stream.
- Futures candles (session-aligned, unflagged): daily for the contract's life (/ESZ26 1,305 from
  2021-09-16, /VXZ26 174 from 2026-03-22); one-minute 8,000, about six sessions, every hour of
  the nearly 24-hour session; none for contracts that have not traded (/ESH32). One-minute
  candles carry volume and open interest throughout; daily candles of back months often have
  no volume.
- Indexes: SPX daily 8,000 from 1995-02-14 (no volume), NDX 3,868 from 2011-05-23, VIX 8,000 from
  1995-02-10, VIX9D 2,130 from 2018-06-08, VIX3M 2,312 from 2017-09-18, VVIX 3,677 from
  2012-03-15; one-minute 8,000 each, back to late October. VIX's one-minute candles start at
  03:15, its extended session.
- Option quotes and Greeks stream outside the session: on the Saturday, SPY contracts returned
  their closing bid and ask and a Greeks event (vol, delta, gamma, theta, vega, rho, theo). A
  close snapshot that runs past 16:00 records the closing quote.
- The account's quotes are real time (`has-delayed-quotes` false, quote token level `api`).

## Still to measure, in a live session

1. Whether a session holds 24,000 contracts at four event types, and what failing past the cap
   looks like (26,000 pairs held; see above).
2. Greeks: which contracts get them, and how often each updates.
3. Events and rows a minute for a banded SPX chain over 30 minutes.
4. Whether a socket outlives its 24-hour token.
5. Which indexes stream (NDX, RUT, DJI, VIX9D, VIX3M, VIX6M, VVIX, VXN, SKEW), /VX, and ETH/USD.
6. Expired contracts older than 2020, and expired weeklies.

*2026-11-28: first probe, with `scripts/probe_history.py`. Second probe the same night for the
74-instrument universe: chains, subscription counting, futures, indexes.*

# Dashboard

A React app (`web/`) served by the API (`alphasurface.api`). Five pages: the collector (the home
page), the inventory, charts, the vol screen and one page per name. Every number is context, not
a forecast or a signal. Formulas: `docs/formulas.md` section 12.

The header carries New York time to the second and the countdown to the regular session's next
open or close (holidays and early closes from the API's calendar), with the local time beside it
when the browser is not on New York time.

## Data

The pages read `/api/*` only; the API reads through the gateway (`collector.feed`), so what a page
pulls is also stored.

| Route | Returns | Cached |
|---|---|---|
| `/api/status` | tastytrade connection and its problem if any, the market session, the option names and every instrument | 60 s in the page |
| `/api/screen?symbols=` | the four readings and the verdict per name | metrics 60 s, closes 5 min |
| `/api/symbol/{symbol}` | readings, the term structure now and a week ago, two years of IV and realized vol | 60 s |
| `/api/symbol/{symbol}/expiries` | listed expiries | 1 h |
| `/api/symbol/{symbol}/chain?expiry=` | every contract flagged, the smile, the straddle and the move | 60 s; stored at most every 5 min |
| `/api/history/{symbol}` | every stored daily bar: open, high, low, close, volume, 30-day implied and 21-session realized vol | 5 min |
| `/api/archive/{symbol}` | what the store holds for one name, dataset by dataset (prices per interval, its implied vol, option candles and expirations, futures contracts, close snapshots, minute rows, metrics, the term) with how far back and how much; a futures root goes as `_ES` | 5 min |
| `/api/archive/{symbol}/candles?interval=&contract=&start=&end=` | bars of the name or of one option or futures contract, the latest copy of each candle | none |
| `/api/archive/{symbol}/chain?date=&expiry=&source=&minute=` | one day's chain for one expiration from the option candles, the close snapshot or the minute rows | the dates 5 min |
| `/api/archive/{symbol}/vol?term_date=` | the name's implied vol, realized vol, nightly metrics, one night's IV by expiration | none |
| `/api/archive/{symbol}/minutes?date=&contract=` | one contract's minute rows on one session | none |
| `/api/collector` | the collector's and recorder's state files and settings, the collection day's schedule, backfill progress by kind, the disk, the store's size | 5 min for the store |
| `/api/inventory` | the universe by profile, a status per instrument and dataset, each dataset's first and last date per instrument, the store's tables, names no longer collected | 5 min for the store |

Sources, in order of preference:

- Implied vol: tastytrade market metrics (IVx, IV rank, percentile, per-expiry IV), pulled when the
  stored copy is older than 15 minutes. Without tastytrade, SPY, QQQ and DIA read the Cboe vol
  index (VIX, VXN, VXD) from stored Yahoo closes, ranked against its own year; SPY's term curve
  is VIX9D, VIX, VIX3M and VIX6M. Single names have no implied vol without tastytrade.
  tastytrade numbers pulled before the previous session opened are never scored as current: the
  index ETFs fall back to their vol index, other names show "stale since" and no reading.
- IV history: the last stored IVx of each day, then the backfilled underlying candles' implied
  vol, then the vol index.
- Prices and realized vol: daily closes from the `ohlcv` store, topped up from Yahoo; the live
  tastytrade mark for spot when the streamer has one.
- Chains: tastytrade when connected, else Yahoo (delayed); when neither answers, the latest
  stored pull of that expiry, labeled as such.
- The dashboard holds one of the login's five DXLink sessions; the recorder holds four. Run with
  `ALPHASURFACE_STREAMING=off`, the dashboard opens none and reads live prices and chains from
  the recorder's minute snapshot (`collector.live`) instead, which frees a fifth session for
  the recorder.

## Collector (`/`)

What is being recorded and collected, on the New York day.

- The collection day: three lanes (the market's regular session, the recorder, the collector) on
  a 24-hour axis: the recorder subscribing and recording, the close snapshot, the collector's
  history windows, the stretch it stays off DXLink, and the contract lists, metrics and futures
  tasks. What is done is solid, what is still to come pale, with a line at now; before a session
  it shows the next trading day. A table view lists every step.
- The recorder: in the session, contracts held, the minute it is on, rows and ticks, how many
  contracts had a quote last minute and how many of those had Greeks solved, the close snapshot,
  each DXLink session's subscriptions and errors; before it, the next session's estimate
  (contracts, subscriptions used of the budget, how long subscribing takes).
- History backfill: jobs done per kind (underlying candles, option daily and 1-minute candles,
  futures), contracts fetched, today's contract budget and the nights left at it.
- Scheduled tasks with when they run and their last result; recorded sessions (contracts,
  minutes, rows, ticks, complete or stopped); the limits every request spends from against
  tastytrade's, and the disk; the latest backfill jobs, folded away.

## Vol screen (`/screen`)

Every reading is taken at a tenor chosen at the top, 1 week, 30 days or 90 days (`?t=7`, `30`,
`90`): the tenor's implied vol (IVx at 30 days, read off the per-expiry curve at 7 and 90),
realized vol over 5, 21 or 63 sessions, the 1 SD move priced to the tenor and how often the last
year's moves over as many sessions beat it, and the term from the tenor to the next one out (7 to
30, 30 to 90, 90 to 180 days). IV rank stays the 30-day 52-week rank, the only year-long one.
An earnings date inside the tenor is marked.

- A map of the two readings that carry most of the verdict: IV rank across, implied over
  realized vol up on a log scale (0.5x and 2x equally far from 1x), the threshold lines dashed,
  the corners rich or cheap on both tinted, each name a dot in its verdict's color. Hover or focus
  a dot for its four readings; a click opens the name. A table view lists the points.
- Verdicts: the names priced rich and cheap with the readings behind each and those against it,
  and the names that read neither.
- Every reading, one row per name: spot with the next session's priced move, 30-day IV and its
  source, IV rank on a meter marking the thresholds, implied against realized as a dumbbell on
  one vol scale for every row, the 30-day move and how often it was beaten, the 30 to 90-day
  term as a slope, days to earnings, the four reading dots and the verdict. Sorted by verdict,
  richest first; any column sorts.
- How the screen reads: each reading and its thresholds in a sentence.

The names are the collector's option names unless chosen on the page (kept in the browser).

## Symbol (`/symbol/{symbol}`)

- The four readings as cards: the value, the sentence, the thresholds.
- The priced moves (next session, 30 days), IV, realized vol and IV minus RV against its own
  history.
- Implied against realized: both lines over 6 months to 2 years, the gap shaded warm where
  implied is above realized and cool where it is below.
- Term structure: IV by days to expiry now and a week ago (same expiries), each expiry flagged
  when it sits 1.5 points or more off the curve through its neighbors, with the 1 SD move to it.
- Chain, for one expiry (`?expiry=`): ATM IV against realized, the straddle, the 1 SD move to
  expiry, and counts of rich and cheap contracts; the smile (IV at the mid of each
  out-of-the-money strike, its bid-to-ask range, and what the neighboring strikes imply); and
  the contracts table, calls and puts around the strike, within 1 SD of spot or every strike.
  In-the-money cells are shaded and never flagged.

## Charts (`/charts`; `/history` still opens it)

One name's whole archive, any name: the box at the top opens another (a name the collector does
not follow gets Yahoo's daily bars, stored on first look). A sidebar lists everything stored for
the name with how far back each goes and how much; the view beside it (`?v=`):

- Prices: candles at any stored interval, 1 day to 1 minute (`?i=`), or for a futures root, any
  of its contracts. The chart draws candlesticks when the window holds fewer than 220 bars and the
  close otherwise, with volume and its 20-bar average beneath. A strip under it holds the whole
  history: drag its box to move through it, drag the edges to widen or narrow it, click to jump;
  arrow keys move it too. Presets (1D to 10Y and all, ending where the window ends), earlier and
  later by a window's width, and a date to go to do the same. Bars sit side by side, so nights
  and weekends take no room. The window is in the query (`a`, `b`). The daily view compares up to
  three more names, indexed to the window's start.
- Implied vol: the name's own implied vol on its daily candles against 21-session realized,
  tastytrade's IVx and HV30, IV rank and percentile, and any night's implied vol by expiration.
- Chains by day: one day's chain for one expiration, calls and puts around the strike, opened at
  the money, from the daily option candles (close, volume, implied vol, open interest), the close
  snapshot (bid, ask, volume, open interest) or the recorder's minute rows at a chosen minute
  (bid, ask, implied vol, delta). Earlier and later step through the stored days.
- A contract (a click in the chain): its daily or 1-minute candles with the same navigation, its
  implied vol and open interest beneath, and its minute rows with Greeks for any recorded session.

Every view has a table of what is shown and a CSV download of it.

## Inventory (`/inventory`)

What the store holds for every instrument in `config/universe.yaml` (`docs/universe.md`).

- Tiles: sessions of option minute data stored, option contracts followed, the earliest daily
  bar, the earliest contract implied vol with when the minute Greeks start, the share of
  instrument datasets collected, the store's size and the disk's free space.
- Four views (`?view=`):
  - Timeline: how far back each dataset goes. Up to four datasets at once, in three groups:
    prices (daily to 1-minute candles), options (option daily and 1-minute candles, minute rows,
    quote ticks, close snapshots), and implied vol and Greeks (the name's own implied vol on its
    daily candles, each contract's implied vol on the option candles daily and 1-minute, the
    recorder's Greeks each minute, IV by expiration, market metrics). Each in its slot's color; per instrument, one lane per dataset from its first stored
    date to its last, on a log scale of time back so thirty years and a day share the axis
    (ticks at 30, 10 and 3 years, a year, 3 months, a month, a week, a day, with their dates).
    A hollow mark is a dataset the profile collects with nothing stored yet; a pale bar is data
    kept from before the profile stopped collecting it. Above the lanes, each dataset's earliest
    date and how many instruments have it. The selection is in the query string (`ds`); a name
    opens its chart.
  - Coverage: per dataset, instruments collected, partly collected, over budget or failed, with
    the rest still to collect; per instrument, one cell per dataset pairing a glyph with a word
    and a short figure. IV history, Option IV and Greeks have their own columns.
  - Tables: where implied vol and Greeks live (which table and column, from when, how many rows
    and names), then each table the collector writes, what it holds, rows, symbols, first and
    last date, and its size as a share of the store.
  - Profiles: one card per collection profile with what it collects and its members, what every
    instrument gets, what is deferred, and the names from earlier lists whose data stays stored.
- A profile filter and a symbol or group search scope the timeline and coverage.

## Look

Light only, in the manner of Databento's site: a navy header, white pages, navy ink, an indigo
accent, lavender-tinted hairlines and table heads, pill-shaped segmented controls. Inter for
text and Inconsolata for code, both bundled with the app (no font request leaves the tailnet).
Chart colors do one job each: the accent for the series that matters, gray for the reference
series, a warm and a cool hue for rich and cheap, and indigo, orange, teal and amber for
compared names. They were checked with the palette validator (lightness band, chroma,
color-vision separation on every pair, contrast) on white; four compared names is the most that
pass. Every chart has a legend, labels at the line ends, a table of the same data, and a
crosshair that arrow keys move as well as the pointer.

*2026-11-28: React dashboard in place of the Streamlit pages: vol screen, symbol, history,
collector. Light theme. 2026-11-29: the Inventory page. Its status colors (collected, partly
collected, over budget, failed, in bar order) passed the validator's adjacent-pair checks;
partly collected and over budget sit under 3:1 on white, so every bar carries its counts and a
table view, and every cell a glyph shape and a word. Later that day: the collector became the
home page with the collection day; the inventory's timeline; History renamed Charts, with a
volume pane; the vol screen's map and verdicts; the market clock.*

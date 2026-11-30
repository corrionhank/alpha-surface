# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow
[Semantic Versioning](https://semver.org/); before 1.0 a minor version may change anything.
Open work lives in [TODO.md](TODO.md).

## [Unreleased]

The Streamlit app is replaced by a React dashboard on a FastAPI API, cut to what the app is for:
whether options are priced rich or cheap, and a collector that builds the dataset to study it.
Pages added since 0.2.0 (News, NDX, 0DTE, Risk) were removed with the rest before release.

### Added

- Collection profiles (`config/universe.yaml`, `collector.universe`, `docs/universe.md`): 74
  instruments, each in one of `full_ticks`, `banded_1m`, `narrow_1m`, `index_only`,
  `underlying_only` and `futures_1m`, replacing the 119-name list. Option data for 18 of them:
  every listed contract within two years, the same minute granularity for every one. Every instrument gets 1m to 1d candles (daily back
  30 years), nightly metrics with every field tastytrade returns, a daily metadata snapshot and a
  membership record.
- The recorder (`collector.recorder`, Docker service `recorder`): every option contract within
  two years streamed 09:20 to 16:20 on four DXLink sessions, quotes only (one subscription each),
  one-minute rows with implied vol and Greeks solved from the quotes
  (`derive.black_scholes.implied_vol_many`, `greeks_many`), quote ticks for SPY and QQQ, and a
  minute snapshot of every price and contract the dashboard can read (`collector.live`). Events
  read from DXLink's compact rows directly. Nightly 1-minute trade candles for every contract.
- The close snapshot of every listed contract of every name with options: the recorder's 15:50
  state for what it holds, and the collector's walk of the rest from 15:50, resumable.
- Futures: every listed /ES, /NQ and /VX contract at 1m and 1d after each session, and their
  metadata (`future_contracts`).
- Every listed option contract of every root (`collector.contracts`, `option_contracts`
  snapshotted daily), daily candles of each topped up nightly.
- Inventory page and `/api/inventory`: the profiles as a glossary, the streaming budget, and per
  instrument and dataset what is stored and still to collect.
- React dashboard (`web/`, Vite and TypeScript): the vol screen, one page per name with its chain,
  and the collector page. Charts with crosshair tooltips, keyboard steps and a table view each;
  colors checked for color-vision separation and contrast. Light only, styled after Databento's
  site, with Inter and Inconsolata bundled. `docs/dashboard.md`.
- History page and `/api/history/{symbol}`: every stored daily bar on one schema with implied
  and realized vol, a price chart with volume, up to four names compared from a common start,
  and a CSV download. API responses are gzipped.
- HTTP API (`alphasurface.api`): status, screen, symbol, expiries, chain and collector routes,
  short caches, and the built dashboard on the same port.
- Rich or cheap (`derive.richness`, formulas section 12): IV rank, IV over 21-session realized,
  how often the priced 30-day move was beaten over the last year, and 90 against 30-day IV, each
  scored and summed into a verdict with its reason. Each expiry against the curve through its
  neighbors; each out-of-the-money contract against the smile its neighboring strikes imply,
  flagged only when its bid or ask is off it, and against realized vol.
- Black-76 implied vol for a whole expiry at once (`derive.forward.black76_iv_many`), about ten
  times faster than solving contract by contract.
- Collector service (`collector.service`): the close snapshot, nightly market metrics,
  futures, metadata and contract lists on a New York schedule, and a backfill of candles (OHLC,
  volume, VWAP, implied vol, open interest) for the underlyings at 1m to 1d, every listed option
  contract at 1d and every futures contract at 1m and 1d, before the feed drops them
  (`docs/probe-results.md`), with expired monthlies once a probe finds them served. What each
  instrument gets comes from its collection profile (above); each listed job gets a last pass
  the day after its expiry, so a contract's final sessions are kept, and jobs for names that
  leave the list are dropped while their rows stay. Every request spends from a budget
  (`collector.pacing`); jobs resume from a cursor and commit only after their rows are stored.
  `--status`, `--once`, `--check`; a `collector` Docker service and launchd and systemd units.
  `docs/collector.md`.
- `candles` table, partitioned by underlying, and `data/collector/state.json`.
- Nightly compaction (`storage.writer.compact`): each finished day of chain and metrics pulls,
  and each finished month of an underlying's candles, merged into one file.
- Candle history for many symbols in one request (`collector.tasty.candles_many`).
- Without tastytrade, SPY, QQQ and DIA read implied vol from VIX, VXN and VXD, SPY's term curve
  from VIX9D to VIX6M, and a chain falls back to its latest stored pull.
- Chains from tastytrade carry their settlement (AM or PM), so each expiry is timed to it.
- Futures roots for micros, Treasuries, energy, metals, grains, currencies and crypto in
  `alphasurface.symbols`.
- `TODO.md`: open work by priority, with what needs a go-ahead.
- Tests for the market clock, the symbol map, the feed status, candles, chain coverage, the rate,
  dividend, horizon IV and metrics-table helpers, and the Yahoo collector's default universe.

### Changed

- The dashboard leads with collection. The Collector page is the home page: the collection day
  on New York time (the recorder's subscribing and recording window, the close snapshot, the
  collector's history windows and tasks, a line at now), the recorder live or its next-session
  estimate (contracts, subscriptions, each DXLink session), backfill progress by kind with the
  nights left, scheduled tasks, recorded sessions, the limits against tastytrade's and the disk.
  The per-name backfill list, the budgets panel and the store table are gone from it.
- The Inventory page has four views: a timeline of how far back each dataset goes per
  instrument (up to four datasets, log scale of time back), coverage by status, the store's
  tables with what each holds, and the profiles. The streaming budget moved to the Collector.
- History is now Charts (`/charts`; `/history` still opens it): volume in its own pane with a
  scale and its 20-session average, rolled up to weeks or months when days get too thin, kept
  when names are compared; names are added from a box offering every instrument.
- The vol screen (now `/screen`) opens with a map of IV rank against implied over realized vol
  and the verdicts with the readings behind them; the table draws implied against realized as a
  dumbbell and the term as a slope, with the four reading dots beside the verdict. It screens
  the collector's option names by default.
- The header shows New York time and the countdown to the next open or close.
- The vol screen reads at 1 week, 30 days or 90 days: the tenor's IV (read off the per-expiry
  curve at 7 and 90 days), realized vol over 5, 21 or 63 sessions, the priced move to the tenor
  and how often such moves were beaten, and the term to the next tenor out. IV rank stays the
  30-day rank. `GET /api/screen?tenor=`.
- Charts is one name's whole archive, any name: a sidebar of everything stored for it and how
  far back each goes; candles at every stored interval (candlesticks under 220 bars) with a
  navigator strip over the whole history, presets, earlier and later, a date to go to; the
  name's implied vol, metrics and term by night; option chains by day from the daily candles,
  the close snapshot or the minute rows; each contract's candles, implied vol, open interest and
  minute rows. `GET /api/archive/{symbol}` and its candles, chain, vol and minutes routes.
- The Inventory counts each candle once: top-ups store a session's candles again, and the
  counts had included every copy (about a quarter more than stored).
- The Inventory notes implied vol and Greek data in every view: a timeline group (the name's own
  IV, each contract's IV daily and 1-minute, the minute Greeks, IV by expiration, metrics),
  coverage columns for IV history, option IV and Greeks, and a table of where each lives and how
  far back. The candles' implied vol, stored all along, is counted for the first time: the
  names' daily back to 2016, the contracts' daily back to their listing (late 2022 for SPX).
- The recorder notes, each minute, how many held contracts had a quote and how many had Greeks
  solved, and keeps whether each finished session ran to the end.

- tastytrade credentials are checked before any sign-in: a refresh token without its three
  dot-separated parts (a paste cut short) is reported as incomplete instead of failing with
  "Invalid JWT" and counting toward the IP block.
- Docker: one image built in three stages (the dashboard in Node, then Python), served by uvicorn
  on container port 8000, health at `/healthz`; a second service runs the collector. Both publish
  and store as before: `${BIND_IP:-127.0.0.1}:${ALPHASURFACE_PORT:-8100}`, the external `hub`
  network, `${DATA_DIR:-./data}/app`.
- `TastytradeChains.contracts` lists a chain's contracts in the band without quoting them, so the
  collector sizes each request first.
- Lock files: Streamlit and Plotly out, FastAPI in with Starlette 1.10.0; certifi, filelock,
  soupsieve and virtualenv raised past advisories published since October.
- CI type-checks, tests and builds the dashboard before publishing the image; Dependabot watches
  `web/`.
- Yahoo collector: daily bars default to every symbol in `Config.universe()`, hourly bars to the
  index ETFs and single names.
- CI secret scan runs a pinned, checksum-verified gitleaks over the full history instead of
  gitleaks-action, which failed on the history rewrite.

### Removed

- Streamlit and every page on it: News, Dashboard, Options, NDX, 0DTE, Screener, Charts, Research,
  Volatility, Risk and Docs, the landing page, the mock sign-in and the Tools dialogs.
- The code only those pages used: the 0DTE watcher, the fund, news, calendar, fundamentals and
  macro collectors and their tables, watchlists and position books, simulation and the
  options-or-underlying comparison, the vol surface, fair value, mispricings, pot odds, the
  regime flag and sentiment. The screener CLI, its alerts and the studies stay.
- The Finnhub and FRED keys, the hourly collect timer and plist, and `docs/risk.md`.

### Fixed

- Dividend yields are read as the decimals tastytrade reports. The check against the dividend
  per share, which is per payment, had read SPY's 1.05% yield as 0.01%, in the dashboard's
  implied vol as well.

- Daily candles were asked for with dxfeed's regular-hours flag and came back rebuilt from
  intraday trades: about 40% of the day's volume, a close that was not the official one, days
  missing and nothing before late 2022. They are asked for without it now and are the official
  bars, 8,000 sessions deep (to 1995); the plan fetches every daily job again once.
- A listed contract's last sessions were never fetched, because the plan runs before the
  session and the chain drops an expiry the day after. Each listed job now gets a last pass
  after its expiry, from the contracts already stored.
- tastytrade chains stopped at strikes within 25% of spot, so long-dated 10-delta wings were
  never requested. The band now widens with tenor, from about 12% for a weekly to 60% past six
  months, and the streamer cache holds 6,000 symbols instead of 4,000.

### Security

- History rewritten: every commit's author email is the GitHub noreply address, and the early
  project brief, requirements log, context handoff and open-decisions docs, which held personal
  details, are gone from history. Gitleaks and GitHub secret scanning find nothing in it.

## [0.2.0] - 2026-10-08

Renamed to Alpha Surface. Commit `7a110ed`.

### Added

- Research page with a Fundamentals tab (statements, valuation and profitability, earnings
  history with surprises, analyst targets, recent SEC filings with links) and an Economy tab
  (economic calendar, Treasury curve today against a month and a year ago, 10Y minus 3M spread,
  FRED macro series when `FRED_API_KEY` is set). Deep links: `/research?tab=fundamentals&symbol=X`
  and `/research?tab=economy`, used by the Dashboard calendar and the Charts stats.
- Tools menu in the market bar: the option pricer (price, Greeks, value against spot today and
  at expiry) and pot odds (breakeven win rate against implied and realized probabilities), as
  dialogs. The selected contract on the Options page opens either one prefilled.
- Charts watchlist as a native list: click to open, right-click or the row menu for open,
  replace, move to top, move up, move down and remove, an add row at the bottom that appends,
  keyboard support. Thirty-day sparklines, live last and change.
- Charts: ranges from 1D to 5Y with intraday bars, an "At close" price with the pre-market or
  after-hours mark beside it, and price, volatility (IVx, IV rank and percentile, realized vol,
  IVx minus realized, one-week expected move) and profile stats.
- Market clock on the NYSE and CME calendars: holidays and 13:00 half days honored everywhere
  the app asks whether the market is open (`alphasurface.clock`).
- One symbol map between the store, Yahoo, the tastytrade streamer and display, for indices
  (SPX, NDX, RUT, the VIX family) and futures roots (`alphasurface.symbols`).
- tastytrade candles for 5-minute and hourly bars, written through to `ohlcv`; Yahoo is the
  fallback. Windows are capped at 5 sessions of 5-minute bars and 30 of hourly.
- Live risk-free rate (tastytrade, then the 13-week bill), dividend yield and horizon-matched
  implied vol for every page that prices an option.
- Feed status from tastytrade: the app says "real-time" or "delayed" instead of the raw token
  level.
- Symbol search and descriptions through tastytrade, stored in a new `instruments` table.
- New stored tables: `fundamentals`, `financials`, `earnings`, `macro_series`, `instruments`;
  more `market_metrics` columns (dividends, market cap, P/E, EPS, borrow rate, liquidity rank).
- Universe in `config/symbols.toml` wired end to end: index ETFs, single names, the vol complex,
  cross-asset vol, macro ETFs, Treasury yields and futures.
- CI on Python 3.11 and 3.13 with lint, format check, a coverage floor, a dependency audit, a
  secret scan, an informational type check, a pull-request image build and the GHCR publish on
  main. Makefile, pre-commit, Dependabot, pinned lockfiles, `.editorconfig`, CONTRIBUTING,
  SECURITY, `docs/architecture.md` and `docs/decisions.md`.
- launchd and systemd schedules in `deploy/` for hourly tastytrade collection and the daily bar
  top-up (not installed).

### Changed

- Package `alphasurface` under `src/alphasurface`, repository `corrionhank/alpha-surface`, image
  `ghcr.io/corrionhank/alpha-surface`, data directory variable `ALPHASURFACE_DATA_DIR`.
- Navigation: Dashboard, Options, Screener, Charts, Research, Volatility, Docs.
- Every secret comes from `.env` (tastytrade, Finnhub, FRED); `config/config.toml` holds settings
  only.
- The market bar shows the official close and the day's change outside the session, so an
  after-hours move never reads as the day's change.
- Screener CLI defaults to tastytrade when connected and reads its universe from config; the
  throttle applies to Yahoo only.
- Chains: the nested chain is cached for an hour, contracts that miss the first quote get a
  second wait, and the result carries its coverage.
- Docs consolidated into the README, `architecture.md`, `decisions.md`, `schema.md`,
  `formulas.md`, `dashboard.md` and `scanner.md`; the Docs page lists those.

### Removed

- Scenarios page, until it is rebuilt with more substance. The simulation engine stays; the
  Screener's comparison uses it.
- Pricer and Odds as pages (now tools).
- Terminal snapshot (`rich`) and its summary module; the one-off day-partition migration; unused
  helpers.
- Unused dependencies: fredapi, pandas-datareader, vix-utils, pandas-ta, textual, rich; the
  `notebooks` and `phase2` extras; the empty `notebooks/` directory.
- Project brief, context handoff, requirements log and open-decisions docs (folded in).

### Fixed

- Daily bars stamped at Chicago midnight and New York midnight for the same session (22 ^VIX
  days) showed VIX at 0.00% and crashed the Dashboard. Daily bars are now keyed by New York
  session date on write and read; the stored files were repaired with a backup kept.
- The implied vs realized panel collapsed to one symbol after any single-symbol metrics pull.
- A `-0.00%` change shown in red.

### Security

- `.env` only for credentials; settings objects never print them; a failed tastytrade sign-in is
  never retried, avoiding the IP block.
- anyio, gitpython, pillow, soupsieve, starlette and urllib3 pinned past known advisories.

## [0.1.0] - 2026-10-08

Everything before the rename, through commit `a0b7486`.

### Added

- Collector and store for Yahoo daily and hourly bars: Parquet with DuckDB views, idempotent
  upserts, UTC timestamps (2026-07-10).
- Multipage Streamlit app with TradingView Lightweight charts and an in-app Docs page
  (2026-07-11).
- Black-Scholes model with Greeks (2026-07-13).
- tastytrade over read-only OAuth: one session and one DXLink streamer per process, chains,
  market metrics and per-expiry IV stored from the first pull (2026-10-08).
- Write-through market-data gateway: every pull is returned to the caller and appended to the
  store in the same step.
- Options page: straddle board per expiry and single-contract metrics (own IV and Greeks,
  intrinsic and extrinsic, extrinsic per day, priced against realized vol, seller yield and APY).
- Screener page and CLI: eight presets, saved scans, the options-or-underlying comparison over
  simulated paths, opt-in macOS and ntfy alerts.
- Dashboard: KPI band, SPY and QQQ charts, implied vol panel and VIX term curve, fear and greed
  lens, fund fundamentals and holdings, economic calendar and news.
- Landing page and a mock sign-in that gates the app pages.
- Protective put study in `studies/`, with a pre-registered protocol.
- CI with lint and tests, and a container image published to GHCR from main.

### Changed

- `ohlcv` stored as one file per series instead of day partitions: a six-series read went from
  about 0.9 s to 0.03 s.
- Light theme with the accent kept to navigation, primary buttons and the logo; sticky market
  bar, hairline panels; sidebars hold page controls only, rails hold feeds and the watchlist.

### Fixed

- DuckDB catalog conflicts when several sessions refreshed views at once.
- Panel rules crossing text, and spacing across panels.

[Unreleased]: https://github.com/corrionhank/alpha-surface/compare/7a110ed...HEAD
[0.2.0]: https://github.com/corrionhank/alpha-surface/compare/a0b7486...7a110ed
[0.1.0]: https://github.com/corrionhank/alpha-surface/commits/a0b7486

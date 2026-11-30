# TODO

Open work, highest value first. Finished items move to [CHANGELOG.md](CHANGELOG.md). Items marked
**needs OK** wait on an explicit go-ahead (bulk or historical data pulls, installing schedules,
anything outward-facing).

## Now

- [ ] Ask tastytrade (api.support@tastytrade.com), in writing: whether a personal archive of
      74 instruments, with full option chains streamed for four, is within the API terms
      (section 8(3) rules out "subscribing to large cross-sections of the market for data
      collection purposes"), and whether a DXLink session's 25,000 subscriptions count symbols
      or (symbol, event type) pairs. The list is collected meanwhile, by the owner's choice
      (`docs/decisions.md`).
- [ ] The recorder's first session, 2026-11-30: whether three sessions hold their
      subscriptions, events a minute, CPU and memory, one-minute rows and ticks a day on disk,
      whether the 15:50 walk finishes and how long it takes, whether a socket outlives its
      24-hour token. Add the answers to `docs/probe-results.md`, then size the drive.
- [ ] If tastytrade confirms the 25,000 counts symbols, set `recorder.count: symbol` and add
      the Greeks and Trade feeds back (`feeds` in `config/universe.yaml`): every contract would
      still fit, with tastytrade's own Greeks and live trades.
- [ ] Headroom: every contract within two years uses 92,555 of 94,080 subscriptions. When a new
      expiration comes within two years the farthest are left out first; moving the
      dashboard off DXLink (`ALPHASURFACE_STREAMING=off`, recorder `sessions: 5`) gives 120,000.
- [ ] Verify 5m to 1h candles aggregated from 1m against the feed's, then stop storing them
      (`every_instrument` in `config/universe.yaml`).
- [ ] Review the list each quarter (`docs/universe.md`); HOOD and COIN are marked "confirm
      top-100 S&P 500 by market cap".
- [ ] Daily candle flaws (`docs/probe-results.md`): the close is off on the session before a
      split or an ex-dividend date, 93 candles have a zero open, high and low, and a reused
      ticker carries an earlier company's candles. Flag them in a view (close outside low and
      high; a gap of months before the listing), then read daily bars from `candles` in place
      of Yahoo's.
- [ ] Extended hours and the closing auction: intraday candles stop at 15:59. A second series
      asked for without session alignment has every hour, 7 sessions deep at one minute.
- [ ] Expired contracts: the feed serves their daily candles back to at least 2020. Set
      `[collector.backfill] expired_months`, then extend the strike grid to weeklies.
- [ ] Warehouse plan, after the recorder's first week: the staged write path, `ingest_log`,
      backups, and a drive to hold it (the plan asks for 2 TB; the server has 310 GB free).
- [ ] Collector health check: after a restart it passes on the previous container's heartbeat
      for up to 15 minutes. Tie it to the running process.
- [ ] Confirm against one live response whether tastytrade reports the risk-free rate as a
      decimal or a percent (`feed.as_fraction` guesses). Dividend yields are decimals (SPY
      0.0105 on 2026-11-29).
- [ ] homebase (outside this repo): `docs/BUILD_SPEC.md` and step 7 of `docs/SERVER_SETUP.md`
      still check `/_stcore/health`; it is `/healthz` now. Step 8 still describes collection as
      systemd timers; it is the `collector` compose service.

## Next

- [ ] IV rank from the stored history (backfilled underlying IV, then every metrics pull) beside
      tastytrade's published rank, once a year of it exists.
- [ ] Type check: clear the mypy backlog (`collector.tasty`, `collector.feed`), then make the CI
      step blocking.
- [ ] Coverage: re-measure on CI now that the pages are gone, and raise the floor.
- [ ] Strategy studies on the collected data: average, median, quartiles, swing, high and low,
      tail risk and hit rate for a rule.
- [ ] Install the launchd or systemd collector on a host that stays up (**needs OK**).

## Later

- [ ] Futures options: a futures options chain (`NestedFutureOptionChain`), Black-76 off the
      future, the CME calendar.
- [ ] Greeks and TheoPrice events from the streamer as a cross-check on the in-house model.
- [ ] Put/call volume from `Underlying` events for the vol screen.
- [ ] Show quote age on the chain; evict dead streamer symbols.
- [ ] Move collection to a Linux host when one is available.

## Decisions

- [ ] Delete the old public image `ghcr.io/corrionhank/derivative-implied-pricing`: its
      `sha-bf10437` tag was built from a tree that held the removed personal docs.
- [ ] License.
- [ ] A licensed source (Databento is the candidate) for intraday history before the feed's
      windows and for anything wider than a watchlist, if tastytrade's answer on the terms is
      no (`docs/probe-results.md`).

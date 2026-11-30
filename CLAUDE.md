# CLAUDE.md

Alpha Surface: tracks IV rank, the volatility risk premium, the expected move and the term
structure to flag options priced rich or cheap, on live tastytrade data with Yahoo Finance for
history, and a collector that stores tastytrade options data in DuckDB over Parquet for studies
and backtests. A React dashboard on a FastAPI API. Informs trade decisions; never predicts or
trades.

## Architecture

```
provider APIs -> collector.feed (gateway) -> caller, at once
                                          -> storage (Parquet + DuckDB), append-only
collector.service (schedule, budgets, candle backfill) -> the same store
derive (pure functions) <- api (FastAPI) <- web (React)
```

Details: `docs/architecture.md`. Tables: `docs/schema.md`. Formulas: `docs/formulas.md`.
Collector: `docs/collector.md`. Decisions: `docs/decisions.md`.

## Layout

```
src/alphasurface/
  config.py         settings; secrets from .env, paths from config/config.toml or ALPHASURFACE_DATA_DIR
  api/              FastAPI routes (app) and reads with short caches (data); serves web/dist
  collector/        tasty (session, DXLink streamer, candles), chains (providers), feed (gateway),
                    service (the collector), history (backfill jobs), pacing (budgets),
                    scan and alerts (screener CLI), one-shot CLIs
  storage/          writer, reader, reference tables, DuckDB views
  derive/           Black-Scholes, implied vol, parity forward and Black-76, realized vol,
                    richness (rich or cheap by name, expiry, contract), scanner rules
web/                React dashboard: Vite, TypeScript, no UI or chart library
tests/              pytest, no network (conftest blocks tastytrade and Yahoo)
studies/            standalone research, run with make study
config/             symbols.toml, *.example.toml (config.toml and scans.toml are gitignored)
deploy/             launchd and systemd units, deploy/README.md
docs/               architecture, schema, formulas, dashboard, collector, scanner, decisions, ai-policy
data/               gitignored: Parquet, market.duckdb, collector and alert state
```

## Commands

`make` lists every target. Common: `make install`, `make web`, `make run` (port 8000),
`make api` with `make web-dev` for dashboard work, `make collector`, `make check`, `make web-test`,
`make cov`, `make scan ARGS="--list"`. Node 24 for `web/`.

## Rules

`.claude/Development-Principles.md`, `docs/ai-policy.md`, `CONTRIBUTING.md`. Read-only: never
touch order entry. Secrets only in `.env`. Every collector request spends from a budget
(`collector.pacing`); never retry a failed tastytrade sign-in.

# Alpha Surface

[![CI](https://github.com/corrionhank/alpha-surface/actions/workflows/ci.yml/badge.svg)](https://github.com/corrionhank/alpha-surface/actions/workflows/ci.yml)

Alpha Surface tracks IV rank, the volatility risk premium, the expected move and the term
structure to flag options priced rich or cheap: by name, by expiry and contract by contract. A
collector saves tastytrade options data to DuckDB over Parquet for studies and backtests, paced so
it can run for years without bursting against the API. It informs decisions; it never predicts,
signals or trades.

## Features

| Page | What it does |
|---|---|
| Collector (home) | The collection day on New York time (the recorder's window, the collector's history and tasks, now), the recorder live or its next-session estimate, backfill progress, scheduled tasks, recorded sessions, the limits and the disk |
| Inventory | What is stored per instrument: a timeline of how far back each dataset goes, coverage by status, the store's tables, and the collection profiles |
| Charts | Any name's whole archive: candles at every stored interval with a strip to move through all of history, its implied vol and metrics, option chains by day from candles, close snapshots or minute rows, and any contract's own history; tables and CSV for each |
| Vol screen | A map of IV rank against implied over realized vol, the rich and cheap verdicts with their reasons, and every reading per name: IV rank, implied against realized, the priced 30-day move and how often it was beaten, the 30 to 90-day term, earnings |
| Symbol | The four readings, implied against realized over two years, the term structure now and a week ago with each expiry against its neighbors, and one expiry's chain: the smile, the straddle and the move to expiry, every out-of-the-money contract flagged when its bid or ask is off what the neighboring strikes imply |

Collection follows 74 instruments, each in one collection profile (`config/universe.yaml`,
[docs/universe.md](docs/universe.md)): every option contract within two years of 18 names
streamed minute by minute (SPY and QQQ with quote ticks), price data only for the other indexes
and stocks, and every listed /ES, /NQ and /VX contract. The collector service stores
the close snapshot of every listed contract, nightly metrics, metadata, contract lists and a
backfill of candles (1-minute to daily for the underlyings, daily for every option contract,
1-minute and daily for every futures contract); the recorder streams the one-minute option rows
and ticks through each session. What the feed serves, its limits and its terms:
[docs/probe-results.md](docs/probe-results.md). Both processes:
[docs/collector.md](docs/collector.md).

## Architecture

```mermaid
flowchart LR
    TT[tastytrade API] --> GW[collector.feed gateway]
    YF[Yahoo Finance] --> GW
    GW -->|frame returned at once| API[FastAPI: derive in memory]
    GW -->|same frame, append-only| ST[(Parquet + DuckDB)]
    ST --> API
    API --> UI[React dashboard]
    CS[collector service: schedule, budgets, backfill] --> GW
    CS -->|candles| ST
    RC[recorder: one-minute rows, ticks] -->|DXLink| ST
```

Every pull goes through one gateway: the caller gets the data immediately and the same frame is
written to the store, so the history for backtests builds up as a side effect of using the app.
Details in [docs/architecture.md](docs/architecture.md).

## Quickstart

Python 3.11 or later and Node 24.

```bash
git clone https://github.com/corrionhank/alpha-surface.git
cd alpha-surface
python -m venv .venv && source .venv/bin/activate
make install            # editable install with dev tools and git hooks
cp .env.example .env    # tastytrade credentials for live data
make web                # build the dashboard into web/dist
make run                # http://localhost:8000
make collector          # in another shell: the collector service
```

For dashboard work, `make api` and `make web-dev` run the API with reload and Vite on
http://localhost:5173. Run `make` to list every target.

## Configuration

| Setting | Where | Notes |
|---|---|---|
| tastytrade OAuth | `.env` (`TASTYTRADE_CLIENT_SECRET`, `TASTYTRADE_REFRESH_TOKEN`) | A personal OAuth app with the read scope only, then a grant for its refresh token. Paste the whole token: it is three parts separated by dots. Without credentials, SPY, QQQ and DIA read implied vol from their Cboe vol index and chains come from Yahoo. |
| Data directory | `ALPHASURFACE_DATA_DIR`, else `[storage] data_dir` in `config/config.toml`, else `./data` | Parquet files and `market.duckdb` |
| Universe | `config/symbols.toml` | Index ETFs and single names |
| Collector | `[collector]` in `config/config.toml` (from `config.example.toml`) | Schedule, budgets and backfill reach |
| Collection universe | `config/universe.yaml` | Every instrument, its collection profile, and the collector's and recorder's settings ([docs/universe.md](docs/universe.md)) |
| Saved scans, alerts | `config/scans.toml`, `[notify]` in `config/config.toml` | The screener CLI (`make scan`), off by default |

`.env`, `config/config.toml` and `data/` are gitignored.

## Development

```bash
make check        # lint, type check, tests
make web-test     # dashboard type check and tests
make cov          # tests with the coverage floor
make format       # ruff fixes and formatting
pre-commit run --all-files
```

CI runs lint, a type check, the tests on Python 3.11 and 3.13 with a coverage floor, the
dashboard's type check, tests and build, a dependency audit and a secret scan on every push and
pull request. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Running with Docker

Three services from one image: `app`, the API and the built dashboard; `collector`, the
collector service; `recorder`, the intraday option recorder.

| Service | Container port | Published on | Data |
| --- | --- | --- | --- |
| `app` | 8000 | `${BIND_IP:-127.0.0.1}:${ALPHASURFACE_PORT:-8100}` | `${DATA_DIR:-./data}/app` mounted at `/data` |
| `collector` | none | not published | the same folder |
| `recorder` | none | not published | the same folder |

The port is never published on 0.0.0.0, because Docker bypasses ufw. The app also joins the
external `hub` network so a reverse proxy can reach it. All three restart unless stopped. The
app's healthcheck polls `/healthz`; the collector's and the recorder's check that each wrote a
heartbeat in the last 15 minutes.

**Environment** (`.env`, copied from `.env.example`; it stays gitignored):

- `TASTYTRADE_CLIENT_SECRET`, `TASTYTRADE_REFRESH_TOKEN`, `TASTYTRADE_SANDBOX`: tastytrade OAuth.
- `BIND_IP`: the IP to publish on. `127.0.0.1` locally, the Tailscale IP on the server.
- `ALPHASURFACE_PORT`: host port, in this repo's range of 8100-8109. Default 8100.
- `DATA_DIR`: host folder for persistent data. Default `./data`, so the containers' data lands
  in `./data/app`.

Docker reads `.env` when it creates a container. After an edit, run `docker compose up -d` (Start
in the homebase panel); `docker compose restart` keeps the old values.

**Run locally**

```bash
cp .env.example .env            # then fill in the tastytrade values
docker network create hub       # once per machine
docker compose up -d --build
open http://127.0.0.1:8100
```

**Deploy on the server**

```bash
sudo mkdir -p /srv/hub-data/alpha-surface/app
sudo chown -R 1000:1000 /srv/hub-data/alpha-surface   # the containers run as uid 1000
# in .env: BIND_IP=<the server's Tailscale IP>, DATA_DIR=/srv/hub-data/alpha-surface
docker network create hub 2>/dev/null || true
docker compose up -d --build    # or: docker compose pull && docker compose up -d
```

**Build for amd64 from an Apple Silicon Mac.** Nothing pins a platform, so a plain build targets
the machine it runs on. To build the server's architecture on the Mac:

```bash
DOCKER_DEFAULT_PLATFORM=linux/amd64 docker compose build
# or a single image
docker buildx build --platform linux/amd64 -t ghcr.io/corrionhank/alpha-surface:latest --load .
```

## Deployment

The image `ghcr.io/corrionhank/alpha-surface` is published from main. Running the collector
under launchd or systemd instead of Docker: [deploy/README.md](deploy/README.md).

## Project structure

```
src/alphasurface/
  config.py         settings and secrets (.env, config/config.toml)
  api/              FastAPI: the routes the dashboard reads, and the built dashboard
  collector/        providers, the feed gateway, tastytrade session and streamer, the collector
                    service, its backfill and budgets, the screener CLI
  storage/          Parquet writers, DuckDB views and readers
  derive/           pricing, implied vol, the rich-or-cheap readings, screener rules
web/                the React dashboard (Vite, TypeScript)
tests/              pytest suite, no network
studies/            standalone research (protective puts)
config/             universe and example configs
deploy/             launchd and systemd units
docs/               architecture, schema, formulas, dashboard, collector, scanner, decisions
```

## Data and limits

- tastytrade: free real-time data for funded accounts; unfunded accounts get delayed quotes. Each
  process keeps one session and one DXLink streamer, backs off on 429 and 5xx, checks the
  credentials' shape before signing in, and never retries a failed sign-in (repeated failures
  block the IP for hours). DXLink allows 5 sessions, 25,000 subscriptions a session and 10,000
  subscription changes a minute; in market hours the recorder holds four sessions and the app
  one, the collector streams only at night, and each spends at most 9,000 changes a minute. There is no historical chain
  endpoint, so chains and one-minute option rows build forward from the day collection starts;
  history comes from candles: daily ones go back decades, intraday ones only weeks to months
  (`docs/probe-results.md`). The API terms do not permit "subscribing to large cross-sections
  of the market for data collection purposes"; the collected list is in `config/universe.yaml`.
- Yahoo Finance: unofficial, rate limited, about 15 minutes delayed. Bars are topped up
  incrementally, never bulk re-pulled.

## Disclaimer

For research and education. Nothing here is investment advice. The tastytrade connection is
read-only by design: no code path places, cancels or changes an order.

## Docs

| File | Contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Layers, data flow, storage, concurrency, principles |
| [docs/schema.md](docs/schema.md) | Every stored table and its columns |
| [docs/formulas.md](docs/formulas.md) | Formula reference for every computed metric |
| [docs/dashboard.md](docs/dashboard.md) | The five pages, their data and sources |
| [docs/universe.md](docs/universe.md) | The instruments, their collection profiles and what fits the streaming budget |
| [docs/collector.md](docs/collector.md) | The collector and the recorder: schedule, budgets, backfill, how far back the data reaches |
| [docs/probe-results.md](docs/probe-results.md) | What tastytrade's feed serves by interval and asset class, its limits and its terms |
| [docs/scanner.md](docs/scanner.md) | Screener CLI rules, thresholds and alerts |
| [docs/decisions.md](docs/decisions.md) | Architecture decisions and their dates |
| [CHANGELOG.md](CHANGELOG.md) | Release notes |
| [TODO.md](TODO.md) | Open work, highest value first |

License: not yet chosen.

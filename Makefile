# Common tasks. Uses .venv/bin/python when it exists, else the python on PATH.
# Pass extra flags with ARGS, e.g. make scan ARGS="--preset rich --symbols SPY,QQQ".

PY    := $(if $(wildcard .venv/bin/python),.venv/bin/python,python)
NPM   ?= npm
IMAGE ?= ghcr.io/corrionhank/alpha-surface:latest
ARGS  ?=

.DEFAULT_GOAL := help
.PHONY: help install install-locked lock lint format typecheck test cov check web web-dev \
        web-test run api collector backfill collect collect-bars scan study docker-build \
        docker-run clean

help:  ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-15s %s\n", $$1, $$2}'

install:  ## Editable install with dev tools, then the git hooks
	$(PY) -m pip install -e ".[dev]"
	$(PY) -m pre_commit install

install-locked:  ## Install the pinned set from requirements-dev.lock
	$(PY) -m pip install -r requirements-dev.lock
	$(PY) -m pip install --no-deps -e .

lock:  ## Re-resolve requirements.lock and requirements-dev.lock (needs pip-tools)
	$(PY) -m piptools compile --quiet --strip-extras -o requirements.lock pyproject.toml
	$(PY) -m piptools compile --quiet --strip-extras --extra dev -o requirements-dev.lock pyproject.toml

lint:  ## Lint and check formatting
	$(PY) -m ruff check src tests studies
	$(PY) -m ruff format --check src tests studies

format:  ## Apply lint fixes and formatting
	$(PY) -m ruff check --fix src tests studies
	$(PY) -m ruff format src tests studies

typecheck:  ## Static types
	$(PY) -m mypy src

test:  ## Test suite
	$(PY) -m pytest -q $(ARGS)

cov:  ## Tests with coverage; fails under the floor in pyproject.toml
	$(PY) -m pytest -q --cov --cov-report=term --cov-report=xml $(ARGS)

check: lint test  ## Lint and tests, then the type check (reported, not enforced yet)
	-$(MAKE) --no-print-directory typecheck

web:  ## Build the React dashboard into web/dist (needs Node 24)
	cd web && $(NPM) ci --no-audit --no-fund && $(NPM) run build

web-dev:  ## Dashboard dev server on http://localhost:5173, proxying /api to make api
	cd web && $(NPM) run dev

web-test:  ## Dashboard type check and tests
	cd web && $(NPM) run typecheck && $(NPM) test

run:  ## Dashboard and API on http://localhost:8000 (build the dashboard first: make web)
	$(PY) -m alphasurface.api.app $(ARGS)

api:  ## API on :8000, reloading on edits (pair with make web-dev)
	$(PY) -m alphasurface.api.app --reload $(ARGS)

collector:  ## The collector service: metrics, chain snapshots, paced history backfill
	$(PY) -m alphasurface.collector.service $(ARGS)

backfill:  ## One backfill pass now (make backfill ARGS="--batches 200")
	$(PY) -m alphasurface.collector.service --once backfill $(ARGS)

collect:  ## One-off: tastytrade market metrics and SPY/QQQ chains into the store
	$(PY) -m alphasurface.collector.tastytrade_collector $(ARGS)

collect-bars:  ## Top up daily and hourly bars from Yahoo
	$(PY) -m alphasurface.collector.yfinance_collector --interval 1d --period 5d $(ARGS)
	$(PY) -m alphasurface.collector.yfinance_collector --interval 1h --period 5d $(ARGS)

scan:  ## Run the screener from the command line (make scan ARGS="--list")
	$(PY) -m alphasurface.collector.scan $(ARGS)

study:  ## Protective put study (needs the studies extra)
	$(PY) -m studies.protective_puts $(ARGS)

docker-build:  ## Build the app image
	docker build -t $(IMAGE) .

docker-run:  ## Run the image with ./data mounted and .env if present
	docker run --rm -p 8000:8000 -v "$(CURDIR)/data:/data" \
		$(if $(wildcard .env),--env-file .env,) $(IMAGE)

clean:  ## Remove caches and build output (never data/)
	rm -rf build dist web/dist .pytest_cache .ruff_cache .mypy_cache htmlcov .coverage coverage.xml
	find src tests studies -type d -name __pycache__ -prune -exec rm -rf {} +
	find src -maxdepth 2 -type d -name '*.egg-info' -prune -exec rm -rf {} +

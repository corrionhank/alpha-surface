# The API with the built dashboard, and the collector service, in one image. Market data lives on
# a bind mount at /data; tastytrade credentials come in as environment variables at run time,
# never baked in. compose.yaml runs the image twice: the app (default command) and the collector.

# Dashboard stage: the React app, built with Vite from the lockfile.
FROM node:25-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# Build stage: the pinned Python dependencies, installed into a virtualenv the runtime copies.
FROM python:3.13-slim AS build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY requirements.lock /tmp/requirements.lock
RUN pip install -r /tmp/requirements.lock

# Runtime stage: the virtualenv, the package and the built dashboard, run as a non-root user.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ALPHASURFACE_DATA_DIR=/data \
    PATH="/opt/venv/bin:$PATH"

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 app

COPY --from=build /opt/venv /opt/venv

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY config/symbols.toml config/universe.yaml config/config.example.toml config/scans.example.toml ./config/
COPY --from=web /web/dist ./web/dist
# Editable install: the app resolves config/ and web/dist relative to the repo root.
RUN pip install --no-deps -e . && mkdir -p /data && chown -R app:app /data /app

USER app
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD curl -fsS http://localhost:8000/healthz || exit 1

# One worker: the process holds the one tastytrade session and streamer (collector.tasty).
CMD ["uvicorn", "alphasurface.api.app:app", "--host", "0.0.0.0", "--port", "8000"]

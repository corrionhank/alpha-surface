# Deploy

Two long-running processes and one daily job:

| Process | Runs | Writes |
|---|---|---|
| app | always: the API and the built dashboard (`make run`, or the Docker `app` service) | chains and metrics a page pulls, through the gateway |
| collector | always: `collector.service`, which keeps its own New York schedule | `market_metrics`, `iv_term`, `option_chain`, `candles`, `collector/state.json` |
| bars | weekdays 17:15 ET | daily and hourly `ohlcv` top-up for the universe (Yahoo) |

What the collector does when, and how it paces requests: `docs/collector.md`. Without
tastytrade credentials, or after a failed sign-in, it stays up, does nothing and says why on the
Collector page; fix `.env` and start it again (under Docker `docker compose up -d`: a restart
keeps the old environment). It never retries a failed sign-in by itself, because repeated
failures block the IP for about 8 hours.

## Docker

```bash
docker compose up -d --build               # dashboard on ${BIND_IP}:${ALPHASURFACE_PORT}, plus the collector
docker compose logs -f collector
docker compose run --rm collector python -m alphasurface.collector.service --status
docker compose run --rm collector python -m alphasurface.collector.service --once eod
```

Both services run the same image against the same `${DATA_DIR}/app` folder, mounted at `/data`.
The image is published to `ghcr.io/corrionhank/alpha-surface` on every push to main.
Credentials come from `.env` at run time and are never baked into the image. Stopping the
collector gives it two minutes to write buffered candles; a hard kill only repeats some work
on the next run.

Build after every code change. `up -d` without `--build`, like Start in the homebase panel, reuses
the image already there. An image from before the React dashboard crash-loops the collector with
`No module named alphasurface.collector.service` and leaves nothing listening behind the
published port. After editing `.env`, `docker compose up -d` recreates the containers with it;
`docker compose restart` keeps the old values.

## macOS (launchd)

The plists in `launchd/` use `__REPO__` for the repo path. The bars job runs on local time: the
file is written for a Mac on Pacific time, so shift its `Hour` if yours is elsewhere. The
collector keeps New York time itself.

```bash
mkdir -p data/logs
for f in deploy/launchd/*.plist; do
  sed "s#__REPO__#$PWD#g" "$f" > ~/Library/LaunchAgents/"$(basename "$f")"
done
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.alphasurface.collector.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.alphasurface.bars.plist
```

Check and restart:

```bash
launchctl print gui/$(id -u)/local.alphasurface.collector
launchctl kickstart -k gui/$(id -u)/local.alphasurface.collector
tail -f data/logs/collector.log
```

Remove with `launchctl bootout gui/$(id -u)/local.alphasurface.collector` (and
`local.alphasurface.bars`), then delete the files from `~/Library/LaunchAgents`. A sleeping Mac
pauses the collector; it picks up the schedule and the backfill where they stood when it wakes.

## Linux (systemd)

The units in `systemd/` use `__REPO__` and `__USER__`. The bars timer is pinned to New York time,
so the host's zone does not matter (systemd 235 or later).

```bash
for f in deploy/systemd/*; do
  sed -e "s#__REPO__#$PWD#g" -e "s#__USER__#$USER#g" "$f" | sudo tee /etc/systemd/system/"$(basename "$f")" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable --now alphasurface-collector.service alphasurface-bars.timer
```

Check and restart:

```bash
systemctl status alphasurface-collector.service
journalctl -u alphasurface-collector.service -f
sudo systemctl restart alphasurface-collector.service
```

`Persistent=true` runs a bars job missed while the host was off once at boot.

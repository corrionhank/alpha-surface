"""History probe: what candle history tastytrade's DXLink feed serves, by asset class and interval
(docs/probe-results.md). Read-only: one streamer, one candle subscription at a time, nothing
stored. Prints one JSON object per request. Run it where the credentials are:

    docker compose exec -T collector python - < scripts/probe_history.py
"""

import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import UTC, datetime, timedelta

from tastytrade import DXLinkStreamer, Session
from tastytrade.dxfeed import Candle
from tastytrade.instruments import Cryptocurrency, Future, NestedOptionChain

logging.getLogger("tastytrade").setLevel(logging.WARNING)
NOW = datetime.now(UTC)
EPOCH = datetime(2001, 1, 1, tzinfo=UTC)
_P = re.compile(r"(\d+(?:\.\d+)?)?([A-Za-z]+)")


def unit(period: str) -> str:
    m = _P.fullmatch(period)
    count, u = m.groups()
    return u if count in (None, "1") else period


def iso(ms):
    return None if ms is None else datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M")


async def pull(streamer, sym, interval, start, ext=False, quiet=8.0, first_wait=20.0, limit=420.0):
    want = unit(interval.split(",")[0])
    await streamer.subscribe_candle([sym], interval, start_time=start, extended_trading_hours=ext)
    times, iv, oi, vol, end, events = set(), 0, 0, 0, None, 0
    t0 = time.monotonic()
    try:
        while time.monotonic() - t0 < limit:
            try:
                e = await asyncio.wait_for(
                    streamer.get_event(Candle), quiet if events else first_wait
                )
            except TimeoutError:
                end = "quiet" if events else "nothing"
                break
            base, _, attrs = e.event_symbol.partition("{")
            per = next((a[1:] for a in attrs.rstrip("}").split(",") if a.startswith("=")), "")
            if base != sym or unit(per) != want:
                continue
            events += 1
            if not e.remove and e.close and e.time not in times:
                times.add(e.time)
                iv += e.imp_volatility is not None
                oi += e.open_interest is not None
                vol += bool(e.volume)
            if e.snapshot_end or e.snapshot_snip:
                end = "snip" if e.snapshot_snip else "end"
                break
        else:
            end = "time limit"
    finally:
        await streamer.unsubscribe_candle(sym, interval, extended_trading_hours=ext)
        await asyncio.sleep(0.4)
        while streamer.get_event_nowait(Candle) is not None:
            pass
    out = {
        "symbol": sym,
        "interval": interval,
        "ext": ext,
        "asked_from": start.strftime("%Y-%m-%d"),
        "candles": len(times),
        "first": iso(min(times)) if times else None,
        "last": iso(max(times)) if times else None,
        "with_iv": iv,
        "with_oi": oi,
        "with_volume": vol,
        "ended": end,
        "secs": round(time.monotonic() - t0, 1),
    }
    print(json.dumps(out), flush=True)
    return out


async def main():
    session = Session(
        os.environ["TASTYTRADE_CLIENT_SECRET"], os.environ["TASTYTRADE_REFRESH_TOKEN"]
    )
    await session.refresh()

    def note(**k):
        print(json.dumps(k), flush=True)

    # Streamer symbols for a future, a crypto pair and a few options.
    symbols = {"stock": "AAPL", "etf": "SPY", "index": "SPX", "vol_index": "VIX"}
    try:
        futs = await Future.get(session, product_codes=["ES"])
        front = sorted(
            (f for f in futs if f.active_month or f.is_tradeable), key=lambda f: f.expiration_date
        )[0]
        symbols["future"] = front.streamer_symbol
        note(found="future", symbol=front.symbol, streamer=front.streamer_symbol)
    except Exception as exc:
        note(error="future lookup", detail=f"{type(exc).__name__}: {exc}"[:200])
    try:
        btc = await Cryptocurrency.get(session, "BTC/USD")
        symbols["crypto"] = btc.streamer_symbol
        note(found="crypto", symbol=btc.symbol, streamer=btc.streamer_symbol)
    except Exception as exc:
        note(error="crypto lookup", detail=f"{type(exc).__name__}: {exc}"[:200])
    options = {}
    for und, spot in (("SPY", 728.0), ("SPX", 7290.0)):
        try:
            chain = (await NestedOptionChain.get(session, und))[0]
            exps = sorted(chain.expirations, key=lambda x: x.expiration_date)
            today = NOW.date()
            near = min(exps, key=lambda x: abs((x.expiration_date - today).days - 30))
            far = exps[-1]
            for tag, exp in (("near", near), ("leap", far)):
                k = min(exp.strikes, key=lambda s: abs(float(s.strike_price) - spot))
                options[f"{und} {tag}"] = k.call_streamer_symbol
                note(
                    found=f"option {und} {tag}",
                    expiry=str(exp.expiration_date),
                    strike=float(k.strike_price),
                    streamer=k.call_streamer_symbol,
                )
            note(
                found=f"chain {und}",
                expirations=len(exps),
                strikes=sum(len(x.strikes) for x in exps),
                first=str(exps[0].expiration_date),
                last=str(exps[-1].expiration_date),
            )
        except Exception as exc:
            note(error=f"chain {und}", detail=f"{type(exc).__name__}: {exc}"[:200])

    async with DXLinkStreamer(session) as streamer:
        # 1. Does the start time bound a 1-minute request, and how deep does it go?
        for days in (5, 45, 400):
            await pull(streamer, "AAPL", "1m", NOW - timedelta(days=days))
        # 2. Depth by interval, per asset class, asked from 2001.
        for sym in symbols.values():
            for interval in ("1m", "5m", "15m", "30m", "1h", "1d"):
                await pull(streamer, sym, interval, EPOCH)
        # 3. Extended hours for a stock and an index ETF.
        for sym in ("AAPL", "SPY"):
            await pull(streamer, sym, "1m", EPOCH, ext=True)
        # 4. Listed options.
        for sym in options.values():
            for interval in ("1m", "5m", "1h", "1d"):
                await pull(streamer, sym, interval, EPOCH)
        # 5. Expired options: last week's monthly, and older ones.
        for sym in (
            ".SPY261120C730",
            ".SPY261120P700",
            ".SPY260918C700",
            ".SPY260116C650",
            ".SPXW261120C7300",
        ):
            for interval in ("1d", "1m"):
                await pull(streamer, sym, interval, EPOCH, first_wait=12.0)
        # 6. Does regular-hours-only (tho=true) shorten daily history? Ask with every hour.
        for sym in ("AAPL", "SPY", "SPX", "VIX"):
            await pull(streamer, sym, "1d", EPOCH, ext=True)
        await pull(streamer, "AAPL", "1d", datetime(1990, 1, 1, tzinfo=UTC), ext=True)
        for interval in ("1w", "1mo", "1h", "5m"):
            await pull(streamer, "AAPL", interval, EPOCH, ext=True)
        # 7. Older expired contracts, daily.
        for sym in (".SPY250117C500", ".SPY240119C450", ".SPY230120C400"):
            await pull(streamer, sym, "1d", EPOCH, first_wait=12.0)
    note(done=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # report and exit non-zero
        print(json.dumps({"fatal": f"{type(exc).__name__}: {exc}"[:300]}), flush=True)
        sys.exit(1)

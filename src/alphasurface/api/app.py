"""HTTP API for the React dashboard (web/), and the built dashboard itself.

    uvicorn alphasurface.api.app:app --port 8000

Read-only: every route reads the store, the collector's state or a provider through the
gateway (collector.feed); nothing here can place, cancel or change an order.

    GET /healthz                              liveness
    GET /api/status                           tastytrade connection, market session, universe
    GET /api/screen?symbols=SPY,QQQ           the rich-or-cheap reading per name
    GET /api/symbol/{symbol}                  one name: readings, term structure, IV history
    GET /api/symbol/{symbol}/expiries         listed expiries
    GET /api/symbol/{symbol}/chain?expiry=    one expiry, every contract flagged
    GET /api/collector                        the collector's jobs, tasks and the store's size
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import re

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from alphasurface import clock
from alphasurface.api import archive, data
from alphasurface.collector import tasty
from alphasurface.config import REPO_ROOT
from alphasurface.derive import richness as rc
from alphasurface.symbols import describe, display, to_store, to_tasty

log = logging.getLogger(__name__)
NY = clock.NY
WEB = REPO_ROOT / "web" / "dist"

app = FastAPI(title="Alpha Surface", docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_middleware(GZipMiddleware, minimum_size=2048)  # a full history is a few hundred KB of JSON


def clean(x):
    """JSON-safe: NaN and infinities to null, numpy and pandas scalars to Python, times to ISO."""
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, pd.DataFrame):
        return [clean(r) for r in x.to_dict("records")]
    if isinstance(x, (pd.Timestamp, dt.datetime)):
        return None if pd.isna(x) else pd.Timestamp(x).isoformat()
    if isinstance(x, dt.date):
        return x.isoformat()
    if isinstance(x, np.generic):
        x = x.item()
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if x is pd.NaT or x is pd.NA:
        return None
    return x


def ok(payload) -> JSONResponse:
    return JSONResponse(clean(payload))


def _float(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return math.nan


def _symbol(raw: str) -> str:
    sym = to_store(raw)
    if not sym or len(sym) > 12:
        raise HTTPException(400, f"not a symbol: {raw!r}")
    return sym


@app.get("/healthz", response_class=PlainTextResponse)
def healthz() -> str:
    return "ok\n"


@app.get("/api/status")
def status():
    now = pd.Timestamp.now(tz="UTC")
    session = clock.session(now)
    problem = tasty.problem()
    feed_label = ""
    if tasty.connected():
        from alphasurface.collector.feed import feed_label as label

        feed_label = label()
    return ok(
        {
            "now": now,
            "market": {
                "open": clock.is_open(now),
                "session": list(session) if session else None,
                "next_open": clock.next_open(now),
            },
            "tastytrade": {
                "configured": data.config.tastytrade.ready,
                "connected": tasty.connected(),
                "problem": problem,
                "feed": feed_label,
            },
            "chain_source": data.source(),
            "universe": data.option_names() or data.config.scan_universe(),
            "instruments": data.instrument_symbols(),
        }
    )


def _row(sym: str, m: pd.DataFrame, quotes: dict, tenor: int = 30) -> dict:
    """One name's readings at a tenor (7, 30 or 90 days) from its stored metrics, closes and
    term structure. At 30 days IV is tastytrade's IVx; at 7 and 90 it is read off the per-expiry
    curve (total variance between listed expiries), and IV rank stays the 30-day 52-week rank,
    the only year-long one."""
    tsym = to_tasty(sym)
    mrow = (
        m[m["symbol"] == tsym].iloc[0].to_dict() if not m.empty and tsym in set(m["symbol"]) else {}
    )
    asof = mrow.get("collected_at")
    iv = _float(mrow.get("ivx"))
    if math.isnan(iv):
        iv = _float(mrow.get("iv30"))
    info = {
        "iv_source": "tastytrade IVx" if iv == iv else "",
        "asof": asof,
        "iv_rank": mrow.get("iv_rank", math.nan),
        "iv_percentile": mrow.get("iv_percentile", math.nan),
    }
    hv30 = mrow.get("hv30", math.nan)
    if iv == iv and not data.fresh(asof):  # tastytrade down for days: never score old numbers
        info = {
            "iv_source": f"tastytrade IVx, stale since {pd.Timestamp(asof).date()}",
            "asof": asof,
            "iv_rank": math.nan,
            "iv_percentile": math.nan,
        }
        iv = hv30 = math.nan
    if math.isnan(iv):
        fallback = data.index_iv(sym)
        if fallback:
            iv = fallback.pop("iv")
            info |= fallback
    closes = data.closes(sym)
    q = quotes.get(sym)
    spot, spot_source = (
        (float(q["last"]), q["source"])
        if q
        else (
            (float(closes.iloc[-1]), f"close {closes.index[-1]}") if len(closes) else (math.nan, "")
        )
    )
    term, term_at = data.term(sym)
    if tenor != 30:
        today = pd.Timestamp.now(tz=NY).tz_localize(None).normalize()
        at = rc.term_points(term, today, (tenor,))[tenor] if not term.empty else math.nan
        span = rc.listed_span(term, today)
        inside = span is not None and span[0] <= tenor <= span[1]
        iv = at
        info["iv_source"] = (
            ""
            if math.isnan(at)
            else ("VIX term" if isinstance(term_at, str) else "tastytrade term")
            + (f", {tenor}-day interpolated" if inside else ", nearest expiry")
        )
    a = rc.assess(
        spot,
        iv,
        info["iv_rank"],
        closes,
        term,
        iv_percentile=info["iv_percentile"],
        tenor=tenor,
    )
    earnings = mrow.get("earnings_date")
    days = (
        (pd.Timestamp(earnings).date() - pd.Timestamp.now(tz=NY).date()).days
        if earnings is not None and not pd.isna(earnings)
        else None
    )
    return {
        "symbol": display(sym),
        "name": describe(sym),
        "spot": spot,
        "spot_source": spot_source,
        **info,
        "term_asof": term_at,
        "hv30": hv30,
        "earnings_date": earnings,
        "earnings_days": days,
        **a.as_dict(),
    }


@app.get("/api/screen")
def screen(
    symbols: str = Query("", description="comma-separated; default the option names"),
    tenor: int = Query(30, description="calendar days: 7, 30 or 90"),
):
    if tenor not in rc.TENORS:
        raise HTTPException(400, f"tenor must be one of {sorted(rc.TENORS)}")
    wanted = [_symbol(s) for s in symbols.split(",") if s.strip()] or [
        to_store(s) for s in (data.option_names() or data.config.scan_universe())
    ]
    wanted = list(dict.fromkeys(wanted))[:40]
    m = data.metrics(tuple(wanted))
    quotes = data.quotes(tuple(wanted))
    rows = []
    for sym in wanted:
        try:
            rows.append(_row(sym, m, quotes, tenor))
        except Exception:
            log.warning("screen row for %s failed", sym, exc_info=True)
            rows.append({"symbol": display(sym), "error": "unavailable"})
    return ok(
        {
            "asof": pd.Timestamp.now(tz="UTC"),
            "tenor": tenor,
            "sessions": rc.TENORS[tenor][0],
            "term_days": [tenor, rc.TENORS[tenor][1]],
            "rows": rows,
            "thresholds": _thresholds(),
        }
    )


def _thresholds() -> dict:
    return {
        "iv_rank": rc.IV_RANK,
        "vrp_ratio": rc.VRP_RATIO,
        "breach": rc.BREACH,
        "term_pts": rc.TERM_PTS,
        "priced_breach": rc.PRICED_BREACH,
        "smile_pts": rc.SMILE_PTS,
        "neighbor_pts": rc.NEIGHBOR_PTS,
    }


@app.get("/api/symbol/{symbol}")
def symbol(symbol: str):
    sym = _symbol(symbol)
    m = data.metrics((sym,))
    row = _row(sym, m, data.quotes((sym,)))
    today = pd.Timestamp.now(tz=NY).tz_localize(None).normalize()
    term, _ = data.term(sym)
    prior, prior_at = data.term(sym, 7)
    table = rc.term_table(term, row["spot"], today)
    if not prior.empty:
        before = prior.drop_duplicates("expiry").set_index("expiry")["iv"]
        table["iv_prior"] = table["expiry"].map(before)
    closes = data.closes(sym)
    iv = data.iv_history(sym)
    history = pd.DataFrame({"close": closes})
    history["rv"] = rc.rolling_vol(history["close"], rc.HORIZON) / 100
    history = history.join(iv.rename("iv"), how="left").tail(504)
    history.index.name = "date"
    mrow = m.iloc[0].to_dict() if not m.empty else {}
    return ok(
        {
            **row,
            "metrics": {
                k: mrow.get(k)
                for k in (
                    "ivx",
                    "iv30",
                    "hv30",
                    "hv60",
                    "hv90",
                    "iv_rank_source",
                    "liquidity_rating",
                    "beta",
                    "corr_spy_3m",
                )
            },
            "term": table,
            "term_prior_asof": prior_at,
            "vrp_percentile": rc.vrp_percentile(iv, closes),
            "history": history.reset_index(),
            "thresholds": _thresholds(),
        }
    )


@app.get("/api/history/{symbol}")
def history(symbol: str):
    """Every stored daily bar of one name on one schema: date, open, high, low, close, volume,
    with 30-day implied vol and 21-session realized vol beside them where they exist."""
    sym = _symbol(symbol)
    bars = data.bars(sym)
    if bars.empty:
        raise HTTPException(404, f"no stored history for {sym}")
    rows = bars.copy()
    rows["rv"] = rc.rolling_vol(rows["close"], rc.HORIZON) / 100
    rows = rows.join(data.iv_history(sym).rename("iv"), how="left")
    rows.index.name = "date"
    return ok(
        {
            "symbol": sym,
            "name": describe(sym),
            "interval": "1d",
            "count": len(rows),
            "first": rows.index[0],
            "last": rows.index[-1],
            "rows": rows.reset_index(),
        }
    )


# --- One name's archive (the Charts page) ---------------------------------------------------------

CONTRACT = re.compile(r"^[A-Za-z0-9./:_-]{1,40}$")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HHMM = re.compile(r"^\d{2}:\d{2}$")


def _archived(raw: str) -> str:
    """A name as the archive routes take it: a futures root's slash travels as an underscore
    (_ES for /ES, as the store spells its folders), since a slash cannot sit in one path part."""
    return _symbol(raw.replace("_", "/"))


def _match(pattern: re.Pattern, value: str, what: str) -> str:
    if value and not pattern.match(value):
        raise HTTPException(400, f"not a {what}: {value!r}")
    return value


@app.get("/api/archive/{symbol}")
def archive_catalog(symbol: str):
    """What the store holds for one name, dataset by dataset: how far back and how much."""
    return ok(archive.catalog(data.config, _archived(symbol)))


@app.get("/api/archive/{symbol}/candles")
def archive_candles(
    symbol: str,
    interval: str = "1d",
    contract: str = "",
    start: str = "",
    end: str = "",
):
    """Bars of the name, or of one option or futures contract (its streamer symbol)."""
    _match(CONTRACT, contract, "contract")
    for bound in (start, end):
        if bound:
            try:
                pd.Timestamp(bound)
            except ValueError as e:
                raise HTTPException(400, f"not a time: {bound!r}") from e
    try:
        out = archive.candles(
            data.config, _archived(symbol), interval, contract or None, start or None, end or None
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return ok(out)


@app.get("/api/archive/{symbol}/chain")
def archive_chain(
    symbol: str, date: str = "", expiry: str = "", source: str = "candles", minute: str = ""
):
    """One day's chain for one expiry from the option candles, the close snapshot or the
    recorder's minute rows."""
    if source not in ("candles", "snapshot", "minute"):
        raise HTTPException(400, "source must be candles, snapshot or minute")
    _match(DAY, date, "date")
    _match(DAY, expiry, "date")
    _match(HHMM, minute, "time")
    return ok(
        archive.chain(
            data.config, _archived(symbol), date or None, expiry or None, source, minute or None
        )
    )


@app.get("/api/archive/{symbol}/vol")
def archive_vol(symbol: str, term_date: str = ""):
    """The name's implied and realized vol by day, tastytrade's nightly metrics, and one
    night's per-expiry implied vol."""
    _match(DAY, term_date, "date")
    return ok(archive.vol(data.config, _archived(symbol), term_date or None))


@app.get("/api/archive/{symbol}/minutes")
def archive_minutes(symbol: str, date: str = Query(...), contract: str = Query(...)):
    """One contract's minute rows on one session."""
    _match(DAY, date, "date")
    _match(CONTRACT, contract, "contract")
    return ok(archive.minutes(data.config, _archived(symbol), date, contract))


@app.get("/api/symbol/{symbol}/expiries")
def symbol_expiries(symbol: str):
    sym = _symbol(symbol)
    today = pd.Timestamp.now(tz=NY).date()
    listed = data.expiries(sym)
    return ok(
        {
            "symbol": display(sym),
            "source": data.source(),
            "expiries": [
                {"expiry": e, "dte": (pd.Timestamp(e).date() - today).days} for e in listed
            ],
        }
    )


@app.get("/api/symbol/{symbol}/chain")
def symbol_chain(symbol: str, expiry: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$")):
    sym = _symbol(symbol)
    frame, src, stored = data.chain(sym, expiry)
    if frame.empty:
        raise HTTPException(404, f"no quotes for {display(sym)} {expiry} from {src} or the store")
    when = pd.to_datetime(frame["ts"], utc=True).max()
    settlement = "PM"
    if "settlement" in frame and frame["settlement"].notna().any():
        settlement = str(frame["settlement"].dropna().iloc[0])
    r, rate_source = data.rate()
    rv = rc.realized(data.closes(sym))
    contracts, summary = rc.flag_contracts(frame, r, when, rv, settlement)
    sides = {
        kind: contracts[contracts["kind"] == kind].drop(columns="kind").set_index("strike")
        for kind in ("call", "put")
    }
    rows = [
        {
            "strike": k,
            "call": sides["call"].loc[k].to_dict() if k in sides["call"].index else None,
            "put": sides["put"].loc[k].to_dict() if k in sides["put"].index else None,
        }
        for k in sorted(set(contracts["strike"]))
    ]
    spot = float(frame["underlying"].iloc[0])
    return ok(
        {
            "symbol": display(sym),
            "expiry": expiry,
            "dte": (pd.Timestamp(expiry).date() - when.tz_convert(NY).date()).days,
            "spot": spot,
            "source": src,
            "stored": stored,
            "asof": when,
            "coverage": frame.attrs.get("coverage"),
            "rate": r,
            "rate_source": rate_source,
            "settlement": settlement,
            "summary": summary | {"move_pct": summary["move"] / spot if spot else None},
            "rows": rows,
            "thresholds": _thresholds(),
        }
    )


@app.get("/api/collector")
def collector():
    return ok({"state": data.collector_state(), "store": data.store_stats(False)})


@app.get("/api/inventory")
def inventory():
    """Every instrument by collection profile, what is stored and what is still to collect."""
    from alphasurface.api import inventory as inv

    return ok(inv.inventory(data.config))


# --- The built dashboard ---------------------------------------------------------------------


@app.get("/{path:path}", include_in_schema=False)
def web(path: str):
    """Files from web/dist, and index.html for any other path so the client router owns it."""
    if path.startswith("api/"):
        raise HTTPException(404, "no such route")
    target = (WEB / path).resolve()
    if path and target.is_file() and WEB.resolve() in target.parents:
        return FileResponse(target)
    index = WEB / "index.html"
    if not index.exists():
        return PlainTextResponse("The dashboard is not built: run make web.", status_code=503)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


def main() -> None:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description="Alpha Surface API and dashboard.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    uvicorn.run("alphasurface.api.app:app", host=args.host, port=args.port, reload=args.reload)


if __name__ == "__main__":
    main()

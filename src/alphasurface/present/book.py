"""Position books, one per signed-in user, saved to data/portfolios.json.

A position comes in three ways: added by hand, imported from the connected tastytrade account
(read-only), or loaded from a CSV. Each is stored as a row of derive.portfolio.BOOK columns, the
file written whole through a temp file and a rename under an exclusive lock, as watchlists are.
An import keeps instruments, quantities and prices only: the account number that comes back with
each tastytrade position is dropped here and never stored.
"""

from __future__ import annotations

import fcntl
import io
import json
import math
import re
import uuid
from pathlib import Path
from typing import Any

import pandas as pd

from alphasurface.config import Config
from alphasurface.derive import portfolio as pf

MAX = 500
TEXT = {"id", "kind", "symbol", "expiry", "right", "maturity", "contract", "source"}
# Header spellings a broker export might use, lower-cased, to BOOK columns.
ALIASES = {
    "type": "kind",
    "instrument": "kind",
    "instrument type": "kind",
    "asset": "kind",
    "ticker": "symbol",
    "underlying": "symbol",
    "underlying symbol": "symbol",
    "quantity": "qty",
    "shares": "qty",
    "contracts": "qty",
    "face": "qty",
    "exp date": "expiry",
    "expiration": "expiry",
    "expiration date": "expiry",
    "strike price": "strike",
    "call/put": "right",
    "put/call": "right",
    "option type": "right",
    "avg price": "cost",
    "average price": "cost",
    "trade price": "cost",
    "cost basis": "cost",
    "price": "mark",
    "last": "mark",
    "mark price": "mark",
    "yield": "ytm",
    "maturity date": "maturity",
}
KIND_ALIASES = {
    "equity": "stock",
    "etf": "stock",
    "stock or etf": "stock",
    "equity option": "option",
    "future option": "future_option",
    "futures option": "future_option",
    "futures": "future",
    "fixed income": "bond",
    "bill": "bond",
    "note": "bond",
}
OCC = re.compile(r"^([A-Z0-9]{1,6})\s*(\d{6})([CP])(\d{8})$")  # AAPL  261120C00250000
STREAMER = re.compile(r"^\.([A-Z0-9]+?)(\d{6})([CP])(\d+(?:\.\d+)?)$")  # .AAPL261120C250
FUTURE_OPTION = re.compile(r"^\./?(/?[A-Z0-9]+)\s+\S+\s+(\d{6})([CP])(\d+(?:\.\d+)?)$")
FUTURE_CONTRACT = re.compile(r"^/[A-Z0-9]+[FGHJKMNQUVXZ]\d{1,2}(?::\w+)?$")

TEMPLATE = """kind,symbol,qty,expiry,strike,right,multiplier,cost,mark,coupon,maturity,ytm
stock,AAPL,100,,,,,190.50,,,,
option,SPY,-2,2026-12-18,560,put,100,4.20,,,,
future,/MES,1,,,,5,,,,,
future_option,/ES,1,2026-12-18,5600,put,50,60.25,,,,
bond,UST,50000,,,,,99.10,,0.0425,2034-11-15,
"""


def _path(config: Config) -> Path:
    return config.data_dir / "portfolios.json"


def _read(config: Config) -> dict[str, list[dict]]:
    path = _path(config)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _num(x) -> float:
    try:
        v = float(str(x).replace(",", "").replace("$", "")) if x not in (None, "") else math.nan
    except (TypeError, ValueError):
        return math.nan
    return v


def _date(x) -> str:
    if x is None or x == "" or (isinstance(x, float) and x != x):
        return ""
    try:
        return pd.Timestamp(x).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""


def _yymmdd(s: str) -> str:
    return f"20{s[:2]}-{s[2:4]}-{s[4:]}"


def parse_symbol(text: str) -> dict:
    """Fields a symbol alone implies: an OCC or streamer option symbol, a futures option, a
    futures contract month (/ESZ6), or a plain ticker."""
    s = str(text or "").strip().upper()
    if m := FUTURE_OPTION.match(s):
        future = m.group(1) if m.group(1).startswith("/") else "/" + m.group(1)
        return {
            "kind": "future_option",
            "symbol": pf.root(future),
            "expiry": _yymmdd(m.group(2)),
            "right": "call" if m.group(3) == "C" else "put",
            "strike": float(m.group(4)),
            "contract": s,
        }
    if m := OCC.match(s):
        return {
            "kind": "option",
            "symbol": m.group(1),
            "expiry": _yymmdd(m.group(2)),
            "right": "call" if m.group(3) == "C" else "put",
            "strike": int(m.group(4)) / 1000,
            "contract": s,
        }
    if m := STREAMER.match(s):
        return {
            "kind": "option",
            "symbol": m.group(1),
            "expiry": _yymmdd(m.group(2)),
            "right": "call" if m.group(3) == "C" else "put",
            "strike": float(m.group(4)),
            "contract": s,
        }
    if FUTURE_CONTRACT.match(s) or (s.startswith("/") and pf.root(s) in pf.FUTURES):
        return {"kind": "future", "symbol": pf.root(s), "contract": s if s != pf.root(s) else ""}
    return {"symbol": s.replace("/", "-") if s.endswith("/USD") else s}


def normalize(rows: list[dict]) -> tuple[pd.DataFrame, list[str]]:
    """Clean positions in BOOK columns, and a note for each row that could not be read."""
    out, problems = [], []
    for n, raw in enumerate(rows, start=1):
        r: dict[str, Any] = {k: raw.get(k) for k in pf.BOOK}
        kind = str(r["kind"] or "").strip().lower()
        kind = KIND_ALIASES.get(kind, kind)
        implied = parse_symbol(r["symbol"]) if kind != "bond" else {}
        r |= {k: v for k, v in implied.items() if k == "symbol" or not r.get(k)}
        kind = kind or implied.get("kind", "stock")
        r["kind"] = kind
        if kind not in pf.KINDS:
            problems.append(f"Row {n}: unknown kind {kind!r}.")
            continue
        r["symbol"] = str(r["symbol"] or "").strip()
        if kind != "bond":
            r["symbol"] = r["symbol"].upper()
        if kind in ("future", "future_option"):
            r["symbol"] = pf.root(r["symbol"])
        for col in ("qty", "multiplier", "strike", "cost", "mark", "coupon", "ytm"):
            r[col] = _num(r[col])
        for col in ("expiry", "maturity"):
            r[col] = _date(r[col])
        right = str(r["right"] or "").strip().lower()
        r["right"] = {"c": "call", "p": "put"}.get(right, right)
        if not (r["multiplier"] == r["multiplier"] and r["multiplier"] > 0):
            r["multiplier"] = pf.multiplier(kind, r["symbol"])
        for col in ("coupon", "ytm"):  # percent written as 4.25 means 4.25%
            if r[col] == r[col] and abs(r[col]) >= 0.25:
                r[col] /= 100
        if kind == "bond" and r["coupon"] != r["coupon"]:
            r["coupon"] = 0.0
        r["id"] = str(r["id"] or uuid.uuid4().hex[:10])
        r["contract"] = str(r["contract"] or "")
        r["source"] = str(r["source"] or "manual")
        missing = _missing(r)
        if missing:
            problems.append(f"Row {n} ({r['symbol'] or kind}): needs {missing}.")
            continue
        out.append(r)
    frame = pd.DataFrame(out, columns=pf.BOOK)
    return frame, problems


def _missing(r: dict) -> str:
    if r["qty"] != r["qty"] or r["qty"] == 0:
        return "a quantity"
    if r["kind"] != "bond" and not r["symbol"]:
        return "a symbol"
    if r["kind"] in ("option", "future_option"):
        if not r["expiry"] or not (r["strike"] == r["strike"] and r["strike"] > 0):
            return "an expiry and a strike"
        if r["right"] not in ("call", "put"):
            return "call or put"
    if r["kind"] == "bond":
        if not r["maturity"]:
            return "a maturity"
        if r["ytm"] != r["ytm"] and r["mark"] != r["mark"]:
            return "a yield or a price"
    return ""


def parse_csv(text: str) -> tuple[pd.DataFrame, list[str]]:
    """A CSV in the template's columns, or a broker export with similar headers."""
    try:
        raw = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
    except (ValueError, pd.errors.ParserError) as exc:
        return pd.DataFrame(columns=pf.BOOK), [f"Could not read the file: {exc}"]
    raw.columns = [ALIASES.get(c.strip().lower(), c.strip().lower()) for c in raw.columns]
    raw = raw.loc[:, ~raw.columns.duplicated()]
    if "symbol" not in raw:
        return pd.DataFrame(columns=pf.BOOK), ["The file needs a symbol column."]
    frame, problems = normalize(raw.to_dict("records"))
    frame["source"] = "csv"
    return frame, problems


def from_tastytrade(items: list) -> tuple[pd.DataFrame, list[str]]:
    """Positions as the tastytrade SDK returns them (CurrentPosition), as book rows."""
    rows, skipped = [], []
    for p in items:
        itype = getattr(p.instrument_type, "value", str(p.instrument_type))
        qty = _num(p.quantity) * (-1 if str(p.quantity_direction).lower() == "short" else 1)
        if not qty:
            continue
        mark = p.mark_price if getattr(p, "mark_price", None) is not None else p.close_price
        row = {
            "qty": qty,
            "multiplier": _num(p.multiplier),
            "cost": _num(p.average_open_price),
            "mark": _num(mark),
            "contract": str(p.symbol),
            "source": "tastytrade",
        }
        if itype in ("Equity", "Cryptocurrency"):
            rows.append(row | {"kind": "stock", "symbol": str(p.symbol).replace("/", "-")})
        elif itype in ("Equity Option", "Future", "Future Option"):
            implied = parse_symbol(p.symbol)
            if itype == "Future Option" and implied.get("kind") != "future_option":
                implied = {
                    "kind": "future_option",
                    "symbol": pf.root(p.underlying_symbol),
                    "expiry": _date(p.expires_at),
                }
            rows.append(row | implied | {"contract": str(p.symbol)})
        else:
            skipped.append(f"{p.symbol} ({itype}) is not a supported instrument.")
    frame, problems = normalize(rows)
    frame["source"] = "tastytrade"
    return frame, skipped + problems


def load(user: str, config: Config) -> pd.DataFrame:
    rows = _read(config).get(user) or []
    frame, _ = normalize(rows)
    return frame


def save(user: str, frame: pd.DataFrame, config: Config) -> pd.DataFrame:
    """Store the book (at most MAX positions) and return what was stored."""
    clean = frame[pf.BOOK].head(MAX).astype(object).where(frame[pf.BOOK].notna(), None)
    records = clean.to_dict("records")
    path = _path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            books = _read(config)
            books[user] = records
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(books, indent=2, default=str))
            tmp.replace(path)
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
    return load(user, config)


def append(user: str, rows: pd.DataFrame, config: Config, replace_source: str = "") -> pd.DataFrame:
    """Add positions to the user's book; replace_source first drops the rows an earlier import
    from that source left, so importing again refreshes rather than doubles."""
    book = load(user, config)
    if replace_source:
        book = book[book["source"] != replace_source]
    return save(user, pd.concat([book, rows], ignore_index=True), config)


def remove(user: str, ids: list[str], config: Config) -> pd.DataFrame:
    book = load(user, config)
    return save(user, book[~book["id"].isin(ids)], config)


def streamer_symbol(row: dict) -> str | None:
    """The DXLink symbol of an equity option: from the OCC contract when imported, else built
    from the underlying. None for anything else."""
    if row["kind"] != "option":
        return None
    contract = str(row.get("contract") or "")
    if m := OCC.match(contract.upper()):
        root, exp, cp, strike = m.group(1), m.group(2), m.group(3), int(m.group(4)) / 1000
    else:
        sym = str(row["symbol"]).lstrip("^")
        root = {"^GSPC": "SPX", "^NDX": "NDX", "^RUT": "RUT"}.get(str(row["symbol"]), sym)
        exp = pd.Timestamp(row["expiry"]).strftime("%y%m%d")
        cp, strike = ("C" if row["right"] == "call" else "P"), float(row["strike"])
    return f".{root}{exp}{cp}{strike:g}"


def sample(spots: dict[str, float], ten_year: float, today: pd.Timestamp) -> pd.DataFrame:
    """A small cross-asset book to explore the page with: stock long and short, a short put, long
    calls, naked short calls, micro futures long and short, a bond fund and a Treasury note. The
    short calls, short stock and short crude carry losses with no ceiling. Strikes are set from
    the latest prices."""

    def third_friday(months: int) -> str:
        first = (today + pd.DateOffset(months=months)).replace(day=1)
        return (first + pd.offsets.WeekOfMonth(week=2, weekday=4)).strftime("%Y-%m-%d")

    def strike(sym: str, m: float, step: float) -> float:
        return round(spots.get(sym, 100.0) * m / step) * step

    rows = [
        {"kind": "stock", "symbol": "AAPL", "qty": 200},
        {"kind": "stock", "symbol": "MSFT", "qty": 100},
        {"kind": "stock", "symbol": "XOM", "qty": 300},
        {
            "kind": "option",
            "symbol": "SPY",
            "qty": -3,
            "expiry": third_friday(1),
            "strike": strike("SPY", 0.95, 5),
            "right": "put",
        },
        {
            "kind": "option",
            "symbol": "NVDA",
            "qty": 5,
            "expiry": third_friday(2),
            "strike": strike("NVDA", 1.05, 5),
            "right": "call",
        },
        {
            "kind": "option",
            "symbol": "TSLA",
            "qty": -2,
            "expiry": third_friday(1),
            "strike": strike("TSLA", 1.10, 5),
            "right": "call",
        },
        {"kind": "stock", "symbol": "META", "qty": -50},
        {"kind": "future", "symbol": "/MES", "qty": 2},
        {"kind": "future", "symbol": "/MCL", "qty": -2},
        {"kind": "stock", "symbol": "TLT", "qty": 400},
        {
            "kind": "bond",
            "symbol": "UST",
            "qty": 100000,
            "coupon": 0.0425,
            "maturity": (today + pd.DateOffset(years=8)).strftime("%Y-11-15"),
            "ytm": ten_year if ten_year == ten_year else 0.045,
        },
    ]
    frame, _ = normalize([r | {"source": "sample"} for r in rows])
    return frame

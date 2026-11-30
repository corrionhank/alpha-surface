"""The collection universe: every instrument, its type, its group and its one collection profile,
and what each profile collects (config/universe.yaml; readable version: docs/universe.md).

    full_ticks   full chains streamed all session, one-minute rows and raw ticks
    banded_1m    one-minute rows inside a standard-deviation band, out to 60 days
    narrow_1m    a narrower band out to 30 days; first to drop if the streaming budget runs short
    index_only   index values only, no options
    futures_1m   every listed futures contract, 1m and 1d candles, nightly

Every instrument also gets underlying candles (1m to 1d), nightly market metrics, a daily
instrument metadata snapshot and a daily membership record (`every_instrument`).

Without a universe file the collector falls back to the dashboard's names, each with the close
snapshot and option candles and no recording, as before the file existed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from alphasurface.config import Config

TYPES = ("index", "etf", "stock", "future")
# The DXLink event types an option contract can stream, by the universe file's names.
FEEDS = {"quote": "Quote", "greeks": "Greeks", "trade": "Trade", "summary": "Summary"}
ALL_FEEDS = ("Quote", "Greeks", "Trade", "Summary")
SECTIONS = {"index": "Indexes and ETFs", "etf": "Indexes and ETFs", "future": "Futures"}
DEFAULT_EVERY = {
    "underlying_candles": ["1m", "5m", "15m", "30m", "1h", "1d"],
    "daily_years": 30,
    "market_metrics": "nightly",
    "instrument_metadata": "daily",
    "universe_membership": "daily",
}
# The profile a name gets without a universe file: what the collector did before it existed.
FALLBACK = {
    "description": "Close snapshot and option candles (no universe file)",
    "intraday_options": None,
    "eod_full_chain_snapshot": True,
    "option_contracts_metadata": "daily",
    "option_candles": "nightly",
}


class UniverseError(ValueError):
    """config/universe.yaml names something the collector cannot follow; the message says what."""


@dataclass(frozen=True)
class Band:
    """Strikes within std_devs of the underlying (S * exp(+-n * sigma * sqrt(T))), expiries out to
    max_dte days, and at least min_strikes_each_side strikes below and above the price."""

    std_devs: float
    max_dte: int
    min_strikes_each_side: int = 0

    @classmethod
    def read(cls, raw: dict, where: str) -> Band:
        try:
            return cls(
                float(raw["std_devs"]),
                int(raw["max_dte"]),
                int(raw.get("min_strikes_each_side", 0)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise UniverseError(f"{where}: a band needs std_devs and max_dte ({exc})") from exc


@dataclass(frozen=True)
class Profile:
    name: str
    description: str = ""
    session: tuple[str, str] | None = None  # intraday options, New York time
    all_contracts: bool = False  # intraday: every listed strike and expiry
    band: Band | None = None  # intraday: the band, when not every contract
    one_minute_rows: bool = False
    raw_ticks: bool = False
    feeds: tuple[str, ...] = (
        ALL_FEEDS  # DXLink events streamed per contract; each is a subscription
    )
    eod_snapshot: bool = False
    option_metadata: bool = False
    option_candles: bool = False
    budget_priority: str = ""
    futures: dict = field(default_factory=dict)  # futures_1m's own keys, as written
    spec: dict = field(default_factory=dict)  # the profile as written, for the glossary

    @property
    def options(self) -> bool:
        """Collects anything about option contracts."""
        return self.eod_snapshot or self.option_candles or self.records or self.option_metadata

    @property
    def records(self) -> bool:
        """Streams option contracts through the session (collector.recorder)."""
        return self.session is not None and (self.one_minute_rows or self.raw_ticks)

    @property
    def is_futures(self) -> bool:
        return bool(self.futures)

    def future_intervals(self) -> tuple[str, ...]:
        return tuple(str(i) for i in self.futures.get("candles", ["1m", "1d"]))


@dataclass(frozen=True)
class Instrument:
    symbol: str  # tastytrade spelling: SPX, AAPL, /ES
    type: str  # index | etf | stock | future
    group: str  # the key it is listed under, e.g. semiconductors
    profile: str
    section: str  # Indexes and ETFs, Stocks, Futures
    description: str = ""
    note: str = ""
    options_rank: int | None = None


@dataclass(frozen=True)
class Universe:
    instruments: list[Instrument]
    profiles: dict[str, Profile]
    every: dict = field(default_factory=lambda: dict(DEFAULT_EVERY))
    deferred: list[str] = field(default_factory=list)
    settings: dict = field(default_factory=dict)  # the file's collector block
    as_of: str = ""
    from_file: bool = True
    max_expiry_days: int | None = None  # no option data on contracts expiring later than this

    def expiry_limit(self, today) -> str | None:
        """The last expiration collected, as of a New York date; None without a limit."""
        if not self.max_expiry_days:
            return None
        import pandas as pd

        return (pd.Timestamp(today) + pd.Timedelta(days=self.max_expiry_days)).strftime("%Y-%m-%d")

    def within(self, contracts: list, today) -> list:
        """Contracts expiring no later than the limit."""
        limit = self.expiry_limit(today)
        return contracts if limit is None else [c for c in contracts if c.expiry <= limit]

    def profile(self, symbol: str) -> Profile:
        return self.profiles[self.get(symbol).profile]

    def get(self, symbol: str) -> Instrument:
        for i in self.instruments:
            if i.symbol == symbol:
                return i
        raise KeyError(symbol)

    def members(self, profile: str) -> list[Instrument]:
        return [i for i in self.instruments if i.profile == profile]

    @property
    def symbols(self) -> list[str]:
        return [i.symbol for i in self.instruments]

    @property
    def underlyings(self) -> list[str]:
        """Everything that has its own candles: every instrument but the futures roots."""
        return [i.symbol for i in self.instruments if not self.profiles[i.profile].is_futures]

    @property
    def option_names(self) -> list[str]:
        return [i.symbol for i in self.instruments if self.profiles[i.profile].options]

    @property
    def recorded(self) -> list[str]:
        return [i.symbol for i in self.instruments if self.profiles[i.profile].records]

    @property
    def futures(self) -> list[str]:
        return [i.symbol for i in self.instruments if self.profiles[i.profile].is_futures]

    def underlying_intervals(self) -> tuple[str, ...]:
        """Finest first, as the backfill works them."""
        order = {"1m": 0, "5m": 1, "15m": 2, "30m": 3, "1h": 4, "1d": 5}
        wanted = [str(i) for i in self.every.get("underlying_candles", ["1d"])]
        return tuple(sorted(dict.fromkeys(wanted), key=lambda i: order.get(i, 9)))

    def daily_years(self) -> int:
        return int(self.every.get("daily_years", 30))

    def membership(self) -> list[dict]:
        """One record per instrument, as universe_membership stores it."""
        return [
            {
                "symbol": i.symbol,
                "type": i.type,
                "section": i.section,
                "group": i.group,
                "profile": i.profile,
                "as_of": self.as_of,
            }
            for i in self.instruments
        ]


def _session(text: str, where: str) -> tuple[str, str]:
    """ "09:20-16:20 ET" -> ("09:20", "16:20")."""
    body = str(text).replace("ET", "").strip()
    try:
        start, end = (part.strip() for part in body.split("-"))
        for t in (start, end):
            hh, mm = t.split(":")
            assert 0 <= int(hh) < 24 and 0 <= int(mm) < 60
    except (ValueError, AssertionError) as exc:
        raise UniverseError(
            f"{where}: session must read like 09:20-16:20 ET, not {text!r}"
        ) from exc
    return start, end


def _flag(value) -> bool:
    """true, a schedule word (daily, nightly) or a list of intervals all mean yes."""
    if isinstance(value, str):
        return value.strip().lower() not in ("", "false", "no", "none", "off")
    return bool(value)


def profile(name: str, raw: dict) -> Profile:
    where = f"profiles.{name}"
    if not isinstance(raw, dict):
        raise UniverseError(f"{where} must be a mapping")
    intraday = raw.get("intraday_options")
    session, all_contracts, band, rows, ticks = None, False, None, False, False
    feeds = ALL_FEEDS
    if intraday:
        if not isinstance(intraday, dict):
            raise UniverseError(f"{where}.intraday_options must be a mapping or null")
        session = _session(intraday.get("session", "09:20-16:20 ET"), where)
        contracts = intraday.get("contracts")
        if isinstance(contracts, dict):
            if contracts.get("band") != "std_dev":
                raise UniverseError(f"{where}: only band: std_dev is supported")
            band = Band.read(contracts, where)
        elif isinstance(contracts, str) and contracts.strip().lower().startswith("all"):
            all_contracts = True
        else:
            raise UniverseError(f"{where}: contracts must be 'all listed ...' or a std_dev band")
        rows = _flag(intraday.get("one_minute_rows", False))
        ticks = _flag(intraday.get("raw_ticks", False))
        if intraday.get("feeds") is not None:
            names = [str(f).strip().lower() for f in intraday["feeds"]]
            unknown = [f for f in names if f not in FEEDS]
            if unknown or "quote" not in names:
                raise UniverseError(f"{where}: feeds are some of {sorted(FEEDS)}, quote included")
            feeds = tuple(FEEDS[f] for f in FEEDS if f in names)
    futures = {}
    if raw.get("candles") is not None or raw.get("collection_time") is not None:
        futures = {
            k: raw[k]
            for k in (
                "session",
                "contracts",
                "candles",
                "collection_time",
                "backfill",
                "contract_metadata",
            )
            if k in raw
        }
    return Profile(
        name=name,
        description=str(raw.get("description", "")),
        session=session,
        all_contracts=all_contracts,
        band=band,
        one_minute_rows=rows,
        raw_ticks=ticks,
        feeds=feeds,
        eod_snapshot=_flag(raw.get("eod_full_chain_snapshot", False)),
        option_metadata=_flag(raw.get("option_contracts_metadata", False)),
        option_candles=_flag(raw.get("option_candles", False)),
        budget_priority=str(raw.get("budget_priority", "") or ""),
        futures=futures,
        spec=dict(raw),
    )


def _section(kind: str, prof: Profile) -> str:
    return SECTIONS.get(kind, "Stocks")


def parse(raw: dict) -> Universe:
    """The universe file, checked: every instrument once, with a type and a known profile."""
    profiles = {name: profile(name, p) for name, p in (raw.get("profiles") or {}).items()}
    groups = raw.get("instruments") or {}
    if not isinstance(groups, dict):
        raise UniverseError("instruments must map group names to lists")
    out: list[Instrument] = []
    seen: set[str] = set()
    for group, items in groups.items():
        for item in items or []:
            if not isinstance(item, dict) or not str(item.get("symbol", "")).strip():
                raise UniverseError(f"instruments.{group}: every entry needs a symbol")
            sym = str(item["symbol"]).strip().upper()
            if sym in seen:
                raise UniverseError(f"{sym} is listed twice; each instrument has one profile")
            seen.add(sym)
            name = str(item.get("profile", "")).strip()
            if name not in profiles:
                raise UniverseError(f"{sym}: unknown profile {name!r} (have {sorted(profiles)})")
            kind = str(item.get("type", "future" if sym.startswith("/") else "stock")).lower()
            if kind not in TYPES:
                raise UniverseError(f"{sym}: type must be one of {TYPES}, not {kind!r}")
            if (kind == "future") != profiles[name].is_futures:
                raise UniverseError(
                    f"{sym}: a future takes a futures profile and nothing else does"
                )
            rank = item.get("options_rank")
            out.append(
                Instrument(
                    symbol=sym,
                    type=kind,
                    group=str(group),
                    profile=name,
                    section=_section(kind, profiles[name]),
                    description=str(item.get("description", "") or ""),
                    note=str(item.get("note", "") or ""),
                    options_rank=int(rank) if rank is not None else None,
                )
            )
    every = {**DEFAULT_EVERY, **(raw.get("every_instrument") or {})}
    horizon = (raw.get("options") or {}).get("max_days_to_expiry")
    return Universe(
        instruments=out,
        profiles=profiles,
        every=every,
        deferred=[str(d) for d in raw.get("deferred") or []],
        settings=dict(raw.get("collector") or {}),
        as_of=str(raw.get("as_of", "") or ""),
        max_expiry_days=int(horizon) if horizon else None,
    )


def fallback(symbols: list[str]) -> Universe:
    prof = profile("eod_only", FALLBACK)
    return Universe(
        instruments=[
            Instrument(s, "stock", "dashboard", "eod_only", "Dashboard names") for s in symbols
        ],
        profiles={"eod_only": prof},
        from_file=False,
    )


def load(config: Config) -> Universe:
    """config/universe.yaml as Config.collection holds it, or the fallback without one."""
    raw = config.collection or {}
    if raw.get("instruments"):
        return parse(raw)
    names = [str(s).upper() for s in (config.collector or {}).get("symbols", [])]
    return fallback(names or config.scan_universe())


def settings(config: Config, uni: Universe | None = None) -> dict:
    """[collector] from config.toml with the universe file's collector block laid over it:
    schedule keys at the top, backfill and recorder as their own sections."""
    uni = uni or load(config)
    section = dict(config.collector or {})
    block = uni.settings
    section.update(block.get("schedule") or {})
    for name in ("backfill", "recorder"):
        section[name] = {**section.get(name, {}), **(block.get(name) or {})}
    return section

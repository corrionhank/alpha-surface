// The API's responses (src/alphasurface/api/app.py) and a polling fetch hook. Every number may
// be null: the API sends null for a value it does not have, never NaN.
import { useCallback, useEffect, useRef, useState } from "react";

type N = number | null;
export type Flag = "" | "rich" | "cheap";

export type Signal = {
  key: "iv_rank" | "vrp" | "move" | "term";
  label: string;
  value: N;
  points: number;
  reading: string;
};

export type Assessment = {
  iv: N;
  iv_rank: N;
  iv_percentile: N;
  rv: N;
  vrp: N;
  vrp_ratio: N;
  move: N;
  move_pct: N;
  move_1d_pct: N;
  tenor?: number;
  sessions?: number;
  term_days?: [number, number];
  breach: N;
  iv_front: N;
  iv_back: N;
  term_slope: N;
  term_shape: string; // flat, inverted or upward; empty without a slope
  signals: Signal[];
  score: number;
  verdict: string;
  known: number;
};

export type ScreenRow = Assessment & {
  symbol: string;
  name: string;
  spot: N;
  spot_source: string;
  iv_source: string;
  asof: string | null;
  term_asof: string | null;
  hv30: N;
  earnings_date: string | null;
  earnings_days: N;
  error?: string;
};

export type Thresholds = {
  iv_rank: [number, number];
  vrp_ratio: [number, number];
  breach: [number, number];
  term_pts: [number, number];
  priced_breach: number;
  smile_pts: number;
  neighbor_pts: number;
};

export type Screen = { asof: string; tenor: number; sessions: number; term_days: [number, number]; rows: ScreenRow[]; thresholds: Thresholds };

export type TermRow = {
  expiry: string;
  dte: number;
  iv: number;
  move: N;
  move_pct: N;
  curve_iv: N;
  vs_curve: N;
  flag: Flag;
  iv_prior?: N;
};

export type HistoryRow = { date: string; close: N; rv: N; iv: N };

export type SymbolDetail = ScreenRow & {
  metrics: Record<string, number | string | null>;
  term: TermRow[];
  term_prior_asof: string | null;
  vrp_percentile: N;
  history: HistoryRow[];
  thresholds: Thresholds;
};

export type Side = {
  otm: boolean;
  bid: N;
  ask: N;
  mark: N;
  volume: N;
  open_interest: N;
  iv: N;
  iv_bid: N;
  iv_ask: N;
  delta: N;
  fit_iv: N;
  vs_smile: N;
  vs_rv: N;
  flag: Flag;
};

export type Chain = {
  symbol: string;
  expiry: string;
  dte: number;
  spot: number;
  source: string;
  stored: boolean;
  asof: string;
  coverage: N;
  rate: number;
  rate_source: string;
  settlement: string;
  summary: {
    forward: number;
    tenor: number;
    atm_iv: N;
    straddle_strike: N;
    straddle: N;
    move: N;
    move_pct: N;
    rv: N;
    fitted: boolean;
    rich: number;
    cheap: number;
  };
  rows: { strike: number; call: Side | null; put: Side | null }[];
  thresholds: Thresholds;
};

export type Expiries = { symbol: string; source: string; expiries: { expiry: string; dte: number }[] };

export type Status = {
  now: string;
  market: { open: boolean; session: [string, string] | null; next_open: string | null };
  tastytrade: { configured: boolean; connected: boolean; problem: string; feed: string };
  chain_source: string;
  universe: string[];
  instruments?: string[];
};

export type Task = { at: string; date: string; ok: boolean; detail: string; seconds: number };
export type JobView = {
  key: string;
  status: string;
  through: string;
  rows: number;
  contracts: number;
  error: string;
  updated: string;
};

export type Collector = {
  state: {
    error?: string;
    settings?: {
      schedule: {
        subscriptions_per_minute: number;
        rest_per_minute: number;
        backfill_in_session: boolean;
        metrics_minutes: number;
        metrics_at: string;
        eod_at: string;
        futures_at: string;
        chunk_contracts: number;
      };
      backfill: { batch: number; contracts_per_day: number; underlying_years: number; expired_months: number };
      universe?: number;
      option_names?: number;
    };
    service: {
      started?: string;
      heartbeat?: string;
      activity?: string;
      problem?: string;
      budgets?: Record<string, number>;
    };
    tasks: Record<string, Task>;
    probe: { at?: string; served?: boolean; symbol?: string; expiry?: string; detail?: string };
    cap: { day?: string; used?: number };
    planned: string;
    summary: { jobs: number; by_kind: Record<string, Record<string, number>>; rows: number; contracts: number };
    symbols: Record<string, { jobs: number; finished: number; rows: number; through: string }>;
    recent: JobView[];
    failed: { key: string; error: string; attempts: number }[];
    recorder?: RecorderView;
    day?: DaySchedule | Record<string, never>;
    disk?: Disk;
    jobs?: JobGroup[];
    eod_walk?: { date?: string; next?: number; contracts?: number; done?: number; rows?: number; held_by_recorder?: number; started?: string; finished?: string };
  };
  store: { table: string; files: number; bytes: number; rows?: number; first?: string; last?: string; symbols?: number }[];
};

export type DaySchedule = {
  date: string;
  today: boolean;
  day_start: string;
  day_end: string;
  open: string;
  close: string;
  ramp: string | null;
  record_start: string | null;
  record_end: string | null;
  eod: string | null;
  metrics: string;
  futures: string | null;
  plan: string;
  backfill: [string, string][];
  collector_off: [string, string];
};
export type Disk = { total?: number; used?: number; free?: number };
export type JobGroup = { label: string; jobs: number; done: number; pending: number; retrying: number; failed: number; contracts: number };

export type InvStatus = "collected" | "partial" | "pending" | "short" | "unserved" | "failed" | "kept" | "na";
export type InvCell = { status: InvStatus; label: string; detail: string; rows?: number; first?: string; last?: string };
export type InvInstrument = {
  symbol: string;
  type: string;
  group: string;
  section: string;
  profile: string;
  description: string;
  note: string;
  options_rank: number | null;
  cells: Record<string, InvCell>;
};
export type InvProfile = { name: string; description: string; collects: string[]; budget_priority: string; members: string[] };
export type RecorderPlan = {
  for: string;
  at: string;
  listed: number;
  tiers: Record<string, number>;
  iv_source: Record<string, number>;
  no_price: string[];
  event: { capacity: number; used: number; held: number; by_tier: Record<string, number>; short: Record<string, number>; ramp_minutes: number };
  symbol: { capacity: number; used: number; held: number; by_tier: Record<string, number>; short: Record<string, number>; ramp_minutes: number };
};
export type RecorderSession = {
  date?: string;
  window?: { ramp: string; start: string; end: string; eod: string };
  count?: string;
  capacity?: number;
  held?: number;
  rows?: number;
  ticks?: number;
  minutes?: number;
  events?: Record<string, number>;
  tiers?: Record<string, { wanted: number; held: number; short: number }>;
  connections?: { symbols: number; used: number; capacity: number; aggregation: number | null; up: boolean; dead: boolean; error: string }[];
  errors?: string[];
  eod?: { at: string; rows: number };
  complete?: boolean;
  last_minute?: string;
  quoted?: number;
  solved?: number;
  additions?: unknown[];
};
export type RecorderView = {
  service: { activity?: string; heartbeat?: string; problem?: string; started?: string };
  settings: { sessions?: number; subscriptions_per_session?: number; count?: string; changes_per_minute?: number; reserve?: number; capacity?: number };
  session: RecorderSession;
  days: { date: string; held: number; rows: number; ticks: number; minutes: number; complete?: boolean; eod_rows?: number | null; errors?: number; quoted?: number }[];
  plan: RecorderPlan | null;
};
export type Inventory = {
  as_of: string;
  from_file: boolean;
  counts: {
    instruments: number;
    by_section: Record<string, number>;
    by_profile: Record<string, number>;
    option_names: number;
    listed_contracts: number | null;
    futures_contracts: number | null;
  };
  every_instrument: string[];
  deferred: string[];
  profiles: InvProfile[];
  datasets: { key: string; label: string; detail: string }[];
  statuses: Record<string, Partial<Record<InvStatus, number>>>;
  instruments: InvInstrument[];
  recorder: RecorderView;
  former: { symbol: string; rows: number; first: string; last: string }[];
  sizes: Record<string, { files: number; bytes: number }>;
  spans: Span[];
  span_datasets: { key: string; label: string; group: string }[];
  greek_sources: GreekSource[];
  tables?: Collector["store"];
  disk: Disk;
  generated: string;
};
export type GreekSource = { key: string; what: string; where: string; first?: string; last?: string; rows?: number; symbols?: number; names?: number };
export type Span = { symbol: string; dataset: string; first: string; last: string; rows: number | null; contracts: number | null; days: number | null };

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  const r = await fetch(path, { signal, headers: { Accept: "application/json" } });
  if (!r.ok) {
    let detail = `${r.status} ${r.statusText}`;
    try {
      const body = await r.json();
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* not JSON: keep the status line */
    }
    throw new ApiError(detail, r.status);
  }
  return (await r.json()) as T;
}

export type Loaded<T> = { data?: T; error?: string; loading: boolean; reload: () => void };

/**
 * Fetch `path` (null: nothing) and refetch every `every` ms while the tab is visible. A refetch
 * keeps the previous data on screen until the new answer lands; a new path starts empty.
 */
export type BarRow = { date: string; open: N; high: N; low: N; close: N; volume: N; rv: N; iv: N };
export type History = { symbol: string; name: string; interval: string; count: number; first: string; last: string; rows: BarRow[] };

export function useApi<T>(path: string | null, every = 0): Loaded<T> {
  const [state, setState] = useState<{ path: string | null; data?: T; error?: string; loading: boolean }>({
    path,
    loading: path !== null,
  });
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  const current = useRef(path);
  current.current = path;

  useEffect(() => {
    if (path === null) return;
    const ctl = new AbortController();
    setState((s) => (s.path === path ? { ...s, loading: true } : { path, loading: true }));
    get<T>(path, ctl.signal)
      .then((data) => current.current === path && setState({ path, data, loading: false }))
      .catch((e: unknown) => {
        if (ctl.signal.aborted || current.current !== path) return;
        setState((s) => ({ ...s, path, loading: false, error: e instanceof Error ? e.message : String(e) }));
      });
    return () => ctl.abort();
  }, [path, tick]);

  useEffect(() => {
    if (!every || path === null) return;
    const id = setInterval(() => {
      if (document.visibilityState === "visible") reload();
    }, every);
    return () => clearInterval(id);
  }, [every, path, reload]);

  const same = state.path === path;
  return { data: same ? state.data : undefined, error: same ? state.error : undefined, loading: state.loading || !same, reload };
}

// --- One name's archive (/api/archive) ------------------------------------------------------------

export type ArchiveSpan = { interval: string; rows: number; first: string; last: string; contracts?: number; iv_rows?: number };
export type ArchiveReach = { days: number; rows: number; first: string; last: string };
export type ArchiveCatalog = {
  symbol: string;
  name: string;
  profile: string | null;
  prices: ArchiveSpan[];
  iv: ArchiveSpan[];
  options: ArchiveSpan[];
  expiries: { expiry: string; contracts: number; first: string; last: string; rows_1d?: number; rows_1m?: number }[];
  futures: { symbol: string; expiry: string | null; first: string; last: string; rows_1d?: number; rows_1m?: number }[];
  snapshots: ArchiveReach | null;
  minutes: ArchiveReach | null;
  minute_days: string[];
  metrics: ArchiveReach | null;
  term: ArchiveReach | null;
  empty: boolean;
};
export type ArchiveBar = { t: string; o: N; h: N; l: N; c: N; v: N; vwap: N; iv: N; oi: N };
export type ArchiveCandles = {
  symbol: string;
  interval: string;
  contract: string | null;
  rows: ArchiveBar[];
  truncated: boolean;
  expiry?: string;
  strike?: number;
  kind?: string;
};
export type ChainSide = {
  symbol?: string;
  close?: N;
  volume?: N;
  vwap?: N;
  iv?: N;
  oi?: N;
  bid?: N;
  ask?: N;
  last?: N;
  delta?: N;
  gamma?: N;
  theta?: N;
  vega?: N;
  rho?: N;
};
export type ArchiveChain = {
  symbol: string;
  date: string | null;
  source: "candles" | "snapshot" | "minute";
  dates: { candles: string[]; snapshot: string[]; minute: string[] };
  expiries: { expiry: string; dte: number; contracts: number }[];
  expiry: string | null;
  spot: N;
  minute?: string;
  rows: { strike: number; call: ChainSide | null; put: ChainSide | null }[];
};
export type ArchiveVol = {
  symbol: string;
  rows: { date: string; iv?: N; rv?: N; ivx?: N; iv_rank?: N; iv_percentile?: N; hv30?: N }[];
  term: { dates: string[]; date: string | null; points: { expiry: string; dte: number; iv: N }[] };
};
export type ArchiveMinutes = {
  symbol: string;
  date: string;
  contract: string;
  rows: { ts: string; bid: N; ask: N; bid_size: N; ask_size: N; iv: N; delta: N; gamma: N; theta: N; vega: N; rho: N; oi: N; spot: N; greeks_from: string | null }[];
};

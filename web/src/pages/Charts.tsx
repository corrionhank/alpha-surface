// Charts: one name's whole archive, organized. A sidebar lists everything the store holds for the
// name, with how far back each goes; the main pane shows one of them:
//   prices    candles at any stored interval. A strip under the chart holds the whole history:
//             drag its box to move through it, drag the edges to widen or narrow; presets,
//             earlier and later, and a date to jump to do the same. The daily view compares up
//             to three more names from the start of the window.
//   vol       the name's implied vol against realized, tastytrade's IVx, IV rank and percentile,
//             and one night's implied vol by expiration
//   chain     one day's chain for one expiration, from the daily option candles, the close
//             snapshot or the recorder's minute rows; a contract opens its own history
//   contract  one option contract: its candles, implied vol and open interest, its minute rows
// A name the collector does not follow still charts: its daily bars come from Yahoo through the
// store. The view lives in the query string (s, v, i, a, b, c, d, e, src, m), so it can be linked.
import { type FormEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";

import {
  type ArchiveBar,
  type ArchiveCandles,
  type ArchiveCatalog,
  type ArchiveChain,
  type ArchiveMinutes,
  type ArchiveVol,
  type ChainSide,
  type History,
  useApi,
} from "../api";
import { Chart, type Ohlc, type Series } from "../components/Chart";
import { Navigator } from "../components/Navigator";
import { Notice, Panel, Stat } from "../components/ui";
import { NA, compact, num, pct, signedPct } from "../format";
import { Link, setQueries } from "../router";

const NY = "America/New_York";
const DAY = 86400e3;
// One color per compared name, checked on every pair (lines cross). Four is the most that pass.
const COLORS = ["var(--accent)", "var(--series-2)", "var(--series-3)", "var(--series-4)"];
const VALID = /^[A-Z0-9.^/=-]{1,12}$/;
const INTERVAL_TEXT: Record<string, string> = { "1d": "Daily", "1h": "Hourly", "30m": "30-minute", "15m": "15-minute", "5m": "5-minute", "1m": "1-minute" };
const CANDLES_UNDER = 220; // bars in the window below which the chart draws candlesticks
const VIEWS = ["prices", "vol", "chain", "contract"] as const;
type View = (typeof VIEWS)[number];

const fmtDay = new Intl.DateTimeFormat("en-US", { timeZone: NY, month: "short", day: "numeric", year: "numeric" });
const fmtShort = new Intl.DateTimeFormat("en-US", { timeZone: NY, month: "short", day: "numeric" });
const fmtMonth = new Intl.DateTimeFormat("en-US", { timeZone: NY, month: "short" });
const fmtYear = new Intl.DateTimeFormat("en-US", { timeZone: NY, year: "numeric" });
const fmtTime = new Intl.DateTimeFormat("en-GB", { timeZone: NY, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const fmtTitle = new Intl.DateTimeFormat("en-US", { timeZone: NY, weekday: "short", month: "short", day: "numeric", year: "numeric" });
const fmtIso = new Intl.DateTimeFormat("en-CA", { timeZone: NY });
const nyDate = (t: number) => fmtIso.format(t);
const dayOf = (iso: string) => Date.parse(`${iso.slice(0, 10)}T12:00:00Z`);
/** A name in an archive path: a futures root's slash goes as an underscore (_ES for /ES). */
const part = (sym: string) => encodeURIComponent(sym.replace(/\//g, "_"));
const reach = (first?: string | null, last?: string | null) => (first && last ? `${fmtDay.format(Date.parse(first))} to ${fmtDay.format(Date.parse(last))}` : NA);

type Bar = ArchiveBar & { ms: number };

// --- Small pieces ----------------------------------------------------------------------------------

function parseSlots(raw: string | null): string[] {
  const slots = (raw ?? "SPY")
    .split(",")
    .slice(0, COLORS.length)
    .map((s) => s.trim().toUpperCase())
    .map((s) => (VALID.test(s) ? s : ""));
  while (slots.length && !slots[slots.length - 1]) slots.pop();
  return slots[0] ? slots : ["SPY", ...slots.slice(1)];
}

function bars(rows: ArchiveBar[] | undefined): Bar[] {
  return (rows ?? []).map((r) => ({ ...r, ms: Date.parse(r.t) })).filter((r) => r.c !== null);
}

function fromHistory(h: History | undefined): Bar[] {
  return (h?.rows ?? [])
    .filter((r) => r.close !== null)
    .map((r) => ({ t: `${r.date}T05:00:00Z`, ms: dayOf(r.date), o: r.open, h: r.high, l: r.low, c: r.close, v: r.volume, vwap: null, iv: r.iv, oi: null }));
}

/** First index at or after t, last at or before t. */
function atOrAfter(ms: number[], t: number): number {
  let lo = 0;
  let hi = ms.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (ms[mid] < t) lo = mid + 1;
    else hi = mid;
  }
  return Math.min(lo, ms.length - 1);
}
function atOrBefore(ms: number[], t: number): number {
  let lo = 0;
  let hi = ms.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (ms[mid] <= t) lo = mid + 1;
    else hi = mid;
  }
  return Math.max(0, lo - 1);
}

function intraday(interval: string): boolean {
  return interval !== "1d";
}

/** Ticks on an ordinal axis (bar indices), at the boundaries of the unit the window's span calls
 *  for: years, quarters, months, weeks, days or hours. */
function boundaryTicks(ms: number[], i0: number, i1: number, max: number, hours: boolean): { at: number[]; text: Map<number, string> } {
  const text = new Map<number, string>();
  if (i1 <= i0 || !ms.length) return { at: [], text };
  const span = ms[i1] - ms[i0];
  const unit = span > 4 * 365 * DAY ? "year" : span > 200 * DAY ? "quarter" : span > 45 * DAY ? "month" : span > 10 * DAY ? "week" : span > 1.4 * DAY || !hours ? "day" : "hour";
  const key = (t: number) => {
    const d = nyDate(t);
    if (unit === "year") return d.slice(0, 4);
    if (unit === "quarter") return `${d.slice(0, 4)}-${Math.floor((Number(d.slice(5, 7)) - 1) / 3)}`;
    if (unit === "month") return d.slice(0, 7);
    if (unit === "week") {
      const w = new Date(`${d}T12:00:00Z`);
      return new Date(w.getTime() - ((w.getUTCDay() + 6) % 7) * DAY).toISOString().slice(0, 10);
    }
    if (unit === "day") return d;
    return `${d} ${fmtTime.format(t).slice(0, 2)}`;
  };
  const label = (t: number) => {
    if (unit === "year") return fmtYear.format(t);
    if (unit === "quarter" || unit === "month") return fmtMonth.format(t) === "Jan" ? fmtYear.format(t) : fmtMonth.format(t);
    if (unit === "hour") return fmtTime.format(t);
    return fmtShort.format(t);
  };
  const at: number[] = [];
  let prev = key(ms[i0]);
  for (let i = i0 + 1; i <= i1; i += 1) {
    const k = key(ms[i]);
    if (k !== prev) at.push(i);
    prev = k;
  }
  const every = Math.max(1, Math.ceil(at.length / max));
  const kept = at.filter((_, k) => k % every === 0);
  for (const i of kept) text.set(i, label(ms[i]));
  return { at: kept, text };
}

function stamp(t: number, hours: boolean): string {
  return hours ? `${fmtTitle.format(t)}, ${fmtTime.format(t)} ET` : fmtTitle.format(t);
}

function defaultSpan(interval: string): number {
  return { "1d": 365, "1h": 91, "30m": 30, "15m": 30, "5m": 14, "1m": 5 }[interval] ?? 365;
}

function presets(interval: string): [string, number][] {
  if (interval === "1d")
    return [
      ["1M", 31],
      ["3M", 92],
      ["6M", 183],
      ["1Y", 366],
      ["5Y", 5 * 366],
      ["10Y", 10 * 366],
    ];
  if (interval === "1h")
    return [
      ["1W", 7],
      ["1M", 31],
      ["3M", 92],
    ];
  return [
    ["1D", 1],
    ["5D", 7],
    ["1M", 31],
  ];
}

function csv(name: string, header: string[], rows: (string | number | null | undefined)[][]): void {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([`${[header.join(","), ...rows.map((r) => r.map((v) => v ?? "").join(","))].join("\n")}\n`], { type: "text/csv" }));
  a.download = name;
  a.click();
  URL.revokeObjectURL(a.href);
}

/** The window over a series of bars, from the query (a, b) or the interval's default, kept in
 *  state while the navigator moves and written back to the query once it rests. */
function useWindow(ms: number[], interval: string, query: URLSearchParams): [number, number, (a: number, b: number) => void] {
  const n = ms.length;
  const qa = query.get("a");
  const qb = query.get("b");
  const first = n ? ms[0] : 0;
  const last = n ? ms[n - 1] : 0;
  const initial = useMemo((): [number, number] => {
    if (!n) return [0, 0];
    const endT = qb ? Date.parse(qb) + (qb.length === 10 ? DAY - 1 : 0) : last;
    let b = Number.isFinite(endT) ? atOrBefore(ms, endT) : n - 1;
    const startT = qa ? Date.parse(qa) : ms[b] - defaultSpan(interval) * DAY;
    let a = Number.isFinite(startT) ? atOrAfter(ms, startT) : 0;
    if (b <= a) [a, b] = [Math.max(0, b - 1), Math.max(b, Math.min(n - 1, a + 1))];
    return [a, b];
  }, [n, first, last, qa, qb, interval]);
  const [win, setWin] = useState(initial);
  useEffect(() => setWin(initial), [initial[0], initial[1]]);
  const timer = useRef<number | undefined>(undefined);
  const set = (a: number, b: number) => {
    setWin([a, b]);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      const iso = (t: number) => (intraday(interval) ? new Date(t).toISOString().slice(0, 16) + "Z" : nyDate(t));
      setQueries({ a: iso(ms[a]), b: iso(ms[b]) });
    }, 400);
  };
  return [Math.min(win[0], Math.max(0, n - 1)), Math.min(win[1], Math.max(0, n - 1)), set];
}

// --- The price explorer ------------------------------------------------------------------------------

type Compared = { sym: string; color: string; bars: Bar[] };

function Explorer({
  title,
  series,
  interval,
  query,
  compared = [],
  ivPane = false,
  toolbar,
  csvName,
}: {
  title: string;
  series: Bar[];
  interval: string;
  query: URLSearchParams;
  compared?: Compared[];
  ivPane?: boolean;
  toolbar?: ReactNode;
  csvName: string;
}) {
  const ms = useMemo(() => series.map((b) => b.ms), [series]);
  const [a, b, setWindow] = useWindow(ms, interval, query);
  const [jump, setJump] = useState("");
  const [shown, setShown] = useState(100);
  const hours = intraday(interval);
  const n = series.length;
  const win = series.slice(a, b + 1);
  const ticks = useMemo(() => boundaryTicks(ms, a, b, 8, hours), [ms, a, b, hours]);
  const navTicks = useMemo(() => {
    const t = boundaryTicks(ms, 0, n - 1, 10, hours);
    return t.at.map((i) => ({ at: i, text: t.text.get(i) ?? "" }));
  }, [ms, n, hours]);
  const indexed = compared.length > 0 && !hours;

  const chartSeries: Series[] = useMemo(() => {
    if (!win.length) return [];
    if (indexed) {
      const pos = new Map(win.map((x, k) => [nyDate(x.ms), a + k]));
      const base = win[0].c as number;
      const own: Series = { key: title, label: title, color: COLORS[0], points: win.map((x, k) => ({ x: a + k, y: (x.c as number) / base - 1 })) };
      const others = compared.map((cmp) => {
        const rows = cmp.bars.filter((x) => pos.has(nyDate(x.ms)));
        const b0 = rows[0]?.c ?? null;
        return {
          key: cmp.sym,
          label: cmp.sym,
          color: cmp.color,
          points: b0 ? rows.map((x) => ({ x: pos.get(nyDate(x.ms)) as number, y: (x.c as number) / b0 - 1 })) : [],
        };
      });
      return [own, ...others];
    }
    if (win.length <= CANDLES_UNDER && win.every((x) => x.o !== null && x.h !== null && x.l !== null)) return [];
    return [{ key: "close", label: `${title} close`, color: "var(--accent)", area: true, points: win.map((x, k) => ({ x: a + k, y: x.c })) }];
  }, [win, a, indexed, compared, title]);
  const ohlc: Ohlc[] | undefined = !indexed && !chartSeries.length ? win.map((x, k) => ({ x: a + k, o: x.o, h: x.h, l: x.l, c: x.c })) : undefined;

  const tip = (i: number) => {
    const x = series[i];
    if (!x) return { title: "", rows: [] };
    const rows = indexed
      ? chartSeries.map((s) => ({ label: s.label, value: signedPct(s.points.find((p) => p.x === i)?.y ?? null, 2), color: s.color }))
      : [
          { label: "Open", value: num(x.o) },
          { label: "High", value: num(x.h) },
          { label: "Low", value: num(x.l) },
          { label: "Close", value: num(x.c), color: chartSeries[0]?.color },
        ];
    rows.push({ label: "Volume", value: compact(x.v) });
    if (x.iv !== null) rows.push({ label: "Implied vol", value: pct(x.iv) });
    if (x.oi !== null) rows.push({ label: "Open interest", value: compact(x.oi) });
    return { title: stamp(x.ms, hours), rows };
  };

  const shift = (dir: number) => {
    const w = b - a;
    let na = a + dir * w;
    let nb = b + dir * w;
    if (na < 0) [na, nb] = [0, w];
    if (nb > n - 1) [na, nb] = [Math.max(0, n - 1 - w), n - 1];
    setWindow(na, nb);
  };
  const preset = (days: number | null) => {
    if (days === null) return setWindow(0, n - 1);
    setWindow(atOrAfter(ms, ms[b] - days * DAY), b);
  };
  const go = (e: FormEvent) => {
    e.preventDefault();
    const t = Date.parse(`${jump}T12:00:00Z`);
    if (!Number.isFinite(t)) return;
    const c = atOrAfter(ms, t - (hours ? 12 * 3600e3 : 0));
    const w = b - a;
    const na = Math.max(0, Math.min(n - 1 - w, c - Math.round(w / 2)));
    setWindow(na, Math.min(n - 1, na + w));
  };

  if (!n) return <div className="empty">Nothing stored at this interval.</div>;
  const firstC = win[0]?.c ?? null;
  const lastC = win[win.length - 1]?.c ?? null;
  const highs = win.map((x) => x.h ?? x.c).filter((v): v is number => v !== null);
  const lows = win.map((x) => x.l ?? x.c).filter((v): v is number => v !== null);
  const vols = win.map((x) => x.v).filter((v): v is number => v !== null && v > 0);
  const newest = [...win].reverse();
  const ivs = win.some((x) => x.iv !== null);
  const ois = win.some((x) => x.oi !== null && x.oi > 0);

  return (
    <>
      <section className="panel">
        <div className="toolbar arc-toolbar">
          {toolbar}
          <div className="toolbar-group">
            <div className="seg" role="group" aria-label="Show the last stretch up to the window's end">
              {presets(interval)
                .filter(([, d]) => d * DAY < ms[n - 1] - ms[0])
                .map(([label, d]) => (
                  <button key={label} type="button" onClick={() => preset(d)}>
                    {label}
                  </button>
                ))}
              <button type="button" onClick={() => preset(null)}>
                All
              </button>
            </div>
            <div className="seg" role="group" aria-label="Move through history">
              <button type="button" onClick={() => shift(-1)} disabled={a === 0}>
                Earlier
              </button>
              <button type="button" onClick={() => shift(1)} disabled={b >= n - 1}>
                Later
              </button>
            </div>
            <form className="arc-jump" onSubmit={go}>
              <input type="date" value={jump} onChange={(e) => setJump(e.target.value)} aria-label="Go to a date" min={nyDate(ms[0])} max={nyDate(ms[n - 1])} />
              <button type="submit" className="quiet" disabled={!jump}>
                Go
              </button>
            </form>
          </div>
        </div>
        <div className="panel-body">
          <p className="arc-window">
            <strong>
              {stamp(ms[a], hours)} to {stamp(ms[b], hours)}
            </strong>
            <span className="sub-inline">
              {" "}
              {(b - a + 1).toLocaleString("en-US")} of {n.toLocaleString("en-US")} bars
            </span>
          </p>
          <Chart
            title={`${title}, ${INTERVAL_TEXT[interval] ?? interval} bars`}
            series={chartSeries}
            ohlc={ohlc}
            ticks={ticks.at}
            xPad={0.5}
            x={{ kind: "number", format: (v) => ticks.text.get(v) ?? "" }}
            y={{ format: (v, step) => (indexed ? (v === 0 ? "0%" : signedPct(v, step >= 0.01 ? 0 : 1)) : num(v, step >= 1 ? 0 : 2)) }}
            sub={{ label: indexed ? `${title} volume` : "Volume", points: win.map((x, k) => ({ x: a + k, y: x.v })), format: compact, average: 20, unit: hours ? "bar" : "session" }}
            tip={tip}
            endLabel={chartSeries.length ? (s, p) => (indexed ? `${s.key} ${signedPct(p.y)}` : num(p.y)) : undefined}
            height={indexed ? 440 : 460}
          />
          <Navigator values={series.map((x) => x.c)} from={a} to={b} onChange={setWindow} ticks={navTicks} label={(i) => stamp(ms[i], hours)} />
          {ivPane && (ivs || ois) && (
            <Chart
              title={`${title} implied vol and open interest`}
              series={ivs ? [{ key: "iv", label: "Implied vol", color: "var(--series-2)", points: win.map((x, k) => ({ x: a + k, y: x.iv })) }] : []}
              ticks={ticks.at}
              xPad={0.5}
              x={{ kind: "number", format: (v) => ticks.text.get(v) ?? "" }}
              y={{ format: (v, step) => pct(v, step >= 0.01 ? 0 : 1) }}
              sub={ois ? { label: "Open interest", points: win.map((x, k) => ({ x: a + k, y: x.oi })), format: compact } : undefined}
              tip={tip}
              height={ivs ? 260 : 140}
            />
          )}
        </div>
      </section>

      <div className="stats">
        <Stat label="Close at the window's end" value={num(lastC)} sub={stamp(ms[b], hours)} />
        <Stat
          label="Change over the window"
          value={firstC && lastC !== null ? <span className={lastC >= firstC ? "up" : "down"}>{signedPct(lastC / firstC - 1, 2)}</span> : NA}
          sub={`from ${stamp(ms[a], hours)}`}
        />
        <Stat label="High" value={num(highs.length ? Math.max(...highs) : null)} />
        <Stat label="Low" value={num(lows.length ? Math.min(...lows) : null)} />
        <Stat label="Average volume" value={compact(vols.length ? vols.reduce((s, v) => s + v, 0) / vols.length : null)} sub="a bar" />
      </div>

      <section className="panel">
        <header className="panel-head">
          <h2>Bars in the window</h2>
          <div className="panel-meta">
            <span>newest first</span>
            <button
              type="button"
              className="quiet"
              onClick={() =>
                csv(
                  `${csvName}-${interval}-${nyDate(ms[a])}-${nyDate(ms[b])}.csv`,
                  ["time", "open", "high", "low", "close", "volume", "vwap", "implied_vol", "open_interest"],
                  win.map((x) => [x.t, x.o, x.h, x.l, x.c, x.v, x.vwap, x.iv, x.oi]),
                )
              }
            >
              Download CSV
            </button>
          </div>
        </header>
        <div className="table-wrap">
          <table className="grid-table">
            <thead>
              <tr>
                <th>{hours ? "Time, New York" : "Date"}</th>
                <th className="num">Open</th>
                <th className="num">High</th>
                <th className="num">Low</th>
                <th className="num">Close</th>
                <th className="num">Change</th>
                <th className="num">Volume</th>
                {ivs && <th className="num">Implied vol</th>}
                {ois && <th className="num">Open interest</th>}
              </tr>
            </thead>
            <tbody>
              {newest.slice(0, shown).map((x, k) => {
                const prev = newest[k + 1]?.c ?? null;
                return (
                  <tr key={x.t}>
                    <td className="nowrap">{hours ? `${fmtShort.format(x.ms)}, ${fmtTime.format(x.ms)}` : fmtDay.format(x.ms)}</td>
                    <td className="num">{num(x.o)}</td>
                    <td className="num">{num(x.h)}</td>
                    <td className="num">{num(x.l)}</td>
                    <td className="num">{num(x.c)}</td>
                    <td className="num">{prev && x.c !== null ? <span className={x.c >= prev ? "up" : "down"}>{signedPct(x.c / prev - 1, 2)}</span> : NA}</td>
                    <td className="num">{compact(x.v)}</td>
                    {ivs && <td className="num">{pct(x.iv)}</td>}
                    {ois && <td className="num">{compact(x.oi)}</td>}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {newest.length > shown && (
          <div className="panel-foot">
            <button type="button" className="quiet" onClick={() => setShown((s) => s + 400)}>
              Show {Math.min(400, newest.length - shown)} more
            </button>
            <span className="sub-inline">
              {shown} of {newest.length.toLocaleString("en-US")} shown
            </span>
          </div>
        )}
      </section>
    </>
  );
}

// --- Views -----------------------------------------------------------------------------------------

function useDaily(symbols: string[]): Record<string, Bar[]> {
  const [out, setOut] = useState<Record<string, Bar[]>>({});
  const asked = useRef(new Set<string>());
  const key = symbols.join(",");
  useEffect(() => {
    for (const s of key.split(",").filter(Boolean)) {
      if (asked.current.has(s)) continue;
      asked.current.add(s);
      fetch(`/api/archive/${part(s)}/candles?interval=1d`)
        .then((r) => (r.ok ? (r.json() as Promise<ArchiveCandles>) : null))
        .then(async (c) => {
          let rows = bars(c?.rows);
          if (!rows.length) {
            const h = await fetch(`/api/history/${encodeURIComponent(s)}`).then((r) => (r.ok ? (r.json() as Promise<History>) : undefined));
            rows = fromHistory(h);
          }
          setOut((o) => ({ ...o, [s]: rows }));
        })
        .catch(() => setOut((o) => ({ ...o, [s]: [] })));
    }
  }, [key]);
  return out;
}

function PricesView({ cat, slots, query, names }: { cat: ArchiveCatalog; slots: string[]; query: URLSearchParams; names: string[] }) {
  const sym = cat.symbol;
  const futures = cat.futures.length > 0;
  const front = useMemo(() => {
    if (!futures) return null;
    const latest = cat.futures.reduce((m, f) => (f.last > m ? f.last : m), "");
    return cat.futures.filter((f) => f.last.slice(0, 10) === latest.slice(0, 10)).sort((x, y) => String(x.expiry).localeCompare(String(y.expiry)))[0]?.symbol ?? cat.futures[0].symbol;
  }, [cat, futures]);
  const contract = futures ? query.get("c") || front : null;
  const fut = cat.futures.find((f) => f.symbol === contract);
  const intervals = futures
    ? ["1d", "1m"].filter((i) => (fut as Record<string, unknown> | undefined)?.[`rows_${i}`])
    : cat.prices.map((p) => p.interval);
  const wanted = query.get("i") ?? "1d";
  const interval = intervals.includes(wanted) ? wanted : (intervals[0] ?? "1d");
  const fromStore = !cat.empty;
  const path = fromStore ? `/api/archive/${part(sym)}/candles?interval=${interval}${contract ? `&contract=${encodeURIComponent(contract)}` : ""}` : null;
  const { data, error, loading } = useApi<ArchiveCandles>(path);
  const yahoo = useApi<History>(fromStore ? null : `/api/history/${encodeURIComponent(sym)}`);
  const others = slots.slice(1).filter(Boolean);
  const daily = useDaily(interval === "1d" && !futures ? others : []);
  const [draft, setDraft] = useState("");
  const series = useMemo(() => (fromStore ? bars(data?.rows) : fromHistory(yahoo.data)), [fromStore, data, yahoo.data]);
  const compared: Compared[] = slots
    .map((s, k) => ({ s, k }))
    .filter(({ s, k }) => k > 0 && s && daily[s]?.length)
    .map(({ s, k }) => ({ sym: s, color: COLORS[k], bars: daily[s] }));

  const setSlots = (next: string[]) => {
    while (next.length > 1 && !next[next.length - 1]) next.pop();
    setQueries({ s: next.join(",") });
  };
  const add = (e: FormEvent) => {
    e.preventDefault();
    const s = draft.trim().toUpperCase();
    setDraft("");
    if (!VALID.test(s) || slots.includes(s)) return;
    const next = [...slots];
    const free = next.indexOf("", 1);
    if (free > 0) next[free] = s;
    else if (next.length < COLORS.length) next.push(s);
    setSlots(next);
  };

  const toolbar = (
    <div className="toolbar-group">
      {futures && (
        <select value={contract ?? ""} onChange={(e) => setQueries({ c: e.target.value, a: null, b: null })} aria-label="Contract">
          {cat.futures.map((f) => (
            <option key={f.symbol} value={f.symbol}>
              {f.symbol.split(":")[0]}
              {f.expiry ? `, expires ${f.expiry}` : ""}
            </option>
          ))}
        </select>
      )}
      <div className="seg" role="group" aria-label="Interval">
        {(fromStore ? intervals : ["1d"]).map((i) => {
          const span = cat.prices.find((p) => p.interval === i);
          return (
            <button key={i} type="button" aria-pressed={interval === i} title={span ? `${reach(span.first, span.last)}, ${span.rows.toLocaleString("en-US")} bars` : undefined} onClick={() => setQueries({ i: i === "1d" ? null : i, a: null, b: null })}>
              {i}
            </button>
          );
        })}
      </div>
      {interval === "1d" && !futures && (
        <div className="picks" role="group" aria-label="Names compared from the window's start">
          {slots.slice(1).map((s, k) =>
            s ? (
              <button key={s} type="button" className="pick pick-on" aria-pressed="true" title={`Stop comparing ${s}`} onClick={() => setSlots(slots.map((x, j) => (j === k + 1 ? "" : x)))}>
                <i style={{ background: COLORS[k + 1] }} aria-hidden="true" />
                {s}
                <span aria-hidden="true">×</span>
              </button>
            ) : null,
          )}
          {slots.filter(Boolean).length < COLORS.length && (
            <form className="pick-add" onSubmit={add}>
              <input value={draft} onChange={(e) => setDraft(e.target.value)} list="arc-names" placeholder="Compare with" aria-label="Compare with another name" spellCheck={false} />
            </form>
          )}
          <datalist id="arc-names">
            {names.map((s) => (
              <option key={s} value={s} />
            ))}
          </datalist>
        </div>
      )}
    </div>
  );

  if (error && !data) return <Notice tone="risk">The bars could not load: {error}</Notice>;
  if ((fromStore && !data) || (!fromStore && !yahoo.data && !yahoo.error)) return <div className="empty">{loading ? "Loading the bars." : "Loading."}</div>;
  if (!fromStore && yahoo.error) return <Notice tone="warn">Nothing is stored for {sym}, and Yahoo returned no daily bars for it: {yahoo.error}</Notice>;
  return (
    <>
      {!fromStore && (
        <Notice tone="info">
          The collector does not follow {sym}: these are Yahoo's daily bars, stored when first looked at. Add it to <code>config/universe.yaml</code> to collect it.
        </Notice>
      )}
      {data?.truncated && <Notice tone="info">More bars are stored than one answer carries; this is the newest stretch.</Notice>}
      <Explorer
        key={`${sym}|${interval}|${contract ?? ""}`}
        title={contract ? contract.split(":")[0] : sym}
        series={series}
        interval={interval}
        query={query}
        compared={compared}
        toolbar={toolbar}
        csvName={(contract ?? sym).replace(/[^A-Za-z0-9]/g, "")}
      />
    </>
  );
}

function VolView({ sym, query }: { sym: string; query: URLSearchParams }) {
  const termDate = query.get("d");
  const { data, error } = useApi<ArchiveVol>(`/api/archive/${part(sym)}/vol${termDate ? `?term_date=${termDate}` : ""}`);
  const rows = useMemo(() => (data?.rows ?? []).filter((r) => r.iv !== null || r.rv !== null || r.ivx !== null), [data]);
  const ms = useMemo(() => rows.map((r) => dayOf(r.date)), [rows]);
  const [a, b, setWindow] = useWindow(ms, "1d", query);
  const ticks = useMemo(() => boundaryTicks(ms, a, b, 8, false), [ms, a, b]);
  const navTicks = useMemo(() => {
    const t = boundaryTicks(ms, 0, ms.length - 1, 10, false);
    return t.at.map((i) => ({ at: i, text: t.text.get(i) ?? "" }));
  }, [ms]);
  if (error && !data) return <Notice tone="risk">The implied vol could not load: {error}</Notice>;
  if (!data) return <div className="empty">Loading the implied vol.</div>;
  if (!rows.length) return <div className="empty">No implied vol is stored for {sym}.</div>;
  const win = rows.slice(a, b + 1);
  const line = (key: "iv" | "rv" | "ivx" | "hv30", label: string, color: string): Series => ({ key, label, color, points: win.map((r, k) => ({ x: a + k, y: r[key] ?? null })) });
  const series = [
    line("iv", "Implied vol (the feed's, on the daily candle)", "var(--accent)"),
    line("ivx", "tastytrade IVx", "var(--series-2)"),
    line("rv", "Realized, 21 sessions", "var(--series-ref)"),
    line("hv30", "tastytrade HV30", "var(--series-3)"),
  ].filter((s) => s.points.some((p) => p.y !== null));
  const ranks = rows.filter((r) => r.iv_rank !== null && r.iv_rank !== undefined);
  const term = data.term;
  const tip = (i: number) => {
    const r = rows[i];
    return {
      title: r ? fmtTitle.format(dayOf(r.date)) : "",
      rows: series.map((s) => ({ label: s.label, value: pct(s.points.find((p) => p.x === i)?.y ?? null), color: s.color })),
    };
  };
  return (
    <>
      <section className="panel">
        <header className="panel-head">
          <h2>Implied against realized</h2>
          <div className="panel-meta">
            {fmtDay.format(ms[a])} to {fmtDay.format(ms[b])}
          </div>
        </header>
        <div className="panel-body">
          <Chart
            title={`${sym} implied and realized vol`}
            series={series}
            ticks={ticks.at}
            xPad={0.5}
            x={{ kind: "number", format: (v) => ticks.text.get(v) ?? "" }}
            y={{ format: (v, step) => pct(v, step >= 0.01 ? 0 : 1) }}
            tip={tip}
            height={400}
          />
          <Navigator values={rows.map((r) => r.iv ?? r.rv ?? null)} from={a} to={b} onChange={setWindow} ticks={navTicks} label={(i) => fmtDay.format(ms[i])} />
        </div>
      </section>
      <div className="two-col">
        <Panel title="IV rank and percentile" meta={<span>tastytrade, nightly</span>}>
          {ranks.length ? (
            <Chart
              title={`${sym} IV rank and percentile`}
              series={[
                { key: "rank", label: "IV rank", color: "var(--accent)", dots: true, points: ranks.map((r) => ({ x: dayOf(r.date), y: r.iv_rank ?? null })) },
                { key: "pctile", label: "IV percentile", color: "var(--series-2)", dots: true, points: ranks.map((r) => ({ x: dayOf(r.date), y: r.iv_percentile ?? null })) },
              ]}
              x={{ kind: "time", format: (v) => fmtShort.format(v) }}
              y={{ format: (v) => pct(v, 0) }}
              tip={(x) => {
                const r = ranks.find((q) => dayOf(q.date) === x);
                return {
                  title: fmtTitle.format(x),
                  rows: [
                    { label: "IV rank", value: pct(r?.iv_rank ?? null, 0), color: "var(--accent)" },
                    { label: "IV percentile", value: pct(r?.iv_percentile ?? null, 0), color: "var(--series-2)" },
                    { label: "IVx", value: pct(r?.ivx ?? null) },
                  ],
                };
              }}
              height={240}
            />
          ) : (
            <div className="empty">No metrics stored yet.</div>
          )}
        </Panel>
        <Panel
          title="Implied vol by expiration"
          meta={
            term.dates.length ? (
              <select value={term.date ?? ""} onChange={(e) => setQueries({ d: e.target.value })} aria-label="Night">
                {[...term.dates].reverse().map((d) => (
                  <option key={d} value={d}>
                    {fmtDay.format(dayOf(d))}
                  </option>
                ))}
              </select>
            ) : undefined
          }
        >
          {term.points.length ? (
            <Chart
              title={`${sym} implied vol by days to expiration`}
              series={[{ key: "term", label: "Implied vol", color: "var(--accent)", dots: true, points: term.points.map((p) => ({ x: p.dte, y: p.iv })) }]}
              x={{ kind: "number", format: (v) => `${Math.round(v)}d` }}
              y={{ format: (v) => pct(v, 0) }}
              tip={(x) => {
                const p = term.points.find((q) => q.dte === x);
                return { title: p ? `${p.expiry}, ${p.dte} days` : "", rows: [{ label: "Implied vol", value: pct(p?.iv ?? null), color: "var(--accent)" }] };
              }}
              height={240}
            />
          ) : (
            <div className="empty">No per-expiration implied vol stored.</div>
          )}
        </Panel>
      </div>
      <section className="panel">
        <header className="panel-head">
          <h2>By day</h2>
          <div className="panel-meta">
            <button
              type="button"
              className="quiet"
              onClick={() =>
                csv(
                  `${sym.replace(/[^A-Za-z0-9]/g, "")}-vol-${win[0].date}-${win[win.length - 1].date}.csv`,
                  ["date", "implied_vol", "realized_vol_21", "ivx", "iv_rank", "iv_percentile", "hv30"],
                  win.map((r) => [r.date, r.iv, r.rv, r.ivx, r.iv_rank, r.iv_percentile, r.hv30]),
                )
              }
            >
              Download CSV
            </button>
          </div>
        </header>
        <div className="table-wrap arc-scroll">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Date</th>
                <th className="num">Implied vol</th>
                <th className="num">Realized, 21</th>
                <th className="num">IVx</th>
                <th className="num">IV rank</th>
                <th className="num">Percentile</th>
                <th className="num">HV30</th>
              </tr>
            </thead>
            <tbody>
              {[...win].reverse().map((r) => (
                <tr key={r.date}>
                  <td className="nowrap">{fmtDay.format(dayOf(r.date))}</td>
                  <td className="num">{pct(r.iv ?? null)}</td>
                  <td className="num">{pct(r.rv ?? null)}</td>
                  <td className="num">{pct(r.ivx ?? null)}</td>
                  <td className="num">{pct(r.iv_rank ?? null, 0)}</td>
                  <td className="num">{pct(r.iv_percentile ?? null, 0)}</td>
                  <td className="num">{pct(r.hv30 ?? null)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}

const SOURCES = [
  ["candles", "Daily candles"],
  ["snapshot", "Close snapshot"],
  ["minute", "Minute rows"],
] as const;
const COLUMNS: Record<string, [keyof ChainSide, string, (v: number | null | undefined) => string][]> = {
  candles: [
    ["close", "Close", (v) => num(v ?? null)],
    ["volume", "Volume", (v) => compact(v ?? null)],
    ["iv", "IV", (v) => pct(v ?? null)],
    ["oi", "OI", (v) => compact(v ?? null)],
  ],
  snapshot: [
    ["bid", "Bid", (v) => num(v ?? null)],
    ["ask", "Ask", (v) => num(v ?? null)],
    ["volume", "Volume", (v) => compact(v ?? null)],
    ["oi", "OI", (v) => compact(v ?? null)],
  ],
  minute: [
    ["bid", "Bid", (v) => num(v ?? null)],
    ["ask", "Ask", (v) => num(v ?? null)],
    ["iv", "IV", (v) => pct(v ?? null)],
    ["delta", "Delta", (v) => num(v ?? null, 2)],
  ],
};

function ChainView({ sym, query }: { sym: string; query: URLSearchParams }) {
  const scroller = useRef<HTMLDivElement>(null);
  const source = (query.get("src") ?? "candles") as ArchiveChain["source"];
  const day = query.get("d") ?? "";
  const expiry = query.get("e") ?? "";
  const minute = query.get("m") ?? "";
  const params = new URLSearchParams({ source, ...(day ? { date: day } : {}), ...(expiry ? { expiry } : {}), ...(minute ? { minute } : {}) });
  const { data, error, loading } = useApi<ArchiveChain>(`/api/archive/${part(sym)}/chain?${params}`);
  // Open at the money: scroll the strike nearest spot to the middle of the table.
  useEffect(() => {
    const box = scroller.current;
    const row = box?.querySelector<HTMLTableRowElement>("tr.arc-atm");
    if (box && row) box.scrollTop = Math.max(0, row.offsetTop - box.clientHeight / 2);
  }, [data?.date, data?.expiry, data?.source]);
  if (error && !data) return <Notice tone="risk">The chain could not load: {error}</Notice>;
  if (!data) return <div className="empty">Loading the chain.</div>;
  const dates = data.dates[data.source];
  const at = data.date ? dates.indexOf(data.date) : -1;
  const cols = COLUMNS[data.source];
  const spot = data.spot;
  const atm = spot !== null && data.rows.length ? data.rows.reduce((best, r) => (Math.abs(r.strike - spot) < Math.abs(best.strike - spot) ? r : best)).strike : null;
  const open = (side: ChainSide | null) => side?.symbol && setQueries({ v: "contract", c: side.symbol }, true);
  const cell = (side: ChainSide | null, kind: "call" | "put", itm: boolean) =>
    cols.map(([k, , f]) => (
      <td key={`${kind}${k}`} className={`num ${itm ? "itm" : ""} ${side?.symbol ? "clickable-cell" : ""}`} onClick={() => open(side)} title={side?.symbol ? `Open ${side.symbol}'s history` : undefined}>
        {side ? f(side[k] as number | null | undefined) : ""}
      </td>
    ));
  return (
    <section className="panel" style={loading ? { opacity: 0.7 } : undefined}>
      <div className="toolbar arc-toolbar">
        <div className="toolbar-group">
          <div className="seg" role="group" aria-label="Source">
            {SOURCES.map(([k, label]) => (
              <button key={k} type="button" aria-pressed={data.source === k} disabled={!data.dates[k].length} title={!data.dates[k].length ? "Nothing stored yet" : undefined} onClick={() => setQueries({ src: k === "candles" ? null : k, d: null })}>
                {label}
              </button>
            ))}
          </div>
          <div className="seg" role="group" aria-label="Day">
            <button type="button" disabled={at <= 0} onClick={() => setQueries({ d: dates[at - 1] })}>
              Earlier
            </button>
            <select value={data.date ?? ""} onChange={(e) => setQueries({ d: e.target.value })} aria-label="Day">
              {[...dates].reverse().map((d) => (
                <option key={d} value={d}>
                  {fmtTitle.format(dayOf(d))}
                </option>
              ))}
            </select>
            <button type="button" disabled={at < 0 || at >= dates.length - 1} onClick={() => setQueries({ d: dates[at + 1] })}>
              Later
            </button>
          </div>
          {data.source === "minute" && (
            <input type="time" value={minute || data.minute || "16:00"} min="09:20" max="16:20" onChange={(e) => setQueries({ m: e.target.value })} aria-label="Minute, New York" />
          )}
          <select value={data.expiry ?? ""} onChange={(e) => setQueries({ e: e.target.value })} aria-label="Expiration">
            {data.expiries.map((x) => (
              <option key={x.expiry} value={x.expiry}>
                {x.expiry}, {x.dte} days, {x.contracts} contracts
              </option>
            ))}
          </select>
        </div>
        <span className="filters-meta">
          {data.symbol} at {num(spot)}
          {data.source === "minute" && data.minute ? `, ${data.minute} ET` : ""}
        </span>
      </div>
      {data.rows.length ? (
        <div className="table-wrap arc-scroll" ref={scroller}>
          <table className="grid-table arc-chain">
            <thead>
              <tr>
                <th colSpan={cols.length} className="arc-side-head">
                  Calls
                </th>
                <th />
                <th colSpan={cols.length} className="arc-side-head">
                  Puts
                </th>
              </tr>
              <tr>
                {[...cols].reverse().map(([k, label]) => (
                  <th key={`c${k}`} className="num">
                    {label}
                  </th>
                ))}
                <th className="num arc-strike">Strike</th>
                {cols.map(([k, label]) => (
                  <th key={`p${k}`} className="num">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.rows.map((r) => (
                <tr key={r.strike} className={r.strike === atm ? "arc-atm" : undefined}>
                  {cell(r.call, "call", spot !== null && r.strike < spot).reverse()}
                  <td className="num arc-strike">{num(r.strike, r.strike % 1 ? 1 : 0)}</td>
                  {cell(r.put, "put", spot !== null && r.strike > spot)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="empty">Nothing stored for this day and source.</div>
      )}
      <p className="sub arc-foot">
        {data.source === "candles"
          ? "Each contract's daily candle: the close, the day's volume, the feed's implied vol and open interest. A contract with no trade that day has no candle."
          : data.source === "snapshot"
            ? "The close snapshot: each contract's bid, ask, volume and open interest from 15:30 on."
            : "The recorder's row for each contract at the minute chosen or the last before it: the quote, implied vol and delta solved from the mid."}{" "}
        In-the-money cells are shaded; a click opens the contract's own history.
      </p>
    </section>
  );
}

function ContractView({ cat, contract, query }: { cat: ArchiveCatalog; contract: string; query: URLSearchParams }) {
  const sym = cat.symbol;
  const interval = query.get("i") === "1m" ? "1m" : "1d";
  const { data, error } = useApi<ArchiveCandles>(`/api/archive/${part(sym)}/candles?interval=${interval}&contract=${encodeURIComponent(contract)}`);
  const [day, setDay] = useState(cat.minute_days[cat.minute_days.length - 1] ?? "");
  const mins = useApi<ArchiveMinutes>(day ? `/api/archive/${part(sym)}/minutes?date=${day}&contract=${encodeURIComponent(contract)}` : null);
  const series = useMemo(() => bars(data?.rows), [data]);
  const what = data?.kind ? `${sym} ${data.expiry} ${num(data.strike ?? null, (data.strike ?? 0) % 1 ? 1 : 0)} ${data.kind}` : contract;
  const toolbar = (
    <div className="toolbar-group">
      <div className="seg" role="group" aria-label="Interval">
        {["1d", "1m"].map((i) => (
          <button key={i} type="button" aria-pressed={interval === i} onClick={() => setQueries({ i: i === "1d" ? null : i, a: null, b: null })}>
            {i}
          </button>
        ))}
      </div>
    </div>
  );
  return (
    <>
      <div className="arc-crumb">
        <button type="button" className="quiet" onClick={() => setQueries({ v: "chain", c: null, i: null, a: null, b: null }, true)}>
          Back to the chain
        </button>
        <h2>
          {what} <code>{contract}</code>
        </h2>
      </div>
      {error && !data ? (
        <Notice tone="risk">The contract could not load: {error}</Notice>
      ) : !data ? (
        <div className="empty">Loading the contract.</div>
      ) : !series.length ? (
        <div className="empty">No {interval === "1m" ? "1-minute" : "daily"} candles are stored for this contract: candles come from trades, and it may not have traded.</div>
      ) : (
        <Explorer key={`${contract}|${interval}`} title={contract} series={series} interval={interval} query={query} ivPane toolbar={toolbar} csvName={contract.replace(/[^A-Za-z0-9]/g, "")} />
      )}
      <Panel
        title="Minute rows"
        meta={
          cat.minute_days.length ? (
            <select value={day} onChange={(e) => setDay(e.target.value)} aria-label="Session">
              {[...cat.minute_days].reverse().map((d) => (
                <option key={d} value={d}>
                  {fmtTitle.format(dayOf(d))}
                </option>
              ))}
            </select>
          ) : (
            <span>none yet</span>
          )
        }
      >
        {!cat.minute_days.length ? (
          <div className="empty">The recorder's minute rows start with the next session: the quote, implied vol and Greeks every minute, 09:20 to 16:20.</div>
        ) : !mins.data ? (
          <div className="empty">Loading the minute rows.</div>
        ) : !mins.data.rows.length ? (
          <div className="empty">The recorder did not hold this contract that session.</div>
        ) : (
          <div className="table-wrap arc-scroll">
            <table className="grid-table">
              <thead>
                <tr>
                  <th>Minute</th>
                  <th className="num">Bid</th>
                  <th className="num">Ask</th>
                  <th className="num">IV</th>
                  <th className="num">Delta</th>
                  <th className="num">Gamma</th>
                  <th className="num">Theta</th>
                  <th className="num">Vega</th>
                  <th className="num">OI</th>
                  <th className="num">Underlying</th>
                </tr>
              </thead>
              <tbody>
                {mins.data.rows.map((r) => (
                  <tr key={r.ts}>
                    <td className="nowrap">{fmtTime.format(Date.parse(r.ts))}</td>
                    <td className="num">{num(r.bid)}</td>
                    <td className="num">{num(r.ask)}</td>
                    <td className="num">{pct(r.iv)}</td>
                    <td className="num">{num(r.delta, 3)}</td>
                    <td className="num">{num(r.gamma, 4)}</td>
                    <td className="num">{num(r.theta, 3)}</td>
                    <td className="num">{num(r.vega, 3)}</td>
                    <td className="num">{compact(r.oi)}</td>
                    <td className="num">{num(r.spot)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </>
  );
}

// --- The sidebar -----------------------------------------------------------------------------------

function Side({ cat, view, interval, source }: { cat: ArchiveCatalog; view: View; interval: string; source: string }) {
  const item = (key: string, on: boolean, title: string, sub: string, go: () => void, disabled = false) => (
    <li key={key}>
      <button type="button" className={`arc-item ${on ? "arc-item-on" : ""}`} aria-current={on ? "true" : undefined} onClick={go} disabled={disabled}>
        <span>{title}</span>
        <span className="sub">{sub}</span>
      </button>
    </li>
  );
  const optionDaily = cat.options.find((o) => o.interval === "1d");
  const optionMinute = cat.options.find((o) => o.interval === "1m");
  const ivDaily = cat.iv.find((o) => o.interval === "1d");
  return (
    <aside className="arc-side" aria-label={`What is stored for ${cat.symbol}`}>
      <h3>Prices</h3>
      <ul>
        {cat.empty && item("yahoo", view === "prices", "Daily", "Yahoo's bars, not collected", () => setQueries({ v: null }, true))}
        {cat.futures.length > 0 &&
          item("fut", view === "prices", `${cat.futures.length} contracts`, `daily and 1-minute candles`, () => setQueries({ v: null }, true))}
        {!cat.futures.length &&
          cat.prices.map((p) =>
            item(
              p.interval,
              view === "prices" && interval === p.interval,
              `${INTERVAL_TEXT[p.interval] ?? p.interval} candles`,
              `${reach(p.first, p.last)}, ${compact(p.rows)} bars`,
              () => setQueries({ v: null, i: p.interval === "1d" ? null : p.interval, a: null, b: null, c: null }, true),
            ),
          )}
      </ul>
      {(cat.iv.length > 0 || cat.metrics || cat.term) && (
        <>
          <h3>Implied vol</h3>
          <ul>
            {ivDaily && item("iv", view === "vol", "The name's, daily", `${reach(ivDaily.first, ivDaily.last)}, ${compact(ivDaily.rows)} days`, () => setQueries({ v: "vol", a: null, b: null, d: null }, true))}
            {cat.metrics && item("metrics", false, "IVx and IV rank, nightly", `${reach(cat.metrics.first, cat.metrics.last)}, ${cat.metrics.days} nights`, () => setQueries({ v: "vol", a: null, b: null }, true))}
            {cat.term && item("term", false, "By expiration, nightly", `${reach(cat.term.first, cat.term.last)}, ${cat.term.days} nights`, () => setQueries({ v: "vol", a: null, b: null }, true))}
          </ul>
        </>
      )}
      {(cat.options.length > 0 || cat.snapshots || cat.minutes) && (
        <>
          <h3>Options</h3>
          <ul>
            {optionDaily &&
              item(
                "chain",
                view === "chain" && source === "candles",
                "Chains by day",
                `${reach(optionDaily.first, optionDaily.last)}, ${compact(optionDaily.contracts)} contracts, ${cat.expiries.length} expirations`,
                () => setQueries({ v: "chain", src: null, d: null, e: null }, true),
              )}
            {optionMinute && item("m1", false, "1-minute option candles", `${reach(optionMinute.first, optionMinute.last)}, ${compact(optionMinute.contracts)} contracts; open a contract`, () => setQueries({ v: "chain", src: null }, true))}
            {item(
              "snap",
              view === "chain" && source === "snapshot",
              "Close snapshots",
              cat.snapshots ? `${reach(cat.snapshots.first, cat.snapshots.last)}, ${cat.snapshots.days} days` : "none stored",
              () => setQueries({ v: "chain", src: "snapshot", d: null, e: null }, true),
              !cat.snapshots,
            )}
            {item(
              "minutes",
              view === "chain" && source === "minute",
              "Minute rows with Greeks",
              cat.minutes ? `${reach(cat.minutes.first, cat.minutes.last)}, ${cat.minutes.days} sessions` : "from the next session",
              () => setQueries({ v: "chain", src: "minute", d: null, e: null }, true),
              !cat.minutes,
            )}
          </ul>
        </>
      )}
    </aside>
  );
}

// --- The page --------------------------------------------------------------------------------------

export function ChartsPage({ query, names }: { query: URLSearchParams; names: string[] }) {
  const slots = parseSlots(query.get("s"));
  const sym = slots[0];
  const raw = query.get("v") ?? "prices";
  const view: View = (VIEWS as readonly string[]).includes(raw) ? (raw as View) : "prices";
  const contract = query.get("c");
  const { data: cat, error, loading } = useApi<ArchiveCatalog>(`/api/archive/${part(sym)}`);
  const [draft, setDraft] = useState("");
  const open = (e: FormEvent) => {
    e.preventDefault();
    const s = draft.trim().toUpperCase();
    setDraft("");
    if (VALID.test(s)) setQueries({ s, c: null, d: null, e: null, a: null, b: null, i: null, v: view === "contract" ? "chain" : view === "prices" ? null : view }, true);
  };

  let body: ReactNode;
  if (error && !cat) body = <Notice tone="risk">The archive could not load: {error}</Notice>;
  else if (!cat) body = <div className="empty">Loading what is stored for {sym}.</div>;
  else if (view === "vol") body = <VolView key={sym} sym={cat.symbol} query={query} />;
  else if (view === "chain") body = <ChainView key={sym} sym={cat.symbol} query={query} />;
  else if (view === "contract" && contract && !cat.futures.length) body = <ContractView key={contract} cat={cat} contract={contract} query={query} />;
  else body = <PricesView key={sym} cat={cat} slots={slots} query={query} names={names} />;

  return (
    <div className="stack" style={loading && cat ? { opacity: 0.85 } : undefined}>
      <div className="page-head arc-head">
        <div>
          <h1>
            {sym}
            {cat?.name ? <span className="h1-sub"> {cat.name}</span> : null}
          </h1>
          <p className="lede">
            Everything stored for one name, from its first bar to its last: prices at every interval, its implied vol, option chains by day and each contract's history.
            {cat?.profile ? (
              <>
                {" "}
                Collected under <code>{cat.profile}</code>.
              </>
            ) : null}
          </p>
        </div>
        <form className="arc-open" onSubmit={open} role="search">
          <input value={draft} onChange={(e) => setDraft(e.target.value)} list="arc-all" placeholder="Open another name" aria-label="Open another name" spellCheck={false} />
          <datalist id="arc-all">
            {names.map((s) => (
              <option key={s} value={s} />
            ))}
          </datalist>
          <button type="submit">Open</button>
          {!sym.startsWith("/") && (
            <Link to={`/symbol/${encodeURIComponent(sym)}`} className="arc-link">
              {sym}'s vol page
            </Link>
          )}
        </form>
      </div>
      <div className="arc">
        {cat ? <Side cat={cat} view={view} interval={query.get("i") ?? "1d"} source={query.get("src") ?? "candles"} /> : <aside className="arc-side" />}
        <div className="arc-main stack">{body}</div>
      </div>
    </div>
  );
}

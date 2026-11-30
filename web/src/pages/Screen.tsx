// The vol screen: where each name's options are priced against their own year, against what the
// stock has done, and along the term. A map of the two readings that carry most of it (IV rank
// across, implied over realized up, on a log scale so 0.5x and 2x sit equally far from 1x), the
// verdicts with the readings behind them, and every reading per name in a sortable table with
// small inline marks. Every reading but IV rank is read at a tenor, 1 week, 30 days or 90 days
// (`?t=`): the tenor's IV, realized vol over as many sessions, the priced move and how often
// such moves were beaten, and the term out to the next tenor. IV rank stays tastytrade's 30-day
// 52-week rank, the only year-long one. The symbol list is the collector's option names unless
// you set your own (kept in this browser).
import { type FormEvent, type KeyboardEvent, useMemo, useState } from "react";

import { type Screen, type ScreenRow, type Signal, type Thresholds, useApi } from "../api";
import { useWidth } from "../components/Chart";
import { Dot, Meter, Notice, Panel, Verdict, pointsFlag } from "../components/ui";
import { NA, ago, num, pct, pm, pts, ratio } from "../format";
import { Link, navigate, setQuery } from "../router";

const STORE_KEY = "alphasurface.symbols";
const SYMBOL = /^[A-Z0-9.^/=-]{1,12}$/;
const READINGS: Signal["key"][] = ["iv_rank", "vrp", "move", "term"];
const READING_NAME: Record<Signal["key"], string> = { iv_rank: "IV rank", vrp: "IV against realized", move: "Expected move", term: "Term structure" };
const TENORS = [
  [7, "1 week"],
  [30, "30 days"],
  [90, "90 days"],
] as const;
type Tenor = (typeof TENORS)[number][0];
const SESSIONS: Record<Tenor, number> = { 7: 5, 30: 21, 90: 63 };
const NEXT_OUT: Record<Tenor, number> = { 7: 30, 30: 90, 90: 180 };

type SortKey = "symbol" | "iv" | "iv_rank" | "vrp_ratio" | "move_pct" | "breach" | "term_slope" | "earnings_days" | "score";

function stored(): string[] {
  try {
    const v = JSON.parse(localStorage.getItem(STORE_KEY) ?? "[]");
    return Array.isArray(v) ? v.filter((s) => typeof s === "string" && SYMBOL.test(s)) : [];
  } catch {
    return [];
  }
}

function ivLabel(source: string): string {
  if (!source) return NA;
  if (source.includes("stale")) return "stale";
  if (source.includes("nearest expiry")) return "nearest expiry";
  if (source.startsWith("tastytrade term")) return "tastytrade curve";
  if (source.startsWith("VIX term")) return "VIX curve";
  return source.startsWith("tastytrade") ? "tastytrade IVx" : source.split(" ")[0];
}

const signal = (row: ScreenRow, key: Signal["key"]) => row.signals?.find((s) => s.key === key);
const flagColor = (points: number) => (points > 0 ? "var(--rich)" : points < 0 ? "var(--cheap)" : "var(--series-ref)");

function value(row: ScreenRow, key: SortKey): number | string | null {
  if (key === "symbol") return row.symbol;
  if (key === "score") return row.known ? row.score : null;
  return row[key] ?? null;
}

/** One reading in a few words, for the verdict list. */
function short(key: Signal["key"], r: ScreenRow, tenor: Tenor): string {
  if (key === "iv_rank") return `IV rank ${pct(r.iv_rank, 0)}`;
  if (key === "vrp") return `IV ${ratio(r.vrp_ratio)} realized`;
  if (key === "move") return `${tenor}-day move beaten ${pct(r.breach, 0)} of the time`;
  return `term ${r.term_shape || "slope"} ${pts(r.term_slope)}`;
}

// --- The map ----------------------------------------------------------------------------------

type Placed = { r: ScreenRow; x: number; y: number; lx: number; ly: number; anchor: "start" | "end" | "middle" };

function RichMap({ rows, t, tenor, onPick }: { rows: ScreenRow[]; t: Thresholds; tenor: Tenor; onPick: (r: ScreenRow | null) => void }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<string | null>(null);
  const M = { top: 18, right: 22, bottom: 44, left: 54 };
  const height = 420;
  const W = width - M.left - M.right;
  const H = height - M.top - M.bottom;
  const pts_ = rows.filter((r) => r.iv_rank !== null && r.vrp_ratio !== null && r.vrp_ratio > 0);
  const ratios = pts_.map((r) => r.vrp_ratio as number);
  const lo = Math.min(0.6, ...ratios.map((v) => v * 0.9));
  const hi = Math.max(1.8, ...ratios.map((v) => v * 1.1));
  const sx = (v: number) => M.left + Math.min(1, Math.max(0, v)) * W;
  const sy = (v: number) => M.top + (1 - (Math.log(v) - Math.log(lo)) / (Math.log(hi) - Math.log(lo))) * H;
  const yTicks = [0.4, 0.5, 0.6, 0.75, 1, 1.25, 1.5, 2, 2.5, 3, 4].filter((v) => v >= lo && v <= hi);
  const [richRank, cheapRank] = t.iv_rank;
  const [richRatio, cheapRatio] = t.vrp_ratio;

  // Labels go right of the dot, else left, above or below: the first spot that overlaps no
  // label or dot already placed.
  const placed: Placed[] = useMemo(() => {
    const boxes: [number, number, number, number][] = pts_.map((r) => {
      const x = sx(r.iv_rank as number);
      const y = sy(r.vrp_ratio as number);
      return [x - 7, y - 7, x + 7, y + 7];
    });
    const out: Placed[] = [];
    const order = [...pts_].sort((a, b) => Math.abs(b.score) - Math.abs(a.score));
    for (const r of order) {
      const x = sx(r.iv_rank as number);
      const y = sy(r.vrp_ratio as number);
      const w = r.symbol.length * 7.4 + 2;
      const tries: [number, number, "start" | "end" | "middle", [number, number, number, number]][] = [
        [x + 10, y + 4, "start", [x + 9, y - 7, x + 10 + w, y + 7]],
        [x - 10, y + 4, "end", [x - 10 - w, y - 7, x - 9, y + 7]],
        [x, y - 12, "middle", [x - w / 2, y - 23, x + w / 2, y - 9]],
        [x, y + 20, "middle", [x - w / 2, y + 9, x + w / 2, y + 23]],
        [x + 7, y - 9, "start", [x + 6, y - 20, x + 7 + w, y - 6]],
        [x + 7, y + 17, "start", [x + 6, y + 6, x + 7 + w, y + 20]],
        [x - 7, y - 9, "end", [x - 7 - w, y - 20, x - 6, y - 6]],
        [x - 7, y + 17, "end", [x - 7 - w, y + 6, x - 6, y + 20]],
      ];
      const overlap = (b: [number, number, number, number]) =>
        (b[0] < M.left - 4 || b[2] > M.left + W + 4 ? 1e6 : 0) +
        boxes.reduce((a, o) => a + Math.max(0, Math.min(b[2], o[2]) - Math.max(b[0], o[0])) * Math.max(0, Math.min(b[3], o[3]) - Math.max(b[1], o[1])), 0);
      const pick = tries.reduce((best, c) => (overlap(c[3]) < overlap(best[3]) ? c : best));
      boxes.push(pick[3]);
      out.push({ r, x, y, lx: pick[0], ly: pick[1], anchor: pick[2] });
    }
    return out;
  }, [pts_.map((r) => `${r.symbol}${r.iv_rank}${r.vrp_ratio}`).join(), width, lo, hi]);

  const active = placed.find((p) => p.r.symbol === hover);
  const key = (e: KeyboardEvent, r: ScreenRow) => {
    if (e.key === "Enter") navigate(`/symbol/${encodeURIComponent(r.symbol)}`);
  };
  const missing = rows.filter((r) => !pts_.includes(r) && !r.error);

  return (
    <div className="map" ref={ref}>
      <svg width={width} height={height} role="img" aria-label="Names by IV rank and by implied over realized vol; the table view lists them">
        <rect className="map-zone-rich" x={sx(richRank)} y={M.top} width={sx(1) - sx(richRank)} height={Math.max(0, sy(richRatio) - M.top)} />
        <rect className="map-zone-cheap" x={sx(0)} y={sy(cheapRatio)} width={sx(cheapRank) - sx(0)} height={Math.max(0, M.top + H - sy(cheapRatio))} />
        {yTicks.map((v) => (
          <g key={v}>
            <line className="grid" x1={M.left} x2={M.left + W} y1={sy(v)} y2={sy(v)} />
            <text className="tick" x={M.left - 8} y={sy(v)} dy="0.32em" textAnchor="end">
              {v}x
            </text>
          </g>
        ))}
        {[0, 0.25, 0.5, 0.75, 1].map((v) => (
          <g key={v}>
            <line className="grid" x1={sx(v)} x2={sx(v)} y1={M.top} y2={M.top + H} />
            <text className="tick" x={sx(v)} y={M.top + H + 17} textAnchor={v === 0 ? "start" : v === 1 ? "end" : "middle"}>
              {pct(v, 0)}
            </text>
          </g>
        ))}
        <line className="map-one" x1={M.left} x2={M.left + W} y1={sy(1)} y2={sy(1)} />
        {[richRank, cheapRank].map((v) => (
          <line key={`r${v}`} className="map-threshold" x1={sx(v)} x2={sx(v)} y1={M.top} y2={M.top + H} />
        ))}
        {[richRatio, cheapRatio].map((v) => (
          <line key={`v${v}`} className="map-threshold" x1={M.left} x2={M.left + W} y1={sy(v)} y2={sy(v)} />
        ))}
        <text className="map-zone-label" x={sx(1) - 8} y={M.top + 14} textAnchor="end">
          rich on both
        </text>
        <text className="map-zone-label" x={sx(0) + 8} y={M.top + H - 8}>
          cheap on both
        </text>
        <text className="map-axis" x={M.left + W / 2} y={height - 6} textAnchor="middle">
          IV rank: where 30-day implied vol sits in its 52-week range
        </text>
        <text className="map-axis" transform={`translate(13 ${M.top + H / 2}) rotate(-90)`} textAnchor="middle">
          {tenor}-day implied over {SESSIONS[tenor]}-session realized vol
        </text>
        {placed.map((p) => {
          const on = hover === p.r.symbol;
          return (
            <g
              key={p.r.symbol}
              className="map-point"
              tabIndex={0}
              role="link"
              aria-label={`${p.r.symbol}: ${p.r.verdict}, IV rank ${pct(p.r.iv_rank, 0)}, IV ${ratio(p.r.vrp_ratio)} realized`}
              onPointerEnter={() => {
                setHover(p.r.symbol);
                onPick(p.r);
              }}
              onPointerLeave={() => {
                setHover(null);
                onPick(null);
              }}
              onFocus={() => {
                setHover(p.r.symbol);
                onPick(p.r);
              }}
              onBlur={() => {
                setHover(null);
                onPick(null);
              }}
              onKeyDown={(e) => key(e, p.r)}
              onClick={() => navigate(`/symbol/${encodeURIComponent(p.r.symbol)}`)}
            >
              <circle cx={p.x} cy={p.y} r={16} fill="transparent" />
              <circle cx={p.x} cy={p.y} r={on ? 8 : 6} fill={flagColor(p.r.score)} stroke="var(--surface)" strokeWidth="2" />
              <text className={`map-label ${on ? "map-label-on" : ""}`} x={p.lx} y={p.ly} textAnchor={p.anchor}>
                {p.r.symbol}
              </text>
            </g>
          );
        })}
      </svg>
      {active && (
        <div className="map-tip" style={{ left: Math.min(active.x + 16, width - 290), top: Math.max(active.y - 30, 0) }} role="status">
          <MapCard r={active.r} />
        </div>
      )}
      {missing.length > 0 && <p className="sub">Not on the map, missing IV rank or realized vol: {missing.map((r) => r.symbol).join(", ")}.</p>}
    </div>
  );
}

function MapCard({ r }: { r: ScreenRow }) {
  return (
    <div className="map-card">
      <div className="map-card-head">
        <strong>{r.symbol}</strong>
        <Verdict verdict={r.verdict} score={r.score} known={r.known} />
      </div>
      <ul>
        {READINGS.map((k) => {
          const s = signal(r, k);
          return (
            <li key={k}>
              <Dot points={s?.points ?? 0} />
              <span>{s?.reading ?? `${READING_NAME[k]}: no data`}</span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

// --- Verdicts ---------------------------------------------------------------------------------

function Verdicts({ rows, tenor }: { rows: ScreenRow[]; tenor: Tenor }) {
  const known = rows.filter((r) => r.known && !r.error);
  const groups: { title: string; sign: number; rows: ScreenRow[] }[] = [
    { title: "Priced rich", sign: 1, rows: known.filter((r) => r.score > 0).sort((a, b) => b.score - a.score) },
    { title: "Priced cheap", sign: -1, rows: known.filter((r) => r.score < 0).sort((a, b) => a.score - b.score) },
  ];
  const neither = known.filter((r) => r.score === 0);
  const none = rows.filter((r) => !r.known || r.error);
  return (
    <div className="verdicts">
      {groups.map((g) => (
        <section key={g.title} className="verdict-group">
          <h3>
            {g.title} <span className="sub-inline">{g.rows.length}</span>
          </h3>
          {g.rows.length ? (
            <ul>
              {g.rows.map((r) => {
                const sigs = r.signals ?? [];
                const why = sigs.filter((s) => Math.sign(s.points) === g.sign).map((s) => short(s.key, r, tenor));
                const against = sigs.filter((s) => Math.sign(s.points) === -g.sign).map((s) => short(s.key, r, tenor));
                return (
                  <li key={r.symbol}>
                    <Link to={`/symbol/${encodeURIComponent(r.symbol)}`} className="sym">
                      {r.symbol}
                    </Link>
                    <Verdict verdict={r.verdict} score={r.score} known={r.known} />
                    <span className="verdict-why">
                      {why.join(", ")}
                      {against.length > 0 && <span className="sub-inline">; against it: {against.join(", ")}</span>}
                    </span>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="sub">None.</p>
          )}
        </section>
      ))}
      <section className="verdict-group">
        <h3>
          Neither <span className="sub-inline">{neither.length}</span>
        </h3>
        <p className="verdict-chips">
          {neither.map((r) => (
            <Link key={r.symbol} to={`/symbol/${encodeURIComponent(r.symbol)}`} className="inv-chip">
              {r.symbol}
            </Link>
          ))}
          {!neither.length && <span className="sub-inline">None.</span>}
        </p>
        {none.length > 0 && <p className="sub">No readings yet: {none.map((r) => r.symbol).join(", ")}.</p>}
      </section>
    </div>
  );
}

// --- Table marks --------------------------------------------------------------------------------

/** Realized (hollow) to implied (filled) on one vol scale shared by every row. */
function Dumbbell({ iv, rv, lo, hi, points }: { iv: number | null; rv: number | null; lo: number; hi: number; points: number }) {
  const W = 96;
  const x = (v: number) => 4 + ((v - lo) / (hi - lo || 1)) * (W - 8);
  if (iv === null || rv === null) return <svg width={W} height={14} aria-hidden="true" />;
  return (
    <svg width={W} height={14} aria-hidden="true" className="dumbbell">
      <line x1={x(rv)} x2={x(iv)} y1={7} y2={7} stroke={flagColor(points)} strokeWidth="2" />
      <circle cx={x(rv)} cy={7} r={3.5} fill="var(--surface)" stroke="var(--series-ref)" strokeWidth="1.5" />
      <circle cx={x(iv)} cy={7} r={4} fill="var(--fg)" />
    </svg>
  );
}

/** 30-day to 90-day implied vol as a two-point line; the drop or rise is to scale across rows. */
function Slope({ slope, points }: { slope: number | null; points: number }) {
  if (slope === null) return <svg width={40} height={18} aria-hidden="true" />;
  const d = Math.max(-7, Math.min(7, slope * 100));
  return (
    <svg width={40} height={18} aria-hidden="true">
      <line x1={4} x2={36} y1={9 + d} y2={9 - d} stroke={flagColor(points)} strokeWidth="2" strokeLinecap="round" />
      <circle cx={4} cy={9 + d} r={2.5} fill={flagColor(points)} />
    </svg>
  );
}

export function ScreenPage({ query }: { query: URLSearchParams }) {
  const raw = Number(query.get("t") ?? 30);
  const tenor: Tenor = raw === 7 || raw === 90 ? raw : 30;
  const sessions = SESSIONS[tenor];
  const nextOut = NEXT_OUT[tenor];
  const [symbols, setSymbols] = useState<string[]>(stored);
  const [draft, setDraft] = useState(() => symbols.join(", "));
  const [editing, setEditing] = useState(false);
  const [sort, setSort] = useState<{ key: SortKey; dir: 1 | -1 }>({ key: "score", dir: -1 });
  const [picked, setPicked] = useState<string | null>(null);
  const path = `/api/screen?tenor=${tenor}${symbols.length ? `&symbols=${encodeURIComponent(symbols.join(","))}` : ""}`;
  const { data, error, loading } = useApi<Screen>(path, 60_000);

  const rows = useMemo(() => {
    const list = [...(data?.rows ?? [])];
    list.sort((a, b) => {
      const x = value(a, sort.key);
      const y = value(b, sort.key);
      if (x === null && y === null) return 0;
      if (x === null) return 1;
      if (y === null) return -1;
      return (x < y ? -1 : x > y ? 1 : 0) * sort.dir;
    });
    return list;
  }, [data, sort]);

  const apply = (e: FormEvent) => {
    e.preventDefault();
    const list = [...new Set(draft.toUpperCase().split(/[\s,]+/).filter((s) => SYMBOL.test(s)))].slice(0, 40);
    localStorage.setItem(STORE_KEY, JSON.stringify(list));
    setSymbols(list);
    setDraft(list.join(", "));
    setEditing(false);
  };
  const reset = () => {
    localStorage.removeItem(STORE_KEY);
    setSymbols([]);
    setDraft("");
    setEditing(false);
  };

  const t = data?.thresholds;
  const vols = rows.flatMap((r) => [r.iv, r.rv]).filter((v): v is number => v !== null && Number.isFinite(v));
  const vlo = vols.length ? Math.min(...vols) * 0.95 : 0;
  const vhi = vols.length ? Math.max(...vols) * 1.05 : 1;

  const head = (key: SortKey, label: string, title?: string, numeric = true) => (
    <th className={numeric ? "num" : undefined} aria-sort={sort.key === key ? (sort.dir > 0 ? "ascending" : "descending") : "none"} title={title}>
      <button type="button" onClick={() => setSort((s) => ({ key, dir: s.key === key ? (-s.dir as 1 | -1) : key === "symbol" ? 1 : -1 }))}>
        {label}
        {sort.key === key ? (sort.dir > 0 ? " ↑" : " ↓") : ""}
      </button>
    </th>
  );

  const mapTable = (
    <table className="grid-table">
      <thead>
        <tr>
          <th>Name</th>
          <th className="num">IV rank</th>
          <th className="num">IV over realized</th>
          <th>Verdict</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.symbol}>
            <td>{r.symbol}</td>
            <td className="num">{pct(r.iv_rank, 0)}</td>
            <td className="num">{ratio(r.vrp_ratio)}</td>
            <td>{r.known ? r.verdict : "No data"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>Vol screen</h1>
          <p className="lede">
            Where each name's options are priced: against their own year, against what the stock has done, and along the term. A statement about price, not a forecast or
            a trade.
          </p>
        </div>
      </div>

      <div className="toolbar screen-bar">
        <div className="seg" role="radiogroup" aria-label="Tenor of the readings">
          {TENORS.map(([days, label]) => (
            <button key={days} type="button" role="radio" aria-checked={tenor === days} aria-pressed={tenor === days} onClick={() => setQuery("t", days === 30 ? null : String(days))}>
              {label}
            </button>
          ))}
        </div>
        <span className="screen-names">
          {symbols.length ? `Your ${symbols.length} names` : `The collector's ${data?.rows.length ?? ""} option names`}
          <span className="sub-inline">{data ? `, updated ${ago(data.asof)}` : loading ? ", loading" : ""}</span>
        </span>
        {editing ? (
          <form className="screen-edit" onSubmit={apply}>
            <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="SPY, QQQ, NVDA" aria-label="Names to screen" spellCheck={false} autoFocus />
            <button type="submit">Screen these</button>
            <button type="button" className="quiet" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </form>
        ) : (
          <>
            <button type="button" className="quiet" onClick={() => setEditing(true)}>
              Choose names
            </button>
            {symbols.length > 0 && (
              <button type="button" className="quiet" onClick={reset}>
                Back to the option names
              </button>
            )}
          </>
        )}
      </div>

      {error && <Notice tone="risk">The screen could not load: {error}</Notice>}

      {t && rows.length > 0 && (
        <div className="screen-top">
          <Panel
            title="Rich or cheap on the two main readings"
            meta={
              <span className="legend">
                <span className="legend-item">
                  <i className="dot dot-rich" /> verdict rich
                </span>
                <span className="legend-item">
                  <i className="dot dot-cheap" /> verdict cheap
                </span>
                <span className="legend-item">
                  <i className="dot dot-none" /> neither
                </span>
              </span>
            }
            table={mapTable}
            className="map-panel"
          >
            <RichMap rows={rows} t={t} tenor={tenor} onPick={(r) => setPicked(r?.symbol ?? null)} />
          </Panel>
          <Panel title="Verdicts" meta={<span>all four readings</span>} className="verdicts-panel">
            <Verdicts rows={rows} tenor={tenor} />
          </Panel>
          <section className="how">
            <h2>How the screen reads</h2>
            <dl>
              <div>
                <dt>IV rank</dt>
                <dd>
                  Where 30-day implied vol sits in its 52-week range. Rich at {pct(t.iv_rank[0], 0)} or more, cheap at {pct(t.iv_rank[1], 0)} or less.
                  {tenor !== 30 && " It reads the same at every tenor: no year of 7 or 90-day implied vol is stored yet."}
                </dd>
              </div>
              <div>
                <dt>Implied against realized</dt>
                <dd>
                  {tenor}-day implied vol over the last {sessions} sessions' realized. Rich at {ratio(t.vrp_ratio[0])} or more, cheap at {ratio(t.vrp_ratio[1])} or less.
                </dd>
              </div>
              <div>
                <dt>Expected move</dt>
                <dd>
                  How often the last year's {sessions}-session moves beat today's priced {tenor}-day move; {pct(t.priced_breach, 0)} if fairly priced. Rich at {pct(t.breach[0], 0)} or less, cheap
                  at {pct(t.breach[1], 0)} or more.
                </dd>
              </div>
              <div>
                <dt>Term structure</dt>
                <dd>
                  {nextOut}-day implied vol minus {tenor}-day. Rich when inverted past {t.term_pts[0]} pt (the nearer tenor is bid), cheap when steeper than +{t.term_pts[1]} pts.
                </dd>
              </div>
              <div>
                <dt>Verdict</dt>
                <dd>+1 for each reading priced rich, −1 for each priced cheap: Expensive at +2 or more, Cheap at −2 or less, leaning at ±1.</dd>
              </div>
            </dl>
          </section>

        </div>
      )}

      <section className="panel" style={loading && data ? { opacity: 0.6 } : undefined}>
        <header className="panel-head">
          <h2>Every reading</h2>
          <div className="panel-meta">a row opens the name; hover a dot for its reading</div>
        </header>
        <div className="table-wrap">
          <table className="grid-table screen">
            <thead>
              <tr>
                {head("symbol", "Name", undefined, false)}
                <th className="num">Spot</th>
                {head(
                  "iv",
                  `IV ${tenor}d`,
                  tenor === 30
                    ? "30-day implied vol: tastytrade IVx, or the Cboe vol index without tastytrade"
                    : `${tenor}-day implied vol, read off the per-expiry curve in total variance between listed expiries`,
                )}
                {head(
                  "iv_rank",
                  tenor === 30 ? "IV rank" : "IV rank 30d",
                  t && `Where 30-day IV sits in its 52-week range, at every tenor: the only year-long rank. Rich at ${pct(t.iv_rank[0], 0)} or more, cheap at ${pct(t.iv_rank[1], 0)} or less`,
                )}
                {head(
                  "vrp_ratio",
                  `Implied against ${sessions}-session realized`,
                  t && `${tenor}-day IV (filled) against ${sessions}-session realized (hollow), on one scale. Rich at ${ratio(t.vrp_ratio[0])} or more, cheap at ${ratio(t.vrp_ratio[1])} or less`,
                )}
                {head("move_pct", `${tenor}-day move`, `The 1 SD move IV prices to ${tenor} days out`)}
                {head(
                  "breach",
                  "Beaten",
                  t &&
                    `Share of the last year's ${sessions}-session moves larger than today's priced ${tenor}-day move; ${pct(t.priced_breach, 0)} if fairly priced. Rich at ${pct(t.breach[0], 0)} or less, cheap at ${pct(t.breach[1], 0)} or more`,
                )}
                {head(
                  "term_slope",
                  `Term ${tenor}d to ${nextOut}d`,
                  t && `${nextOut}-day IV minus ${tenor}-day. Rich when inverted past ${t.term_pts[0]} pt, cheap when steeper than +${t.term_pts[1]} pts`,
                )}
                {head("earnings_days", "Earnings")}
                {head("score", "Verdict", "+1 for each reading priced rich, −1 for each priced cheap")}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.symbol} className={`clickable ${picked === r.symbol ? "row-on" : ""}`} onClick={() => navigate(`/symbol/${encodeURIComponent(r.symbol)}`)}>
                  <td>
                    <Link to={`/symbol/${encodeURIComponent(r.symbol)}`} className="sym" onClick={(e) => e.stopPropagation()}>
                      {r.symbol}
                    </Link>
                    {r.name && <span className="sub">{r.name}</span>}
                  </td>
                  <td className="num" title={r.spot_source}>
                    {num(r.spot)}
                    <span className="sub">{r.move_1d_pct !== null ? `${pm(r.move_1d_pct, 2)} next session` : ""}</span>
                  </td>
                  <td className="num" title={r.iv_source}>
                    {pct(r.iv)}
                    <span className="sub">{ivLabel(r.iv_source)}</span>
                  </td>
                  <td className="num reading" title={signal(r, "iv_rank")?.reading}>
                    <span className="reading-main">
                      <Meter value={r.iv_rank} marks={t ? [t.iv_rank[1], t.iv_rank[0]] : []} flag={pointsFlag(signal(r, "iv_rank")?.points ?? 0)} />
                      {pct(r.iv_rank, 0)}
                    </span>
                    {r.iv_percentile !== null && <span className="sub">percentile {pct(r.iv_percentile, 0)}</span>}
                  </td>
                  <td className="num reading" title={signal(r, "vrp")?.reading}>
                    <span className="reading-main">
                      <Dumbbell iv={r.iv} rv={r.rv} lo={vlo} hi={vhi} points={signal(r, "vrp")?.points ?? 0} />
                      {ratio(r.vrp_ratio)}
                    </span>
                    <span className="sub">realized {pct(r.rv)}</span>
                  </td>
                  <td className="num">{pm(r.move_pct)}</td>
                  <td className="num reading" title={signal(r, "move")?.reading}>
                    <span className="reading-main">
                      <Dot points={signal(r, "move")?.points ?? 0} />
                      {pct(r.breach, 0)}
                    </span>
                    {r.breach !== null && t && <span className="sub">fair {pct(t.priced_breach, 0)}</span>}
                  </td>
                  <td className="num reading" title={signal(r, "term")?.reading}>
                    <span className="reading-main">
                      <Slope slope={r.term_slope} points={signal(r, "term")?.points ?? 0} />
                      {pts(r.term_slope)}
                    </span>
                    {r.term_shape && <span className="sub">{r.term_shape}</span>}
                  </td>
                  <td className="num">
                    {r.earnings_days !== null && r.earnings_days >= 0 ? `${r.earnings_days} d` : NA}
                    {r.earnings_days !== null && r.earnings_days >= 0 && r.earnings_days <= tenor && <span className="sub">inside the {tenor} days</span>}
                  </td>
                  <td>
                    {r.error ? (
                      <span className="sub">{r.error}</span>
                    ) : (
                      <span className="verdict-cell">
                        <span className="reading-dots" aria-label={READINGS.map((k) => `${READING_NAME[k]}: ${pointsFlag(signal(r, k)?.points ?? 0) || "neither"}`).join(", ")}>
                          {READINGS.map((k) => (
                            <Dot key={k} points={signal(r, k)?.points ?? 0} title={signal(r, k)?.reading ?? `${READING_NAME[k]}: no data`} />
                          ))}
                        </span>
                        <Verdict verdict={r.verdict} score={r.score} known={r.known} />
                      </span>
                    )}
                  </td>
                </tr>
              ))}
              {!rows.length && (
                <tr>
                  <td colSpan={10} className="empty">
                    {loading ? "Loading the screen. A name seen for the first time backfills its daily history first." : "No names."}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

    </div>
  );
}

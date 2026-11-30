// The inventory: what the store holds for every instrument the collector follows, how far back
// each dataset reaches, and what is still to collect. Four views over one filter: a timeline of
// each dataset's first to last date on a log scale of time back (so 30 years of daily bars and
// a week of minute rows read on one axis), coverage by status, the store's tables, and the
// collection profiles (config/universe.yaml). Status cells pair a glyph shape with a word, never
// color alone; timeline colors follow the dataset's slot, so dropping one never repaints another.
import { type FocusEvent, type PointerEvent, type ReactNode, useMemo, useState } from "react";

import { type InvCell, type InvInstrument, type InvStatus, type Inventory, type Span, useApi } from "../api";
import { Notice, Panel, Stat } from "../components/ui";
import { NA, ago, bytes, compact } from "../format";
import { Link, setQuery } from "../router";

const STATUS_TEXT: Record<InvStatus, string> = {
  collected: "Collected",
  partial: "Partly collected",
  pending: "To collect",
  short: "Over budget",
  unserved: "Not served",
  failed: "Failed",
  kept: "Kept, no longer collected",
  na: "Not in the profile",
};
const LEGEND: InvStatus[] = ["collected", "partial", "pending", "short", "failed", "unserved", "kept"];
// Stacked-bar segments in this order; validated adjacent-pair set (dataviz validator, light).
const BAR_ORDER: InvStatus[] = ["collected", "partial", "short", "failed"];
const SCALE_START = Date.parse("1995-01-01T00:00:00Z");
const VIEWS = [
  ["timeline", "Timeline"],
  ["coverage", "Coverage"],
  ["tables", "Tables"],
  ["profiles", "Profiles"],
] as const;
type View = (typeof VIEWS)[number][0];

// The timeline: four slots, the comparison colors validated on every pair against white.
const SLOT_COLORS = ["var(--accent)", "var(--series-2)", "var(--series-3)", "var(--series-4)"];
const DEFAULT_SETS = ["1d", "1m", "option_iv_1d", "greeks_1m"];
// The coverage cell that says why a timeline lane is empty.
const CELL_OF: Record<string, string> = {
  option_1d: "option_candles",
  option_1m: "option_candles",
  iv_1d: "iv",
  option_iv_1d: "option_iv",
  option_iv_1m: "option_iv",
  greeks_1m: "greeks",
  iv_term: "metrics",
};
const DAY = 86400e3;
const NEAR = 0.5; // days back at the right edge
const FAR = 365.25 * 40; // and at the left
const TICKS: [number, string][] = [
  [365.25 * 30, "30 years"],
  [365.25 * 10, "10 years"],
  [365.25 * 3, "3 years"],
  [365.25, "1 year"],
  [91, "3 months"],
  [30, "1 month"],
  [7, "1 week"],
  [1, "1 day"],
];
const TABLE_TEXT: Record<string, [string, string]> = {
  option_quotes_1m: [
    "Option minute rows",
    "Every contract within two years, each minute 09:20 to 16:20: bid, ask, sizes, implied vol and Greeks solved from the quotes, open interest, the underlying's price",
  ],
  option_ticks: ["Option quote ticks", "Every quote change of SPY's and QQQ's contracts"],
  option_chain: ["Close snapshots", "Every listed contract's bid, ask and open interest at 15:50, with the underlying's price"],
  candles: ["Candles", "OHLC, volume, VWAP, implied vol and open interest: instruments at 1m to 1d, option contracts at 1d and 1m, futures at 1m and 1d"],
  option_contracts: ["Option contract lists", "Every listed contract within two years, daily"],
  future_contracts: ["Futures contract lists", "Every listed futures contract with its dates, multiplier and tick size, daily"],
  market_metrics: ["Market metrics", "Every field tastytrade's market metrics return, nightly"],
  iv_term: ["Implied vol by expiration", "tastytrade's implied vol for every listed expiration, nightly"],
  instruments: ["Instrument metadata", "Every field tastytrade returns for each instrument, daily"],
  universe_membership: ["Universe membership", "The universe file's instruments, groups and profiles, daily"],
};

type Tip = { x: number; y: number; value: string; label: string; detail?: string } | null;

function human(key: string): string {
  const s = key.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function Glyph({ status }: { status: InvStatus }) {
  const box = { width: 12, height: 12, viewBox: "0 0 12 12", className: "inv-glyph", "aria-hidden": true } as const;
  switch (status) {
    case "collected":
      return (
        <svg {...box}>
          <circle cx="6" cy="6" r="5" fill="var(--good)" />
        </svg>
      );
    case "partial":
      return (
        <svg {...box}>
          <circle cx="6" cy="6" r="4.4" fill="none" stroke="var(--good)" strokeWidth="1.4" />
          <path d="M6 1.6 A4.4 4.4 0 0 0 6 10.4 Z" fill="var(--good)" />
        </svg>
      );
    case "pending":
      return (
        <svg {...box}>
          <circle cx="6" cy="6" r="4.3" fill="none" stroke="var(--series-ref)" strokeWidth="1.4" />
        </svg>
      );
    case "short":
      return (
        <svg {...box}>
          <path d="M6 0.8 L11.2 6 L6 11.2 L0.8 6 Z" fill="var(--warn-line)" />
        </svg>
      );
    case "failed":
      return (
        <svg {...box}>
          <circle cx="6" cy="6" r="5" fill="var(--risk)" />
          <path d="M6 3.2 V6.4" stroke="#fff" strokeWidth="1.5" strokeLinecap="round" />
          <circle cx="6" cy="8.6" r="0.9" fill="#fff" />
        </svg>
      );
    case "unserved":
      return (
        <svg {...box}>
          <circle cx="6" cy="6" r="4.3" fill="none" stroke="var(--subtle)" strokeWidth="1.2" />
          <path d="M3 9 L9 3" stroke="var(--subtle)" strokeWidth="1.2" />
        </svg>
      );
    case "kept":
      return (
        <svg {...box}>
          <rect x="1.5" y="1.5" width="9" height="9" rx="2" fill="var(--line-strong)" />
        </svg>
      );
    default:
      return null;
  }
}

function TipBox({ tip }: { tip: Tip }) {
  if (!tip) return null;
  return (
    <div className="inv-tip" style={{ left: tip.x, top: tip.y }} role="tooltip">
      <strong>{tip.value}</strong>
      <span>{tip.label}</span>
      {tip.detail && <span className="inv-tip-detail">{tip.detail}</span>}
    </div>
  );
}

type ShowTip = (e: PointerEvent<Element> | FocusEvent<Element>, value: string, label: string, detail?: string) => void;

function useTip(): { tip: Tip; show: ShowTip; hide: () => void } {
  const [tip, setTip] = useState<Tip>(null);
  const show: ShowTip = (e, value, label, detail) => {
    const r = (e.currentTarget as Element).getBoundingClientRect();
    setTip({ x: r.left + r.width / 2, y: r.top, value, label, detail });
  };
  return { tip, show, hide: () => setTip(null) };
}

/** Where a date sits on the shared 1995-to-now history scale, 0 to 100. */
function onScale(iso: string | undefined, now: number): number {
  if (!iso) return 0;
  const t = Date.parse(iso);
  return Math.min(100, Math.max(0, ((t - SCALE_START) / (now - SCALE_START)) * 100));
}

function HistoryAxis({ now }: { now: number }) {
  const years = [2000, 2010, 2020];
  return (
    <svg className="inv-axis" viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true">
      {years.map((y) => {
        const x = onScale(`${y}-01-01T00:00:00Z`, now);
        return <line key={y} x1={x} x2={x} y1={7} y2={10} stroke="var(--line-strong)" vectorEffect="non-scaling-stroke" />;
      })}
    </svg>
  );
}

function HistoryCell({ cell, symbol, now, show, hide }: { cell: InvCell; symbol: string; now: number; show: ShowTip; hide: () => void }) {
  if (cell.status === "na") return <td className="inv-cell inv-na" aria-label="not collected for this profile" />;
  const x0 = onScale(cell.first, now);
  const x1 = onScale(cell.last, now);
  const text = STATUS_TEXT[cell.status];
  const label = `${symbol} · Daily candles`;
  return (
    <td
      className={`inv-cell inv-history inv-${cell.status}`}
      tabIndex={0}
      aria-label={`${label}: ${text}${cell.detail ? `, ${cell.detail}` : ""}`}
      onPointerEnter={(e) => show(e, cell.label ? `${text} · from ${cell.label}` : text, label, cell.detail)}
      onPointerLeave={hide}
      onFocus={(e) => show(e, cell.label ? `${text} · from ${cell.label}` : text, label, cell.detail)}
      onBlur={hide}
    >
      <span className="inv-cell-body">
        <Glyph status={cell.status} />
        <svg className="inv-span" viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">
          <line x1="0" x2="100" y1="4" y2="4" stroke="var(--grid)" strokeWidth="1" vectorEffect="non-scaling-stroke" />
          {cell.first && <rect x={x0} y="1" width={Math.max(x1 - x0, 1.5)} height="6" rx="3" ry="3" fill="var(--accent)" />}
        </svg>
        <span className="inv-cell-label">{cell.label}</span>
      </span>
    </td>
  );
}

function Cell({ cell, symbol, dataset, show, hide }: { cell: InvCell; symbol: string; dataset: string; show: ShowTip; hide: () => void }) {
  if (cell.status === "na") return <td className="inv-cell inv-na" aria-label={`${dataset}: not collected for this profile`} />;
  const text = STATUS_TEXT[cell.status];
  const value = cell.label ? `${text} · ${cell.label}` : text;
  const label = `${symbol} · ${dataset}`;
  return (
    <td
      className={`inv-cell inv-${cell.status}`}
      tabIndex={0}
      aria-label={`${label}: ${text}${cell.detail ? `, ${cell.detail}` : ""}`}
      onPointerEnter={(e) => show(e, value, label, cell.detail)}
      onPointerLeave={hide}
      onFocus={(e) => show(e, value, label, cell.detail)}
      onBlur={hide}
    >
      <span className="inv-cell-body">
        <Glyph status={cell.status} />
        {cell.label && <span className="inv-cell-label">{cell.label}</span>}
      </span>
    </td>
  );
}

function Legend() {
  return (
    <ul className="inv-legend" aria-label="Status key">
      {LEGEND.map((s) => (
        <li key={s}>
          <Glyph status={s} />
          {STATUS_TEXT[s]}
        </li>
      ))}
    </ul>
  );
}

type Tally = Partial<Record<InvStatus, number>>;

function tally(rows: InvInstrument[], key: string): Tally {
  const out: Tally = {};
  for (const r of rows) {
    const s = r.cells[key]?.status ?? "na";
    out[s] = (out[s] ?? 0) + 1;
  }
  return out;
}

function CollectBars({ data, rows, show, hide }: { data: Inventory; rows: InvInstrument[]; show: ShowTip; hide: () => void }) {
  const lines = data.datasets.map((ds) => ({ ds, t: tally(rows, ds.key) }));
  const table = (
    <div className="table-wrap">
      <table className="grid-table">
        <thead>
          <tr>
            <th>Dataset</th>
            {LEGEND.map((s) => (
              <th key={s} className="num">
                {STATUS_TEXT[s]}
              </th>
            ))}
            <th className="num">Not in the profile</th>
          </tr>
        </thead>
        <tbody>
          {lines.map(({ ds, t }) => (
            <tr key={ds.key}>
              <td>{ds.label}</td>
              {LEGEND.map((s) => (
                <td key={s} className="num">
                  {t[s] ?? 0}
                </td>
              ))}
              <td className="num">{t.na ?? 0}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
  return (
    <Panel title="Collected and still to collect" meta={<span>instruments per dataset, for the filter above</span>} table={table}>
      <div className="inv-bar-legend">
        {BAR_ORDER.map((s) => (
          <span key={s}>
            <i className={`inv-swatch inv-fill-${s}`} aria-hidden="true" />
            {STATUS_TEXT[s]}
          </span>
        ))}
        <span>
          <i className="inv-swatch inv-fill-track" aria-hidden="true" />
          To collect
        </span>
      </div>
      <ul className="inv-bars">
        {lines.map(({ ds, t }) => {
          const applies = rows.length - (t.na ?? 0) - (t.kept ?? 0);
          const whole = applies - (t.unserved ?? 0);
          if (!applies) {
            return (
              <li key={ds.key} className="inv-bar-row inv-bar-none">
                <span className="inv-bar-label">{ds.label}</span>
                <span className="sub">no instrument here collects it</span>
              </li>
            );
          }
          const done = t.collected ?? 0;
          return (
            <li key={ds.key} className="inv-bar-row">
              <span className="inv-bar-label" title={ds.detail}>
                {ds.label}
              </span>
              <span className="inv-bar" role="img" aria-label={`${ds.label}: ${LEGEND.map((s) => `${t[s] ?? 0} ${STATUS_TEXT[s].toLowerCase()}`).join(", ")}`}>
                {BAR_ORDER.filter((s) => t[s]).map((s) => (
                  <span
                    key={s}
                    className={`inv-seg inv-fill-${s}`}
                    style={{ flexBasis: `${((t[s] ?? 0) / Math.max(whole, 1)) * 100}%` }}
                    tabIndex={0}
                    onPointerEnter={(e) => show(e, `${t[s]} of ${whole}`, `${ds.label} · ${STATUS_TEXT[s]}`)}
                    onPointerLeave={hide}
                    onFocus={(e) => show(e, `${t[s]} of ${whole}`, `${ds.label} · ${STATUS_TEXT[s]}`)}
                    onBlur={hide}
                  />
                ))}
                {(t.pending ?? 0) > 0 && (
                  <span
                    className="inv-seg inv-fill-track"
                    style={{ flexBasis: `${((t.pending ?? 0) / Math.max(whole, 1)) * 100}%` }}
                    tabIndex={0}
                    onPointerEnter={(e) => show(e, `${t.pending} of ${whole}`, `${ds.label} · To collect`)}
                    onPointerLeave={hide}
                    onFocus={(e) => show(e, `${t.pending} of ${whole}`, `${ds.label} · To collect`)}
                    onBlur={hide}
                  />
                )}
              </span>
              <span className="inv-bar-text">
                <strong>
                  {done} of {whole}
                </strong>{" "}
                collected
                {t.partial ? ` · ${t.partial} under way` : ""}
                {t.pending ? ` · ${t.pending} to collect` : ""}
                {t.short ? ` · ${t.short} over budget` : ""}
                {t.failed ? ` · ${t.failed} failed` : ""}
                {t.unserved ? ` · ${t.unserved} not served` : ""}
                {t.kept ? ` · ${t.kept} kept from before` : ""}
              </span>
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

function Profiles({ data }: { data: Inventory }) {
  const futures = new Set(data.instruments.filter((i) => i.type === "future").map((i) => i.symbol));
  return (
    <section className="inv-profiles" aria-label="Collection profiles">
      {data.profiles.map((p) => (
        <article key={p.name} className="inv-profile">
          <header>
            <h3>
              <code>{p.name}</code>
            </h3>
            <span className="sub-inline">
              {p.members.length} instrument{p.members.length === 1 ? "" : "s"}
            </span>
          </header>
          <p>{p.description}</p>
          <ul className="inv-collects">
            {p.collects.map((c) => (
              <li key={c}>{c}</li>
            ))}
            {p.budget_priority && <li>Budget priority: {p.budget_priority}; the first to drop to the close snapshot only</li>}
          </ul>
          <div className="inv-members">
            {p.members.map((m) =>
              futures.has(m) ? (
                <span key={m} className="inv-chip">
                  {m}
                </span>
              ) : (
                <Link key={m} to={`/symbol/${encodeURIComponent(m)}`} className="inv-chip">
                  {m}
                </Link>
              ),
            )}
          </div>
        </article>
      ))}
      <article className="inv-profile inv-profile-quiet">
        <header>
          <h3>Every instrument</h3>
        </header>
        <ul className="inv-collects">
          {data.every_instrument.map((c) => (
            <li key={c}>{c}</li>
          ))}
        </ul>
        {data.deferred.length > 0 && (
          <>
            <h4>Not collected yet</h4>
            <div className="inv-members">
              {data.deferred.map((d) => (
                <span key={d} className="inv-chip inv-chip-quiet">
                  {d}
                </span>
              ))}
            </div>
          </>
        )}
      </article>
    </section>
  );
}


const fullDate = (iso: string) => new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });

/** Where an instant sits on the timeline, 0 (forty years back) to 100 (now), log of time back. */
function onLog(t: number, now: number): number {
  const d = Math.min(FAR, Math.max(NEAR, (now - t) / DAY));
  return 100 * (1 - (Math.log(d) - Math.log(NEAR)) / (Math.log(FAR) - Math.log(NEAR)));
}

function tickDate(daysBack: number, now: number): string {
  const d = new Date(now - daysBack * DAY);
  if (daysBack >= 365) return String(d.getFullYear());
  if (daysBack >= 28) return d.toLocaleDateString("en-US", { month: "short", year: "numeric" });
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

function parseSets(raw: string | null, known: string[]): string[] {
  const slots = (raw ?? DEFAULT_SETS.join(",")).split(",").slice(0, SLOT_COLORS.length);
  const out = slots.map((k) => (known.includes(k) ? k : ""));
  while (out.length && !out[out.length - 1]) out.pop();
  return out.some(Boolean) ? out : DEFAULT_SETS.filter((k) => known.includes(k));
}

function Timeline({
  data,
  rows,
  groups,
  query,
  show,
  hide,
  now,
}: {
  data: Inventory;
  rows: InvInstrument[];
  groups: { name: string; description: string; members: InvInstrument[] }[];
  query: URLSearchParams;
  show: ShowTip;
  hide: () => void;
  now: number;
}) {
  const known = data.span_datasets.map((d) => d.key);
  const label = Object.fromEntries(data.span_datasets.map((d) => [d.key, d.label]));
  const slots = parseSets(query.get("ds"), known);
  const picked = slots.filter(Boolean);
  const bySym = useMemo(() => {
    const m = new Map<string, Map<string, Span>>();
    for (const s of data.spans) {
      if (!m.has(s.symbol)) m.set(s.symbol, new Map());
      m.get(s.symbol)?.set(s.dataset, s);
    }
    return m;
  }, [data.spans]);
  const toggle = (key: string) => {
    const next = [...slots];
    const i = next.indexOf(key);
    if (i >= 0) {
      if (picked.length === 1) return;
      next[i] = "";
    } else {
      const free = next.indexOf("");
      if (free >= 0) next[free] = key;
      else if (next.length < SLOT_COLORS.length) next.push(key);
      else return;
    }
    while (next.length && !next[next.length - 1]) next.pop();
    setQuery("ds", next.join(",") === DEFAULT_SETS.join(",") ? null : next.join(","));
  };
  // Per selected dataset: how far back the filtered instruments reach, at the earliest.
  const reach = picked.map((k) => {
    const firsts = rows.map((r) => bySym.get(r.symbol)?.get(k)?.first).filter((f): f is string => !!f);
    return { key: k, n: firsts.length, first: firsts.sort()[0] };
  });
  const lane = (k: string) => slots.indexOf(k);
  const lanes = slots.length;
  const rowH = 10 + lanes * 8;

  return (
    <section className="panel tl-panel">
      <header className="panel-head tl-head">
        <h2>How far back the data goes</h2>
        <div className="panel-meta">up to four datasets; a log scale of time back, so decades and days share the axis</div>
      </header>
      <div className="tl-sets" aria-label="Datasets on the timeline, up to four">
        {[...new Set(data.span_datasets.map((d) => d.group))].map((group) => (
          <div key={group} className="tl-set-group" role="group" aria-label={group}>
            <span className="tl-set-label">{group}</span>
            {data.span_datasets
              .filter((d) => d.group === group)
              .map((d) => {
                const i = slots.indexOf(d.key);
                return (
                  <button
                    key={d.key}
                    type="button"
                    className="pick"
                    aria-pressed={i >= 0}
                    disabled={i < 0 && picked.length >= SLOT_COLORS.length}
                    onClick={() => toggle(d.key)}
                    title={i < 0 && picked.length >= SLOT_COLORS.length ? "Four datasets at most: remove one first" : undefined}
                  >
                    {i >= 0 && <i style={{ background: SLOT_COLORS[i] }} aria-hidden="true" />}
                    {d.label}
                  </button>
                );
              })}
          </div>
        ))}
      </div>
      <ul className="tl-reach" aria-label="Earliest date per dataset">
        {reach.map((r) => (
          <li key={r.key}>
            <i style={{ background: SLOT_COLORS[lane(r.key)] }} aria-hidden="true" />
            <strong>{label[r.key]}</strong>
            <span>{r.first ? `from ${fullDate(r.first)}` : "nothing stored yet"}</span>
            <span className="sub-inline">
              {r.n} of {rows.length} instruments
            </span>
          </li>
        ))}
      </ul>
      <div className="tl" role="table" aria-label="First to last stored date per instrument and dataset">
        <div className="tl-axis" role="row">
          <span className="tl-name" role="columnheader">
            Instrument
          </span>
          <span className="tl-track" role="columnheader" aria-label="Time back from today">
            {TICKS.map(([d, text]) => (
              <span key={d} className="tl-tick" style={{ left: `${onLog(now - d * DAY, now)}%` }}>
                <b>{text}</b>
                <span>{tickDate(d, now)}</span>
              </span>
            ))}
            <span className="tl-tick tl-tick-now" style={{ left: "100%" }}>
              <b>today</b>
              <span>&nbsp;</span>
            </span>
          </span>
        </div>
        {groups.map((g) => (
          <div key={g.name} role="rowgroup">
            <div className="tl-group" role="row">
              <span role="cell">
                <code>{g.name}</code> <span className="sub-inline">{g.description}</span>
              </span>
            </div>
            {g.members.map((r) => (
              <div key={r.symbol} className="tl-row" role="row" style={{ height: rowH }}>
                <span className="tl-name" role="rowheader">
                  {r.type === "future" ? (
                    <span className="sym">{r.symbol}</span>
                  ) : (
                    <Link to={`/charts?s=${encodeURIComponent(r.symbol)}`} className="sym" title={`Chart ${r.symbol}'s stored daily bars`}>
                      {r.symbol}
                    </Link>
                  )}
                </span>
                <span className="tl-track" role="cell">
                  {TICKS.map(([d]) => (
                    <i key={d} className="tl-grid" style={{ left: `${onLog(now - d * DAY, now)}%` }} aria-hidden="true" />
                  ))}
                  {slots.map((k, i) => {
                    if (!k) return null;
                    const sp = bySym.get(r.symbol)?.get(k);
                    const cell = r.cells[CELL_OF[k] ?? k];
                    const top = 5 + i * 8;
                    const name = `${r.symbol}, ${label[k]}`;
                    if (!sp) {
                      if (!cell || cell.status === "na") return null;
                      const word = cell.status === "unserved" ? "Not served" : cell.status === "failed" ? "Failed" : "Nothing stored yet";
                      return (
                        <span
                          key={k}
                          className="tl-empty"
                          style={{ top, borderColor: SLOT_COLORS[i] }}
                          tabIndex={0}
                          onPointerEnter={(e) => show(e, word, name, cell.detail)}
                          onPointerLeave={hide}
                          onFocus={(e) => show(e, word, name, cell.detail)}
                          onBlur={hide}
                          aria-label={`${name}: ${word}`}
                        />
                      );
                    }
                    const a = onLog(Date.parse(sp.first), now);
                    const b = onLog(Date.parse(sp.last), now);
                    const what = [
                      sp.rows !== null ? `${compact(sp.rows)} rows` : "",
                      sp.contracts ? `${compact(sp.contracts)} contracts` : "",
                      sp.days ? `${sp.days} day${sp.days === 1 ? "" : "s"} stored` : "",
                      cell?.status === "kept" ? "no longer collected" : "",
                    ]
                      .filter(Boolean)
                      .join(", ");
                    const value = `${fullDate(sp.first)} to ${fullDate(sp.last)}`;
                    return (
                      <span
                        key={k}
                        className={`tl-bar ${cell?.status === "kept" ? "tl-bar-kept" : ""}`}
                        style={{ left: `${a}%`, width: `max(${Math.max(0, b - a)}%, 4px)`, top, background: SLOT_COLORS[i] }}
                        tabIndex={0}
                        onPointerEnter={(e) => show(e, value, name, what)}
                        onPointerLeave={hide}
                        onFocus={(e) => show(e, value, name, what)}
                        onBlur={hide}
                        aria-label={`${name}: ${value}${what ? `, ${what}` : ""}`}
                      />
                    );
                  })}
                </span>
              </div>
            ))}
          </div>
        ))}
        {!rows.length && <div className="empty">No instrument matches.</div>}
      </div>
      <p className="sub tl-foot">
        A bar runs from the first stored date to the last. A hollow mark at the right edge is a dataset the profile collects with nothing stored yet. Hover or focus a bar for its
        dates and rows; a name opens its chart.
      </p>
    </section>
  );
}

function GreekSources({ data }: { data: Inventory }) {
  const rows = data.greek_sources ?? [];
  return (
    <Panel title="Implied vol and Greeks" meta={<span>where each lives and how far back, every stored name included</span>}>
      <div className="table-wrap">
        <table className="grid-table tables-table">
          <thead>
            <tr>
              <th>What</th>
              <th>From</th>
              <th>To</th>
              <th className="num">Rows</th>
              <th className="num">Names</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((g) => (
              <tr key={g.key}>
                <td>
                  <strong>{g.what}</strong>
                  <span className="sub">
                    <code>{g.where}</code>
                  </span>
                </td>
                <td className="nowrap">{g.first ? fullDate(g.first) : g.key === "greeks_1m" ? "from the next session" : "nothing yet"}</td>
                <td className="nowrap">{g.last ? fullDate(g.last) : NA}</td>
                <td className="num">
                  {compact(g.rows)}
                  {g.symbols ? <span className="sub">{compact(g.symbols)} contracts</span> : null}
                </td>
                <td className="num">{g.names ?? NA}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="sub">
        Candles carry the feed's implied vol for each bar: an instrument's own on its bars, each contract's on the option bars. The recorder's Greeks are solved from each
        minute's mid with Black-Scholes-Merton on the underlying's price, tastytrade's rate and the name's dividend yield (<code>greeks_from</code> says which). Delta, gamma,
        theta and vega for any earlier day can be computed from the stored contract implied vol and the underlying's candle; units in <code>docs/schema.md</code>.
      </p>
    </Panel>
  );
}

function Tables({ data }: { data: Inventory }) {
  const tables = data.tables ?? [];
  const total = tables.reduce((a, t) => a + (t.bytes ?? 0), 0);
  return (
    <Panel title="The store's tables" meta={<span>{bytes(total)} in Parquet; {bytes(data.disk?.free)} free on the disk</span>}>
      <div className="table-wrap">
        <table className="grid-table tables-table">
          <thead>
            <tr>
              <th>Dataset</th>
              <th className="num">Rows</th>
              <th className="num">Symbols</th>
              <th>First</th>
              <th>Last</th>
              <th>Size</th>
            </tr>
          </thead>
          <tbody>
            {tables.map((t) => {
              const [name, what] = TABLE_TEXT[t.table] ?? [t.table, ""];
              return (
                <tr key={t.table}>
                  <td>
                    <strong>{name}</strong> <code>{t.table}</code>
                    <span className="sub">{what}</span>
                  </td>
                  <td className="num">{t.files ? compact(t.rows) : NA}</td>
                  <td className="num">{t.files ? compact(t.symbols) : NA}</td>
                  <td className="nowrap">{t.first ? fullDate(t.first) : t.files ? NA : "nothing yet"}</td>
                  <td className="nowrap">{t.last ? fullDate(t.last) : NA}</td>
                  <td className="size-cell">
                    <span className="size-bar" aria-hidden="true">
                      <span style={{ width: `${total ? Math.max(t.bytes ? 1 : 0, (t.bytes / total) * 100) : 0}%` }} />
                    </span>
                    <span className="num">{bytes(t.bytes)}</span>
                    <span className="sub-inline">{compact(t.files)} files</span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="sub">
        Parquet under <code>data/parquet/</code>, read through DuckDB views of the same names. Minute rows and ticks are one folder per name and session; the nightly compaction
        merges finished days into few files. Columns: <code>docs/schema.md</code>.
      </p>
    </Panel>
  );
}

function Former({ data }: { data: Inventory }) {
  return (
    <Panel title="Stored, no longer collected" meta={<span>{data.former.length} names</span>}>
      {data.former.length ? (
        <>
          <p className="inv-budget-lede">
            <strong>{compact(data.former.reduce((a, f) => a + f.rows, 0))}</strong> candles of names from the earlier lists stay on disk; nothing new is collected for them.
          </p>
          <div className="inv-members">
            {data.former.map((f) => (
              <span key={f.symbol} className="inv-chip inv-chip-quiet" title={`${f.rows.toLocaleString("en-US")} candles, ${f.first?.slice(0, 10)} to ${f.last?.slice(0, 10)}`}>
                {f.symbol}
              </span>
            ))}
          </div>
        </>
      ) : (
        <div className="empty">Every stored name is in the universe.</div>
      )}
    </Panel>
  );
}

export function InventoryPage({ query }: { query: URLSearchParams }) {
  const { data, error, loading } = useApi<Inventory>("/api/inventory", 60_000);
  const { tip, show, hide } = useTip();
  const profile = query.get("profile") ?? "";
  const view: View = (VIEWS.map((v) => v[0]) as string[]).includes(query.get("view") ?? "") ? (query.get("view") as View) : "timeline";
  const [search, setSearch] = useState("");
  const now = useMemo(() => Date.now(), []);

  const rows = useMemo(() => {
    const all = data?.instruments ?? [];
    const q = search.trim().toUpperCase();
    return all.filter((r) => (!profile || r.profile === profile) && (!q || r.symbol.includes(q) || r.group.toUpperCase().includes(q.replace(/ /g, "_"))));
  }, [data, profile, search]);

  if (error && !data) return <Notice tone="risk">The inventory could not load: {error}</Notice>;
  if (!data) return <div className="empty">Loading the inventory.</div>;

  const keys = data.datasets.map((d) => d.key);
  const applicable = data.instruments.flatMap((r) => keys.map((k) => r.cells[k]?.status)).filter((s) => s && s !== "na" && s !== "unserved" && s !== "kept");
  const collected = applicable.filter((s) => s === "collected").length;
  const stored = Object.values(data.sizes).reduce((a, s) => a + s.bytes, 0);
  const minuteDays = Math.max(0, ...data.spans.filter((s) => s.dataset === "quotes_1m").map((s) => s.days ?? 0));
  const firstMinute = data.spans.filter((s) => s.dataset === "quotes_1m").map((s) => s.first).sort()[0];
  const daily = data.spans.filter((s) => s.dataset === "1d").map((s) => s.first).sort()[0];
  const optionIv = data.greek_sources?.find((g) => g.key === "option_iv_1d")?.first;
  const greeksFrom = data.greek_sources?.find((g) => g.key === "greeks_1m")?.first;
  const plan = data.recorder.plan;
  const byProfile = data.profiles.map((p) => ({ name: p.name, n: data.counts.by_profile[p.name] ?? 0 }));
  const groups = data.profiles.map((p) => ({ name: p.name, description: p.description, members: rows.filter((r) => r.profile === p.name) })).filter((g) => g.members.length);
  const pick = (name: string) => setQuery("profile", name || null);
  const cols = data.datasets.filter((d) => d.key !== "1d");

  const filters = (
    <div className="toolbar inv-filters" role="group" aria-label="Filter the instruments">
      <div className="seg" role="radiogroup" aria-label="Profile">
        <button type="button" aria-pressed={!profile} onClick={() => pick("")}>
          All {data.counts.instruments}
        </button>
        {byProfile.map((p) => (
          <button key={p.name} type="button" aria-pressed={profile === p.name} onClick={() => pick(p.name)}>
            {p.name} {p.n}
          </button>
        ))}
      </div>
      <input className="inv-search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Symbol or group" aria-label="Find a symbol or group" spellCheck={false} />
      <span className="filters-meta">
        {rows.length} of {data.instruments.length} shown
      </span>
    </div>
  );

  let body: ReactNode = null;
  if (view === "timeline") body = <Timeline data={data} rows={rows} groups={groups} query={query} show={show} hide={hide} now={now} />;
  else if (view === "coverage")
    body = (
      <>
        <CollectBars data={data} rows={rows} show={show} hide={hide} />
        <Panel title="Coverage by instrument" meta={<Legend />} className="inv-matrix-panel">
          {!rows.length ? (
            <div className="empty">No instrument matches.</div>
          ) : (
            <div className="table-wrap inv-matrix-wrap">
              <table className="grid-table inv-matrix">
                <thead>
                  <tr>
                    <th className="inv-sym-col">Instrument</th>
                    <th className="inv-history-head">
                      Daily history
                      <span className="inv-axis-labels" aria-hidden="true">
                        <span>1995</span>
                        <span>now</span>
                      </span>
                      <HistoryAxis now={now} />
                    </th>
                    {cols.map((d) => (
                      <th key={d.key} title={d.detail}>
                        {d.label}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {groups.map(({ name, description, members }) => [
                    <tr key={`g-${name}`} className="inv-group">
                      <th colSpan={cols.length + 2} scope="colgroup">
                        <code>{name}</code> <span className="sub-inline">{description}</span>
                        <span className="sub-inline inv-group-n">{members.length}</span>
                      </th>
                    </tr>,
                    ...members.map((r) => (
                      <tr key={r.symbol}>
                        <th scope="row" className="inv-sym-col">
                          {r.type === "future" ? <span className="sym">{r.symbol}</span> : <Link to={`/symbol/${encodeURIComponent(r.symbol)}`} className="sym">{r.symbol}</Link>}
                          <span className="sub">
                            {r.description || human(r.group)}
                            {r.note ? `, ${r.note}` : ""}
                          </span>
                        </th>
                        <HistoryCell cell={r.cells["1d"]} symbol={r.symbol} now={now} show={show} hide={hide} />
                        {cols.map((d) => (
                          <Cell key={d.key} cell={r.cells[d.key]} symbol={r.symbol} dataset={d.label} show={show} hide={hide} />
                        ))}
                      </tr>
                    )),
                  ])}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
      </>
    );
  else if (view === "tables")
    body = (
      <>
        <GreekSources data={data} />
        <Tables data={data} />
      </>
    );
  else
    body = (
      <>
        <Profiles data={data} />
        <Former data={data} />
      </>
    );

  return (
    <div className="stack inv" style={loading ? { opacity: 0.85 } : undefined}>
      <div className="page-head">
        <div>
          <h1>Inventory</h1>
          <p className="lede">
            What the store holds for the {data.counts.instruments} instruments in <code>config/universe.yaml</code>, how far back each dataset reaches, and what is still to collect.
          </p>
        </div>
      </div>

      {!data.from_file && <Notice tone="info">No universe file: the collector is following the dashboard's names with the close snapshot and option candles only.</Notice>}

      <div className="stats">
        <Stat
          label="Option minute data"
          value={minuteDays ? `${minuteDays} session${minuteDays === 1 ? "" : "s"}` : "None yet"}
          sub={firstMinute ? `since ${fullDate(firstMinute)}` : plan ? `first session ${fullDate(`${plan.for}T12:00:00Z`)}` : "from the next session"}
        />
        <Stat
          label="Option contracts followed"
          value={compact(data.counts.listed_contracts ?? plan?.listed ?? null)}
          sub={`${data.counts.option_names} names, every contract within two years`}
        />
        <Stat label="Daily history" value={daily ? new Date(daily).getFullYear() : NA} sub="the earliest daily bar stored" />
        <Stat
          label="Option implied vol"
          value={optionIv ? new Date(optionIv).getFullYear() : NA}
          sub={greeksFrom ? `per contract, daily; Greeks each minute since ${fullDate(greeksFrom)}` : "per contract, daily; Greeks each minute from the next session"}
        />
        <Stat
          label="Collected"
          value={applicable.length ? `${Math.round((collected / applicable.length) * 100)}%` : NA}
          sub={`${collected} of ${applicable.length} instrument datasets`}
        />
        <Stat label="Stored" value={bytes(stored)} sub={data.disk?.free ? `${bytes(data.disk.free)} free on the disk` : undefined} />
      </div>

      <div className="views" role="tablist" aria-label="Inventory views">
        {VIEWS.map(([key, text]) => (
          <button key={key} type="button" role="tab" aria-selected={view === key} onClick={() => setQuery("view", key === "timeline" ? null : key)}>
            {text}
          </button>
        ))}
      </div>

      {(view === "timeline" || view === "coverage") && filters}
      {body}
      <p className="sub">Updated {ago(data.generated)}.</p>
      <TipBox tip={tip} />
    </div>
  );
}

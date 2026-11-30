// One name: the four readings, the expected moves, implied against realized over time, the term
// structure with each expiry against its neighbors, and one expiry's chain flagged by contract.
import { useMemo, useState } from "react";

import { type Chain, type Expiries, type Side, type Signal, type SymbolDetail, type Thresholds, useApi } from "../api";
import { Chart, type Mark, type Series, type TipRow } from "../components/Chart";
import { Dot, FlagChip, Notice, Panel, Stat, Verdict } from "../components/ui";
import { NA, ago, axisPct, clock, day, num, pct, pm, pmNum, pts, ratio } from "../format";
import { Link, setQuery } from "../router";

const RANGES = { "6M": 126, "1Y": 252, "2Y": 504 } as const;

function threshold(key: Signal["key"], t: Thresholds): string {
  switch (key) {
    case "iv_rank":
      return `Rich at ${pct(t.iv_rank[0], 0)} or more, cheap at ${pct(t.iv_rank[1], 0)} or less.`;
    case "vrp":
      return `Rich at ${ratio(t.vrp_ratio[0])} or more, cheap at ${ratio(t.vrp_ratio[1])} or less.`;
    case "move":
      return `A fair price is beaten ${pct(t.priced_breach, 0)} of the time. Rich at ${pct(t.breach[0], 0)} or less, cheap at ${pct(t.breach[1], 0)} or more.`;
    case "term":
      return `Rich when inverted past ${t.term_pts[0]} pt, cheap when steeper than +${t.term_pts[1]} pts.`;
  }
}

function headline(s: Signal, d: SymbolDetail): string {
  switch (s.key) {
    case "iv_rank":
      return pct(d.iv_rank, 0);
    case "vrp":
      return ratio(d.vrp_ratio);
    case "move":
      return d.breach === null ? NA : `${pct(d.breach, 0)} beaten`;
    case "term":
      return pts(d.term_slope);
  }
}

export function SymbolPage({ symbol, expiry, live }: { symbol: string; expiry: string | null; live: boolean }) {
  const { data: d, error, loading } = useApi<SymbolDetail>(`/api/symbol/${encodeURIComponent(symbol)}`, 60_000);
  const [range, setRange] = useState<keyof typeof RANGES>("1Y");

  if (error && !d) return <Notice tone="risk">{symbol}: {error}</Notice>;
  if (!d) return <div className="empty">Loading {symbol}. A symbol seen for the first time backfills its daily history first.</div>;

  return (
    <div className="stack" style={loading ? { opacity: 0.85 } : undefined}>
      <div className="page-head">
        <div>
          <p className="crumb">
            <Link to="/screen">Vol screen</Link> / {d.symbol}
          </p>
          <h1>
            {d.symbol} <span className="h1-sub">{d.name}</span>
          </h1>
          <p className="lede">
            {num(d.spot)} <span className="sub-inline">{d.spot_source}</span> · IV from {d.iv_source || "no source"}
            {d.asof && d.asof.length > 10 ? `, ${ago(d.asof)}` : ""}
            {d.earnings_days !== null && d.earnings_days >= 0 ? ` · earnings in ${d.earnings_days} d (${day(d.earnings_date)})` : ""}
          </p>
        </div>
        <Verdict verdict={d.verdict} score={d.score} known={d.known} />
      </div>

      <div className="readings">
        {d.signals.map((s) => (
          <div key={s.key} className="reading-card">
            <div className="stat-label">
              <Dot points={s.points} /> {s.label}
            </div>
            <div className="stat-value">{headline(s, d)}</div>
            <p>{s.reading}</p>
            <p className="sub">{threshold(s.key, d.thresholds)}</p>
          </div>
        ))}
      </div>

      <div className="stats">
        <Stat label="Priced move, next session" value={pm(d.move_1d_pct, 2)} sub={d.spot && d.move_1d_pct ? pmNum(d.spot * d.move_1d_pct) : undefined} />
        <Stat label="Priced move, 30 days" value={pm(d.move_pct)} sub={`${pmNum(d.move)}, 1 SD`} />
        <Stat label="IV 30d" value={pct(d.iv)} sub={d.iv_percentile !== null ? `percentile ${pct(d.iv_percentile, 0)}` : undefined} />
        <Stat label="Realized 21d" value={pct(d.rv)} sub={d.hv30 !== null ? `tastytrade HV30 ${pct(d.hv30)}` : undefined} />
        <Stat
          label="IV − RV"
          value={pts(d.vrp)}
          sub={d.vrp_percentile !== null ? `higher than on ${pct(d.vrp_percentile, 0)} of past days` : "history still building"}
        />
      </div>

      <HistoryPanel d={d} range={range} setRange={setRange} />
      <TermPanel d={d} />
      <ChainSection symbol={d.symbol} chosen={expiry} live={live} />
    </div>
  );
}

function HistoryPanel({ d, range, setRange }: { d: SymbolDetail; range: keyof typeof RANGES; setRange: (r: keyof typeof RANGES) => void }) {
  const rows = d.history.slice(-RANGES[range]);
  const series: Series[] = useMemo(() => {
    const t = (iso: string) => Date.parse(`${iso}T12:00:00`);
    return [
      { key: "iv", label: "Implied 30d", color: "var(--accent)", points: rows.map((r) => ({ x: t(r.date), y: r.iv })) },
      { key: "rv", label: "Realized 21d", color: "var(--series-ref)", points: rows.map((r) => ({ x: t(r.date), y: r.rv })) },
    ];
  }, [rows]);
  const byX = new Map(rows.map((r) => [Date.parse(`${r.date}T12:00:00`), r]));
  const hasIv = rows.some((r) => r.iv !== null);
  return (
    <Panel
      title="Implied against realized"
      meta={
        <div className="seg" role="group" aria-label="Range">
          {(Object.keys(RANGES) as (keyof typeof RANGES)[]).map((k) => (
            <button key={k} type="button" aria-pressed={range === k} onClick={() => setRange(k)}>
              {k}
            </button>
          ))}
        </div>
      }
      table={
        <div className="table-wrap tall">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Date</th>
                <th className="num">Close</th>
                <th className="num">Implied</th>
                <th className="num">Realized</th>
                <th className="num">Gap</th>
              </tr>
            </thead>
            <tbody>
              {[...rows].reverse().map((r) => (
                <tr key={r.date}>
                  <td>{r.date}</td>
                  <td className="num">{num(r.close)}</td>
                  <td className="num">{pct(r.iv)}</td>
                  <td className="num">{pct(r.rv)}</td>
                  <td className="num">{r.iv !== null && r.rv !== null ? pts(r.iv - r.rv) : NA}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      }
    >
      {!hasIv && <p className="sub">No implied vol history stored for {d.symbol} yet: it builds with every metrics pull and the candle backfill.</p>}
      <Chart
        title={`${d.symbol} implied and realized vol`}
        series={series}
        gap={{ a: "iv", b: "rv" }}
        x={{ kind: "time", format: (v) => new Date(v).toLocaleDateString() }}
        y={{ format: axisPct }}
        endLabel={(s, last) => `${s.key === "iv" ? "IV" : "RV"} ${pct(last.y)}`}
        legend={
          <>
            <span className="legend-item">
              <i className="swatch swatch-rich" /> implied above realized
            </span>
            <span className="legend-item">
              <i className="swatch swatch-cheap" /> implied below
            </span>
          </>
        }
        tip={(x) => {
          const r = byX.get(x);
          return {
            title: new Date(x).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }),
            rows: [
              { label: "implied", value: pct(r?.iv ?? null), color: "var(--accent)" },
              { label: "realized", value: pct(r?.rv ?? null), color: "var(--series-ref)" },
              { label: "gap", value: r && r.iv !== null && r.rv !== null ? pts(r.iv - r.rv) : NA },
            ],
          };
        }}
      />
    </Panel>
  );
}

function TermPanel({ d }: { d: SymbolDetail }) {
  const term = d.term;
  const hasPrior = term.some((r) => r.iv_prior != null);
  const series: Series[] = [
    { key: "now", label: "Now", color: "var(--accent)", dots: true, points: term.map((r) => ({ x: r.dte, y: r.iv })) },
    ...(hasPrior
      ? [{ key: "prior", label: `A week ago${d.term_prior_asof ? ` (${day(d.term_prior_asof)})` : ""}`, color: "var(--series-ref)", points: term.map((r) => ({ x: r.dte, y: r.iv_prior ?? null })) }]
      : []),
  ];
  const marks: Mark[] = term.filter((r) => r.flag).map((r) => ({ x: r.dte, y: r.iv, color: `var(--${r.flag})`, label: r.flag }));
  const byDte = new Map(term.map((r) => [r.dte, r]));
  return (
    <Panel
      title="Term structure"
      meta={<span>{d.term_asof ? `As of ${d.term_asof.length > 10 ? clock(d.term_asof) : `the ${day(d.term_asof)} close`}` : "No per-expiry IV"}</span>}
      table={
        <div className="table-wrap">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Expiry</th>
                <th className="num">Days</th>
                <th className="num">IV</th>
                {hasPrior && <th className="num">Week ago</th>}
                <th className="num">Neighbors imply</th>
                <th className="num">Against them</th>
                <th className="num">1 SD move</th>
                <th>Flag</th>
              </tr>
            </thead>
            <tbody>
              {term.map((r) => (
                <tr key={r.expiry}>
                  <td>{day(r.expiry)}</td>
                  <td className="num">{r.dte}</td>
                  <td className="num">{pct(r.iv)}</td>
                  {hasPrior && <td className="num">{pct(r.iv_prior ?? null)}</td>}
                  <td className="num">{pct(r.curve_iv)}</td>
                  <td className="num">{pts(r.vs_curve, 1)}</td>
                  <td className="num">
                    {pmNum(r.move)} <span className="sub-inline">{pm(r.move_pct)}</span>
                  </td>
                  <td>
                    <FlagChip flag={r.flag} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      }
    >
      {term.length ? (
        <Chart
          title={`${d.symbol} implied vol by days to expiry`}
          series={series}
          marks={marks}
          x={{ kind: "number", format: (v) => `${Math.round(v)}d` }}
          y={{ format: axisPct }}
          legend={
            marks.length ? (
              <span className="legend-item">
                <i className="dot dot-rich" />
                <i className="dot dot-cheap" /> off the curve through its neighbors by {d.thresholds.neighbor_pts} pts or more
              </span>
            ) : undefined
          }
          tip={(x) => {
            const r = byDte.get(x);
            const rows: TipRow[] = [
              { label: "IV now", value: pct(r?.iv ?? null), color: "var(--accent)" },
              ...(hasPrior ? [{ label: "a week ago", value: pct(r?.iv_prior ?? null), color: "var(--series-ref)" }] : []),
              { label: "neighbors imply", value: pct(r?.curve_iv ?? null) },
              { label: "1 SD move", value: r ? `${pmNum(r.move)} (${pm(r.move_pct)})` : NA },
            ];
            if (r?.flag) rows.push({ label: "against neighbors", value: `${r.flag}, ${pts(r.vs_curve, 1)}` });
            return { title: r ? `${day(r.expiry)}, ${r.dte} days` : "", rows };
          }}
        />
      ) : (
        <div className="empty">No per-expiry IV stored for {d.symbol}. It comes with tastytrade's market metrics.</div>
      )}
    </Panel>
  );
}

function defaultExpiry(list: { expiry: string; dte: number }[]): string | null {
  return (list.find((e) => e.dte >= 25) ?? list[list.length - 1])?.expiry ?? null;
}

function ChainSection({ symbol, chosen, live }: { symbol: string; chosen: string | null; live: boolean }) {
  const ex = useApi<Expiries>(`/api/symbol/${encodeURIComponent(symbol)}/expiries`);
  const list = ex.data?.expiries ?? [];
  const expiry = chosen && list.some((e) => e.expiry === chosen) ? chosen : defaultExpiry(list);
  const chain = useApi<Chain>(expiry ? `/api/symbol/${encodeURIComponent(symbol)}/chain?expiry=${expiry}` : null, live ? 30_000 : 0);
  const [all, setAll] = useState(false);
  const c = chain.data;

  return (
    <>
      <div className="section-head">
        <h2>Chain</h2>
        <label className="inline">
          <span>Expiry</span>
          <select value={expiry ?? ""} onChange={(e) => setQuery("expiry", e.target.value)} disabled={!list.length}>
            {list.map((e) => (
              <option key={e.expiry} value={e.expiry}>
                {day(e.expiry)} · {e.dte} d
              </option>
            ))}
          </select>
        </label>
        <button type="button" className="toggle" onClick={() => setAll(!all)} aria-pressed={all} disabled={!c}>
          {all ? "Within 1 SD" : "All strikes"}
        </button>
        {c && (
          <span className="sub-inline">
            {c.source}
            {c.stored ? ", latest stored pull" : ""} · {clock(c.asof)}
            {c.coverage != null && c.coverage < 0.95 ? ` · ${pct(c.coverage, 0)} of contracts quoted` : ""}
          </span>
        )}
      </div>
      {ex.error && <Notice tone="warn">No expiries for {symbol}: {ex.error}</Notice>}
      {chain.error && !c && <Notice tone="warn">{chain.error}</Notice>}
      {!c && expiry && !chain.error && <div className="empty">Loading the {day(expiry)} chain.</div>}
      {c && <ChainView c={c} all={all} stale={chain.loading} />}
    </>
  );
}

function smileSide(r: Chain["rows"][number]): Side | null {
  if (r.call?.otm) return r.call;
  if (r.put?.otm) return r.put;
  return null;
}

function ChainView({ c, all, stale }: { c: Chain; all: boolean; stale: boolean }) {
  const s = c.summary;
  // Near the money: strikes within 1 SD of spot in the table and 2.5 SD on the chart, from the
  // move priced to this expiry; the toggle shows every strike in both.
  const sd = s.move ?? c.spot * 0.05;
  const inside = (k: number, n: number) => all || Math.abs(k - c.spot) <= n * sd;
  const smile = c.rows
    .map((r) => ({ strike: r.strike, side: smileSide(r) }))
    .filter((p) => p.side && p.side.iv !== null && inside(p.strike, 2.5)) as { strike: number; side: Side }[];
  const byStrike = new Map(smile.map((p) => [p.strike, p.side]));
  const series: Series[] = [
    { key: "iv", label: "IV at the mid, out of the money", color: "var(--accent)", dots: true, line: false, points: smile.map((p) => ({ x: p.strike, y: p.side.iv })) },
    { key: "fit", label: "What neighboring strikes imply", color: "var(--series-ref)", points: smile.map((p) => ({ x: p.strike, y: p.side.fit_iv })) },
  ];
  const whiskers = smile
    .filter((p) => p.side.iv_bid !== null && p.side.iv_ask !== null)
    .map((p) => ({ x: p.strike, y0: p.side.iv_bid as number, y1: p.side.iv_ask as number }));
  const marks: Mark[] = smile.filter((p) => p.side.flag).map((p) => ({ x: p.strike, y: p.side.iv as number, color: `var(--${p.side.flag})`, label: p.side.flag }));
  const rows = c.rows.filter((r) => inside(r.strike, 1));
  const atm = c.rows.reduce<number | null>((best, r) => (best === null || Math.abs(r.strike - c.spot) < Math.abs(best - c.spot) ? r.strike : best), null);
  const flagged = c.rows.flatMap((r) => [r.call, r.put]).filter((x) => x?.flag);

  const side = (x: Side | null) =>
    x ? (
      <>
        <td className={`num ${x.otm ? "" : "itm"}`}>{num(x.bid)}</td>
        <td className={`num ${x.otm ? "" : "itm"}`}>{num(x.ask)}</td>
        <td className={`num ${x.otm ? "" : "itm"}`}>{pct(x.iv)}</td>
        <td className={`num ${x.otm ? "" : "itm"}`} title="Mid IV against what the neighboring strikes imply here">
          {pts(x.vs_smile, 1)}
        </td>
        <td className={`num ${x.otm ? "" : "itm"}`} title="IV against 21-session realized vol">
          {pts(x.vs_rv, 1, 0)}
        </td>
        <td className={x.otm ? "" : "itm"}>
          <FlagChip flag={x.flag} />
        </td>
      </>
    ) : (
      <td colSpan={6} className="itm" />
    );

  return (
    <div className="stack" style={stale ? { opacity: 0.6 } : undefined}>
      <div className="stats">
        <Stat label="ATM IV" value={pct(s.atm_iv)} sub={`realized ${pct(s.rv)}, ${s.atm_iv !== null && s.rv !== null ? pts(s.atm_iv - s.rv) : NA}`} />
        <Stat label="Straddle" value={num(s.straddle)} sub={s.straddle_strike !== null ? `at the ${num(s.straddle_strike, 1)} strike` : undefined} />
        <Stat label="1 SD move to expiry" value={pmNum(s.move)} sub={`${pm(s.move_pct)} over ${c.dte} days`} />
        <Stat label="Rich" value={String(s.rich)} sub={`bid over the smile by ${c.thresholds.smile_pts} pts or more`} />
        <Stat label="Cheap" value={String(s.cheap)} sub={`ask under the smile by ${c.thresholds.smile_pts} pts or more`} />
      </div>

      <Panel
        title={`Smile, ${day(c.expiry)}`}
        meta={<span>forward {num(s.forward)} · rate {pct(c.rate, 2)} ({c.rate_source})</span>}
        table={
          <div className="table-wrap tall">
            <table className="grid-table">
              <thead>
                <tr>
                  <th className="num">Strike</th>
                  <th className="num">IV bid</th>
                  <th className="num">IV mid</th>
                  <th className="num">IV ask</th>
                  <th className="num">Neighbors imply</th>
                  <th>Flag</th>
                </tr>
              </thead>
              <tbody>
                {smile.map((p) => (
                  <tr key={p.strike}>
                    <td className="num">{num(p.strike, 1)}</td>
                    <td className="num">{pct(p.side.iv_bid)}</td>
                    <td className="num">{pct(p.side.iv)}</td>
                    <td className="num">{pct(p.side.iv_ask)}</td>
                    <td className="num">{pct(p.side.fit_iv)}</td>
                    <td>
                      <FlagChip flag={p.side.flag} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        }
      >
        <Chart
          title={`${c.symbol} ${c.expiry} implied vol by strike`}
          series={series}
          whiskers={whiskers}
          marks={marks}
          rule={{ x: c.spot, label: `spot ${num(c.spot)}` }}
          x={{ kind: "number", format: (v) => num(v, 0) }}
          y={{ format: axisPct }}
          height={280}
          legend={
            <span className="legend-item">
              <svg width="8" height="12" aria-hidden="true">
                <line x1="4" y1="1" x2="4" y2="11" stroke="var(--accent)" strokeOpacity="0.35" strokeWidth="2" strokeLinecap="round" />
              </svg>
              IV at the bid and the ask
            </span>
          }
          tip={(x) => {
            const p = byStrike.get(x);
            const rows: TipRow[] = [
              { label: "IV at the mid", value: pct(p?.iv ?? null), color: "var(--accent)" },
              { label: "neighbors imply", value: pct(p?.fit_iv ?? null), color: "var(--series-ref)" },
              { label: "bid to ask", value: p ? `${pct(p.iv_bid)} to ${pct(p.iv_ask)}` : NA },
              { label: "against realized", value: pts(p?.vs_rv ?? null, 1, 0) },
            ];
            if (p?.flag) rows.push({ label: "flag", value: p.flag });
            return { title: `${num(x, 1)} ${x >= s.forward ? "call" : "put"}`, rows };
          }}
        />
      </Panel>

      <Panel
        title="Contracts"
        meta={<span>{flagged.length ? `${flagged.length} flagged` : "Nothing flagged"}</span>}
      >
        <div className="table-wrap tall">
          <table className="grid-table chain">
            <thead>
              <tr>
                <th colSpan={6} className="side-head">
                  Calls
                </th>
                <th />
                <th colSpan={6} className="side-head">
                  Puts
                </th>
              </tr>
              <tr>
                {["Bid", "Ask", "IV", "vs smile", "vs RV", ""].map((h, i) => (
                  <th key={`c${i}`} className={i < 5 ? "num" : undefined}>
                    {h}
                  </th>
                ))}
                <th className="num strike">Strike</th>
                {["Bid", "Ask", "IV", "vs smile", "vs RV", ""].map((h, i) => (
                  <th key={`p${i}`} className={i < 5 ? "num" : undefined}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.strike} className={r.strike === atm ? "atm" : undefined}>
                  {side(r.call)}
                  <td className="num strike">{num(r.strike, r.strike % 1 ? 1 : 0)}</td>
                  {side(r.put)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="sub">
          Shaded: in the money, never flagged (mostly intrinsic, wide, and carrying early-exercise value). vs smile is the mid's IV against what the neighboring
          strikes imply at that strike; vs RV is IV minus 21-session realized vol, in points.
        </p>
      </Panel>
    </div>
  );
}

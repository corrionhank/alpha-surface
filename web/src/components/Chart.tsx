// One SVG chart for every plot in the app: lines over a time or numeric x, optional dots, flagged
// marks, bid-ask whiskers, a vertical rule, a soft fill under a line, a shaded gap between two
// lines (warm where the first is above, cool where it is below), and a pane of bars beneath the
// plot that shares its x axis (volume under price) with its own scale and a moving-average line;
// on a time axis the bars roll up to weeks or months when days would be thinner than two pixels.
// Hover or arrow keys move a crosshair that snaps to the nearest x and one tooltip lists every
// series there. Colors are CSS variables.
import {
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  type RefObject,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";

import { niceTicks, timeTicks } from "../format";

export type Pt = { x: number; y: number | null };
export type Series = { key: string; label: string; color: string; points: Pt[]; dots?: boolean; line?: boolean; area?: boolean };
export type Mark = { x: number; y: number; color: string; label: string };
export type Whisker = { x: number; y0: number; y1: number };
export type TipRow = { label: string; value: string; color?: string };
/** One bar for candlesticks: up bars hollow, down bars filled, in one hue. */
export type Ohlc = { x: number; o: number | null; h: number | null; l: number | null; c: number | null };

type Props = {
  title: string;
  series: Series[];
  marks?: Mark[];
  whiskers?: Whisker[];
  gap?: { a: string; b: string };
  x: { kind: "time" | "number"; format: (v: number) => string };
  y: { format: (v: number, step: number) => string };
  rule?: { x: number; label: string };
  /** Candlesticks drawn under the series, on the same axes. */
  ohlc?: Ohlc[];
  /** Tick positions on x in place of the computed ones (an ordinal axis labels its own). */
  ticks?: number[];
  /** Room on either side of x, in x units: half a bar keeps the first and last candles whole. */
  xPad?: number;
  /** Bars in their own pane under the plot, on the same x: a second measure never shares the y axis.
   *  `average` draws the moving average of that many bars as a line over them. */
  sub?: { label: string; points: Pt[]; format: (v: number) => string; average?: number; height?: number; unit?: string };
  tip: (x: number) => { title: string; rows: TipRow[] };
  endLabel?: (s: Series, last: Pt) => string;
  legend?: ReactNode;
  height?: number;
};

const M = { top: 14, bottom: 26, left: 52 };
const DAY = 86400e3;

type Bar = { x0: number; x1: number; x: number; y: number };

/** The pane's bars: one per point, or summed per week (from Monday) or month on a time axis
 *  when a day's bar would be thinner than two pixels. */
export function rollUp(points: Pt[], plotW: number, time: boolean): { bars: Bar[]; unit: "" | "week" | "month" } {
  const pts = points.filter((p): p is { x: number; y: number } => p.y !== null && Number.isFinite(p.y) && p.y >= 0);
  if (!pts.length) return { bars: [], unit: "" };
  const weeks = Math.max(1, (pts[pts.length - 1].x - pts[0].x) / (7 * DAY));
  const unit = !time || plotW / pts.length >= 2 ? "" : plotW / weeks >= 2.5 ? "week" : "month";
  if (!unit) return { bars: pts.map((p) => ({ x0: p.x, x1: p.x, x: p.x, y: p.y })), unit };
  const key = (t: number) => {
    const d = new Date(t);
    if (unit === "month") return new Date(d.getFullYear(), d.getMonth(), 1).getTime();
    const monday = new Date(d.getFullYear(), d.getMonth(), d.getDate() - ((d.getDay() + 6) % 7));
    return monday.getTime();
  };
  const out: Bar[] = [];
  for (const p of pts) {
    const k = key(p.x);
    const last = out[out.length - 1];
    if (last && last.x === k) {
      last.y += p.y;
      last.x1 = p.x;
    } else out.push({ x0: p.x, x1: p.x, x: k, y: p.y });
  }
  return { bars: out, unit };
}

export function useWidth<T extends HTMLElement>(): [RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(640);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(280, Math.floor(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

function linePath(points: Pt[], sx: (v: number) => number, sy: (v: number) => number): string {
  let d = "";
  let open = false;
  for (const p of points) {
    if (p.y === null || !Number.isFinite(p.y)) {
      open = false;
      continue;
    }
    d += `${open ? "L" : "M"}${sx(p.x).toFixed(1)},${sy(p.y).toFixed(1)}`;
    open = true;
  }
  return d;
}

export function Chart(props: Props) {
  const { series, marks = [], whiskers = [], height = 260 } = props;
  const [wrap, width] = useWidth<HTMLDivElement>();
  const [active, setActive] = useState<number | null>(null);
  const [pointer, setPointer] = useState<{ x: number; y: number } | null>(null);
  const clipId = useId().replace(/:/g, "");
  const right = props.endLabel ? 104 : 16;
  const plotW = width - M.left - right;
  const band = props.sub ? { h: props.sub.height ?? Math.round((height - M.top - M.bottom) * 0.24), gap: 14 } : { h: 0, gap: 0 };
  const plotH = height - M.top - M.bottom - band.h - band.gap;

  const xs = useMemo(() => {
    const set = new Set<number>();
    for (const s of series) for (const p of s.points) if (p.y !== null && Number.isFinite(p.y)) set.add(p.x);
    for (const b of props.ohlc ?? []) if (b.c !== null && Number.isFinite(b.c)) set.add(b.x);
    return [...set].sort((a, b) => a - b);
  }, [series, props.ohlc]);

  const geo = useMemo(() => {
    const ys: number[] = [];
    for (const s of series) for (const p of s.points) if (p.y !== null && Number.isFinite(p.y)) ys.push(p.y);
    for (const w of whiskers) ys.push(w.y0, w.y1);
    for (const m of marks) ys.push(m.y);
    for (const b of props.ohlc ?? []) for (const v of [b.h, b.l, b.c]) if (v !== null && Number.isFinite(v)) ys.push(v);
    const xsAll = [...xs, ...marks.map((m) => m.x), ...(props.rule ? [props.rule.x] : [])];
    let x0 = Math.min(...xsAll);
    let x1 = Math.max(...xsAll);
    if (!(x1 > x0)) [x0, x1] = [x0 - 1, x0 + 1];
    if (props.xPad) [x0, x1] = [x0 - props.xPad, x1 + props.xPad];
    let y0 = Math.min(...ys);
    let y1 = Math.max(...ys);
    if (!(y1 > y0)) [y0, y1] = [y0 * 0.9, y0 * 1.1 || 1];
    const pad = (y1 - y0) * 0.08;
    const yt = niceTicks(y0 - pad, y1 + pad, Math.max(3, Math.round(plotH / 52)));
    y0 = Math.min(y0 - pad, yt[0]);
    y1 = Math.max(y1 + pad, yt[yt.length - 1]);
    const sx = (v: number) => M.left + ((v - x0) / (x1 - x0)) * plotW;
    const sy = (v: number) => M.top + (1 - (v - y0) / (y1 - y0)) * plotH;
    const count = Math.max(2, Math.round(plotW / 90));
    const time = props.x.kind === "time" ? timeTicks(x0, x1, count) : null;
    const xt = props.ticks ?? (time ? time.at : niceTicks(x0, x1, count));
    const xl = time ? time.label : props.x.format;
    const step = yt.length > 1 ? yt[1] - yt[0] : Math.abs(y1 - y0);
    return { x0, x1, sx, sy, xt, xl, step, yt: yt.filter((t) => t >= y0 && t <= y1), empty: !ys.length };
  }, [series, whiskers, marks, xs, plotW, plotH, props.rule, props.x.kind, props.ohlc, props.ticks, props.xPad]);

  if (geo.empty) return <div className="empty">No data to plot yet.</div>;
  const { sx, sy } = geo;
  const top = M.top;
  const bottom = M.top + plotH;
  const floor = bottom + band.gap + band.h; // where the x axis sits: under the band when there is one
  const rolled = rollUp(props.sub?.points ?? [], plotW, props.x.kind === "time");
  const subBars = rolled.bars;
  const subTicks = niceTicks(0, subBars.reduce((m, b) => Math.max(m, b.y), 0), 2);
  const subMax = Math.max(subTicks[subTicks.length - 1] ?? 0, subBars.reduce((m, b) => Math.max(m, b.y), 0));
  const subY = (v: number) => floor - (v / (subMax || 1)) * band.h;
  // A bar sits at the middle of its sessions: a day, or a week's or month's first to last.
  const mids = subBars.map((b) => sx(b.x0) + (sx(b.x1) - sx(b.x0)) / 2);
  let slot = plotW / 4;
  for (let i = 1; i < mids.length; i += 1) slot = Math.min(slot, mids[i] - mids[i - 1]);
  const subW = Math.min(14, Math.max(1, slot * 0.7));
  const per = rolled.unit === "week" ? 5 : rolled.unit === "month" ? 21 : 1;
  const avgN = props.sub?.average ? Math.max(2, Math.round(props.sub.average / per)) : 0;
  let avgPath = "";
  if (avgN && subBars.length >= avgN) {
    let sum = 0;
    subBars.forEach((b, i) => {
      sum += b.y;
      if (i >= avgN) sum -= subBars[i - avgN].y;
      if (i >= avgN - 1) avgPath += `${avgPath ? "L" : "M"}${mids[i].toFixed(1)},${subY(sum / avgN).toFixed(1)}`;
    });
  }
  const areas = series
    .filter((s) => s.area && s.line !== false)
    .map((s) => {
      const pts = s.points.filter((p): p is { x: number; y: number } => p.y !== null && Number.isFinite(p.y));
      if (pts.length < 2) return null;
      const d = `${linePath(pts, sx, sy)}L${sx(pts[pts.length - 1].x).toFixed(1)},${bottom}L${sx(pts[0].x).toFixed(1)},${bottom}Z`;
      return { key: s.key, color: s.color, d };
    })
    .filter((a): a is { key: string; color: string; d: string } => a !== null);

  const gapSeries = props.gap && [series.find((s) => s.key === props.gap?.a), series.find((s) => s.key === props.gap?.b)];
  let gap: { area: string; under: string; over: string } | null = null;
  if (gapSeries && gapSeries[0] && gapSeries[1]) {
    const b = new Map(gapSeries[1].points.filter((p) => p.y !== null).map((p) => [p.x, p.y as number]));
    const both = gapSeries[0].points.filter((p) => p.y !== null && b.has(p.x)) as { x: number; y: number }[];
    if (both.length > 1) {
      const a = both.map((p) => `${sx(p.x).toFixed(1)},${sy(p.y).toFixed(1)}`).join("L");
      const back = [...both].reverse().map((p) => `${sx(p.x).toFixed(1)},${sy(b.get(p.x) as number).toFixed(1)}`).join("L");
      const first = sx(both[0].x).toFixed(1);
      const last = sx(both[both.length - 1].x).toFixed(1);
      gap = {
        area: `M${a}L${back}Z`,
        under: `M${a}L${last},${bottom}L${first},${bottom}Z`,
        over: `M${a}L${last},${top}L${first},${top}Z`,
      };
    }
  }

  const pick = (px: number) => {
    if (!xs.length) return null;
    const v = geo.x0 + ((px - M.left) / plotW) * (geo.x1 - geo.x0);
    let lo = 0;
    let hi = xs.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (xs[mid] < v) lo = mid;
      else hi = mid;
    }
    return Math.abs(xs[lo] - v) <= Math.abs(xs[hi] - v) ? lo : hi;
  };

  const move = (e: PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    setPointer({ x: e.clientX - box.left, y: e.clientY - box.top });
    setActive(pick(e.clientX - box.left));
  };
  const key = (e: KeyboardEvent<SVGSVGElement>) => {
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault();
      const step = e.key === "ArrowRight" ? 1 : -1;
      setActive((i) => Math.min(xs.length - 1, Math.max(0, (i ?? (step > 0 ? -1 : xs.length)) + step)));
      setPointer(null);
    } else if (e.key === "Escape") setActive(null);
  };

  const ax = active !== null ? xs[active] : null;
  const tip = ax !== null ? props.tip(ax) : null;

  const labels: { y: number; text: string; color: string }[] = [];
  if (props.endLabel) {
    const want = series
      .map((s) => {
        const last = [...s.points].reverse().find((p) => p.y !== null && Number.isFinite(p.y));
        return last ? { y: sy(last.y as number), text: props.endLabel!(s, last), color: s.color } : null;
      })
      .filter((l): l is { y: number; text: string; color: string } => l !== null)
      .sort((a, b) => a.y - b.y);
    // Lines that end close together keep their labels: spread them apart rather than drop one.
    for (let i = 1; i < want.length; i += 1) if (want[i].y - want[i - 1].y < 15) want[i].y = want[i - 1].y + 15;
    const over = want.length ? want[want.length - 1].y - bottom : 0;
    if (over > 0) for (const l of want) l.y -= over;
    labels.push(...want);
  }

  const tipLeft = pointer ? pointer.x : ax !== null ? sx(ax) : 0;
  return (
    <div className="chart" ref={wrap}>
      <div className="legend">
        {series.map((s) => (
          <span key={s.key} className="legend-item">
            <svg width="16" height="10" aria-hidden="true">
              {s.line === false ? (
                <circle cx="8" cy="5" r="4" fill={s.color} />
              ) : (
                <line x1="1" y1="5" x2="15" y2="5" stroke={s.color} strokeWidth="2" strokeLinecap="round" />
              )}
            </svg>
            {s.label}
          </span>
        ))}
        {props.legend}
      </div>
      <svg
        width={width}
        height={height}
        role="img"
        aria-label={props.title}
        tabIndex={0}
        onPointerMove={move}
        onPointerLeave={() => {
          setActive(null);
          setPointer(null);
        }}
        onKeyDown={key}
        onBlur={() => setActive(null)}
      >
        <defs>
          {areas.map((a) => (
            <linearGradient key={a.key} id={`${clipId}a${a.key.replace(/[^A-Za-z0-9]/g, "")}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" style={{ stopColor: a.color, stopOpacity: 0.16 }} />
              <stop offset="1" style={{ stopColor: a.color, stopOpacity: 0 }} />
            </linearGradient>
          ))}
          {gap && (
            <>
              <clipPath id={`${clipId}u`}>
                <path d={gap.under} />
              </clipPath>
              <clipPath id={`${clipId}o`}>
                <path d={gap.over} />
              </clipPath>
            </>
          )}
        </defs>
        {geo.yt.map((t) => (
          <g key={`y${t}`}>
            <line className="grid" x1={M.left} x2={M.left + plotW} y1={sy(t)} y2={sy(t)} />
            <text className="tick" x={M.left - 8} y={sy(t)} dy="0.32em" textAnchor="end">
              {props.y.format(t, geo.step)}
            </text>
          </g>
        ))}
        <line className="axis" x1={M.left} x2={M.left + plotW} y1={floor} y2={floor} />
        {geo.xt.map((t) => (
          <text key={`x${t}`} className="tick" x={sx(t)} y={floor + 17} textAnchor="middle">
            {geo.xl(t)}
          </text>
        ))}
        {props.sub && subMax > 0 && (
          <g>
            <line className="grid" x1={M.left} x2={M.left + plotW} y1={bottom + band.gap / 2} y2={bottom + band.gap / 2} />
            {subTicks.slice(1).map((t) => (
              <g key={`s${t}`}>
                <line className="grid" x1={M.left} x2={M.left + plotW} y1={subY(t)} y2={subY(t)} />
                <text className="tick" x={M.left - 8} y={subY(t)} dy="0.32em" textAnchor="end">
                  {props.sub?.format(t)}
                </text>
              </g>
            ))}
            {subBars.map((b, i) => {
              const h = Math.max(1, floor - subY(b.y));
              const on = ax !== null && ax >= b.x0 && ax <= b.x1;
              return <rect key={b.x} className={on ? "subbar subbar-on" : "subbar"} x={mids[i] - subW / 2} y={floor - h} width={subW} height={h} rx={subW >= 4 ? 1 : 0} />;
            })}
            {avgPath && <path className="subavg" d={avgPath} />}
            <text className="band-label" x={M.left + 6} y={bottom + band.gap / 2 + 13}>
              {props.sub.label}
              {rolled.unit ? ` by ${rolled.unit}` : ""}
              {avgPath ? ` and its ${avgN}-${rolled.unit || props.sub.unit || "session"} average` : ""}
            </text>
          </g>
        )}
        {areas.map((a) => (
          <path key={`area${a.key}`} d={a.d} fill={`url(#${clipId}a${a.key.replace(/[^A-Za-z0-9]/g, "")})`} />
        ))}
        {gap && (
          <>
            <path d={gap.area} fill="var(--rich)" fillOpacity="0.12" clipPath={`url(#${clipId}u)`} />
            <path d={gap.area} fill="var(--cheap)" fillOpacity="0.12" clipPath={`url(#${clipId}o)`} />
          </>
        )}
        {props.rule && (
          <g>
            <line className="rule" x1={sx(props.rule.x)} x2={sx(props.rule.x)} y1={top} y2={bottom} />
            <text className="tick" x={sx(props.rule.x) + 4} y={top + 10}>
              {props.rule.label}
            </text>
          </g>
        )}
        {whiskers.map((w) => (
          <line
            key={`w${w.x}`}
            x1={sx(w.x)}
            x2={sx(w.x)}
            y1={sy(w.y0)}
            y2={sy(w.y1)}
            stroke={series[0]?.color}
            strokeOpacity="0.35"
            strokeWidth="2"
            strokeLinecap="round"
          />
        ))}
        {props.ohlc && props.ohlc.length > 0 && (
          <g className="candles">
            {(() => {
              const step = props.ohlc.length > 1 ? Math.abs(sx(props.ohlc[1].x) - sx(props.ohlc[0].x)) : plotW / 4;
              const w = Math.max(1, Math.min(12, step * 0.64));
              return props.ohlc.map((b) => {
                if (b.o === null || b.h === null || b.l === null || b.c === null) return null;
                const up = b.c >= b.o;
                const top = sy(Math.max(b.o, b.c));
                const h = Math.max(1, sy(Math.min(b.o, b.c)) - top);
                return (
                  <g key={b.x} className={up ? "candle-up" : "candle-down"}>
                    <line x1={sx(b.x)} x2={sx(b.x)} y1={sy(b.h)} y2={sy(b.l)} />
                    <rect x={sx(b.x) - w / 2} y={top} width={w} height={h} />
                  </g>
                );
              });
            })()}
          </g>
        )}
        {series.map((s) =>
          s.line === false ? null : (
            <path key={s.key} d={linePath(s.points, sx, sy)} fill="none" stroke={s.color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
          ),
        )}
        {series.map((s) =>
          s.dots ? (
            <g key={`${s.key}-dots`}>
              {s.points.map((p) =>
                p.y === null ? null : <circle key={p.x} cx={sx(p.x)} cy={sy(p.y)} r="4" fill={s.color} stroke="var(--surface)" strokeWidth="2" />,
              )}
            </g>
          ) : null,
        )}
        {marks.map((m) => (
          <g key={`m${m.x}`}>
            <circle cx={sx(m.x)} cy={sy(m.y)} r="5" fill={m.color} stroke="var(--surface)" strokeWidth="2" />
            <text className="mark-label" x={sx(m.x)} y={sy(m.y) - 10} textAnchor="middle">
              {m.label}
            </text>
          </g>
        ))}
        {labels.map((l) => (
          <g key={l.text}>
            <circle cx={M.left + plotW + 10} cy={l.y} r="3.5" fill={l.color} />
            <text className="end-label" x={M.left + plotW + 18} y={l.y} dy="0.32em">
              {l.text}
            </text>
          </g>
        ))}
        {ax !== null && (
          <g pointerEvents="none">
            <line className="crosshair" x1={sx(ax)} x2={sx(ax)} y1={top} y2={floor} />
            {series.map((s) => {
              const p = s.points.find((q) => q.x === ax);
              return p && p.y !== null ? (
                <circle key={s.key} cx={sx(ax)} cy={sy(p.y)} r="4" fill={s.color} stroke="var(--surface)" strokeWidth="2" />
              ) : null;
            })}
          </g>
        )}
        <rect x={M.left} y={top} width={plotW} height={floor - top} fill="transparent" />
      </svg>
      {tip && (
        <div
          className="tooltip"
          role="status"
          style={{
            left: Math.min(Math.max(tipLeft + 14, 0), width - 200),
            top: pointer ? Math.max(pointer.y - 20, 0) : M.top,
          }}
        >
          <div className="tooltip-title">{tip.title}</div>
          {tip.rows.map((r) => (
            <div key={r.label} className="tooltip-row">
              {r.color ? (
                <svg width="12" height="8" aria-hidden="true">
                  <line x1="1" y1="4" x2="11" y2="4" stroke={r.color} strokeWidth="2" strokeLinecap="round" />
                </svg>
              ) : (
                <span className="tooltip-key" />
              )}
              <strong>{r.value}</strong>
              <span>{r.label}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

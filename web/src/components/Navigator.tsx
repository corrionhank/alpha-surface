// The whole series in a strip under a chart, with the stretch the chart shows as a box on it.
// Drag the box to move through history, drag its edges to widen or narrow it, click elsewhere to
// move it there. Arrow keys move it by a tenth of its width; with Shift they move its right edge;
// Home and End jump to either end. Positions are bar indices, so nights and weekends take no room.
import { type KeyboardEvent, type PointerEvent, useRef } from "react";

import { useWidth } from "./Chart";

type Drag = { mode: "move" | "from" | "to"; at: number; from: number; to: number };

export function Navigator({
  values,
  from,
  to,
  onChange,
  ticks,
  label,
}: {
  values: (number | null)[];
  from: number;
  to: number;
  onChange: (from: number, to: number) => void;
  ticks: { at: number; text: string }[];
  label: (i: number) => string;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const drag = useRef<Drag | null>(null);
  const n = values.length;
  const H = 66;
  const plotH = H - 20;
  const x = (i: number) => (n > 1 ? (i / (n - 1)) * (width - 2) + 1 : width / 2);
  const index = (px: number) => Math.round(Math.min(Math.max((px - 1) / Math.max(1, width - 2), 0), 1) * (n - 1));
  const finite = values.filter((v): v is number => v !== null && Number.isFinite(v));
  const lo = finite.length ? Math.min(...finite) : 0;
  const hi = finite.length ? Math.max(...finite) : 1;
  const y = (v: number) => 4 + (1 - (v - lo) / (hi - lo || 1)) * (plotH - 8);
  const every = Math.max(1, Math.floor(n / Math.max(300, width)));
  let line = "";
  let first = -1;
  let last = -1;
  for (let i = 0; i < n; i += every) {
    const v = values[i];
    if (v === null || !Number.isFinite(v)) continue;
    line += `${line ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
    if (first < 0) first = i;
    last = i;
  }
  const area = line && first >= 0 ? `${line}L${x(last).toFixed(1)},${plotH}L${x(first).toFixed(1)},${plotH}Z` : "";
  const span = Math.max(1, to - from);
  // Labels closer than 52 px to the one before are dropped, so none overlap.
  const shown: { at: number; text: string }[] = [];
  for (const t of ticks) if (!shown.length || x(t.at) - x(shown[shown.length - 1].at) >= 52) shown.push(t);
  const clamp = (a: number, b: number) => {
    const w = b - a;
    if (a < 0) [a, b] = [0, w];
    if (b > n - 1) [a, b] = [Math.max(0, n - 1 - w), n - 1];
    return [Math.max(0, a), Math.min(n - 1, b)] as const;
  };

  const down = (e: PointerEvent<SVGSVGElement>) => {
    const px = e.clientX - e.currentTarget.getBoundingClientRect().left;
    const near = (i: number) => Math.abs(px - x(i)) <= 7;
    const mode = near(from) ? "from" : near(to) ? "to" : px > x(from) && px < x(to) ? "move" : null;
    if (mode === null) {
      const c = index(px);
      const [a, b] = clamp(c - Math.round(span / 2), c - Math.round(span / 2) + span);
      onChange(a, b);
      drag.current = { mode: "move", at: px, from: a, to: b };
    } else drag.current = { mode, at: px, from, to };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const move = (e: PointerEvent<SVGSVGElement>) => {
    const d = drag.current;
    if (!d) return;
    const px = e.clientX - e.currentTarget.getBoundingClientRect().left;
    const shift = Math.round(((px - d.at) / Math.max(1, width - 2)) * (n - 1));
    if (d.mode === "move") onChange(...clamp(d.from + shift, d.to + shift));
    else if (d.mode === "from") onChange(Math.min(Math.max(0, d.from + shift), d.to - 1), d.to);
    else onChange(d.from, Math.max(Math.min(n - 1, d.to + shift), d.from + 1));
  };
  const up = () => {
    drag.current = null;
  };
  const key = (e: KeyboardEvent<SVGSVGElement>) => {
    const step = Math.max(1, Math.round(span / 10));
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      const dir = e.key === "ArrowLeft" ? -1 : 1;
      if (e.shiftKey) onChange(from, Math.max(from + 1, Math.min(n - 1, to + dir * step)));
      else onChange(...clamp(from + dir * step, to + dir * step));
    } else if (e.key === "Home") {
      e.preventDefault();
      onChange(...clamp(0, span));
    } else if (e.key === "End") {
      e.preventDefault();
      onChange(...clamp(n - 1 - span, n - 1));
    }
  };

  return (
    <div className="nav-strip" ref={ref}>
      <svg
        width={width}
        height={H}
        role="slider"
        tabIndex={0}
        aria-label="The stretch of history the chart shows"
        aria-valuemin={0}
        aria-valuemax={Math.max(0, n - 1)}
        aria-valuenow={from}
        aria-valuetext={`${label(from)} to ${label(to)}`}
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={up}
        onPointerCancel={up}
        onKeyDown={key}
      >
        {area && <path className="nav-area" d={area} />}
        {line && <path className="nav-line" d={line} />}
        {shown.map((t) => (
          <g key={t.at}>
            <line className="nav-tick" x1={x(t.at)} x2={x(t.at)} y1={plotH} y2={plotH + 4} />
            <text className="tick" x={x(t.at)} y={H - 3} textAnchor={x(t.at) < 24 ? "start" : x(t.at) > width - 24 ? "end" : "middle"}>
              {t.text}
            </text>
          </g>
        ))}
        <rect className="nav-shade" x={0} y={0} width={Math.max(0, x(from))} height={plotH} />
        <rect className="nav-shade" x={x(to)} y={0} width={Math.max(0, width - x(to))} height={plotH} />
        <rect className="nav-window" x={x(from)} y={0.5} width={Math.max(2, x(to) - x(from))} height={plotH - 1} rx={3} />
        <rect className="nav-handle" x={x(from) - 3} y={plotH / 2 - 10} width={6} height={20} rx={2} />
        <rect className="nav-handle" x={x(to) - 3} y={plotH / 2 - 10} width={6} height={20} rx={2} />
      </svg>
    </div>
  );
}

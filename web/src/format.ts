// Number and date formatting. Every value the API sends may be null (no data); each formatter
// prints an en dash for it rather than NaN or 0.

export const NA = "–";

const ok = (x: number | null | undefined): x is number => typeof x === "number" && Number.isFinite(x);

export function pct(x: number | null | undefined, digits = 1): string {
  return ok(x) ? `${(x * 100).toFixed(digits)}%` : NA;
}

export function signedPct(x: number | null | undefined, digits = 1): string {
  return ok(x) ? `${x >= 0 ? "+" : "−"}${Math.abs(x * 100).toFixed(digits)}%` : NA;
}

/** Vol points from a decimal gap (0.015 -> "+1.5 pts"), or from points already (scale 1). */
export function pts(x: number | null | undefined, scale = 100, digits = 1): string {
  if (!ok(x)) return NA;
  const v = x * scale;
  const shown = Math.abs(v).toFixed(digits);
  const sign = Number(shown) === 0 ? "" : v > 0 ? "+" : "−";
  return `${sign}${shown} pts`;
}

/** "±6.8%" for a move as a fraction of price, a dash without one. */
export function pm(x: number | null | undefined, digits = 1): string {
  return ok(x) ? `±${pct(x, digits)}` : NA;
}

/** "±49.72" for a move in price, a dash without one. */
export function pmNum(x: number | null | undefined, digits = 2): string {
  return ok(x) ? `±${num(x, digits)}` : NA;
}

/** Axis labels for vols: as many decimals as the tick step needs, so no two ticks read alike. */
export function axisPct(v: number, step: number): string {
  return pct(v, step >= 0.01 ? 0 : step >= 0.001 ? 1 : 2);
}

export function num(x: number | null | undefined, digits = 2): string {
  return ok(x) ? x.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }) : NA;
}

export function ratio(x: number | null | undefined): string {
  return ok(x) ? `${x.toFixed(2)}x` : NA;
}

export function compact(x: number | null | undefined): string {
  if (!ok(x)) return NA;
  return x < 10_000 ? Math.round(x).toLocaleString("en-US") : Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(x);
}

export function bytes(x: number | null | undefined): string {
  if (!ok(x)) return NA;
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = x;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(i ? 1 : 0)} ${units[i]}`;
}

/** "Dec 18" from "2026-12-18"; with the year when it is not this year's. */
export function day(iso: string | null | undefined): string {
  if (!iso) return NA;
  const d = new Date(`${iso.slice(0, 10)}T12:00:00`);
  if (Number.isNaN(d.getTime())) return NA;
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric", ...(sameYear ? {} : { year: "2-digit" }) });
}

/** How long ago an ISO instant was: "just now", "4 min ago", "3 h ago", "2 d ago". */
export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return NA;
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return NA;
  const s = Math.max(0, (now - t) / 1000);
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400 * 2) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export function clock(iso: string | null | undefined): string {
  if (!iso) return NA;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? NA : d.toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

/** Round tick values inside [lo, hi]: the 1, 2, 2.5 or 5 step whose count lands nearest `count`. */
export function niceTicks(lo: number, hi: number, count = 5): number[] {
  if (!(hi > lo)) return [lo];
  const mag = 10 ** Math.floor(Math.log10((hi - lo) / Math.max(count, 1)));
  const n = (step: number) => Math.floor(hi / step + 1e-9) - Math.ceil(lo / step - 1e-9) + 1;
  const step = [1, 2, 2.5, 5, 10, 20, 25, 50]
    .map((m) => m * mag)
    .reduce((best, s) => (Math.abs(n(s) - count) <= Math.abs(n(best) - count) ? s : best));
  const out: number[] = [];
  for (let i = Math.ceil(lo / step - 1e-9); i * step <= hi + step * 1e-9; i += 1) out.push(Number((i * step).toFixed(10)));
  return out;
}

/** First-of-month ticks between two epoch-ms times, at a step from one month to ten years. */
export function monthTicks(lo: number, hi: number, count = 6): number[] {
  const months = (hi - lo) / (30.44 * 86400e3);
  const step = [1, 2, 3, 6, 12, 24, 60, 120].find((m) => months / m <= count) ?? 120;
  const d = new Date(lo);
  let m = Math.ceil((d.getFullYear() * 12 + d.getMonth() + 1) / step) * step;
  const out: number[] = [];
  for (let t = new Date(Math.floor(m / 12), m % 12, 1).getTime(); t <= hi; t = new Date(Math.floor(m / 12), m % 12, 1).getTime()) {
    out.push(t);
    m += step;
  }
  return out;
}

/** Ticks and their labels for a time axis: months or years, or days ("Nov 9") under about ten
 *  weeks, where month starts alone would leave the axis nearly bare. Weekly ticks sit on Mondays. */
export function timeTicks(lo: number, hi: number, count = 6): { at: number[]; label: (t: number) => string } {
  const days = (hi - lo) / 86400e3;
  if (days > 75) return { at: monthTicks(lo, hi, count), label: monthLabel };
  const step = [1, 2, 7, 14].find((d) => days / d <= count) ?? 14;
  const t = new Date(lo);
  t.setHours(12, 0, 0, 0);
  if (t.getTime() < lo) t.setDate(t.getDate() + 1);
  while (step >= 7 && t.getDay() !== 1) t.setDate(t.getDate() + 1);
  const at: number[] = [];
  for (; t.getTime() <= hi; t.setDate(t.getDate() + step)) at.push(t.getTime());
  return { at, label: (v) => new Date(v).toLocaleDateString("en-US", { month: "short", day: "numeric" }) };
}

export function monthLabel(t: number): string {
  const d = new Date(t);
  return d.getMonth() === 0 ? String(d.getFullYear()) : d.toLocaleDateString("en-US", { month: "short" });
}

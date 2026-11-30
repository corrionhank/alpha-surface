import { describe, expect, it } from "vitest";

import { NA, ago, axisPct, bytes, compact, monthTicks, niceTicks, pct, pm, pts, ratio, signedPct, timeTicks } from "./format";

describe("formatters", () => {
  it("print a dash for missing values", () => {
    for (const f of [pct, signedPct, ratio, compact, bytes]) expect(f(null)).toBe(NA);
    expect(pts(Number.NaN)).toBe(NA);
  });

  it("format vols, gaps and counts", () => {
    expect(pct(0.1834)).toBe("18.3%");
    expect(signedPct(-0.021)).toBe("−2.1%");
    expect(pts(0.015)).toBe("+1.5 pts");
    expect(pts(-2.04, 1)).toBe("−2.0 pts");
    expect(pts(-0.0004)).toBe("0.0 pts");
    expect(pm(0.068)).toBe("±6.8%");
    expect(pm(null)).toBe(NA);
    expect(axisPct(0.245, 0.005)).toBe("24.5%");
    expect(axisPct(0.2, 0.05)).toBe("20%");
    expect(ratio(1.254)).toBe("1.25x");
    expect(compact(1234)).toBe("1,234");
    expect(compact(1_250_000)).toBe("1.3M");
    expect(bytes(2048)).toBe("2.0 KB");
  });

  it("say how long ago", () => {
    const now = Date.parse("2026-11-28T12:00:00Z");
    expect(ago("2026-11-28T11:59:30Z", now)).toBe("just now");
    expect(ago("2026-11-28T11:30:00Z", now)).toBe("30 min ago");
    expect(ago("2026-11-25T12:00:00Z", now)).toBe("3 d ago");
  });
});

describe("ticks", () => {
  it("are round and cover the range", () => {
    expect(niceTicks(0.11, 0.39, 4)).toEqual([0.15, 0.2, 0.25, 0.3, 0.35]);
    expect(niceTicks(3, 97, 5)).toEqual([20, 40, 60, 80]);
  });

  it("fall on month starts", () => {
    const lo = Date.parse("2025-11-28T12:00:00");
    const hi = Date.parse("2026-11-28T12:00:00");
    const ticks = monthTicks(lo, hi, 6).map((t) => new Date(t));
    expect(ticks.every((d) => d.getDate() === 1)).toBe(true);
    expect(ticks.length).toBeLessThanOrEqual(6);
    expect(ticks.length).toBeGreaterThanOrEqual(4);
  });
});

describe("time axis ticks", () => {
  it("steps by years over decades and by Mondays over weeks", () => {
    const years = monthTicks(new Date(2006, 10, 28).getTime(), new Date(2026, 10, 27).getTime(), 10).map((t) => new Date(t));
    expect(years.every((d) => d.getMonth() === 0 && d.getDate() === 1 && d.getFullYear() % 2 === 0)).toBe(true);
    expect(years.length).toBe(10);
    const weeks = timeTicks(new Date(2026, 9, 27, 12).getTime(), new Date(2026, 10, 27, 12).getTime(), 6);
    expect(weeks.at.map((t) => new Date(t).getDay())).toEqual([1, 1, 1, 1]);
    expect(weeks.label(weeks.at[0])).toBe("Nov 2");
  });
});

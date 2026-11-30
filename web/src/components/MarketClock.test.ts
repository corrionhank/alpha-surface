import { describe, expect, it } from "vitest";

import { rollUp } from "./Chart";
import { countdown, phase } from "./MarketClock";

const at = (iso: string) => Date.parse(iso);

describe("countdown", () => {
  it("prints hours, minutes and seconds, and days past one", () => {
    expect(countdown(0)).toBe("0:00:00");
    expect(countdown((2 * 3600 + 14 * 60 + 8) * 1000)).toBe("2:14:08");
    expect(countdown((26 * 3600 + 5) * 1000)).toBe("1d 2:00:05");
    expect(countdown(-5000)).toBe("0:00:00");
  });
});

describe("phase", () => {
  const market = { open: true, session: ["2026-11-30T14:30:00Z", "2026-11-30T21:00:00Z"] as [string, string], next_open: "2026-12-01T14:30:00Z" };
  it("counts to the close in the session, to the open before it, and to the next open after it", () => {
    expect(phase(market, at("2026-11-30T15:00:00Z"))).toEqual({ open: true, verb: "closes", at: at("2026-11-30T21:00:00Z") });
    expect(phase(market, at("2026-11-30T13:00:00Z"))).toEqual({ open: false, verb: "opens", at: at("2026-11-30T14:30:00Z") });
    expect(phase(market, at("2026-11-30T21:30:00Z"))).toEqual({ open: false, verb: "opens", at: at("2026-12-01T14:30:00Z") });
  });
  it("has nothing to count to without a calendar", () => {
    expect(phase({ open: false, session: null, next_open: null }, at("2026-11-29T12:00:00Z")).at).toBeNull();
  });
});

describe("rollUp", () => {
  // 52 weeks of weekdays, one share each.
  const points: { x: number; y: number }[] = [];
  for (let d = new Date(2026, 0, 5); points.length < 260; d.setDate(d.getDate() + 1)) if (d.getDay() % 6) points.push({ x: d.getTime(), y: 1 });
  it("keeps days while a bar gets two pixels, then sums weeks, then months", () => {
    expect(rollUp(points, 1000, true).unit).toBe("");
    const weeks = rollUp(points, 400, true);
    expect(weeks.unit).toBe("week");
    expect(weeks.bars).toHaveLength(52);
    expect(weeks.bars.every((b) => b.y === 5)).toBe(true);
    expect(rollUp(points, 100, true).unit).toBe("month");
    expect(rollUp(points, 100, false).unit).toBe("");
  });
});

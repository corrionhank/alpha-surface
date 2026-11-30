// The top bar's clock: New York time to the second and how long until the regular session opens
// or closes, from the API's market calendar (holidays and early closes included). The browser's
// clock is set by the server's when they differ by more than two seconds, so the countdown holds
// on a machine whose clock is off. The local time shows beside it when the browser is not on New
// York time.
import { useEffect, useMemo, useState } from "react";

import type { Status } from "../api";

const NY = "America/New_York";
const local = Intl.DateTimeFormat().resolvedOptions().timeZone;

const hms = new Intl.DateTimeFormat("en-GB", { timeZone: NY, hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
const hm = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit" });
const zone = (t: number) => new Intl.DateTimeFormat("en-US", { timeZoneName: "short" }).formatToParts(t).find((p) => p.type === "timeZoneName")?.value ?? "";
const when = new Intl.DateTimeFormat("en-US", { timeZone: NY, weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

/** "2:14:08", or "1d 2:14:08" a day or more out. */
export function countdown(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const clock = `${h}:${String(m).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  return d ? `${d}d ${clock}` : clock;
}

/** Open or closed at `now`, and the next open or close. Works from the last status between its
 *  refreshes: past today's close it falls to the next open the server already sent. */
export function phase(market: Status["market"], now: number): { open: boolean; verb: string; at: number | null } {
  const s = market.session ? [Date.parse(market.session[0]), Date.parse(market.session[1])] : null;
  if (s && now >= s[0] && now < s[1]) return { open: true, verb: "closes", at: s[1] };
  if (s && now < s[0]) return { open: false, verb: "opens", at: s[0] };
  const next = market.next_open ? Date.parse(market.next_open) : null;
  return { open: false, verb: "opens", at: next !== null && next > now ? next : null };
}

export function MarketClock({ status }: { status?: Status }) {
  const skew = useMemo(() => {
    if (!status) return 0;
    const d = Date.parse(status.now) - Date.now();
    return Math.abs(d) > 2000 ? d : 0;
  }, [status?.now]);
  const [now, setNow] = useState(() => Date.now() + skew);
  useEffect(() => {
    setNow(Date.now() + skew);
    const id = setInterval(() => setNow(Date.now() + skew), 1000);
    return () => clearInterval(id);
  }, [skew]);
  if (!status) return null;
  const p = phase(status.market, now);
  const early = p.open && p.at !== null && hms.format(p.at) !== "16:00:00";
  return (
    <div className={`mclock ${p.open ? "mclock-open" : ""}`}>
      <span className="mclock-state">
        <i aria-hidden="true" title={p.open ? "Market open" : "Market closed"} />
        <span className="mclock-word">{p.open ? "Market open" : "Market closed"}</span>
      </span>
      {p.at !== null && (
        <span className="mclock-count" title={`${p.verb === "opens" ? "Opens" : early ? "Closes early" : "Closes"} ${when.format(p.at)} ET`}>
          {p.verb} in <strong>{countdown(p.at - now)}</strong>
        </span>
      )}
      <time className="mclock-time" dateTime={new Date(now).toISOString()}>
        <strong>{hms.format(now)}</strong> ET
        {local !== NY && (
          <span className="mclock-local">
            {hm.format(now)} {zone(now)}
          </span>
        )}
      </time>
    </div>
  );
}

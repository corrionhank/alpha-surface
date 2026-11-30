// The collector page: what is being recorded and collected, laid out on the New York day. The
// recorder leads (every option contract, every minute of the session); then the history
// backfill and the scheduled tasks around it, the sessions recorded so far, and the limits every
// request spends from. What is stored, per instrument and dataset, is the Inventory page.
import { useEffect, useState } from "react";

import { type Collector, type DaySchedule, type JobGroup, type RecorderView, useApi } from "../api";
import { useWidth } from "../components/Chart";
import { Notice, Panel } from "../components/ui";
import { NA, ago, bytes, compact } from "../format";
import { Link } from "../router";

const NY = "America/New_York";
const hmFmt = new Intl.DateTimeFormat("en-GB", { timeZone: NY, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const dayFmt = new Intl.DateTimeFormat("en-US", { timeZone: NY, weekday: "long", month: "long", day: "numeric" });
const shortDay = new Intl.DateTimeFormat("en-US", { timeZone: "UTC", weekday: "short", month: "short", day: "numeric" });
const nyDate = (ms: number) => new Intl.DateTimeFormat("en-CA", { timeZone: NY }).format(ms);
const ms = (iso: string | null | undefined) => (iso ? Date.parse(iso) : NaN);
const hm = (iso: string | null | undefined) => (iso ? hmFmt.format(ms(iso)) : NA);
const int = (x: number | null | undefined) => (typeof x === "number" && Number.isFinite(x) ? Math.round(x).toLocaleString("en-US") : NA);
const share = (a: number | null | undefined, b: number | null | undefined) => (a && b ? `${Math.round((a / b) * 100)}%` : NA);
const SESSION_MINUTES = 421; // 09:20 to 16:20, both ends

function useNow(every = 20_000): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), every);
    return () => clearInterval(id);
  }, [every]);
  return now;
}

/** A thin bar: filled share of a whole, with an optional second, lighter share after it. */
function Fill({ value, of, then = 0, label }: { value: number; of: number; then?: number; label: string }) {
  const a = of ? Math.min(1, value / of) : 0;
  const b = of ? Math.min(1 - a, then / of) : 0;
  return (
    <span className="fill" role="img" aria-label={label}>
      <span className="fill-a" style={{ width: `${a * 100}%` }} />
      {b > 0 && <span className="fill-b" style={{ width: `${b * 100}%` }} />}
    </span>
  );
}

// --- The collection day ----------------------------------------------------------------------

type Block = { from: number; to: number; kind: "market" | "ramp" | "record" | "history" | "off"; label: string; title: string };
type Mark = { at: number; label: string; title: string };
type Lane = { name: string; sub: string; blocks: Block[]; marks: Mark[] };

function lanes(d: DaySchedule): Lane[] {
  const rec: Block[] = [];
  if (d.ramp && d.record_start)
    rec.push({ from: ms(d.ramp), to: ms(d.record_start), kind: "ramp", label: "", title: `Subscribing every contract, ${hm(d.ramp)} to ${hm(d.record_start)}` });
  if (d.record_start && d.record_end)
    rec.push({
      from: ms(d.record_start),
      to: ms(d.record_end),
      kind: "record",
      label: "Every contract, every minute",
      title: `One row a minute for every contract held, ${hm(d.record_start)} to ${hm(d.record_end)}`,
    });
  return [
    {
      name: "Market",
      sub: "regular session",
      blocks: [{ from: ms(d.open), to: ms(d.close), kind: "market", label: `${hm(d.open)} to ${hm(d.close)}`, title: `Regular session ${hm(d.open)} to ${hm(d.close)}` }],
      marks: [],
    },
    {
      name: "Recorder",
      sub: "option minutes",
      blocks: rec,
      marks: d.eod ? [{ at: ms(d.eod), label: `Close snapshot ${hm(d.eod)}`, title: "Every held contract's state, stored as the day's close snapshot" }] : [],
    },
    {
      name: "Collector",
      sub: "history and tasks",
      blocks: [
        ...d.backfill.map(([a, b]) => ({
          from: ms(a),
          to: ms(b),
          kind: "history" as const,
          label: "History backfill",
          title: `Candle history, one request at a time, ${hm(a)} to ${hm(b) === "00:00" ? "24:00" : hm(b)}`,
        })),
        {
          from: ms(d.collector_off[0]),
          to: ms(d.collector_off[1]),
          kind: "off" as const,
          label: "Off DXLink",
          title: `The collector closes its streaming connection ${hm(d.collector_off[0])} to ${hm(d.collector_off[1])} so the recorder can hold four`,
        },
      ],
      marks: [
        { at: ms(d.plan) + 5 * 60e3, label: "Contract lists", title: "Every listed contract within two years, and the backfill's jobs, after midnight" },
        { at: ms(d.metrics), label: `Metrics ${hm(d.metrics)}`, title: "Every field tastytrade's market metrics return, for every instrument" },
        ...(d.futures ? [{ at: ms(d.futures), label: `Futures ${hm(d.futures)}`, title: "Every listed futures contract and its candle jobs, after the futures session" }] : []),
      ],
    },
  ];
}

function DayStrip({ d, now }: { d: DaySchedule; now: number }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const G = 116;
  const W = Math.max(240, width - G - 14);
  const t0 = ms(d.day_start);
  const t1 = ms(d.day_end);
  const x = (v: number) => G + ((Math.min(Math.max(v, t0), t1) - t0) / (t1 - t0)) * W;
  const step = W < 560 ? 6 : W < 980 ? 3 : 2;
  const ticks: number[] = [];
  for (let h = 0; h <= 24; h += step) ticks.push(t0 + h * 3600e3);
  const ls = lanes(d);
  const AXIS = 26;
  const LANE = 58;
  const height = AXIS + ls.length * LANE + 4;
  const showNow = now >= t0 && now <= t1;
  const nowX = x(now);
  return (
    <div className="daystrip" ref={ref}>
      <svg width={width} height={height} role="img" aria-label={`The collection day, ${dayFmt.format(ms(d.close))}: the table view lists every step`}>
        {ticks.map((tk, i) => (
          <g key={tk}>
            <line className="grid" x1={x(tk)} x2={x(tk)} y1={AXIS - 6} y2={height} />
            <text className="tick" x={x(tk)} y={12} textAnchor={i === 0 ? "start" : i === ticks.length - 1 ? "end" : "middle"}>
              {i === ticks.length - 1 ? "24:00" : hmFmt.format(tk)}
            </text>
          </g>
        ))}
        {ls.map((lane, li) => {
          const y = AXIS + li * LANE;
          const bar = y + 18;
          // Labels of nearby marks drop to a second row rather than overlap.
          const rows: number[] = [];
          const placed = lane.marks
            .slice()
            .sort((a, b) => a.at - b.at)
            .map((m) => {
              const w = m.label.length * 6.3 + 12;
              const right = x(m.at) + w > G + W;
              const left = right ? x(m.at) - w : x(m.at);
              let row = rows.findIndex((end) => left > end + 6);
              if (row < 0) row = rows.length;
              rows[row] = left + w;
              return { ...m, row, right };
            });
          return (
            <g key={lane.name}>
              <text className="ds-lane" x={0} y={bar + 5}>
                {lane.name}
              </text>
              <text className="ds-lane-sub" x={0} y={bar + 19}>
                {lane.sub}
              </text>
              <line className="ds-track" x1={G} x2={G + W} y1={bar + 6} y2={bar + 6} />
              {lane.blocks.map((b) => {
                const x0 = x(b.from);
                const x1 = Math.max(x(b.to), x0 + 3);
                const past = Math.min(Math.max(now, b.from), b.to);
                const xp = x(past);
                return (
                  <g key={`${b.kind}${b.from}`}>
                    <title>{b.title}</title>
                    <rect className={`ds-block ds-${b.kind}`} x={x0} y={bar} width={x1 - x0} height={12} rx={3} />
                    {b.kind !== "off" && b.kind !== "market" && xp > x0 && <rect className={`ds-done ds-${b.kind}-done`} x={x0} y={bar} width={Math.max(0, xp - x0)} height={12} rx={3} />}
                    {b.label && x1 - x0 > b.label.length * 6.4 + 8 && (
                      <text className="ds-block-label" x={x0 + 4} y={bar - 5}>
                        {b.label}
                      </text>
                    )}
                  </g>
                );
              })}
              {placed.map((m) => (
                <g key={m.label}>
                  <title>{m.title}</title>
                  <path className="ds-mark" d={`M${x(m.at)},${bar - 1} l5,7 l-5,7 l-5,-7 Z`} />
                  <text className="ds-mark-label" x={m.right ? x(m.at) - 8 : x(m.at) + 8} y={bar + 27 + m.row * 13} textAnchor={m.right ? "end" : "start"}>
                    {m.label}
                  </text>
                </g>
              ))}
            </g>
          );
        })}
        {showNow && (
          <g pointerEvents="none">
            <line className="ds-now" x1={nowX} x2={nowX} y1={AXIS - 8} y2={height} />
            <rect className="ds-now-pill" x={Math.min(nowX - 30, G + W - 60)} y={0} width={60} height={16} rx={8} />
            <text className="ds-now-label" x={Math.min(nowX, G + W - 30)} y={12} textAnchor="middle">
              now {hmFmt.format(now)}
            </text>
          </g>
        )}
      </svg>
    </div>
  );
}

function DayTable({ d }: { d: DaySchedule }) {
  const steps: [string, string, string][] = [
    [hm(d.plan), "Collector", "Contract lists: every listed contract within two years, and the backfill's jobs"],
    [`${hm(d.backfill[0]?.[0])} to ${hm(d.backfill[0]?.[1])}`, "Collector", "History backfill: candles, one request at a time"],
    [hm(d.ramp), "Recorder", "Opens four DXLink sessions and subscribes every contract's quote"],
    [`${hm(d.record_start)} to ${hm(d.record_end)}`, "Recorder", "One row a minute for every contract; quote ticks for SPY and QQQ"],
    [`${hm(d.open)} to ${hm(d.close)}`, "Market", "Regular session"],
    [hm(d.eod), "Recorder", "Close snapshot of every held contract"],
    [`${hm(d.collector_off[1])} on`, "Collector", "Quotes any contract the recorder did not hold, then the backfill resumes"],
    [hm(d.metrics), "Collector", "Market metrics for every instrument"],
    ...(d.futures ? [[hm(d.futures), "Collector", "Futures contracts and their candles"] as [string, string, string]] : []),
  ];
  return (
    <table className="grid-table">
      <thead>
        <tr>
          <th>New York time</th>
          <th>Process</th>
          <th>Does</th>
        </tr>
      </thead>
      <tbody>
        {steps.map(([when, who, what]) => (
          <tr key={`${when}${what}`}>
            <td className="num-left">{when}</td>
            <td>{who}</td>
            <td>{what}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// --- The recorder ---------------------------------------------------------------------------

function RecorderPanel({ rec, d, now }: { rec: RecorderView; d?: DaySchedule; now: number }) {
  const s = rec.session ?? {};
  const st = rec.settings ?? {};
  const plan = rec.plan;
  const today = s.date === nyDate(now);
  const sessions = st.sessions ?? 4;
  const per = st.subscriptions_per_session ?? 24000;
  const fit = plan ? plan[(st.count ?? "event") as "event" | "symbol"] : null;
  const recording = today && !s.complete && (s.minutes ?? 0) > 0;
  const subscribing = today && !s.complete && !recording && (rec.service.activity ?? "").startsWith("subscrib");
  const beat = rec.service.heartbeat ? now - Date.parse(rec.service.heartbeat) : null;
  const down = beat === null || beat > 5 * 60e3;
  const wanted = s.tiers ? Object.values(s.tiers).reduce((a, x) => a + x.wanted, 0) : null;

  let head;
  if (recording || (today && s.complete)) {
    head = (
      <p className="rec-head">
        <strong>{int(s.held)}</strong> contracts {s.complete ? "recorded today" : "recording"}
        {s.complete ? `, ${int(s.minutes)} minutes` : `: minute ${int(s.minutes)} of ${SESSION_MINUTES}`}, {compact(s.rows)} rows
        {s.ticks ? ` and ${compact(s.ticks)} quote ticks` : ""}.
      </p>
    );
  } else if (subscribing) {
    head = (
      <p className="rec-head">
        Subscribing: <strong>{int(s.held)}</strong> contracts so far{wanted ? ` of ${int(wanted)}` : ""}; rows start at {hm(s.window?.start)}.
      </p>
    );
  } else if (plan) {
    head = (
      <p className="rec-head">
        Next session, {shortDay.format(Date.parse(`${plan.for}T12:00:00Z`))}: <strong>{int(fit?.held)}</strong> contracts, every minute from {hm(d?.record_start)} to {hm(d?.record_end)}
        {fit && plan.listed > fit.held ? `; ${int(plan.listed - fit.held)} listed contracts do not fit` : ", every listed contract within two years"}.
      </p>
    );
  } else head = <p className="rec-head">The recorder estimates the next session once the collector has stored a contract list (after midnight).</p>;

  const conns = s.connections ?? [];
  const used = recording || subscribing ? conns.reduce((a, c) => a + c.used, 0) : (fit?.used ?? 0);
  const capacity = recording || subscribing ? (s.capacity ?? sessions * per) : (fit?.capacity ?? sessions * per);

  return (
    <Panel
      title="Recorder"
      className="rec"
      meta={
        <span className={`status ${down ? "status-warn" : recording ? "status-good" : ""}`}>
          <span aria-hidden="true">{down ? "!" : recording ? "●" : "○"}</span> {down ? "not reporting" : rec.service.activity || "idle"}
          {rec.service.heartbeat ? `, ${ago(rec.service.heartbeat)}` : ""}
        </span>
      }
    >
      {head}
      {rec.service.problem && <Notice tone="warn">{rec.service.problem}</Notice>}
      <div className="rec-grid">
        <div>
          <div className="rec-measure">
            <span>Subscriptions{recording || subscribing ? "" : ", estimated"}</span>
            <strong>
              {int(used)} of {int(capacity)}
            </strong>
            <span className="sub-inline">{capacity > used ? `${int(capacity - used)} spare` : "full"}</span>
          </div>
          <Fill value={used} of={capacity} label={`${int(used)} of ${int(capacity)} subscriptions`} />
          <p className="sub">
            {sessions} DXLink sessions of {int(per)}, one subscription a contract (quotes only), {Math.round((st.reserve ?? 0.02) * 100)}% held back for contracts listed during the
            day. Subscribing takes about {fit?.ramp_minutes ?? NA} minutes at {int(st.changes_per_minute)} a minute.
          </p>
          {conns.length > 0 && (
            <ul className="rec-conns">
              {conns.map((c, i) => (
                <li key={i}>
                  <span>Session {i + 1}</span>
                  <Fill value={c.used} of={c.capacity} label={`${int(c.used)} of ${int(c.capacity)}`} />
                  <span className="num">{int(c.used)}</span>
                  <span className={`status ${c.dead ? "status-risk" : c.up ? "status-good" : ""}`}>{c.dead ? "closed" : c.up ? "up" : "down"}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        <dl className="rec-facts">
          {recording || (today && s.complete) ? (
            <>
              <div>
                <dt>Quoted last minute</dt>
                <dd>
                  {int(s.quoted)} <span className="sub-inline">{share(s.quoted, s.held)} of held</span>
                </dd>
              </div>
              <div>
                <dt>Greeks solved</dt>
                <dd>
                  {int(s.solved)} <span className="sub-inline">{share(s.solved, s.quoted)} of quoted</span>
                </dd>
              </div>
              <div>
                <dt>Last minute written</dt>
                <dd>{s.last_minute ? `${hm(s.last_minute)} ET` : NA}</dd>
              </div>
              <div>
                <dt>Close snapshot</dt>
                <dd>{s.eod ? `${int(s.eod.rows)} contracts at ${hm(s.eod.at)}` : `at ${hm(s.window?.eod)}`}</dd>
              </div>
            </>
          ) : (
            <>
              <div>
                <dt>Per contract, each minute</dt>
                <dd>bid, ask, sizes, implied vol and Greeks solved from the mid, open interest, the underlying's price</dd>
              </div>
              <div>
                <dt>SPY and QQQ</dt>
                <dd>also every quote change</dd>
              </div>
              <div>
                <dt>Trades</dt>
                <dd>1-minute candles of every contract, collected each night</dd>
              </div>
            </>
          )}
        </dl>
      </div>
      {(s.errors ?? []).length > 0 && today && (
        <details className="rec-errors">
          <summary>
            {s.errors?.length} error{s.errors?.length === 1 ? "" : "s"} today
          </summary>
          <ul>
            {s.errors?.slice(-8).map((e, i) => <li key={i}>{e}</li>)}
          </ul>
        </details>
      )}
    </Panel>
  );
}

function SessionsPanel({ rec, d }: { rec: RecorderView; d?: DaySchedule }) {
  const days = [...(rec.days ?? [])].reverse();
  return (
    <Panel title="Recorded sessions" meta={<span>{days.length ? `${days.length} kept here; every row is in the store` : ""}</span>}>
      {days.length ? (
        <div className="table-wrap">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Session</th>
                <th className="num">Contracts</th>
                <th className="num">Minutes</th>
                <th className="num">Rows</th>
                <th className="num">Ticks</th>
                <th>Ended</th>
              </tr>
            </thead>
            <tbody>
              {days.map((x) => (
                <tr key={x.date}>
                  <td>{shortDay.format(Date.parse(`${x.date}T12:00:00Z`))}</td>
                  <td className="num">{int(x.held)}</td>
                  <td className="num">
                    {int(x.minutes)}
                    <span className="sub-inline"> of {SESSION_MINUTES}</span>
                  </td>
                  <td className="num">{compact(x.rows)}</td>
                  <td className="num">{compact(x.ticks)}</td>
                  <td>
                    <span className={`status ${x.complete ? "status-good" : "status-warn"}`}>
                      <span aria-hidden="true">{x.complete ? "✓" : "!"}</span> {x.complete ? "complete" : "stopped early"}
                    </span>
                    {x.errors ? <span className="sub">{x.errors} errors</span> : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="empty">
          No session recorded yet. The first is {d ? dayFmt.format(ms(d.close)) : "the next trading day"}, from {hm(d?.record_start)}. Minute data cannot be fetched later: a
          session the recorder misses is gone.
        </div>
      )}
    </Panel>
  );
}

// --- The backfill and the tasks ---------------------------------------------------------------

function BackfillPanel({ jobs, used, perDay, listed }: { jobs: JobGroup[]; used: number; perDay: number; listed: number | null }) {
  const left = jobs.filter((g) => g.label.startsWith("Option")).reduce((a, g) => a + Math.max(0, (listed ?? 0) - g.contracts), 0);
  return (
    <Panel title="History backfill" meta={<span>outside 09:00 to 16:25</span>}>
      <ul className="bf-list">
        {jobs.map((g) => (
          <li key={g.label}>
            <span className="bf-label">{g.label}</span>
            <Fill value={g.done} of={g.jobs} label={`${g.done} of ${g.jobs} jobs done`} />
            <span className="bf-text">
              <strong>
                {int(g.done)} of {int(g.jobs)}
              </strong>{" "}
              jobs
              {g.failed ? <span className="bf-failed">, {g.failed} failed</span> : null}
              {g.retrying ? <span className="bf-failed">, {g.retrying} retrying</span> : null}
              {g.label.startsWith("Option") ? <span className="sub">{int(g.contracts)} contracts fetched</span> : null}
            </span>
          </li>
        ))}
      </ul>
      <div className="rec-measure">
        <span>History contracts today</span>
        <strong>
          {int(used)} of {int(perDay)}
        </strong>
      </div>
      <Fill value={used} of={perDay} label={`${int(used)} of ${int(perDay)} contracts today`} />
      <p className="sub">
        A job is one name and expiration at one interval (underlyings and futures: one per interval). Candle requests ask for 20 contracts at once.
        {listed && left > 0 ? ` About ${int(left)} option contract fetches remain, ${Math.max(1, Math.ceil(left / perDay))} night${Math.ceil(left / perDay) > 1 ? "s" : ""} at this budget.` : ""}
      </p>
    </Panel>
  );
}

const TASKS: { key: string; name: string; when: (d?: DaySchedule) => string }[] = [
  { key: "plan", name: "Contract lists and backfill jobs", when: () => "after midnight" },
  { key: "eod", name: "Close snapshot, contracts the recorder missed", when: (d) => `after ${hm(d?.collector_off[1])}` },
  { key: "metrics", name: "Market metrics, every instrument", when: (d) => hm(d?.metrics) },
  { key: "futures", name: "Futures contracts and candles", when: (d) => hm(d?.futures) },
  { key: "metadata", name: "Instrument metadata", when: () => "daily, outside the session" },
  { key: "compact", name: "Finished days merged into few files", when: () => "daily, outside the session" },
];

function TasksPanel({ tasks, d }: { tasks: Collector["state"]["tasks"]; d?: DaySchedule }) {
  return (
    <Panel title="Scheduled tasks" meta={<span>New York time</span>}>
      <table className="grid-table tasks-table">
        <thead>
          <tr>
            <th>Task</th>
            <th>Last run</th>
          </tr>
        </thead>
        <tbody>
          {TASKS.map((tk) => {
            const r = tasks?.[tk.key];
            return (
              <tr key={tk.key}>
                <td>
                  {tk.name}
                  <span className="sub">{tk.when(d)}</span>
                </td>
                <td>
                  {r ? (
                    <span className={`status ${r.ok ? "status-good" : "status-risk"}`} title={r.detail}>
                      <span aria-hidden="true">{r.ok ? "✓" : "!"}</span> {ago(r.at)}
                      {r.seconds >= 1 ? `, ${Math.round(r.seconds)} s` : ""}
                    </span>
                  ) : (
                    <span className="sub-inline">not yet</span>
                  )}
                  {r?.detail && <span className="sub">{r.detail}</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Panel>
  );
}

function LimitsPanel({ st, rec, disk, stored }: { st: Collector["state"]; rec?: RecorderView; disk?: Collector["state"]["disk"]; stored: number }) {
  const sched = st.settings?.schedule;
  const fill = st.settings?.backfill;
  const b = st.service?.budgets ?? {};
  const rs = rec?.settings ?? {};
  return (
    <Panel title="Limits and storage">
      <table className="grid-table">
        <thead>
          <tr>
            <th>What</th>
            <th>Set to</th>
            <th>tastytrade's limit</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>DXLink sessions in market hours</td>
            <td>recorder {rs.sessions ?? 4}, dashboard 1, collector 0</td>
            <td>5 a login</td>
          </tr>
          <tr>
            <td>Subscriptions a session</td>
            <td>{int(rs.subscriptions_per_session)}</td>
            <td>25,000</td>
          </tr>
          <tr>
            <td>Subscription changes</td>
            <td>
              {int(sched?.subscriptions_per_minute)} a minute
              <span className="sub">{int(b.subscriptions_spent)} spent by the collector</span>
            </td>
            <td>10,000 a minute</td>
          </tr>
          <tr>
            <td>REST calls</td>
            <td>
              {int(sched?.rest_per_minute)} a minute<span className="sub">{int(b.rest_spent)} spent</span>
            </td>
            <td>none published</td>
          </tr>
          <tr>
            <td>History contracts</td>
            <td>{int(fill?.contracts_per_day)} a day</td>
            <td>none published</td>
          </tr>
        </tbody>
      </table>
      <div className="rec-measure">
        <span>Disk</span>
        <strong>{bytes(disk?.free)} free</strong>
        <span className="sub-inline">
          of {bytes(disk?.total)}; the store holds {bytes(stored)}
        </span>
      </div>
      {disk?.total ? <Fill value={disk.used ?? 0} of={disk.total} label={`${bytes(disk.used)} of ${bytes(disk.total)} used`} /> : null}
    </Panel>
  );
}

export function CollectorPage() {
  const { data, error, loading } = useApi<Collector>("/api/collector", 15_000);
  const now = useNow();
  if (error && !data) return <Notice tone="risk">The collector status could not load: {error}</Notice>;
  if (!data) return <div className="empty">Loading the collector.</div>;
  const st = data.state;
  const svc = st.service ?? {};
  const rec = st.recorder;
  const d = st.day && "date" in st.day ? (st.day as DaySchedule) : undefined;
  const beat = svc.heartbeat ? now - Date.parse(svc.heartbeat) : null;
  const down = beat === null || beat > 10 * 60e3;
  const stored = data.store.reduce((a, t) => a + (t.bytes ?? 0), 0);
  const optionNames = st.settings?.option_names;

  return (
    <div className="stack" style={loading ? { opacity: 0.92 } : undefined}>
      <div className="page-head">
        <div>
          <h1>Collector</h1>
          <p className="lede">
            Every option contract within two years{optionNames ? ` of ${optionNames} names` : ""}, recorded minute by minute through each session, with candle history, close
            snapshots and metrics collected around it. What is stored per instrument: <Link to="/inventory">Inventory</Link>.
          </p>
        </div>
      </div>

      {st.error && <Notice tone="risk">The state file could not be read: {st.error}</Notice>}
      {!st.error && down && (
        <Notice tone="warn">
          {svc.heartbeat ? `The collector last reported ${ago(svc.heartbeat)}.` : "The collector has not run yet."} Start it with <code>docker compose up -d collector</code>.
        </Notice>
      )}
      {svc.problem && <Notice tone="warn">Waiting on tastytrade: {svc.problem}</Notice>}
      {(st.failed ?? []).length > 0 && (
        <Notice tone="warn">
          {st.failed.length} backfill job{st.failed.length > 1 ? "s" : ""} failed and will be reopened by the next plan:{" "}
          {st.failed
            .slice(0, 3)
            .map((f) => `${f.key} (${f.error})`)
            .join("; ")}
          {st.failed.length > 3 ? "; the rest under Recent jobs." : "."}
        </Notice>
      )}

      {d && (
        <Panel
          title={d.today ? `Today, ${dayFmt.format(ms(d.close))}` : `Next trading day, ${dayFmt.format(ms(d.close))}`}
          meta={<span>New York time</span>}
          className="day-panel"
          table={<DayTable d={d} />}
        >
          <DayStrip d={d} now={now} />
          <div className="ds-key" aria-hidden="true">
            <span>
              <i className="ds-key-record" /> recording
            </span>
            <span>
              <i className="ds-key-ramp" /> subscribing
            </span>
            <span>
              <i className="ds-key-history" /> history backfill
            </span>
            <span>
              <i className="ds-key-off" /> collector off DXLink
            </span>
            <span>
              <i className="ds-key-faded" /> still to come
            </span>
          </div>
        </Panel>
      )}

      {rec && <RecorderPanel rec={rec} d={d} now={now} />}

      <div className="two-col">
        <BackfillPanel jobs={st.jobs ?? []} used={st.cap?.used ?? 0} perDay={st.settings?.backfill.contracts_per_day ?? 0} listed={rec?.plan?.listed ?? null} />
        <TasksPanel tasks={st.tasks} d={d} />
      </div>

      <div className="two-col">
        {rec && <SessionsPanel rec={rec} d={d} />}
        <LimitsPanel st={st} rec={rec} disk={st.disk} stored={stored} />
      </div>

      <details className="panel details-panel">
        <summary className="panel-head">
          <h2>Recent backfill jobs</h2>
          <span className="panel-meta">{(st.recent ?? []).length} latest</span>
        </summary>
        <div className="table-wrap">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Job</th>
                <th>Status</th>
                <th>Through</th>
                <th className="num">Contracts</th>
                <th className="num">Candles</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody>
              {(st.recent ?? []).map((j) => (
                <tr key={j.key}>
                  <td>
                    <code>{j.key}</code>
                    {j.error && <span className="sub">{j.error}</span>}
                  </td>
                  <td>{j.status}</td>
                  <td>{j.through || NA}</td>
                  <td className="num">{compact(j.contracts)}</td>
                  <td className="num">{compact(j.rows)}</td>
                  <td>{j.updated ? ago(j.updated) : NA}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

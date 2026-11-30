// Small shared pieces: panels with a chart-or-table toggle, flag and verdict chips, meters,
// stat tiles. Text always wears the text inks; color rides on a dot or a bar beside it.
import { type ReactNode, useState } from "react";

import type { Flag } from "../api";

export function Panel(props: {
  title: string;
  meta?: ReactNode;
  children: ReactNode;
  table?: ReactNode;
  className?: string;
  stale?: boolean;
}) {
  const [asTable, setAsTable] = useState(false);
  return (
    <section className={`panel ${props.className ?? ""}`} style={props.stale ? { opacity: 0.6 } : undefined}>
      <header className="panel-head">
        <h2>{props.title}</h2>
        <div className="panel-meta">
          {props.meta}
          {props.table && (
            <button type="button" className="toggle" onClick={() => setAsTable((t) => !t)} aria-pressed={asTable}>
              {asTable ? "Chart" : "Table"}
            </button>
          )}
        </div>
      </header>
      <div className="panel-body">{asTable && props.table ? props.table : props.children}</div>
    </section>
  );
}

const FLAG_TEXT: Record<string, string> = { rich: "Rich", cheap: "Cheap" };

/** A dot in the flag's color and its word; nothing for no flag. */
export function FlagChip({ flag, title }: { flag: Flag; title?: string }) {
  if (!flag) return null;
  return (
    <span className={`chip chip-${flag}`} title={title}>
      <i className={`dot dot-${flag}`} aria-hidden="true" />
      {FLAG_TEXT[flag]}
    </span>
  );
}

export function pointsFlag(points: number): Flag {
  return points > 0 ? "rich" : points < 0 ? "cheap" : "";
}

/** A reading's dot: warm for rich, cool for cheap, hollow for neither or unknown. */
export function Dot({ points, title }: { points: number; title?: string }) {
  const flag = pointsFlag(points);
  return <i className={`dot ${flag ? `dot-${flag}` : "dot-none"}`} title={title} aria-label={flag || "neither"} />;
}

export function Verdict({ verdict, score, known }: { verdict: string; score: number; known: number }) {
  const flag = pointsFlag(score);
  const strong = Math.abs(score) >= 2 ? " strong" : "";
  return (
    <span className={`verdict verdict-${flag || "fair"}${strong}`} title={`Score ${score > 0 ? "+" : ""}${score} from ${known} of 4 readings`}>
      <i className={`dot ${flag ? `dot-${flag}` : "dot-none"}`} aria-hidden="true" />
      {known ? verdict : "No data"}
    </span>
  );
}

/** A 0 to 1 value as a thin bar with tick marks at the rich and cheap thresholds. */
export function Meter({ value, marks = [], flag = "" }: { value: number | null; marks?: number[]; flag?: Flag }) {
  const v = value === null || !Number.isFinite(value) ? null : Math.min(1, Math.max(0, value));
  return (
    <span className="meter" aria-hidden="true">
      {v !== null && <span className={`meter-fill ${flag ? `meter-${flag}` : ""}`} style={{ width: `${v * 100}%` }} />}
      {marks.map((m) => (
        <span key={m} className="meter-mark" style={{ left: `${m * 100}%` }} />
      ))}
    </span>
  );
}

export function Stat(props: { label: string; value: ReactNode; sub?: ReactNode; title?: string }) {
  return (
    <div className="stat" title={props.title}>
      <div className="stat-label">{props.label}</div>
      <div className="stat-value">{props.value}</div>
      {props.sub && <div className="stat-sub">{props.sub}</div>}
    </div>
  );
}

export function Notice({ tone, children }: { tone: "warn" | "risk" | "info"; children: ReactNode }) {
  const icon = tone === "info" ? "i" : "!";
  return (
    <div className={`notice notice-${tone}`} role={tone === "info" ? "status" : "alert"}>
      <span className="notice-icon" aria-hidden="true">
        {icon}
      </span>
      <div>{children}</div>
    </div>
  );
}

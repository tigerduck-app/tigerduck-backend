// The Overview's cards: one per light, and the review card.

import * as React from "react";
import { Link } from "react-router-dom";
import { cn } from "@/lib/cn";
import { Spark } from "@/pages/status/charts";
import { num } from "@/pages/status/format";
import { LIGHTS, lineOf, STATE, StateDot, valueOf, whenOf } from "./lights";
import type { Light, ReviewStats } from "./types";

const STRETCHED =
  "after:absolute after:inset-0 after:rounded-[14px] focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:outline-link";

function Frame({ light: l, timed = true, className, children }: { light: Light; timed?: boolean; className?: string; children: React.ReactNode }) {
  const when = timed && whenOf(l);
  return (
    <article
      className={cn(
        "relative flex min-h-[148px] min-w-0 flex-1 flex-col gap-2 rounded-[14px] border border-line bg-surface px-5 pt-4 pb-4 transition-colors hover:bg-row-hover",
        l.state === "bad" && "border-dot-bad/50",
        className,
      )}
    >
      <header className="flex items-center gap-2">
        <StateDot state={l.state} />
        <h2 className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink-2">
          <Link to={LIGHTS[l.key].to} className={STRETCHED}>
            {LIGHTS[l.key].title}
          </Link>
        </h2>
        {when && (
          <time dateTime={l.as_of!} className="shrink-0 text-xs text-ink-3">
            {when}
          </time>
        )}
      </header>
      {children}
    </article>
  );
}

/** A light: its value, the line under it, and on a wide card its 24-hour sparkline. */
export function LightTile({ light: l, wide = false }: { light: Light; wide?: boolean }) {
  return (
    <Frame light={l}>
      <p className={cn("font-semibold leading-none tracking-[-0.01em] tabular-nums", wide ? "text-[32px]" : "text-[26px]", STATE[l.state].text)}>
        {valueOf(l)}
      </p>
      {lineOf(l) && <p className="line-clamp-2 text-[13px] text-ink-2">{lineOf(l)}</p>}
      {wide && l.history && <Spark values={l.history.map((p) => p.value)} className="mt-auto h-10" />}
    </Frame>
  );
}

const rate = (n: number, of: number) => (of ? `${Math.round((n / of) * 100)}%` : "—");

/** Announcements waiting and the last 30 days' decisions; amber while anything waits. */
export function ReviewTile({ light, stats }: { light: Light; stats: ReviewStats }) {
  const waiting = stats.pending > 0;
  const decided = stats.approved_30d + stats.rejected_30d;
  return (
    <Frame light={light} timed={false} className={cn(waiting && "border-dot-warn/60 bg-badge-warning hover:bg-badge-warning")}>
      <p className={cn("text-[26px] leading-none font-semibold tracking-[-0.01em] tabular-nums", waiting && "text-badge-warning-fg")}>
        {num(stats.pending)}
      </p>
      {waiting && lineOf(light) && <p className="text-[13px] text-badge-warning-fg">{lineOf(light)}</p>}
      <dl className={cn("mt-auto flex flex-wrap justify-between gap-x-3 gap-y-2 text-[13px]", waiting ? "text-badge-warning-fg" : "text-ink-2")}>
        <Stat label="Reviewed · 30 d" value={num(stats.reviewed_30d)} />
        <Stat label="Approved" value={rate(stats.approved_30d, decided)} />
        <Stat label="Rejected" value={rate(stats.rejected_30d, decided)} />
      </dl>
    </Frame>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col-reverse">
      <dt className="text-xs whitespace-nowrap">{label}</dt>
      <dd className="font-semibold tabular-nums">{value}</dd>
    </div>
  );
}

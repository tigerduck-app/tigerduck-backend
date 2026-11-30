// The Overview's cards: one per light, and the review card.

import * as React from "react";
import { Link } from "react-router-dom";
import { cn } from "@/lib/cn";
import { Spark } from "@/pages/status/charts";
import { num } from "@/pages/status/format";
import { LIGHTS, lineOf, STATE, StateDot, valueOf, whenOf } from "./lights";
import type { Light, ReviewStats } from "./types";

const VALUE = "text-[26px] leading-[1.2] font-semibold tracking-[-0.01em] tabular-nums";

const STRETCHED =
  "after:absolute after:inset-0 after:rounded-[14px] focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:outline-link";

function Frame({ light: l, timed = true, className, children }: { light: Light; timed?: boolean; className?: string; children: React.ReactNode }) {
  const when = timed && whenOf(l);
  return (
    <article
      className={cn(
        "relative flex min-w-0 flex-1 flex-col gap-1.5 rounded-[14px] border border-line bg-surface px-5 pt-3.5 pb-3.5 transition-colors hover:bg-row-hover",
        l.state === "bad" && "border-dot-bad/50",
        className,
      )}
    >
      <header className="flex items-center gap-2">
        <StateDot state={l.state} />
        <h2 title={LIGHTS[l.key].title} className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink-2">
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

/** A light: its value, the line under it, and on a wide card its 24-hour sparkline beside them. */
export function LightTile({ light: l, wide = false }: { light: Light; wide?: boolean }) {
  return (
    <Frame light={l}>
      <div className="flex min-w-0 items-end gap-5">
        <div className="flex min-w-0 flex-col gap-1">
          <p className={cn(VALUE, STATE[l.state].text)}>{valueOf(l)}</p>
          {lineOf(l) && <p className="line-clamp-2 text-[13px] text-ink-2">{lineOf(l)}</p>}
        </div>
        {wide && l.history && <Spark values={l.history.map((p) => p.value)} className="mt-0 h-12 min-w-24 flex-1" />}
      </div>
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
      <div className={cn("flex items-start justify-between gap-4", waiting ? "text-badge-warning-fg" : "text-ink-2")}>
        <p className={cn(VALUE, waiting ? "text-badge-warning-fg" : "text-ink")}>{num(stats.pending)}</p>
        <dl className="grid grid-cols-[auto_auto] gap-x-3 text-xs leading-[1.45]">
          <dt>Reviewed · 30 d</dt>
          <dd className="text-right font-semibold tabular-nums">{num(stats.reviewed_30d)}</dd>
          <dt>Approved</dt>
          <dd className="text-right font-semibold tabular-nums">{rate(stats.approved_30d, decided)}</dd>
          <dt>Rejected</dt>
          <dd className="text-right font-semibold tabular-nums">{rate(stats.rejected_30d, decided)}</dd>
        </dl>
      </div>
    </Frame>
  );
}

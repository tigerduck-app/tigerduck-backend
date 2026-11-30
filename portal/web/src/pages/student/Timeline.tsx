// One timeline of everything that happened to the student (Q19): sign-ins,
// syncs, pushes, course changes, app switches, sessions, crashes and admin
// interventions, newest first, filtered by kind (in the URL), older entries
// loaded on demand.

import { useInfiniteQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { Bell, Bug, CalendarClock, KeyRound, LogIn, RefreshCw, RotateCcw, ShieldCheck, ToggleLeft, type LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ErrorAlert, Pill } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { REASON_LABEL } from "@/pages/audit/types";
import { when } from "./format";
import type { TimelineEntry, TimelineKind, TimelinePage } from "./types";

export const KIND: Record<TimelineKind, [label: string, icon: LucideIcon]> = {
  sign_in: ["Sign-ins", LogIn],
  sync: ["Syncs", RefreshCw],
  push: ["Pushes", Bell],
  course_change: ["Course changes", CalendarClock],
  switch: ["App switches", ToggleLeft],
  session: ["Sessions", KeyRound],
  crash: ["Crashes", Bug],
  intervention: ["Interventions", ShieldCheck],
};
const KINDS = Object.keys(KIND) as TimelineKind[];

export function Timeline({
  base,
  deviceName,
  onResend,
  onUndo,
  shownKinds = KINDS,
}: {
  /** "/api/students/<id>" or "/api/devices/<id>". */
  base: string;
  shownKinds?: TimelineKind[];
  deviceName: (id: string) => string | null;
  onResend?: (entry: TimelineEntry) => void;
  onUndo?: (entry: TimelineEntry) => void;
}) {
  const [params, setParams] = useSearchParams();
  const kinds = (params.get("kinds") ?? "").split(",").filter((k): k is TimelineKind => k in KIND);
  const q = useInfiniteQuery({
    queryKey: ["timeline", base, kinds],
    queryFn: ({ pageParam }) =>
      api<TimelinePage>(`${base}/timeline?${new URLSearchParams({ ...(pageParam ? { before: pageParam } : {}), ...(kinds.length ? { kinds: kinds.join(",") } : {}) })}`),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_before ?? undefined,
  });
  const entries = q.data?.pages.flatMap((p) => p.entries) ?? [];
  const setKinds = (next: string[]) =>
    setParams(
      (old) => {
        const p = new URLSearchParams(old);
        if (next.length) p.set("kinds", next.join(","));
        else p.delete("kinds");
        return p;
      },
      { replace: true },
    );

  return (
    <div className="flex flex-col gap-3">
      <ToggleGroup type="multiple" variant="outline" size="sm" value={kinds} onValueChange={setKinds} aria-label="Show kinds" className="flex-wrap">
        {shownKinds.map((k) => {
          const [label, Icon] = KIND[k];
          return (
            <ToggleGroupItem key={k} value={k} className="gap-1.5 px-2.5">
              <Icon aria-hidden="true" />
              {label}
            </ToggleGroupItem>
          );
        })}
      </ToggleGroup>
      {q.isError && <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>}
      {q.isPending ? (
        <Skeleton className="h-80 w-full rounded-[14px]" />
      ) : entries.length === 0 ? (
        <p className="rounded-[14px] border border-line bg-surface px-6 py-10 text-center text-[13px] text-ink-3">Nothing recorded.</p>
      ) : (
        <ol aria-label="Timeline" className="flex flex-col rounded-[14px] border border-line bg-surface">
          {entries.map((e) => (
            <Entry key={e.id} entry={e} device={e.device_id ? deviceName(e.device_id) : null} onResend={onResend} onUndo={onUndo} />
          ))}
        </ol>
      )}
      {q.hasNextPage && (
        <Button variant="line" size="form" className="self-center" disabled={q.isFetchingNextPage} onClick={() => q.fetchNextPage()}>
          {q.isFetchingNextPage ? "Loading…" : "Load older"}
        </Button>
      )}
    </div>
  );
}

const TONE = { ok: "success", warn: "warning", bad: "danger", off: "neutral" } as const;

function Entry({
  entry: e,
  device,
  onResend,
  onUndo,
}: {
  entry: TimelineEntry;
  device: string | null;
  onResend?: (entry: TimelineEntry) => void;
  onUndo?: (entry: TimelineEntry) => void;
}) {
  const [, Icon] = KIND[e.kind];
  const iv = e.intervention;
  return (
    <li className={cn("flex gap-3 border-b border-divider px-4 py-3 last:border-b-0 phone:px-3", iv && "bg-row-hover")}>
      <span aria-hidden="true" className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-ground text-ink-2">
        <Icon className="size-3.5" />
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
          <span className="font-medium">{e.title}</span>
          <Pill tone={TONE[e.tone]} className="px-[7px] py-px text-[11px]">
            {e.status}
          </Pill>
          <time dateTime={e.at} className="ml-auto text-xs tabular-nums text-ink-3">
            {when(e.at)}
          </time>
        </div>
        {(e.detail || device) && (
          <span className="text-[13px] break-words text-ink-2">
            {[e.detail, device].filter(Boolean).join(" · ")}
          </span>
        )}
        {iv && (
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs text-ink-2">
            <dt className="text-ink-3">By</dt>
            <dd>{iv.actor}</dd>
            <dt className="text-ink-3">Reason</dt>
            <dd className="break-words">
              {REASON_LABEL[iv.reason_code] ?? iv.reason_code} · {iv.reason}
            </dd>
            <dt className="text-ink-3">Change</dt>
            <dd className="break-words">
              {iv.before} → {iv.after}
            </dd>
          </dl>
        )}
        {(e.link || (onResend && e.push_job_id && e.status !== "Skipped") || (onUndo && iv?.undo === "available")) && (
          <div className="flex flex-wrap items-center gap-2 pt-0.5">
            {e.link && (
              <Link to={e.link.to} className="text-[13px] text-link hover:underline">
                {e.link.label}
              </Link>
            )}
            {onResend && e.push_job_id && e.status !== "Skipped" && (
              <Button variant="quiet" size="sm" className="h-7 px-2" onClick={() => onResend(e)}>
                Resend
              </Button>
            )}
            {onUndo && iv?.undo === "available" && (
              <Button variant="line" size="sm" onClick={() => onUndo(e)}>
                <RotateCcw />
                Undo
              </Button>
            )}
          </div>
        )}
      </div>
    </li>
  );
}

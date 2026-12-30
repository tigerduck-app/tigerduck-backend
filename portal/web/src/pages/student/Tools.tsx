// The advanced tools that moved from /inspect into the student page's tabs
// (Q19): this week's timetable, the sync jobs and runs, the push queue and
// the sessions.

import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorAlert, Pill, type Tone } from "@/components/page";
import { cn } from "@/lib/cn";
import { api, errorText } from "@/lib/api";
import { monthDayTime } from "@/lib/format";
import { lift, ReasonDialog, SuspensionRow } from "@/pages/pen-pal-reports";
import { Card } from "@/pages/status/Card";
import { termLabel } from "@/pages/status/format";
import { when } from "./format";
import { Timetable, type Week } from "./Timetable";
import { Private } from "@/components/list-table";
import { useReveal } from "@/lib/reveal";
import type { PenPalSuspension } from "@/types/api";
import { PUSH_KIND_LABEL, type PenPal, type PushKind, type PushQueueTab, type Session, type SyncTab } from "./types";

const changesLink = (term: string | null) =>
  term ? `/course-changes?term=${encodeURIComponent(term)}` : "/course-changes";

function useTab<T>(studentId: string, path: string) {
  return useQuery({ queryKey: ["student", studentId, path], queryFn: () => api<T>(`/api/students/${studentId}/${path}`) });
}

function Loaded<T>({ q, children }: { q: ReturnType<typeof useTab<T>>; children: (data: T) => ReactNode }) {
  if (q.isPending) return <Skeleton className="h-64 w-full rounded-[14px]" />;
  if (q.isError) return <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>;
  return <>{children(q.data)}</>;
}

/** A plain table inside a card, scrolling sideways in its own box on a phone. */
function Grid({ label, head, rows }: { label: string; head: string[]; rows: ReactNode[][] }) {
  return (
    <div tabIndex={0} role="region" aria-label={label} className="relative -mx-6 overflow-x-auto phone:-mx-4">
      <table aria-label={label} className="w-full min-w-max border-collapse text-[13px]">
        <thead>
          <tr className="border-b border-line text-left text-ink-3">
            {head.map((h) => (
              <th key={h} scope="col" className="h-9 px-3 font-medium whitespace-nowrap first:pl-6 last:pr-6 phone:first:pl-4">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b border-divider last:border-b-0">
              {r.map((c, j) => (
                <td
                  key={j}
                  className={cn(
                    "h-10 px-3 whitespace-nowrap first:pl-6 last:pr-6 phone:first:pl-4",
                    head[j] === "" && "phone:sticky phone:right-0 phone:bg-surface phone:last:pr-4",
                  )}
                >
                  {c}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length === 0 && <p className="px-6 py-6 text-[13px] text-ink-3">None.</p>}
    </div>
  );
}

const STATUS_TONE: Record<string, Tone> = { idle: "neutral", queued: "info", running: "info", failed: "danger", stuck: "warning", ok: "success", partial: "warning", applied: "success", accepted: "success", rejected: "danger", error: "danger" };
const status = (s: string) => (
  <Pill tone={STATUS_TONE[s] ?? "neutral"} className="px-[7px] py-px text-[11px] capitalize">
    {s}
  </Pill>
);
const time = (iso: string | null) => (iso ? <span title={monthDayTime(iso)}>{when(iso)}</span> : <span className="text-ink-3">—</span>);
const code = (c: string | null) => (c ? <span className="font-mono text-xs">{c}</span> : <span className="text-ink-3">—</span>);
// A device removed after its sessions or sends were recorded has no id left.
const device = (name: (id: string) => string | null, id: string | null) => (id ? (name(id) ?? id.slice(0, 8)) : <span className="text-ink-3">Removed</span>);

export function TimetableTab({ studentId }: { studentId: string }) {
  const q = useTab<Week>(studentId, "timetable");
  return (
    <Loaded q={q}>
      {(week) => (
        <Card
          title={week.term ? `This week in ${termLabel(week.term)}` : "This week"}
          aside={
            week.term && (
              <Link to={changesLink(week.term)} className="text-[13px] text-link hover:underline">
                Course changes
              </Link>
            )
          }
        >
          <Timetable user={week} />
        </Card>
      )}
    </Loaded>
  );
}

export function SyncTabView({ studentId, deviceName }: { studentId: string; deviceName: (id: string) => string | null }) {
  const q = useTab<SyncTab>(studentId, "sync");
  return (
    <Loaded q={q}>
      {(s) => (
        <div className="flex flex-col gap-6">
          <Card title="Sync jobs">
            <Grid
              label="Sync jobs"
              head={["Job", "Status", "Attempts", "Last success", "Last failure", "Error", "Next run"]}
              rows={s.jobs.map((j) => [j.job_type, status(j.status), j.attempts, time(j.last_success_at), time(j.last_failure_at), code(j.error_code), time(j.run_after)])}
            />
          </Card>
          <Card title="Recent runs">
            <Grid
              label="Recent sync runs"
              head={["Started", "Job", "Result", "Seconds", "Fetched", "Changed", "Error"]}
              rows={s.runs.map((r) => [time(r.started_at), r.job_type, status(r.status), r.seconds ?? "—", r.fetched ?? "—", r.changed ?? "—", code(r.error_code)])}
            />
          </Card>
          <div className="flex flex-wrap gap-6">
            <Card title="Applied on devices" className="flex-[2_1_420px]">
              <Grid
                label="Applied on devices"
                head={["Device", "Last apply", "Result", "Error"]}
                rows={s.applies.map((a) => [deviceName(a.device_id) ?? a.device_id.slice(0, 8), time(a.at), status(a.result), code(a.error_code)])}
              />
            </Card>
            <Card title="Shared sync data" className="flex-[1_1_240px]">
              <dl className="grid grid-cols-[1fr_auto] gap-y-1.5 text-[13px]">
                {(
                  [
                    ["Courses", s.shared.courses],
                    ["Course colors", s.shared.colors],
                    ["Custom names", s.shared.names],
                    ["Assignments", s.shared.assignments],
                    ["Tombstones", s.shared.tombstones],
                  ] as const
                ).map(([k, v]) => (
                  <div key={k} className="contents">
                    <dt className="text-ink-2">{k}</dt>
                    <dd className="text-right font-medium tabular-nums">{v}</dd>
                  </div>
                ))}
              </dl>
            </Card>
          </div>
        </div>
      )}
    </Loaded>
  );
}

export function PushQueueView({ studentId, deviceName }: { studentId: string; deviceName: (id: string) => string | null }) {
  const q = useTab<PushQueueTab>(studentId, "push-queue");
  const other: Record<string, string> = {
    course_reminder: "Class reminder", pen_pal_request: "Pen pal request", pen_pal_paired: "New pen pal",
  };
  const kind = (k: string) => other[k] ?? PUSH_KIND_LABEL[k as PushKind] ?? k;
  return (
    <Loaded q={q}>
      {(p) => (
        <div className="flex flex-col gap-6">
          <Card title="Queued">
            <Grid
              label="Queued pushes"
              head={["Fires", "Kind", "Title", "Recipients"]}
              rows={p.queued.map((j) => [
                time(j.fire_at),
                kind(j.kind),
                <span lang="zh-Hant">{j.title}</span>,
                <span className="flex flex-wrap gap-1">
                  {j.recipients.map((r) => (
                    <Pill key={r.device_id} tone={r.token_ready ? "success" : "warning"} className="px-[7px] py-px text-[11px]">
                      {(deviceName(r.device_id) ?? r.device_id.slice(0, 8)).split(" · ")[0]}
                      {r.token_ready ? "" : ": no token"}
                    </Pill>
                  ))}
                </span>,
              ])}
            />
          </Card>
          <Card title="Send attempts">
            <Grid
              label="Send attempts"
              head={["Time", "Kind", "Device", "Provider", "Result", "Code"]}
              rows={p.attempts.map((a) => [time(a.at), kind(a.kind), device(deviceName, a.device_id), a.provider.toUpperCase(), status(a.result), code(a.code)])}
            />
          </Card>
        </div>
      )}
    </Loaded>
  );
}

export function SessionsView({ studentId, deviceName, onEnd }: { studentId: string; deviceName: (id: string) => string | null; onEnd: (s: Session) => void }) {
  const q = useTab<{ sessions: Session[] }>(studentId, "sessions");
  return (
    <Loaded q={q}>
      {(d) => (
        <Card title="Sessions">
          <Grid
            label="Sessions"
            head={["Device", "Signed in", "Last refresh", "Expires", "Refresh token", ""]}
            rows={d.sessions.map((s) => [
              device(deviceName, s.device_id),
              time(s.created_at),
              time(s.refreshed_at),
              monthDayTime(s.expires_at),
              s.reuse_detected ? (
                <Pill tone="warning" className="px-[7px] py-px text-[11px]">
                  Reuse seen
                </Pill>
              ) : (
                "Normal"
              ),
              <Button variant="line" size="sm" onClick={() => onEnd(s)}>
                End
              </Button>,
            ])}
          />
        </Card>
      )}
    </Loaded>
  );
}

export function PenPalsView({ studentId, onEnd }: { studentId: string; onEnd: (p: PenPal) => void }) {
  const q = useTab<{ pen_pals: PenPal[]; suspension: PenPalSuspension | null }>(studentId, "pen-pals");
  const shown = useReveal();
  const [lifting, setLifting] = useState<PenPalSuspension | null>(null);
  return (
    <Loaded q={q}>
      {(d) => (
        <div className="flex flex-col gap-4">
          {d.suspension && (
            <Card title="New pen pals suspended">
              <SuspensionRow suspension={d.suspension} onLift={() => setLifting(d.suspension)} />
            </Card>
          )}
          {lifting && <ReasonDialog asked={lift(lifting)} onClose={() => setLifting(null)} />}
          <Card title="Pen pals">
            <Grid
              label="Pen pals"
              head={["Student", "Paired", ""]}
              rows={d.pen_pals.map((p) => [
                <Link to={`/students/${p.user_id}`} className="font-mono text-link hover:underline">
                  <Private value={p.student_id} shown={shown} />
                </Link>,
                time(p.paired_at),
                <Button variant="line" size="sm" onClick={() => onEnd(p)}>
                  End
                </Button>,
              ])}
            />
          </Card>
        </div>
      )}
    </Loaded>
  );
}

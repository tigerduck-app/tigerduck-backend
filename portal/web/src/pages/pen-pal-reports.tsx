// Reports of pen pals: the ones waiting, answered by dismissing or by
// suspending the reported student's new pen pals, and lifting a suspension.

import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { PiiToggle } from "@/components/data-table";
import { Private } from "@/components/list-table";
import { ErrorAlert, FormDialog, PageHeading, Panel, Pill } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api, errorText } from "@/lib/api";
import { monthDayTime } from "@/lib/format";
import { oneLineReason } from "@/lib/operatorText";
import { useReveal } from "@/lib/reveal";
import { ReasonField } from "@/pages/moodle/controls";
import type { PenPalReport, PenPalReports, PenPalSuspension, ReportedStudent } from "@/types/api";

const KEY = ["pen-pal-reports"];
const REASON: Record<PenPalReport["reason"], string> = {
  harassment: "Harassment",
  impersonation: "Impersonation",
  other: "Other",
};

type Asked = { title: string; button: string; path: string; body: object; done: string };

const suspend = (r: PenPalReport): Asked => ({
  title: "Suspend new pen pals",
  button: "Suspend",
  path: `/api/pen-pal-reports/${r.id}`,
  body: { outcome: "suspended" },
  done: "Student suspended",
});
const dismiss = (r: PenPalReport): Asked => ({
  title: "Dismiss report",
  button: "Dismiss",
  path: `/api/pen-pal-reports/${r.id}`,
  body: { outcome: "dismissed" },
  done: "Report dismissed",
});
export const lift = (s: { id: number }): Asked => ({
  title: "Lift suspension",
  button: "Lift",
  path: `/api/pen-pal-reports/suspensions/${s.id}/lift`,
  body: {},
  done: "Suspension lifted",
});

export function ReasonDialog({ asked, onClose }: { asked: Asked; onClose: () => void }) {
  const [reason, setReason] = React.useState("");
  const kept = oneLineReason(reason);
  const qc = useQueryClient();
  const send = useMutation({
    mutationFn: () => api(asked.path, { method: "POST", json: { ...asked.body, reason: kept } }),
    onSuccess: () => {
      toast.success(asked.done);
      onClose();
    },
    onSettled: () =>
      Promise.all([qc.invalidateQueries({ queryKey: KEY }), qc.invalidateQueries({ queryKey: ["student"] })]),
  });
  return (
    <FormDialog
      open
      onOpenChange={(o) => !o && !send.isPending && onClose()}
      title={asked.title}
      width={480}
      footer={
        <>
          <Button variant="line" size="form" disabled={send.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="ink" size="form" disabled={kept === null || send.isPending} onClick={() => send.mutate()}>
            {asked.button}
          </Button>
        </>
      }
    >
      <ReasonField value={reason} onChange={setReason} autoFocus />
      {send.isError && <ErrorAlert>{errorText(send.error)}</ErrorAlert>}
    </FormDialog>
  );
}

function Student({ student, shown }: { student: ReportedStudent; shown: boolean }) {
  const id = (
    <span className="font-mono text-[13px]">
      <Private value={student.student_id} shown={shown} />
    </span>
  );
  return (
    <span className="inline-flex min-w-0 flex-wrap items-baseline gap-x-1.5">
      {student.user_id ? (
        <Link to={`/students/${student.user_id}?tab=pen-pals`} className="text-link hover:underline">
          {id}
        </Link>
      ) : (
        id
      )}
      {shown && student.name && <span className="[overflow-wrap:anywhere]">{student.name}</span>}
      {!student.user_id && <span className="text-xs text-ink-3">Account deleted</span>}
    </span>
  );
}

function Report({ report: r, shown, onAsk }: { report: PenPalReport; shown: boolean; onAsk: (a: Asked) => void }) {
  return (
    <li className="flex flex-wrap items-start gap-x-6 gap-y-3 px-6 py-4 phone:px-4">
      <div className="flex min-w-[240px] flex-1 flex-col gap-1.5 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <Pill tone={r.reason === "other" ? "neutral" : "warning"}>{REASON[r.reason]}</Pill>
          {r.reports > 1 && <Pill>{r.reports} reports</Pill>}
          {r.suspended && !r.handled_at && <Pill tone="danger">Suspended</Pill>}
          <span className="text-xs tabular-nums text-ink-3">{monthDayTime(r.created_at)}</span>
        </div>
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
          <dt className="text-ink-3">Reported</dt>
          <dd>
            <Student student={r.reported} shown={shown} />
          </dd>
          <dt className="text-ink-3">By</dt>
          <dd>
            <Student student={r.reporter} shown={shown} />
          </dd>
        </dl>
        {r.details && (
          <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">
            <Private value={r.details} shown={shown} />
          </p>
        )}
      </div>
      {r.handled_at ? (
        <div className="flex flex-col items-end gap-1 text-xs text-ink-3 phone:items-start">
          <Pill tone={r.outcome === "suspended" ? "danger" : "neutral"}>
            {r.outcome === "suspended" ? "Suspended" : "Dismissed"}
          </Pill>
          <span className="tabular-nums">{monthDayTime(r.handled_at)}</span>
          <span className="[overflow-wrap:anywhere]">{r.handled_by}</span>
        </div>
      ) : (
        <div className="flex gap-2">
          <Button variant="line" size="sm" onClick={() => onAsk(dismiss(r))}>
            Dismiss
          </Button>
          <Button variant="ink" size="sm" onClick={() => onAsk(suspend(r))}>
            Suspend
          </Button>
        </div>
      )}
    </li>
  );
}

export function SuspensionRow({
  suspension: s,
  onLift,
  children,
}: {
  suspension: PenPalSuspension;
  onLift: () => void;
  children?: React.ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
      <div className="flex min-w-[200px] flex-1 flex-col gap-1 text-sm">
        {children}
        <span className="[overflow-wrap:anywhere]">{s.reason}</span>
        <span className="text-xs text-ink-3 [overflow-wrap:anywhere]">
          {monthDayTime(s.since)} · {s.by}
        </span>
      </div>
      <Button variant="line" size="sm" onClick={onLift}>
        Lift
      </Button>
    </div>
  );
}

export function PenPalReportsPage() {
  const q = useQuery({ queryKey: KEY, queryFn: () => api<PenPalReports>("/api/pen-pal-reports") });
  const shown = useReveal();
  const [asked, setAsked] = React.useState<Asked | null>(null);
  const list = (reports: PenPalReport[]) =>
    reports.length ? (
      <ul className="divide-y divide-divider">
        {reports.map((r) => (
          <Report key={r.id} report={r} shown={shown} onAsk={setAsked} />
        ))}
      </ul>
    ) : (
      <p className="px-6 py-6 text-[13px] text-ink-3 phone:px-4">None.</p>
    );
  return (
    <>
      <PageHeading title="Pen pal reports" actions={<PiiToggle />} />
      {q.isLoading && <Skeleton className="h-64 w-full rounded-[14px]" />}
      {q.isError && <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>}
      {q.data && (
        <>
          <Panel title="Waiting">{list(q.data.waiting)}</Panel>
          <Panel title="Suspended">
            {q.data.suspended.length ? (
              <ul className="divide-y divide-divider">
                {q.data.suspended.map((s) => (
                  <li key={s.id} className="px-6 py-4 phone:px-4">
                    <SuspensionRow suspension={s} onLift={() => setAsked(lift(s))}>
                      <Student student={s} shown={shown} />
                    </SuspensionRow>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="px-6 py-6 text-[13px] text-ink-3 phone:px-4">None.</p>
            )}
          </Panel>
          <Panel title="Handled">{list(q.data.handled)}</Panel>
        </>
      )}
      {asked && <ReasonDialog key={asked.path} asked={asked} onClose={() => setAsked(null)} />}
    </>
  );
}

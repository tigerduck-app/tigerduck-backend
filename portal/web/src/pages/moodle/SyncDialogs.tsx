// The Sync page's two dialogs: suspending the scheduler and retrying jobs.

import { memo, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Info, Users } from "lucide-react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { FormDialog } from "@/components/page";
import { cn } from "@/lib/cn";
import { oneLineReason } from "@/lib/operatorText";
import { LoadError, ReasonField, Segmented } from "./controls";
import { clock, errorText, jobType, StatusPill, until } from "./format";
import { QUEUE, QueueBar, type QueueKey } from "./SyncCharts";
import type { MoodleStatus, RetryJob, RetryPreview } from "./types";

const HOURS = ["1", "2", "4", "8", "12", "24"] as const;

export function SuspendDialog({
  jobs,
  pending,
  onClose,
  onConfirm,
}: {
  jobs: number;
  pending: boolean;
  onClose: () => void;
  onConfirm: (hours: number) => void;
}) {
  const [hours, setHours] = useState<(typeof HOURS)[number]>("4");
  const h = Number(hours);
  const now = new Date();
  const resume = new Date(now.getTime() + h * 3_600_000);
  const nextDay = resume.toDateString() !== now.toDateString();
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Suspend Moodle sync"
      meta={`${jobs.toLocaleString("en-US")} jobs stay queued`}
      width={520}
      footer={
        <>
          <Button variant="line" size="form" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="ink" size="form" disabled={pending} onClick={() => onConfirm(h)}>
            Suspend for {h} h
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-2">
        <span id="dur-label" className="text-[13px] font-medium">
          Duration
        </span>
        <Segmented
          radio
          label="Duration"
          value={hours}
          onChange={setHours}
          options={HOURS.map((n) => ({ value: n, label: `${n} h` }))}
          className="rounded-[10px]"
          itemClassName="min-h-9 flex-1 rounded-lg tabular-nums"
        />
      </div>
      <div className="flex flex-col gap-2 pb-1">
        <div role="img" aria-label={`Resumes at ${clock(resume)}`} className="relative h-3.5 rounded-full bg-divider">
          <div className="absolute inset-y-0 left-0 rounded-full bg-dot-warn" style={{ width: `${(h / 24) * 100}%` }} />
        </div>
        <div aria-hidden="true" className="flex justify-between text-xs">
          <div className="flex flex-col">
            <span className="text-ink-3">Now</span>
            <span className="font-semibold tabular-nums">{clock(now)}</span>
          </div>
          <div className="flex flex-col items-end">
            <span className="inline-flex items-center gap-1.5 text-ink-3">
              <span className="size-2 rounded-full bg-dot-warn" />
              Resumes
            </span>
            <span className="font-semibold tabular-nums">
              {clock(resume)}
              {nextDay && " +1d"}
            </span>
          </div>
        </div>
      </div>
    </FormDialog>
  );
}

type Scope = "failed" | "all";

export type RetryBody = { scope: Scope; job_ids: number[]; reason: string; notify_job_ids: number[] };

export function RetryDialog({
  counts,
  pending,
  onClose,
  onConfirm,
}: {
  counts: MoodleStatus["job_counts"];
  pending: boolean;
  onClose: () => void;
  onConfirm: (body: RetryBody) => void;
}) {
  const [scope, setScope] = useState<Scope>("failed");
  const [notify, setNotify] = useState(false);
  const [reason, setReason] = useState("");
  // Read once per scope chosen, outside the page's "moodle" queries that
  // refresh: the retry takes the jobs listed here.
  const previewQ = useQuery({
    queryKey: ["retry-preview", scope],
    queryFn: () => api<RetryPreview>(`/api/moodle/retry-preview?scope=${scope}`),
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
  });
  const preview = previewQ.data;
  const color = Object.fromEntries(QUEUE.map((q) => [q.key, q.color])) as Record<QueueKey, string>;
  const tally = (s: Scope, status: "failed" | "disabled" | "pending") => preview?.counts[s][status] ?? 0;
  const total = (s: Scope) => tally(s, "failed") + tally(s, "disabled") + tally(s, "pending");
  // The routes' own picks (portal/app/routes/moodle/jobs.py); neither touches a running job.
  const scopes: Record<Scope, { label: string; taken: QueueKey[]; parts: [string, number, string][] }> = {
    failed: {
      label: "Failed jobs",
      taken: ["failed", "disabled"],
      parts: [
        ["Failed", tally("failed", "failed"), color.failed],
        ["Disabled", tally("failed", "disabled"), color.disabled],
        ["Pending with an error", tally("failed", "pending"), "var(--color-dot-off)"],
      ],
    },
    all: {
      label: "All jobs",
      taken: ["active", "failed", "disabled"],
      parts: [
        ["Active", tally("all", "pending"), color.active],
        ["Failed", tally("all", "failed"), color.failed],
        ["Disabled", tally("all", "disabled"), color.disabled],
      ],
    },
  };
  const loaded = !!preview && !previewQ.isPlaceholderData;
  const jobs = loaded ? preview.jobs : [];
  const leftOut = preview?.invalid_credentials[scope] ?? 0;
  const users = preview?.notify_students ?? counts.waiting_to_sign_in;
  const noticeOnly = loaded && jobs.length === 0 && notify && users > 0;
  const kept = oneLineReason(reason);
  const ready = loaded && (jobs.length > 0 || noticeOnly) && kept !== null;
  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Retry sync jobs"
      meta={
        preview &&
        `One job every ${preview.spacing_seconds} s${
          jobs.length > 1
            ? `, the last ${until(new Date(Date.now() + (jobs.length - 1) * preview.spacing_seconds * 1000).toISOString())}`
            : ""
        } · errors kept`
      }
      width={560}
      footer={
        <>
          <Button variant="line" size="form" onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="ink"
            size="form"
            disabled={pending || !ready}
            onClick={() =>
              onConfirm({
                scope,
                job_ids: jobs.map((j) => j.id),
                reason: kept ?? "",
                notify_job_ids: notify ? (preview?.notify_job_ids ?? []) : [],
              })
            }
          >
            {noticeOnly ? "Send notice" : `Retry ${jobs.length.toLocaleString("en-US")} jobs`}
          </Button>
        </>
      }
    >
      <div role="radiogroup" aria-label="Jobs" className="flex flex-col gap-2">
        {(Object.keys(scopes) as Scope[]).map((id) => {
          const s = scopes[id];
          const on = id === scope;
          return (
            <button
              key={id}
              type="button"
              role="radio"
              aria-checked={on}
              onClick={() => setScope(id)}
              className={cn(
                "flex items-start gap-3 rounded-xl border-2 bg-surface px-4 py-3.5 text-left",
                on ? "border-ink" : "border-line hover:border-field",
              )}
            >
              <span
                aria-hidden="true"
                className={cn(
                  "mt-px flex size-[18px] shrink-0 items-center justify-center rounded-full border-2",
                  on ? "border-ink" : "border-dot-off",
                )}
              >
                {on && <span className="size-2 rounded-full bg-ink" />}
              </span>
              <span className="flex min-w-0 flex-1 flex-col gap-2">
                <span className="flex items-baseline justify-between gap-3">
                  <span className="font-semibold">{s.label}</span>
                  <span className="text-[13px] tabular-nums text-ink-2">
                    {preview ? total(id).toLocaleString("en-US") : "—"} jobs
                  </span>
                </span>
                <QueueBar counts={counts} taken={s.taken} className="h-2" />
                <span className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-2">
                  {s.parts.map(([label, n, swatch]) => (
                    <span key={label} className="inline-flex items-center gap-[5px]">
                      <span aria-hidden="true" className="size-2 rounded-sm" style={{ background: swatch }} />
                      {label} {n.toLocaleString("en-US")}
                    </span>
                  ))}
                </span>
              </span>
            </button>
          );
        })}
      </div>
      {previewQ.isError && (
        <LoadError title="Couldn’t load the jobs" detail={errorText(previewQ.error)} onRetry={() => void previewQ.refetch()} />
      )}
      {!loaded && !previewQ.isError && <Skeleton className="h-[120px] rounded-xl" />}
      {jobs.length > 0 && <RetryJobList jobs={jobs} />}
      {total(scope) > jobs.length && jobs.length > 0 && (
        <span className="flex items-center gap-2 text-[13px] text-ink-3">
          <Info className="h-4 w-4 shrink-0" />
          First {jobs.length.toLocaleString("en-US")} of {total(scope).toLocaleString("en-US")} listed
        </span>
      )}
      {leftOut > 0 && (
        <span className="flex items-center gap-2 text-[13px] text-ink-3">
          <Info className="h-4 w-4 shrink-0" />
          {leftOut.toLocaleString("en-US")} with invalid credentials left out
        </span>
      )}
      <ReasonField value={reason} onChange={setReason} />
      <label className="flex min-h-11 cursor-pointer items-center gap-2.5 rounded-xl bg-ground px-3.5 py-2">
        <input
          type="checkbox"
          checked={notify}
          onChange={(e) => setNotify(e.target.checked)}
          className="size-[18px] accent-ink"
        />
        <span className="flex-1">Send the expire notice to users waiting to sign in</span>
        <span className="inline-flex items-center gap-1 whitespace-nowrap rounded-full bg-soft px-2 py-0.5 text-xs font-medium text-ink-2">
          <Users className="h-3 w-3" />
          {users} {users === 1 ? "user" : "users"}
        </span>
      </label>
    </FormDialog>
  );
}

// Up to 20,000 rows: memoised, so typing the reason does not render them again.
const RetryJobList = memo(function RetryJobList({ jobs }: { jobs: RetryJob[] }) {
  return (
    <ul aria-label="Jobs to retry" className="flex max-h-[220px] flex-col overflow-y-auto rounded-xl border border-line">
      {jobs.map((j) => (
        <li key={j.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-divider px-3.5 py-2 last:border-b-0">
          <span className="font-mono text-[13px]">{j.student_id}</span>
          <span className="text-[13px] text-ink-2">{jobType(j.job_type)}</span>
          <StatusPill status={j.status} />
          {j.last_error && (
            <span className="min-w-0 flex-1 basis-40 break-all text-right font-mono text-xs text-ink-3">{j.last_error}</span>
          )}
        </li>
      ))}
    </ul>
  );
});

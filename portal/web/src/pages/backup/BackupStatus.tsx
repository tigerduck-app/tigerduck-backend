// Phase 2: the backups the host runs (R10, Q33, Q46, Q51-Q53, Q69), the
// server's disk against its budget (Q30) and how long each record is kept
// (Q30, Q67). Read only: restores run on the host.

import { useId, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Skeleton } from "@/components/ui/skeleton";
import { Dot, ErrorAlert, Panel, Pill, type DotTone, type Tone } from "@/components/page";
import { dayDate } from "@/lib/academic";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { ago, fileSize } from "@/lib/format";
import type { BackupCheck, BackupCopy, BackupRun, BackupState, BackupStatus as Status, RetentionRule } from "./types";

const STATE: Record<BackupState, [label: string, tone: Tone, dot: DotTone]> = {
  ok: ["OK", "success", "ok"],
  stale: ["Overdue", "warning", "warn"],
  failed: ["Failed", "danger", "bad"],
  not_configured: ["Not set up", "neutral", "off"],
};
/** What a purge's last night left to look at; a clean one shows only its count. */
const PURGE: Partial<Record<RetentionRule["state"], [label: string, tone: Tone]>> = {
  partial: ["Unfinished", "warning"],
  stale: ["Overdue", "warning"],
  failed: ["Failed", "danger"],
};
const COPY: Record<BackupCopy["id"], [name: string, format: string, keeps: string]> = {
  offsite: ["Off-site restic", "Plain dump · append-only", "Every snapshot, 3 years"],
  r2: ["R2 restic", "Plain dump", "30 days + latest full file"],
  weekly_full: ["Weekly full file", "Custom format · GPG", "156 Sundays, 3 years"],
  legacy_r2: ["Old daily backup", "Custom format · R2", "30 days"],
};
const CHECK: Record<BackupCheck["id"], [name: string, every: string]> = {
  restore_full: ["Restore the full file", "Sundays"],
  restore_snapshot: ["Restore the latest snapshot", "Sundays"],
  restic_check: ["restic check, 10% of data", "Monthly"],
};
const KIND: Record<BackupRun["kind"], string> = { incremental: "Incremental", full: "Full file", legacy: "Old daily" };
const STAGE: Record<NonNullable<BackupRun["failed_stage"]>, string> = {
  start: "start",
  dump: "pg_dump",
  restic_r2: "restic to R2",
  restic_offsite: "restic off-site",
  encrypt: "GPG",
  upload: "Upload",
};
const ERROR: Record<string, string> = { r2_http_503: "R2 returned 503 after 3 tries" };
const FROM: Record<NonNullable<Status["retention"]["rules"][number]["counted_from"]>, string> = {
  created: "Creation",
  term_end: "End of term",
  expiry: "Expiry",
};

const taipei = (iso: string, opts: Intl.DateTimeFormatOptions) => new Date(iso).toLocaleString("en-GB", { timeZone: "Asia/Taipei", ...opts });
const hhmm = (iso: string) => taipei(iso, { hour: "2-digit", minute: "2-digit" });
const dayOf = (iso: string) => taipei(iso, { year: "numeric", month: "2-digit", day: "2-digit" }).split("/").reverse().join("-");
/** "Today 14:30", "Sun, Nov 29 07:05" in Taipei time. */
function when(iso: string): string {
  const day = dayOf(iso);
  const today = dayOf(new Date().toISOString());
  return `${day === today ? "Today" : dayDate(day)} ${hhmm(iso)}`;
}
const duration = (s: number) => (s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`);
const kept = (days: number | null) => (days === null ? "Forever" : days % 365 === 0 ? `${days / 365} ${days === 365 ? "year" : "years"}` : `${days} days`);

export function BackupStatus() {
  const id = useId();
  const q = useQuery({ queryKey: ["backup", "status"], queryFn: () => api<Status>("/api/backup/status"), refetchInterval: 60_000 });
  return (
    <section aria-labelledby={id} className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h2 id={id} className="text-lg font-semibold">
          Status
        </h2>
        {q.data && <span className="ml-auto text-[13px] text-ink-3">Checked {ago(q.data.checked_at)}</span>}
      </div>
      {q.isPending && <Skeleton className="h-[360px] w-full rounded-[14px]" />}
      {q.isError && (
        <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>
      )}
      {q.data && <Body s={q.data} />}
    </section>
  );
}

function Body({ s }: { s: Status }) {
  const copy = (id: BackupCopy["id"]) => s.copies.find((c) => c.id === id)!;
  const r2Known = copy("r2").bytes !== null || copy("legacy_r2").bytes !== null;
  const r2Used = (copy("r2").bytes ?? 0) + (copy("legacy_r2").bytes ?? 0);
  const check = (id: BackupCheck["id"]) => s.checks.find((c) => c.id === id)!;
  const restores = [check("restore_full"), check("restore_snapshot")];
  const restoreState: BackupState = restores.some((c) => c.state === "failed")
    ? "failed"
    : restores.some((c) => c.state === "stale")
      ? "stale"
      : restores.every((c) => c.state === "not_configured")
        ? "not_configured"
        : "ok";
  const day = (iso: string | null) => (iso ? dayDate(dayOf(iso)) : undefined);
  const tiles: { label: string; state: BackupState; value: string; note?: string; bar?: [number, number] }[] = [
    {
      label: "Last backup",
      state: s.last_state,
      value: s.last_success_at ? when(s.last_success_at) : "—",
      note: `Next ${hhmm(s.next_at)}`,
    },
    { label: "Off-site", state: copy("offsite").state, value: STATE[copy("offsite").state][0] },
    {
      label: "R2",
      state: !r2Known ? "not_configured" : r2Used > s.r2_cap_bytes ? "failed" : r2Used >= s.r2_warn_bytes ? "stale" : "ok",
      value: r2Known ? fileSize(r2Used) : "—",
      note: `of ${fileSize(s.r2_cap_bytes)}`,
      bar: r2Known ? [r2Used, s.r2_cap_bytes] : undefined,
    },
    { label: "Restore test", state: restoreState, value: restoreState === "ok" ? "Passed" : STATE[restoreState][0], note: day(restores[0].last_at) },
    {
      label: "restic check",
      state: check("restic_check").state,
      value: STATE[check("restic_check").state][0],
      note: day(check("restic_check").last_at),
    },
    { label: "Deletion log", state: s.deletion_log.state, value: `${s.deletion_log.entries} entries` },
    {
      label: "Server disk",
      state: s.disk.state,
      value: s.disk.free_bytes === null ? "—" : fileSize(s.disk.free_bytes),
      note: "free",
    },
  ];

  return (
    <>
      <ul aria-label="Backup status" className="grid grid-cols-[repeat(auto-fill,minmax(220px,1fr))] gap-3">
        {tiles.map((t) => (
          <li key={t.label} className="flex min-w-0 flex-col gap-1 rounded-[14px] border border-line bg-surface px-[18px] pt-4 pb-3.5">
            <span className="flex items-center gap-1.5 text-xs font-medium text-ink-3">
              <Dot tone={STATE[t.state][2]} />
              {t.label}
              <span className="sr-only">, {STATE[t.state][0]}</span>
            </span>
            <span className="text-[22px] font-semibold tracking-[-0.01em] tabular-nums">{t.value}</span>
            <span className="text-xs text-ink-2">{t.note}</span>
            {t.bar && (
              <span aria-hidden="true" className="mt-1.5 h-1.5 rounded-full bg-divider">
                <span className="block h-1.5 rounded-full bg-chart-1" style={{ width: `${Math.min(100, (t.bar[0] / t.bar[1]) * 100)}%` }} />
              </span>
            )}
          </li>
        ))}
      </ul>

      <div className="flex flex-wrap items-start gap-6">
        <Panel title="Copies" className="flex-[3_1_560px]">
          <Scroll label="Copies table">
            <table className="w-full min-w-[600px] text-[13px]">
              <thead>
                <Head cols={["Copy", "Keeps", "Size", "Last", "State"]} />
              </thead>
              <tbody>
                {s.copies.map((c) => (
                  <tr key={c.id} className="border-t border-divider">
                    <th scope="row" className="py-2.5 pr-3 pl-6 text-left font-normal phone:pl-4">
                      <span className="block font-medium">{COPY[c.id][0]}</span>
                      <span className="block text-xs text-ink-3">{COPY[c.id][1]}</span>
                    </th>
                    <td className="py-2.5 pr-3 text-ink-2">{COPY[c.id][2]}</td>
                    <td className="py-2.5 pr-3 tabular-nums whitespace-nowrap">
                      {c.bytes === null ? "—" : fileSize(c.bytes)}
                      {c.items !== null && <span className="block text-xs text-ink-3">{c.items} {c.id === "r2" || c.id === "offsite" ? "snapshots" : c.items === 1 ? "file" : "files"}</span>}
                    </td>
                    <td className="py-2.5 pr-3 whitespace-nowrap tabular-nums">{c.last_at ? when(c.last_at) : "—"}</td>
                    <td className="py-2.5 pr-6 phone:pr-4">
                      <Pill tone={STATE[c.state][1]}>{STATE[c.state][0]}</Pill>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Scroll>
        </Panel>

        <Panel title="Verification" className="flex-[2_1_340px]">
          <ul>
            {s.checks.map((c) => (
              <li key={c.id} className="flex flex-wrap items-start gap-x-3 gap-y-1.5 border-t border-divider px-6 py-3 first:border-t-0 phone:px-4">
                <Dot tone={STATE[c.state][2]} className="mt-1.5" />
                <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                  <span className="font-medium">{CHECK[c.id][0]}</span>
                  <span className="text-xs text-ink-3 tabular-nums">
                    {CHECK[c.id][1]} · last {c.last_at ? when(c.last_at) : "never"}
                    {c.duration_s !== null && ` · ${duration(c.duration_s)}`}
                  </span>
                </span>
                <span className="flex shrink-0 flex-col items-end gap-0.5 phone:basis-full phone:flex-row phone:items-center phone:gap-2 phone:pl-5">
                  <Pill tone={STATE[c.state][1]}>{c.state === "ok" ? "Passed" : STATE[c.state][0]}</Pill>
                  <span className="text-xs text-ink-3 tabular-nums">Due {when(c.due_at)}</span>
                </span>
              </li>
            ))}
          </ul>
        </Panel>
      </div>

      <Panel title="Recent runs">
        <Scroll label="Recent runs table">
          <table className="w-full min-w-[640px] text-[13px]">
            <thead>
              <Head cols={["Started", "Run", "Result", "Dump", "Stored", "Took"]} />
            </thead>
            <tbody>
              {s.runs.map((r) => (
                <tr key={r.id} className="border-t border-divider">
                  <th scope="row" className="py-2.5 pr-3 pl-6 text-left font-normal whitespace-nowrap tabular-nums phone:pl-4">
                    {when(r.started_at)}
                  </th>
                  <td className="py-2.5 pr-3">
                    {KIND[r.kind]}
                    {r.target && <span className="block text-xs text-ink-3">{r.target === "r2" ? "R2" : "Off-site"}</span>}
                  </td>
                  <td className="py-2.5 pr-3">
                    {r.state === "ok" ? (
                      <Pill tone="success">OK</Pill>
                    ) : (
                      <span className="flex flex-col items-start gap-0.5">
                        <Pill tone="danger">{r.failed_stage ? `Failed at ${STAGE[r.failed_stage]}` : "Failed"}</Pill>
                        <span className="text-xs text-ink-3">{ERROR[r.error!] ?? r.error}</span>
                      </span>
                    )}
                  </td>
                  <td className="py-2.5 pr-3 tabular-nums">{r.dump_bytes === null ? "—" : fileSize(r.dump_bytes)}</td>
                  <td className="py-2.5 pr-3 tabular-nums">{r.added_bytes === null ? "—" : fileSize(r.added_bytes)}</td>
                  <td className="py-2.5 pr-6 tabular-nums whitespace-nowrap phone:pr-4">{duration(r.duration_s)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Scroll>
      </Panel>

      <div className="flex flex-wrap items-start gap-6">
        <Panel title="Disk" className="flex-[2_1_340px]">
          <Disk disk={s.disk} />
        </Panel>
        <Panel title="Retention" aside={s.retention.last_run_at && <span className="text-[13px] text-ink-3">Cleanup {when(s.retention.last_run_at)}</span>} className="flex-[3_1_560px]">
          <Scroll label="Retention table">
            <table className="w-full min-w-[520px] text-[13px]">
              <thead>
                <Head cols={["Data", "Kept", "Counted from", "Deleted"]} />
              </thead>
              <tbody>
                {s.retention.rules.map((r) => (
                  <tr key={r.key} className="border-t border-divider">
                    <th scope="row" className={cn("py-2 pr-3 pl-6 text-left font-normal phone:pl-4", r.key === "user_change_log" && "font-mono text-xs")}>
                      <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                        {r.label}
                        {PURGE[r.state] && <Pill tone={PURGE[r.state]![1]}>{PURGE[r.state]![0]}</Pill>}
                      </span>
                    </th>
                    <td className="py-2 pr-3 whitespace-nowrap tabular-nums">{r.deleted_last_run === null ? "—" : kept(r.keep_days)}</td>
                    <td className="py-2 pr-3 text-ink-2">{r.counted_from ? FROM[r.counted_from] : "—"}</td>
                    <td className="py-2 pr-6 text-right tabular-nums phone:pr-4">
                      {r.deleted_last_run === null || r.state === "failed" ? "—" : r.deleted_last_run.toLocaleString("en-US")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Scroll>
        </Panel>
      </div>
    </>
  );
}

/** A table that scrolls sideways inside its panel; positioned so its hidden text cannot widen the page. */
function Scroll({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div tabIndex={0} role="region" aria-label={label} className="relative overflow-x-auto pb-1 focus-visible:outline-2">
      {children}
    </div>
  );
}

function Head({ cols }: { cols: string[] }) {
  return (
    <tr className="text-left text-xs text-ink-3">
      {cols.map((c, i) => (
        <th key={c} scope="col" className={cn("py-2 pr-3 font-medium", i === 0 && "pl-6 phone:pl-4", i === cols.length - 1 && "pr-6 phone:pr-4")}>
          {c}
        </th>
      ))}
    </tr>
  );
}

const DISK_COLORS = ["bg-chart-1", "bg-[#1baf7a]", "bg-[#6250d6]", "bg-[#eda100]", "bg-[#9aa0a8]"];

function Disk({ disk }: { disk: Status["disk"] }) {
  const used = disk.parts.reduce((t, p) => t + p.bytes, 0);
  const pct = (n: number) => `${(n / disk.budget_bytes) * 100}%`;
  return (
    <div className="flex flex-col gap-3 px-6 py-5 phone:px-4">
      <div
        role="img"
        aria-label={`${fileSize(used)} used of ${fileSize(disk.budget_bytes)}, ${fileSize(disk.reserve_bytes)} kept free for a restore`}
        className="flex h-4 overflow-hidden rounded-[4px] bg-divider"
      >
        {disk.parts.map((p, i) => (
          <span key={p.name} className={cn("h-full", DISK_COLORS[i % DISK_COLORS.length])} style={{ width: pct(p.bytes) }} />
        ))}
        <span className="ml-auto h-full border-l-2 border-dashed border-ink-3 bg-[repeating-linear-gradient(135deg,transparent_0_4px,var(--color-soft)_4px_8px)]" style={{ width: pct(disk.reserve_bytes) }} />
      </div>
      <ul className="grid grid-cols-[repeat(auto-fill,minmax(150px,1fr))] gap-x-4 gap-y-1.5 text-[13px]">
        {disk.parts.map((p, i) => (
          <li key={p.name} className="flex items-center gap-2">
            <span aria-hidden="true" className={cn("size-2.5 shrink-0 rounded-sm", DISK_COLORS[i % DISK_COLORS.length])} />
            <span className="min-w-0 flex-1 truncate">{p.name}</span>
            <span className="tabular-nums text-ink-2">{fileSize(p.bytes)}</span>
          </li>
        ))}
        <li className="flex items-center gap-2">
          <span aria-hidden="true" className="size-2.5 shrink-0 rounded-sm border border-dashed border-ink-3" />
          <span className="min-w-0 flex-1 truncate">Kept free</span>
          <span className="tabular-nums text-ink-2">{fileSize(disk.reserve_bytes)}</span>
        </li>
      </ul>
    </div>
  );
}

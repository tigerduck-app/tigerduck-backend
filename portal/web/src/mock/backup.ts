// Backup fixtures: the phase 2 status (R10) and today's export and restore.
// Runs fall on the three daily times before now, so the page reads the same
// whenever it opens: the fourth run back failed, the off-site machine is not
// set up (Q35), and the monthly restic check is overdue.

import { addDays, isoWeekday, todayIso } from "@/lib/academic";
import type { BackupRun, BackupStatus, RetentionRule } from "@/pages/backup/types";
import { fail, seeded, type Route } from "./util";

const TIMES = ["06:30", "14:30", "22:30"];
const MB = 1024 * 1024;
const GB = 1024 * MB;
const at = (day: string, hhmm: string, plusSeconds = 0) => new Date(Date.parse(`${day}T${hhmm}:00+08:00`) + plusSeconds * 1000).toISOString();

/** The run times before now, newest first. */
function slots(count: number): { day: string; time: string; iso: string }[] {
  const out = [];
  for (let back = 0; out.length < count; back++) {
    const day = addDays(todayIso(), -back);
    for (const time of [...TIMES].reverse()) {
      const iso = at(day, time);
      if (Date.parse(iso) <= Date.now() && out.length < count) out.push({ day, time, iso });
    }
  }
  return out;
}

/** One purge of each kind that needs a look. */
const PURGE_STATES: Record<string, RetentionRule["state"]> = { push: "failed", sync: "stale", user_change_log: "partial" };

const lastSunday = () => {
  const today = todayIso();
  const sunday = addDays(today, -(isoWeekday(today) % 7));
  return Date.parse(at(sunday, "06:30")) <= Date.now() ? sunday : addDays(sunday, -7);
};

function status(): BackupStatus {
  const rand = seeded(1069);
  const recent = slots(9);
  const sunday = lastSunday();
  const dump = () => Math.round((536 + rand() * 9) * MB);
  const runs: BackupRun[] = recent.map((s, i) => {
    const failed = i === 3;
    return {
      id: 4800 - i,
      kind: "incremental",
      target: "r2",
      started_at: s.iso,
      duration_s: failed ? 412 : 150 + Math.round(rand() * 70),
      state: failed ? "failed" : "ok",
      failed_stage: failed ? "restic_r2" : null,
      error: failed ? "r2_http_503" : null,
      dump_bytes: dump(),
      added_bytes: failed ? null : Math.round((14 + rand() * 30) * MB),
    };
  });
  const full: BackupRun = {
    id: 4790,
    kind: "full",
    target: null,
    started_at: at(sunday, "06:30", 190),
    duration_s: 244,
    state: "ok",
    failed_stage: null,
    error: null,
    dump_bytes: 539 * MB,
    added_bytes: 131 * MB,
  };
  const legacy: BackupRun[] = [0, 1].map((back) => ({
    id: 4700 - back,
    kind: "legacy",
    target: null,
    started_at: at(addDays(todayIso(), -back), "03:00"),
    duration_s: 96 + back * 7,
    state: "ok",
    failed_stage: null,
    error: null,
    dump_bytes: null,
    added_bytes: Math.round((128 + back) * MB),
  }));
  const lastOk = runs.find((r) => r.state === "ok")!;
  const next = TIMES.map((t) => at(todayIso(), t)).find((iso) => Date.parse(iso) > Date.now()) ?? at(addDays(todayIso(), 1), TIMES[0]);
  const checkedAt = new Date(Date.now() - 4 * 60_000).toISOString();
  return {
    checked_at: checkedAt,
    times: TIMES,
    next_at: next,
    last_success_at: new Date(Date.parse(lastOk.started_at) + lastOk.duration_s * 1000).toISOString(),
    last_state: "ok",
    copies: [
      { id: "offsite", state: "not_configured", last_at: null, bytes: null, items: null },
      { id: "r2", state: "ok", last_at: lastOk.started_at, bytes: Math.round(3.46 * GB), items: 89 },
      { id: "weekly_full", state: "ok", last_at: full.started_at, bytes: 131 * MB, items: 1 },
      { id: "legacy_r2", state: "ok", last_at: legacy[0].started_at, bytes: Math.round(3.87 * GB), items: 30 },
    ],
    r2_cap_bytes: 9.5 * GB,
    r2_warn_bytes: 8.5 * GB,
    checks: [
      { id: "restore_full", state: "ok", last_at: at(sunday, "07:05"), due_at: at(addDays(sunday, 7), "07:00"), duration_s: 252, error: null },
      { id: "restore_snapshot", state: "ok", last_at: at(sunday, "07:11"), due_at: at(addDays(sunday, 7), "07:00"), duration_s: 228, error: null },
      { id: "restic_check", state: "stale", last_at: at(addDays(todayIso(), -42), "04:10"), due_at: at(addDays(todayIso(), -12), "04:00"), duration_s: 611, error: null },
    ],
    runs: [...runs, full, ...legacy].sort((a, b) => b.started_at.localeCompare(a.started_at)),
    deletion_log: { state: "ok", entries: 37, since: full.started_at, last_at: at(addDays(todayIso(), -1), "16:42") },
    disk: {
      budget_bytes: 100 * GB,
      reserve_bytes: 20 * GB,
      free_bytes: Math.round(64.3 * GB),
      state: "ok",
      parts: [
        { name: "Postgres", bytes: Math.round(0.71 * GB) },
        { name: "Prometheus", bytes: Math.round(2.1 * GB) },
        { name: "Loki", bytes: Math.round(0.19 * GB) },
        { name: "Backup staging", bytes: Math.round(1.4 * GB) },
        { name: "Images and system", bytes: Math.round(9.8 * GB) },
      ],
    },
    retention: {
      last_run_at: at(todayIso(), "04:40"),
      rules: (
        [
          { key: "push", label: "Push jobs and deliveries", keep_days: 365, counted_from: "created", deleted_last_run: 0 },
          { key: "sync", label: "Sync runs and sync log", keep_days: 90, counted_from: "created", deleted_last_run: 0 },
          { key: "events", label: "Event records (R1–R26)", keep_days: 365, counted_from: "created", deleted_last_run: 0 },
          { key: "devices", label: "Retired devices, invalid push tokens, active days", keep_days: 365, counted_from: "created", deleted_last_run: 0 },
          { key: "school_checks", label: "School server checks, 15-minute buckets", keep_days: 365, counted_from: "created", deleted_last_run: 0 },
          { key: "announcement_text", label: "Course announcement text", keep_days: 365, counted_from: "term_end", deleted_last_run: 0 },
          { key: "review_history", label: "Review edit history", keep_days: 365, counted_from: "term_end", deleted_last_run: 0 },
          { key: "course_changes", label: "Course changes and extracted items", keep_days: null, counted_from: null, deleted_last_run: 0 },
          { key: "daily", label: "Daily aggregates", keep_days: null, counted_from: null, deleted_last_run: 0 },
          { key: "audit", label: "Admin audit log", keep_days: 1095, counted_from: "created", deleted_last_run: 0 },
          { key: "sessions", label: "Sessions", keep_days: 7, counted_from: "expiry", deleted_last_run: 214 },
          { key: "user_change_log", label: "user_change_log", keep_days: 30, counted_from: "created", deleted_last_run: 3912 },
          { key: "metrics", label: "Prometheus and Loki", keep_days: 365, counted_from: "created", deleted_last_run: 0 },
        ] as const
      ).map((r) => ({ ...r, last_at: at(todayIso(), "04:40"), state: PURGE_STATES[r.key] ?? "ok" })),
    },
  };
}

export const backupRoutes: Route[] = [
  ["GET", /^\/api\/backup\/status$/, () => status()],
  // Mock only: the real routes stream a file and take a multipart upload.
  ["POST", /^\/api\/backup\/export$/, () => ({ filename: `tigerduck-export-${todayIso().replaceAll("-", "")}-mock.tar.gz` })],
  [
    "POST",
    /^\/api\/backup\/import$/,
    (_, body) => {
      if (!(body as { name?: string } | null)?.name) fail(422, "file is required");
      return { imported_at: new Date().toISOString() };
    },
  ],
];

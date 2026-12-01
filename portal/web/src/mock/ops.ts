// Operations fixtures: /api/env, /api/status for Stack (and Overview's containers) and
// the Moodle sync queue. Jobs belong to the shared population's students, two
// per signed-in account; suspend, resume and retry change them until a reload.

import type { GlobalSyncJob, MoodleStatus, SyncRunRow, SyncStatsData } from "@/pages/moodle/types";
import type { EnvInfo, StatusPayload } from "@/types/api";
import { allStudents } from "./people";
import { minutesAgo, OPERATOR, seeded, type Route } from "./util";

const env: EnvInfo = {
  env: "mock",
  apns_env: "production",
  log_level: "info",
  llm_base_url: "http://llm.invalid",
  skip_llm_probe: true,
  backend_public_url: "https://api.example.app",
  portal_public_url: "https://portal.example.app",
  grafana_url: "https://portal.example.app/grafana/",
  host_lan_ips: [],
  fcm_config: { state: "ok", project_id: "tigerduck-mock" },
  apns_config: { state: "ok", apns_env: "production" },
  access: { email: OPERATOR, logout_url: "#" },
};

const CONTAINERS: [name: string, image: string, restarts: number][] = [
  ["backend", "ghcr.io/tigerduck-app/tigerduck-backend:4.8.0", 0],
  ["portal", "ghcr.io/tigerduck-app/tigerduck-portal:4.8.0", 0],
  ["postgres", "postgres:18.1-alpine", 0],
  ["worker", "ghcr.io/tigerduck-app/tigerduck-backend:4.8.0", 1],
  ["scheduler", "ghcr.io/tigerduck-app/tigerduck-backend:4.8.0", 0],
  ["llm", "ghcr.io/tigerduck-app/tigerduck-llm:1.6.2", 0],
];

function status(): StatusPayload {
  const { access: _, ...rest } = env;
  return {
    env: rest,
    containers: CONTAINERS.map(([name, image, restarts], i) => ({
      name,
      state: "running",
      health: "healthy",
      started_at: minutesAgo(60 * 24 * 9 + i * 3),
      restart_count: restarts,
      image,
    })),
    postgres: {
      reachable: true,
      alembic_head: "fefd80be557b",
      rows: { device_registrations: 2120, bulletins: 4876, push_jobs: 61342 },
    },
    llm: { reachable: true, status_code: 200, latency_ms: 38, url: "http://llm.invalid/v1/models" },
    backend_version: { ok: true, version: "4.8.0", api_base_path: "/v4" },
    secrets: {
      apns_key: { present: true, path: "/run/secrets/apns_key.p8", size_bytes: 257 },
      fcm_credentials: { present: true, path: "/run/secrets/fcm.json", size_bytes: 2389 },
    },
    fcm_config: env.fcm_config,
    apns_config: { ...env.apns_config, team_id: "MOCKTEAM01", key_id: "MOCKKEY001" },
  };
}

// Moodle sync -----------------------------------------------------------------

const ERRORS = [
  "moodle: token rejected (invalidtoken)",
  "ntust_sso: password expired",
  "moodle: HTTP 503 Service Unavailable",
  "ntust: timed out after 20 s",
];

let jobs: GlobalSyncJob[] | null = null;
let suspendedUntil: string | null = null;

function buildJobs(): GlobalSyncJob[] {
  const rand = seeded(5150);
  let id = 90_000;
  return allStudents()
    .filter((s) => s.account)
    .flatMap((s) =>
      (["moodle_assignments", "ntust_courses"] as const).map((job_type): GlobalSyncJob => {
        const roll = rand();
        const status =
          s.account === "needs_sign_in" ? "disabled" : s.account === "failing" ? "failed" : roll < 0.006 ? "running" : "pending";
        const failing = status === "failed" || status === "disabled" || (status === "pending" && roll > 0.985);
        const lastOk = Math.round(rand() * 60 * (job_type === "moodle_assignments" ? 3 : 24));
        return {
          id: id++,
          student_id: s.student_id,
          job_type,
          status,
          attempts: failing ? 1 + Math.floor(rand() * 4) : 0,
          last_success_at: minutesAgo(failing ? lastOk + 60 * 24 * (1 + Math.floor(rand() * 9)) : lastOk),
          last_failure_at: failing ? minutesAgo(Math.round(rand() * 240)) : null,
          last_error: failing ? ERRORS[status === "disabled" ? 1 : status === "failed" ? 0 : 2 + Math.floor(rand() * 2)] : null,
          run_after: status === "disabled" ? null : status === "running" ? minutesAgo(0) : minutesAgo(-Math.round(rand() * 180)),
        };
      }),
    );
}
const allJobs = () => (jobs ??= buildJobs());

function moodleStatus(): MoodleStatus {
  const count = (s: string) => allJobs().filter((j) => j.status === s).length;
  return {
    suspended_until: suspendedUntil && Date.parse(suspendedUntil) > Date.now() ? suspendedUntil : null,
    job_counts: {
      active: count("pending"),
      running: count("running"),
      failed: count("failed"),
      disabled: count("disabled"),
      pending_with_error: allJobs().filter((j) => j.status === "pending" && j.last_error).length,
      waiting_to_sign_in: new Set(allJobs().filter((j) => j.status === "disabled").map((j) => j.student_id)).size,
    },
    interval_seconds: 10_800,
  };
}

function stats(): SyncStatsData {
  const rand = seeded(2424);
  const hourly = Array.from({ length: 24 }, (_, i) => {
    const at = new Date();
    at.setMinutes(0, 0, 0);
    at.setHours(at.getHours() - 23 + i);
    const taipei = (at.getUTCHours() + 8) % 24;
    // Fewer runs overnight in Taipei, when fewer phones wake the queue.
    const base = taipei >= 1 && taipei < 7 ? 380 : 820;
    const succeeded = i === 23 ? Math.round(base * 0.4) : base + Math.round(rand() * 160);
    return { hour: at.toISOString(), succeeded, failed: Math.round(succeeded * (0.006 + rand() * 0.012)) };
  });
  const students = allStudents().filter((s) => s.account);
  const recent_runs = Array.from({ length: 50 }, (_, i): SyncRunRow => {
    const started = i * 0.7 + rand() * 0.5;
    const failed = rand() < 0.03;
    const running = i < 2;
    return {
      id: 4_812_300 - i,
      student_id: students[Math.floor(rand() * students.length)].student_id,
      job_type: rand() < 0.75 ? "moodle_assignments" : "ntust_courses",
      status: running ? "running" : failed ? "failed" : "succeeded",
      started_at: minutesAgo(started),
      finished_at: running ? null : new Date(Date.parse(minutesAgo(started)) + (1.2 + rand() * 6) * 1000).toISOString(),
      fetched_count: running ? null : Math.round(rand() * 40),
      changed_count: running ? null : rand() < 0.8 ? 0 : 1 + Math.floor(rand() * 3),
    };
  });
  const succeeded = hourly.reduce((s, h) => s + h.succeeded, 0);
  const failed = hourly.reduce((s, h) => s + h.failed, 0);
  return {
    summary: {
      succeeded_24h: succeeded,
      failed_24h: failed,
      running_now: allJobs().filter((j) => j.status === "running").length,
      total_24h: succeeded + failed + 2,
      avg_duration_s: 3.4,
      total_fetched: succeeded * 17,
    },
    hourly,
    recent_runs,
  };
}

function retry(all: boolean) {
  let retried = 0;
  jobs = allJobs().map((j) => {
    const hit = all ? j.status !== "running" : j.status === "failed" || j.status === "disabled" || (j.status === "pending" && j.last_error);
    if (!hit) return j;
    retried++;
    return { ...j, status: "pending", attempts: 0, last_error: null, run_after: minutesAgo(0) };
  });
  return retried;
}

function retryRoute(all: boolean) {
  return (_: string[], body: unknown) => {
    const notify = (body as { notify?: boolean } | null)?.notify ?? false;
    const waiting = moodleStatus().job_counts.waiting_to_sign_in;
    return { retried: retry(all), notified: notify ? waiting : 0 };
  };
}

export const opsRoutes: Route[] = [
  ["GET", /^\/api\/env$/, () => env],
  ["GET", /^\/api\/status$/, () => status()],
  ["GET", /^\/api\/moodle\/status$/, () => moodleStatus()],
  ["GET", /^\/api\/moodle\/stats$/, () => stats()],
  [
    "GET",
    /^\/api\/moodle\/jobs$/,
    (_, __, url) => {
      const status = url.searchParams.get("status");
      const limit = Number(url.searchParams.get("limit") ?? 50);
      const offset = Number(url.searchParams.get("offset") ?? 0);
      return { jobs: allJobs().filter((j) => !status || j.status === status).slice(offset, offset + limit) };
    },
  ],
  [
    "POST",
    /^\/api\/moodle\/suspend$/,
    (_, body) => {
      const hours = Number((body as { hours?: number } | null)?.hours ?? 1);
      suspendedUntil = new Date(Date.now() + hours * 3_600_000).toISOString();
      return { suspended_until: suspendedUntil };
    },
  ],
  [
    "POST",
    /^\/api\/moodle\/resume$/,
    () => {
      suspendedUntil = null;
      return { resumed: true };
    },
  ],
  ["POST", /^\/api\/moodle\/retry-all$/, retryRoute(false)],
  ["POST", /^\/api\/moodle\/retry-all-jobs$/, retryRoute(true)],
];

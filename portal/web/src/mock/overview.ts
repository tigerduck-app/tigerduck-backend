// GET /api/overview fixtures. `variant` is mock-only: "today" has only the
// lights whose data exists now (Q54); "later" pictures every record landed;
// "degraded" shows the stale, unknown and red states.

import type { Light, LightKey, Overview } from "@/pages/overview/types";
import { minutesAgo, type Route } from "./util";

const light = (key: LightKey, l: Partial<Light>): Light => ({
  key,
  state: "ok",
  value: null,
  detail: null,
  as_of: minutesAgo(1),
  stale_after_s: 600,
  needs: null,
  last_state: null,
  error: null,
  ...l,
});

const noData = (key: LightKey, needs: string) => light(key, { state: "no_data", as_of: null, needs });

const TODAY = [
  noData("backend", "G9, job results"),
  noData("moodle_queue", "G7, queue health"),
  light("push", { value: "99.6%", detail: "8,521 of 8,555 accepted by Apple or Google", stale_after_s: 1800 }),
  noData("school", "R24, server probes"),
  light("reviews", { state: "warn", value: "7", detail: "Oldest waiting 2 d" }),
  light("backup", { value: "6 h ago", detail: "Daily R2 backup, 412 MB", as_of: minutesAgo(362), stale_after_s: 26 * 3600 }),
  light("tls", { state: "warn", value: "41 d", detail: "First pin set expires Jan 10", stale_after_s: 86400 }),
];

const LATER = [
  light("backend", { value: "14 / 14", detail: "Jobs on time · 6 containers running" }),
  light("moodle_queue", { state: "warn", value: "18 min", detail: "Oldest pending · 312 queued · 0.4% failing" }),
  TODAY[2],
  light("school", { state: "bad", value: "86%", detail: "Moodle succeeded in the last hour · p95 4.2 s", stale_after_s: 1800 }),
  TODAY[4],
  light("backup", { value: "1 h ago", detail: "14:30 run · restic and R2 · verified Sunday", as_of: minutesAgo(64), stale_after_s: 9 * 3600 }),
  TODAY[6],
];

const DEGRADED = [
  light("backend", { state: "bad", value: "13 / 14", detail: "announcement-classify failed 3 runs in a row" }),
  light("moodle_queue", { state: "stale", value: "4 min", detail: "Oldest pending", as_of: minutesAgo(52), last_state: "ok" }),
  light("push", { state: "stale", value: "99.4%", detail: "8,102 of 8,151 accepted by Apple or Google", as_of: minutesAgo(190), stale_after_s: 1800, last_state: "ok" }),
  light("school", { state: "unknown", as_of: null, error: "Probe timed out after 10 s" }),
  light("reviews", { state: "bad", value: "26", detail: "Oldest waiting 4 d" }),
  light("backup", { state: "bad", value: "Failed", detail: "06:30 and 14:30 runs stopped at upload to R2", as_of: minutesAgo(64), stale_after_s: 9 * 3600 }),
  light("tls", { state: "bad", value: "12 d", detail: "First pin set expires Dec 12", stale_after_s: 86400 }),
];

export const overviewRoutes: Route[] = [
  [
    "GET",
    /^\/api\/overview$/,
    (_, __, url): Overview => {
      const variant = url.searchParams.get("variant");
      return { generated_at: new Date().toISOString(), lights: variant === "later" ? LATER : variant === "degraded" ? DEGRADED : TODAY };
    },
  ],
];

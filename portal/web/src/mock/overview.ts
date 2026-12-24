// GET /api/overview fixtures. `variant` is mock-only: "today" has only the
// lights whose data exists now (Q54); "later" pictures every record landed;
// "degraded" shows the stale, unknown and red states.

import { INTERVALS, type Activity, type Interval, type Light, type LightKey, type Overview, type ReviewStats } from "@/pages/overview/types";
import { STUDENT_COUNT } from "./people";
import { fail, hash, minutesAgo, seeded, type Route } from "./util";

/** Hourly (24) or daily (14) points ending now, around `base` give or take `spread`. */
/** Hourly points over 24 h ending now, around `base` give or take `spread`. */
function series(name: string, base: number, spread: number) {
  const rand = seeded(hash(name));
  return Array.from({ length: 24 }, (_, i) => ({ at: minutesAgo((23 - i) * 60), value: Math.round(base + (rand() - 0.5) * 2 * spread) }));
}
const PUSH = series("push", 356, 140);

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
  history: null,
  ...l,
});

const TODAY = [
  light("backend", { value: "12 / 12", as_of: minutesAgo(310) }),
  light("moodle_queue", { value: "On time", detail: "3 running" }),
  light("push", { value: "99.6%", detail: "8,521 of 8,555 accepted", stale_after_s: 1800, history: PUSH }),
  light("school", { value: "99.3%", detail: "Bulletins, the lowest of 3", as_of: minutesAgo(9), stale_after_s: 1800 }),
  light("reviews", { state: "warn", value: "7", detail: "Oldest waiting 2 d", as_of: minutesAgo(240) }),
  light("backup", { value: "6 h ago", detail: "Daily R2 backup, 412 MB", as_of: minutesAgo(362), stale_after_s: 26 * 3600 }),
  light("tls", { state: "warn", value: "41 d", detail: "First pin set expires Jan 10", stale_after_s: 86400 }),
];

const LATER = [
  light("backend", { value: "12 / 12", as_of: minutesAgo(310) }),
  light("moodle_queue", { state: "warn", value: "18 min", detail: "Oldest overdue, 312 waiting, 3 running" }),
  TODAY[2],
  light("school", { state: "bad", value: "86.0%", detail: "Moodle failing in the last hour", stale_after_s: 1800 }),
  TODAY[4],
  light("backup", { value: "1 h ago", detail: "14:30 run · restic and R2 · verified Sunday", as_of: minutesAgo(64), stale_after_s: 9 * 3600 }),
  TODAY[6],
];

const DEGRADED = [
  light("backend", { state: "bad", value: "11 / 12", detail: "push_job_retention has not finished for 2 d", as_of: minutesAgo(310) }),
  light("moodle_queue", { state: "bad", value: "Paused", detail: "Until Dec 10, 18:00" }),
  light("push", { state: "stale", value: "99.4%", detail: "8,102 of 8,151 accepted", as_of: minutesAgo(190), stale_after_s: 1800, last_state: "ok", history: PUSH.slice(0, 21) }),
  light("school", { state: "unknown", as_of: null, error: "QueryCanceledError" }),
  light("reviews", { state: "bad", value: "26", detail: "Oldest waiting 4 d", as_of: minutesAgo(26 * 60) }),
  light("backup", { state: "bad", value: "Failed", detail: "06:30 and 14:30 runs stopped at upload to R2", as_of: minutesAgo(64), stale_after_s: 9 * 3600 }),
  light("tls", { state: "bad", value: "12 d", detail: "First pin set expires Dec 12", stale_after_s: 86400 }),
];

const REVIEWS: Record<string, ReviewStats> = {
  today: { pending: 7, oldest_pending_at: minutesAgo(2 * 1440), reviewed_30d: 182, approved_30d: 412, rejected_30d: 38 },
  degraded: { pending: 26, oldest_pending_at: minutesAgo(4 * 1440), reviewed_30d: 140, approved_30d: 301, rejected_30d: 77 },
};

// Signed-in accounts active per 10 min across a Taipei day: night low, peaks at classes and evening.
const HOURLY = [0.35, 0.22, 0.1, 0.06, 0.05, 0.06, 0.1, 0.3, 0.9, 0.95, 0.75, 0.72, 0.7, 0.85, 0.8, 0.65, 0.62, 0.6, 0.5, 0.52, 0.6, 0.8, 0.78, 0.55];
const SPAN_H: Record<Interval, number> = { 10: 6, 30: 24, 60: 48, 720: 576, 1440: 1152, 10080: 8064 };
// Longer intervals count each account once however many 10-minute slots it was active in.
const WIDEN: Record<Interval, number> = { 10: 1, 30: 1.9, 60: 2.9, 720: 4.2, 1440: 4.6, 10080: 5.4 };
// The first point of each interval on Taipei's clock (Monday 2026-11-30 00:00), as the backend.
const FIRST_POINT = Date.parse("2026-11-29T16:00:00Z");

function activity(interval: Interval): Activity {
  const step = interval * 60_000;
  const to = Date.now() - ((((Date.now() - FIRST_POINT) % step) + step) % step);
  const n = (SPAN_H[interval] * 60) / interval;
  const rand = seeded(hash(`activity ${interval}`));
  const points = Array.from({ length: n }, (_, i) => {
    const at = to - (n - i) * step;
    const hour = new Date(at + 8 * 3600_000).getUTCHours();
    const hoursAgo = (Date.now() - at) / 3600_000;
    return {
      at: new Date(at).toISOString(),
      active: Math.round(260 * (interval >= 720 ? 0.6 : HOURLY[hour]) * WIDEN[interval] * (0.88 + rand() * 0.24)),
      total: Math.round(STUDENT_COUNT * Math.exp(-hoursAgo / 20_000)),
    };
  });
  return { interval_min: interval, from: new Date(to - n * step).toISOString(), to: new Date(to).toISOString(), points };
}

export const overviewRoutes: Route[] = [
  [
    "GET",
    /^\/api\/overview\/activity$/,
    (_, __, url) => {
      const interval = Number(url.searchParams.get("interval") ?? 60);
      return INTERVALS.includes(interval as Interval) ? activity(interval as Interval) : fail(422, "interval must be 10, 30, 60, 720, 1440 or 10080");
    },
  ],
  [
    "GET",
    /^\/api\/overview$/,
    (_, __, url): Overview => {
      const variant = url.searchParams.get("variant");
      return {
        generated_at: new Date().toISOString(),
        lights: variant === "later" ? LATER : variant === "degraded" ? DEGRADED : TODAY,
        reviews: REVIEWS[variant === "degraded" ? "degraded" : "today"],
      };
    },
  ],
];

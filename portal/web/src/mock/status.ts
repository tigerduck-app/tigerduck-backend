// GET /api/users/stats over the shared population (./people), as Activity,
// Push and Sync read it today, and the proposed daily trends of phase 2
// (R11 push outcomes, R12 sync runs, R24 school servers).

import { addDays, mondayOf, todayIso } from "@/lib/academic";
import type { Trend } from "@/pages/analytics/trend";
import type { FeatureKey, UserStats } from "@/types/api";
import { allDevices, allStudents, VERSIONS } from "./people";
import { daysAgo, seeded, type Route } from "./util";

const FEATURE_SHARE: Record<FeatureKey, number> = {
  class_reminders: 0.86,
  bulletin_push: 0.71,
  live_activity: 0.58,
  assignment_reminders: 0.64,
  cloud_sync: 0.47,
  course_name_sync: 0.33,
};

function stats(): UserStats {
  const rand = seeded(1151);
  const today = todayIso();
  const students = allStudents();
  const signedIn = allDevices().filter((d) => d.user_uuid);
  const withDevices = new Set(signedIn.map((d) => d.user_uuid)).size;
  const thisMonday = mondayOf(today);
  const weekly = [96, 142, 88, 61, 54, 47, 39, 52, 44, 37, 33, 41];
  const daily = Array.from({ length: 90 }, (_, i) => {
    const day = addDays(today, i - 89);
    const weekend = [0, 6].includes(new Date(`${day}T00:00:00Z`).getUTCDay());
    // The term started about 90 days back, so use climbs in its first weeks.
    const ramp = Math.min(1, 0.55 + i / 60);
    return { day, users: Math.round((weekend ? 640 : 930) * ramp + rand() * 70) };
  });
  const accounts = { signed_in: 0, needs_sign_in: 0, failing: 0 };
  for (const s of students) if (s.account) accounts[s.account] += 1;
  return {
    users: {
      total: students.length,
      new_7d: 41,
      weekly: weekly.map((users, i) => ({ week: addDays(thisMonday, (i - 11) * 7), users })),
    },
    active: { last_7d: 1104, daily },
    devices: {
      versions: VERSIONS,
      users: withDevices,
      features: Object.fromEntries(
        Object.entries(FEATURE_SHARE).map(([k, share]) => [k, Math.round((k === "class_reminders" ? withDevices : signedIn.length) * share)]),
      ) as Record<FeatureKey, number>,
      daily: Array.from({ length: 20 }, (_, i) => ({ day: daysAgo(19 - i), devices: signedIn.length - (19 - i) * 6 - Math.round(rand() * 4) })),
    },
    anonymous_devices: allDevices().length - signedIn.length,
    accounts,
    pushes: {
      channels: [
        { channel: "schedule", sent: 3912, failed: 14 },
        { channel: "course", sent: 2206, failed: 9 },
        { channel: "bulletin", sent: 1688, failed: 3 },
        { channel: "assignment", sent: 1140, failed: 6 },
        { channel: "custom", sent: 236, failed: 1 },
        { channel: "system", sent: 12, failed: 0 },
      ],
      daily: Array.from({ length: 7 }, (_, i) => ({ day: daysAgo(6 - i), sent: 8200 + Math.round(rand() * 1600), failed: 20 + Math.round(rand() * 25) })),
    },
  };
}

/** Each trend's series and a day's values; weekends run lighter. */
const TRENDS: Record<string, { series: [string, string][]; day: (rand: () => number, weekend: boolean, i: number) => number[] }> = {
  // R11: push outcomes per day.
  push: {
    series: [
      ["accepted", "Accepted"],
      ["failed", "Failed"],
      ["skipped", "Skipped by a rule"],
      ["cancelled", "Cancelled"],
    ],
    day: (r, w) => [Math.round((w ? 5200 : 8600) + r() * 900), Math.round(18 + r() * 30), Math.round((w ? 900 : 1500) + r() * 300), Math.round(40 + r() * 60)],
  },
  // R12: sync runs per day by outcome.
  sync: {
    series: [
      ["ok", "Succeeded"],
      ["partial", "Partly succeeded"],
      ["failed", "Failed"],
      ["sign_in", "Needed sign-in"],
    ],
    day: (r, w, i) => [Math.round((w ? 9100 : 12400) + r() * 800), Math.round(120 + r() * 90), Math.round((i === 23 ? 640 : 35) + r() * 40), Math.round(60 + r() * 30)],
  },
  // R24: school servers, success per day in percent.
  school: {
    series: [
      ["moodle", "Moodle"],
      ["courses", "Course system"],
      ["bulletins", "Bulletins"],
    ],
    day: (r, _w, i) => [i === 23 ? 91.2 : 99.1 + r() * 0.8, 99.4 + r() * 0.5, i === 11 ? 96.4 : 99.6 + r() * 0.4].map((v) => Math.round(v * 10) / 10),
  },
};

/** Daily records start at the backend change that adds them; the mock pictures 45 days in. */
const RECORDED_DAYS = 45;

function trend(metric: string, days: number): Trend {
  const t = TRENDS[metric];
  const rand = seeded(metric.length * 977);
  const today = todayIso();
  const shown = Math.min(days, RECORDED_DAYS);
  return {
    since: addDays(today, -(RECORDED_DAYS - 1)),
    series: t.series.map(([key, label]) => ({ key, label })),
    days: Array.from({ length: shown }, (_, i) => {
      const day = addDays(today, i - shown + 1);
      const weekend = [0, 6].includes(new Date(`${day}T00:00:00Z`).getUTCDay());
      const values = t.day(rand, weekend, RECORDED_DAYS - shown + i);
      return { day, values: Object.fromEntries(t.series.map(([key], k) => [key, values[k]])) };
    }),
  };
}

export const statusRoutes: Route[] = [
  ["GET", /^\/api\/users\/stats$/, () => stats()],
  ["GET", /^\/api\/analytics\/trends\/(push|sync|school)$/, ([metric], _, url) => trend(metric, Number(url.searchParams.get("days")) || 30)],
];

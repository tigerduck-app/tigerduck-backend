// Students list fixtures: POST /api/students/query over the shared
// population. The search text arrives in the body (Q63) and matches the
// student id, the name or either device id.

import type { StudentRow } from "@/pages/students/types";
import { allStudents, devicesOf } from "./people";
import { listPage, type Route } from "./util";

function rows(): StudentRow[] {
  return allStudents().map((s) => {
    const devices = devicesOf(s.id);
    const last = devices.map((d) => d.last_seen_at).sort().at(-1) ?? null;
    return {
      id: s.id,
      student_id: s.student_id,
      display_name: s.display_name,
      created_at: s.created_at,
      platforms: devices.map((d) => d.platform),
      last_active_at: last,
      account: s.account,
      cloud_sync: devices.length ? devices.some((d) => d.cloud_sync_enabled) : null,
    };
  });
}

const active = (r: StudentRow) => {
  if (!r.last_active_at) return "never";
  const minutes = (Date.now() - Date.parse(r.last_active_at)) / 60_000;
  return minutes < 1440 ? "today" : minutes < 10_080 ? "week" : "older";
};

const OPTS = {
  sorts: {
    student_id: (r: StudentRow) => r.student_id,
    display_name: (r: StudentRow) => r.display_name ?? "",
    last_active_at: (r: StudentRow) => r.last_active_at ?? "",
    created_at: (r: StudentRow) => r.created_at,
    devices: (r: StudentRow) => r.platforms.length,
  },
  facets: {
    account: (r: StudentRow) => r.account ?? "no_device",
    active: active,
    cloud_sync: (r: StudentRow) => (r.cloud_sync === null ? "none" : r.cloud_sync ? "on" : "off"),
    family: (r: StudentRow) =>
      !r.platforms.length ? "none" : r.platforms.some((p) => p === "android" || p === "wearos") ? (r.platforms.some((p) => p === "ios") ? "both" : "android") : "apple",
  },
  match: (r: StudentRow, q: string) =>
    r.student_id.toLowerCase().includes(q) ||
    r.display_name.includes(q) ||
    devicesOf(r.id).some((d) => d.device_id.includes(q) || d.client_device_id.toLowerCase().includes(q)),
};

export const studentListRoutes: Route[] = [
  ["POST", /^\/api\/students\/query$/, (_, body) => listPage(rows(), body as Parameters<typeof listPage>[1], OPTS)],
];

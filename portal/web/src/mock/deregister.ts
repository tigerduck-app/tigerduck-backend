// Deregister fixtures (/api/deregister/*) over the shared population. A
// deregistered student's devices leave the Devices page too, until a reload.

import { allStudents, devicesOf, removeDevices, type Student } from "./people";
import { fail, hash, seeded, type Route } from "./util";

const deleted = new Set<string>();
const live = () => allStudents().filter((s) => !deleted.has(s.id));

// A student id matches whole, as login keys it; anything else is part of a name.
function lookup(q: string) {
  const typed = q.trim();
  if (!typed) return { students: [] };
  const exact = live().filter((s) => s.student_id === typed.toUpperCase());
  const found = exact.length ? exact : live().filter((s) => s.display_name.includes(typed));
  return {
    students: found
      .map((s) => {
        const devices = devicesOf(s.id);
        const seen = devices.map((d) => d.last_seen_at).sort().at(-1) ?? null;
        return { student_id: s.student_id, display_name: s.display_name, devices: devices.length, last_active: seen, joined: s.created_at };
      })
      .sort((a, b) => (b.last_active ?? "").localeCompare(a.last_active ?? "") || a.student_id.localeCompare(b.student_id))
      .slice(0, 50),
  };
}

function snapshot(s: Student) {
  const devices = devicesOf(s.id);
  const rand = seeded(hash(s.id));
  const n = (max: number) => Math.round(rand() * max);
  const signedIn = s.account !== null;
  return {
    student_id: s.student_id,
    account_created_at: s.created_at,
    devices: devices.map((d) => ({
      device_id: d.device_id,
      client_device_id: d.client_device_id,
      platform: d.platform,
      app_version: d.app_version,
      os_version: d.os_version,
      last_seen_at: d.last_seen_at,
    })),
    deleted_counts: {
      user_courses: signedIn ? 6 + n(3) : 0,
      user_course_overrides: n(2),
      user_assignments: signedIn ? 20 + n(40) : 0,
      user_assignment_overrides: n(5),
      user_settings_documents: devices.length ? 1 : 0,
      user_bulletin_subscriptions: n(4),
      user_bulletin_states: n(120),
      user_course_skipped_dates: n(1),
      user_moodle_courses: signedIn ? 6 + n(3) : 0,
      auth_sessions: devices.length + n(2),
      device_push_tokens: devices.filter((d) => d.push_token).length + devices.filter((d) => d.has_pts_token).length,
      push_jobs: n(300),
      sync_jobs: signedIn ? 2 : 0,
      sync_log_entries: signedIn ? n(900) : 0,
      user_sync_state: devices.length ? 1 : 0,
      external_accounts: signedIn ? 1 : 0,
      external_account_credentials: signedIn ? 1 : 0,
    },
  };
}

const byStudentId = (id: unknown) =>
  live().find((s) => s.student_id === String(id ?? "").trim().toUpperCase()) ?? fail(404, "user_not_found", { error: "user_not_found" });

export const deregisterRoutes: Route[] = [
  ["GET", /^\/api\/deregister\/lookup$/, (_, __, url) => lookup(url.searchParams.get("q") ?? "")],
  [
    "GET",
    /^\/api\/deregister\/preview$/,
    (_, __, url) => {
      const s = byStudentId(url.searchParams.get("student_id"));
      const snap = snapshot(s);
      return { ...snap, display_name: s.display_name, last_active: snap.devices.map((d) => d.last_seen_at).sort().at(-1) ?? null };
    },
  ],
  [
    "POST",
    /^\/api\/deregister$/,
    (_, body) => {
      const id = (body as { student_id?: string } | null)?.student_id;
      if (!id) fail(400, "student_id_required", { error: "student_id_required" });
      const s = byStudentId(id);
      const snap = snapshot(s);
      removeDevices(new Set(snap.devices.map((d) => d.device_id)));
      deleted.add(s.id);
      return { deleted: true, timestamp: new Date().toISOString(), user_id: s.id, ...snap };
    },
  ],
];

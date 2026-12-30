// The student page's fixtures (Q8, Q9, Q18, Q19, Q56, Q57, Q63) and the
// page of a device with no account. Every route is keyed by an internal id.
// The timeline is invented per student from a seed; the demo student
// (people.ts DEMO_STUDENT_INDEX) carries the walkthrough: a failing sign-in,
// a skipped push, a crash and past interventions, one of them undoable.

import { addDays, todayIso } from "@/lib/academic";
import type {
  DeletedStudent,
  InterventionBody,
  InterventionPreview,
  PenPal,
  PushCheck,
  PushKind,
  PushQueueTab,
  Session,
  StudentDetail,
  StudentDevice,
  SwitchKey,
  SyncTab,
  TimelineEntry,
  TimelineKind,
} from "@/pages/student/types";
import { PUSH_KIND_LABEL, SWITCH_LABEL } from "@/pages/student/types";
import { platformLabel } from "@/lib/platform";
import { appendAudit, DELETED_IDS } from "./audit";
import { allCrashes } from "./crashes";
import { allStudents, DEMO_STUDENT_INDEX, deviceById, devicesOf, removeDevices, studentById, type Device, type Student } from "./people";
import { suspensionOf } from "./penpalreports";
import { fail, hash, minutesAgo, OPERATOR, seeded, type Route } from "./util";

const isDemo = (id: string) => allStudents()[DEMO_STUDENT_INDEX].id === id;

// [code, name, room, [weekday, first period start "HH:MM"][]] from the Course changes fixtures.
const COURSES: [string, string, string, [number, string, string[]][]][] = [
  ["CS1001301", "計算機概論", "TR-312", [[2, "10:20", ["3", "4"]], [4, "09:10", ["2"]]]],
  ["MA1001302", "微積分(上)", "IB-201", [[1, "09:10", ["2", "3"]], [4, "13:20", ["6"]]]],
  ["CS2006301", "資料結構", "RB-105", [[1, "13:20", ["6", "7"]], [3, "10:20", ["3"]]]],
  ["GE1501301", "大學英文", "RB-302", [[5, "10:20", ["3", "4"]]]],
  ["PE1001301", "體育", "GYM-1", [[4, "15:30", ["8", "9"]]]],
];

// ---------------------------------------------------------------- devices

type DeviceState = { switches: Record<SwitchKey, boolean>; overrides: StudentDevice["overrides"] };
const deviceState = new Map<string, DeviceState>();

function stateOf(d: Device): DeviceState {
  let s = deviceState.get(d.device_id);
  if (!s) {
    const rand = seeded(hash(d.device_id));
    const sync = d.cloud_sync_enabled ?? false;
    s = {
      switches: {
        cloud_sync: sync,
        sync_courses: sync,
        sync_assignments: sync && rand() < 0.8,
        sync_live_activity: d.platform === "ios" && rand() < 0.7,
        server_push: d.server_push_enabled,
        bulletin_push: rand() < 0.7,
      },
      overrides: {},
    };
    deviceState.set(d.device_id, s);
  }
  return s;
}

const deviceLabel = (d: Pick<Device, "platform" | "client_device_id">) => `${platformLabel(d.platform)} ${d.client_device_id.slice(0, 6)}`;

function notifications(d: Device): StudentDevice["notifications"] {
  if (!d.app_version || !/^4\./.test(d.app_version) || d.platform === "watchos" || d.platform === "wearos") return null;
  const r = seeded(hash(`n${d.device_id}`))();
  return r < 0.84 ? "allowed" : r < 0.94 ? "denied" : "provisional";
}

function studentDevice(d: Device): StudentDevice {
  const s = stateOf(d);
  return {
    device_id: d.device_id,
    client_device_id: d.client_device_id,
    platform: d.platform,
    model: d.model,
    app_version: d.app_version,
    app_build: d.app_build,
    os_version: d.os_version,
    push_token: d.push_token ? { provider: d.push_token, environment: d.push_token === "apns" ? "production" : null } : null,
    notifications: notifications(d),
    last_seen_at: d.last_seen_at,
    created_at: d.created_at,
    switches: { ...s.switches },
    overrides: { ...s.overrides },
  };
}

function failureOf(s: Student): StudentDetail["account"]["failure"] {
  if (s.account === "needs_sign_in") return { stage: "moodle_token", code: "invalid_token", at: minutesAgo(60 * 46), count: isDemo(s.id) ? 4 : 2 };
  if (s.account === "failing") return { stage: "school_sso", code: "upstream_timeout", at: minutesAgo(60 * 5), count: 7 };
  return null;
}

function detail(id: string): StudentDetail | DeletedStudent {
  const i = DELETED_IDS.indexOf(id);
  if (i >= 0)
    return {
      id,
      deleted: { at: minutesAgo(60 * 24 * (i ? 47 : 21)), by: i ? "admin" : "student", receipt: `DEL-2026-${i ? "0412" : "0587"}`, devices: i ? 1 : 2, rows: i ? 318 : 1204 },
    };
  const s = studentById(id) ?? fail(404, "student not found");
  timelineOf(id); // the demo student's past overrides live in its timeline
  const devices = devicesOf(id).map(studentDevice);
  return {
    id,
    student_id: s.student_id,
    departments: isDemo(id)
      ? [
          { kind: "major", name: "資訊工程系", guessed: false },
          { kind: "double_major", name: "全球發展工程學士學位學程", guessed: false },
          { kind: "minor", name: "應用外語系", guessed: false },
        ]
      : [{ kind: "major", name: "電機工程系", guessed: true }],
    display_name: s.display_name,
    created_at: s.created_at,
    locale: hash(id) % 9 === 0 ? "en" : "zh-Hant",
    account: { state: s.account, last_sign_in_at: devices.length ? minutesAgo(60 * 24 * 9) : null, failure: failureOf(s) },
    devices,
    deleted: null,
  };
}

// ---------------------------------------------------------------- timeline

const timelines = new Map<string, TimelineEntry[]>();
let nextEntry = 1;

/** A Taipei wall-clock time `days` ago, as an ISO instant. */
const taipeiAt = (days: number, hhmm: string) => new Date(`${addDays(todayIso(), -days)}T${hhmm}:00+08:00`).toISOString();
const minus = (hhmm: string, minutes: number) => {
  const [h, m] = hhmm.split(":").map(Number);
  const t = h * 60 + m - minutes;
  return `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(t % 60).padStart(2, "0")}`;
};

function generate(s: Student): TimelineEntry[] {
  const rand = seeded(hash(s.id));
  const devices = devicesOf(s.id);
  const phone = devices.find((d) => d.platform === "ios" || d.platform === "android") ?? devices[0];
  const out: Omit<TimelineEntry, "id">[] = [];
  if (!phone) {
    out.push({ at: s.created_at, kind: "sign_in", title: "Account created", detail: null, tone: "ok", status: "Created", device_id: null });
    return out.map((e, i) => ({ ...e, id: `t${i}` }));
  }
  const demo = isDemo(s.id);
  const brokenSince = demo || s.account === "needs_sign_in" ? 2 : s.account === "failing" ? 1 : 0;
  const now = Date.now();
  for (let day = 0; day < 45; day++) {
    // Moodle syncs at 07:00, 13:00 and 21:00.
    for (const hhmm of ["07:00", "13:00", "21:00"]) {
      const at = taipeiAt(day, hhmm);
      if (Date.parse(at) > now) continue;
      const broken = day < brokenSince;
      const changed = !broken && rand() < 0.25 ? 1 + Math.floor(rand() * 3) : 0;
      out.push({
        at,
        kind: "sync",
        title: `Moodle sync: ${hhmm === "13:00" ? "courses" : "assignments"}`,
        detail: broken ? "Moodle rejected the stored token" : `${3 + Math.floor(rand() * 12)} fetched, ${changed} changed`,
        tone: broken ? "bad" : "ok",
        status: broken ? "invalid_token" : "OK",
        device_id: null,
      });
      if (changed && s.account) {
        const target = devices[Math.floor(rand() * devices.length)];
        const failed = rand() < 0.05;
        out.push({
          at: new Date(Date.parse(at) + 4 * 60_000).toISOString(),
          kind: "sync",
          title: failed ? "Synced data not applied" : "Synced data applied",
          detail: failed ? "The device could not merge the change" : null,
          tone: failed ? "bad" : "ok",
          status: failed ? "merge_conflict" : "Applied",
          device_id: target.device_id,
        });
      }
    }
    if (day % 3 === 1) {
      const at = taipeiAt(day, "20:00");
      out.push({
        at,
        kind: "push",
        title: "Assignment reminder: 資料結構 HW5",
        detail: "Due in 24 hours",
        tone: day < brokenSince ? "off" : "ok",
        status: day < brokenSince ? "Cancelled" : "Accepted",
        device_id: phone.device_id,
        push_job_id: 800_000 + day,
      });
    }
    if (day % 7 === 3) out.push({ at: taipeiAt(day, "08:02"), kind: "session", title: "Session refreshed", detail: null, tone: "ok", status: "Rotated", device_id: phone.device_id });
  }
  out.push({ at: taipeiAt(6, "12:31"), kind: "course_change", title: "Room change: 計算機概論", detail: "CS1001301 · TR-312 → TR-411", tone: "ok", status: "Published", device_id: null, link: { label: "Course changes", to: "/course-changes" } });
  out.push({ at: taipeiAt(18, "22:14"), kind: "switch", title: "Cloud sync turned on in the app", detail: null, tone: "ok", status: "On", device_id: phone.device_id });
  out.push({ at: taipeiAt(9, "08:40"), kind: "sign_in", title: "Signed in", detail: null, tone: "ok", status: "OK", device_id: phone.device_id });
  if (brokenSince > 0) {
    out.push({ at: taipeiAt(brokenSince, "07:02"), kind: "sign_in", title: "Moodle sign-in failed", detail: "Stage moodle_token", tone: "bad", status: "invalid_token", device_id: null });
    out.push({ at: taipeiAt(Math.max(0, brokenSince - 1), "19:45"), kind: "sign_in", title: "Sign-in failed", detail: "Stage moodle_token", tone: "bad", status: "invalid_token", device_id: phone.device_id });
  }
  for (const c of allCrashes().filter((c) => c.user_id === s.id))
    out.push({ at: c.at, kind: "crash", title: `Crash: ${c.exception_type}`, detail: `${c.top_frame} · ${c.app_version} (${c.app_build ?? "unknown"})`, tone: "bad", status: "Crash", device_id: c.device_id, link: { label: "Crash", to: `/crashes?crash=${c.id}` } });
  if (demo) {
    const tablet = devices.find((d) => d !== phone) ?? phone;
    out.push({ at: taipeiAt(0, "08:52"), kind: "session", title: "Refresh token reused", detail: "Presented again after rotation", tone: "warn", status: "Reuse", device_id: tablet.device_id });
    out.push(
      intervention(taipeiAt(3, "15:10"), "maintainer@example.com", "sync_switch", tablet, "support_case", "Assignments missing after reinstall", "Sync assignments: Off (app)", "Sync assignments: On (admin)", "available", "Sync assignments turned on", "sync_assignments"),
      intervention(taipeiAt(11, "10:05"), OPERATOR, "sync_switch", phone, "bug_investigation", "Reproduce the duplicate colors report", "Cloud sync: On (app)", "Cloud sync: Off (admin)", "released", "Cloud sync turned off", "cloud_sync"),
      intervention(taipeiAt(11, "10:40"), OPERATOR, "rerun_sync", null, "bug_investigation", "After the override", "Next run 13:00", "Queued now", null, "Sync re-run"),
      intervention(taipeiAt(2, "09:30"), OPERATOR, "test_push", phone, "support_case", "Student reports no reminders", "—", "Accepted", null, "Test push sent"),
    );
    stateOf(tablet).switches.sync_assignments = true;
    stateOf(tablet).overrides.sync_assignments = { value: true, at: taipeiAt(3, "15:10"), by: "maintainer@example.com" };
  }
  return out.sort((a, b) => b.at.localeCompare(a.at)).map((e) => ({ ...e, id: `t${nextEntry++}` }));
}

function intervention(
  at: string,
  actor: string,
  action: NonNullable<TimelineEntry["intervention"]>["action"],
  device: Device | null,
  reason_code: string,
  reason: string,
  before: string,
  after: string,
  undo: NonNullable<TimelineEntry["intervention"]>["undo"],
  title: string,
  sw?: SwitchKey,
): Omit<TimelineEntry, "id"> {
  return {
    at,
    kind: "intervention",
    title,
    detail: null,
    tone: "ok",
    status: undo === "released" ? "Released: the app reported" : undo === "undone" ? "Undone" : "Done",
    device_id: device?.device_id ?? null,
    intervention: { id: `iv${hash(at + title)}`, action, actor, reason_code, reason, before, after, undo, switch: sw },
  };
}

function timelineOf(id: string): TimelineEntry[] {
  let t = timelines.get(id);
  if (!t) {
    t = generate(studentById(id) ?? fail(404, "student not found"));
    timelines.set(id, t);
  }
  return t;
}

const PAGE = 40;

function timelinePage(entries: TimelineEntry[], url: URL) {
  const before = url.searchParams.get("before");
  const kinds = (url.searchParams.get("kinds") ?? "").split(",").filter(Boolean) as TimelineKind[];
  const list = entries.filter((e) => (!before || e.at < before) && (!kinds.length || kinds.includes(e.kind)));
  const page = list.slice(0, PAGE);
  return { entries: page, next_before: list.length > PAGE ? page[page.length - 1].at : null };
}

// ---------------------------------------------------------------- push check

const CHECK_KIND_SWITCH: Partial<Record<PushKind, SwitchKey>> = {
  assignment_reminder: "sync_assignments",
  live_activity: "sync_live_activity",
  bulletin: "bulletin_push",
  sync_wake: "cloud_sync",
};

function nextClass(): { at: string; label: string } | null {
  const now = Date.now();
  for (let ahead = 0; ahead < 7; ahead++) {
    const date = addDays(todayIso(), ahead);
    const wd = new Date(`${date}T12:00:00+08:00`).getUTCDay() || 7;
    const hits = COURSES.flatMap(([code, , room, meetings]) => meetings.filter(([d]) => d === wd).map(([, start]) => ({ at: new Date(`${date}T${minus(start, 10)}:00+08:00`).toISOString(), label: `${code} · ${room}` })))
      .filter((h) => Date.parse(h.at) > now)
      .sort((a, b) => a.at.localeCompare(b.at));
    if (hits.length) return hits[0];
  }
  return null;
}

function pushCheck(studentId: string, body: { device_id?: string; kind?: PushKind }): PushCheck {
  const s = studentById(studentId) ?? fail(404, "student not found");
  const d = devicesOf(studentId).find((x) => x.device_id === body.device_id) ?? fail(422, "device_id is not this student's device");
  const kind = body.kind ?? fail(422, "kind is required");
  const st = stateOf(d);
  const sw = CHECK_KIND_SWITCH[kind];
  const perm = notifications(d);
  const checks: PushCheck["checks"] = [
    { id: "account", label: "School account", ok: kind !== "assignment_reminder" || s.account === "signed_in", detail: s.account === "signed_in" ? "Signed in" : `${s.account ?? "none"}; assignments cannot sync` },
    { id: "token", label: "Push token", ok: !!d.push_token, detail: d.push_token ? `${d.push_token.toUpperCase()}${d.push_token === "apns" ? " · production" : ""}` : "None registered" },
    { id: "platform", label: "Platform", ok: kind !== "live_activity" || d.platform === "ios", detail: kind === "live_activity" && d.platform !== "ios" ? `${platformLabel(d.platform)} has no Live Activities` : platformLabel(d.platform) },
    { id: "server_push", label: "Server push switch", ok: st.switches.server_push, detail: st.switches.server_push ? "On" : "Off on the device" },
    sw
      ? { id: sw, label: SWITCH_LABEL[sw], ok: st.switches[sw], detail: st.switches[sw] ? "On" : "Off on the device" }
      : { id: "kind", label: PUSH_KIND_LABEL[kind], ok: true, detail: "No switch" },
    { id: "permission", label: "Notifications on the device", ok: perm !== "denied", detail: perm === null ? "Not reported by this app version" : perm === "denied" ? "Denied in system settings" : perm === "provisional" ? "Provisional: delivered quietly" : "Allowed" },
    {
      id: "due",
      label: "Something to send",
      ok: true,
      detail: kind === "bulletin" ? "Matches 2 subscriptions" : "Event-driven",
    },
  ];
  const blocked = checks.find((c) => !c.ok);
  return { verdict: blocked ? "blocked" : "would_send", blocked_by: blocked ? `${blocked.label}: ${blocked.detail}` : null, checks, next_at: null };
}

// ---------------------------------------------------------------- interventions

// One row for both students, as the backend keeps a pairing.
type Pairing = { id: string; students: [string, string]; paired_at: string };
let pairings: Pairing[] | null = null;

function allPairings(): Pairing[] {
  if (pairings) return pairings;
  const all = allStudents();
  const made = new Map<string, Pairing>();
  all.forEach((s, i) => {
    for (const step of [1, 2]) {
      const other = all[(i + step) % all.length];
      const students = [s.id, other.id].sort() as [string, string];
      if (other.id === s.id || made.has(students.join())) continue;
      const id = `${String(made.size).padStart(8, "0")}-0000-4000-8000-000000000000`;
      made.set(students.join(), { id, students, paired_at: minutesAgo(60 * 24 * (3 + (made.size % 12) * 20)) });
    }
  });
  return (pairings = [...made.values()]);
}

function penPalsOf(studentId: string): PenPal[] {
  const byId = new Map(allStudents().map((s) => [s.id, s]));
  return allPairings()
    .filter((p) => p.students.includes(studentId))
    .map((p) => {
      const other = byId.get(p.students.find((id) => id !== studentId)!)!;
      return { id: p.id, user_id: other.id, student_id: other.student_id, paired_at: p.paired_at };
    });
}

const sessions = new Map<string, Session[]>();

function sessionsOf(studentId: string): Session[] {
  let list = sessions.get(studentId);
  if (!list) {
    list = devicesOf(studentId)
      .filter((d) => d.platform !== "watchos" && d.platform !== "wearos")
      .map((d, i) => ({
        id: `ses_${d.device_id.slice(0, 8)}`,
        device_id: d.device_id,
        created_at: minutesAgo(60 * 24 * (12 + i * 9)),
        refreshed_at: d.last_seen_at,
        expires_at: new Date(Date.now() + (78 - i * 9) * 86_400_000).toISOString(),
        reuse_detected: isDemo(studentId) && i === 1,
      }));
    sessions.set(studentId, list);
  }
  return list;
}

const ACTION_AUDIT: Record<InterventionBody["action"], string> = {
  sync_switch: "sync_switch.override",
  rerun_sync: "sync.rerun",
  clear_stuck_jobs: "sync.clear_stuck",
  resend_push: "push.resend",
  test_push: "push.test",
  end_session: "session.end",
  deregister_device: "device.deregister",
  reset_moodle_sign_in: "moodle.reset_sign_in",
  delete_sync_data: "sync_data.delete",
  end_pen_pal: "pen_pal.end",
};

function preview(studentId: string, b: InterventionBody): InterventionPreview {
  const s = studentById(studentId) ?? fail(404, "student not found");
  const d = b.device_id ? (devicesOf(studentId).find((x) => x.device_id === b.device_id) ?? fail(422, "device_id is not this student's device")) : null;
  const on = (v: boolean) => (v ? "On" : "Off");
  switch (b.action) {
    case "sync_switch": {
      if (!d || !b.switch || b.value === undefined) fail(422, "device_id, switch and value are required");
      const cur = stateOf(d).switches[b.switch];
      const held = stateOf(d).overrides[b.switch];
      return {
        title: `Set ${SWITCH_LABEL[b.switch]} ${on(b.value)}`,
        target: deviceLabel(d),
        rows: [{ label: SWITCH_LABEL[b.switch], before: `${on(cur)} (${held ? "admin" : "app"})`, after: `${on(b.value)} (admin)` }],
        removes: null,
        notifies: false,
      };
    }
    case "rerun_sync":
      return { title: "Re-run Moodle sync", target: "All sync jobs", rows: [{ label: "Sync jobs", before: "3 idle, next run 13:00", after: "3 queued now" }], removes: null, notifies: false };
    case "clear_stuck_jobs":
      return { title: "Clear stuck sync jobs", target: "Sync jobs", rows: [{ label: "Stuck jobs", before: isDemo(studentId) ? "2: assignments, grades" : "0", after: "0, requeued" }], removes: null, notifies: false };
    case "resend_push":
      return { title: "Resend push", target: d ? deviceLabel(d) : "Every device", rows: [{ label: `Push ${b.push_job_id ?? ""}`.trim(), before: "Sent once", after: "Sent again now" }], removes: null, notifies: true };
    case "test_push":
      if (!d) fail(422, "device_id is required");
      return { title: "Send a test push", target: deviceLabel(d), rows: [{ label: "Test push", before: "—", after: "Sent now" }], removes: null, notifies: true };
    case "end_session": {
      const ses = sessionsOf(studentId).find((x) => x.id === b.session_id) ?? fail(422, "session_id is not this student's session");
      const dev = ses.device_id ? deviceById(ses.device_id) : undefined;
      return { title: "End session", target: dev ? deviceLabel(dev) : ses.id, rows: [{ label: "Session", before: `Active, expires ${ses.expires_at.slice(0, 10)}`, after: "Ended; the app signs in again" }], removes: null, notifies: false };
    }
    case "end_pen_pal": {
      const pal = penPalsOf(studentId).find((x) => x.id === b.pairing_id) ?? fail(422, "pairing_id is not this student's pairing");
      return { title: "End pen pal pairing", target: `Pairing ${pal.id.replaceAll("-", "").slice(0, 8)}`, rows: [{ label: "Pairing", before: `Paired ${pal.paired_at.slice(0, 10)}`, after: "Ended" }], removes: null, notifies: false };
    }
    case "deregister_device":
      if (!d) fail(422, "device_id is required");
      return { title: "Deregister device", target: deviceLabel(d), rows: [{ label: "Registration", before: "Registered", after: "Deregistered; push tokens invalidated" }], removes: null, notifies: false };
    case "reset_moodle_sign_in": {
      const f = failureOf(s);
      return { title: "Reset Moodle sign-in", target: "School account", rows: [{ label: "Sign-in failures", before: f ? `${f.count} (${f.code})` : "0", after: "0; the next sync tries again" }], removes: null, notifies: false };
    }
    case "delete_sync_data":
      return {
        title: "Delete shared sync data",
        target: "Every device of this student",
        rows: [{ label: "Shared sync data", before: "Stored", after: "Deleted; devices upload again when sync is on" }],
        removes: [
          { label: "Courses", count: 8 },
          { label: "Course colors", count: 8 },
          { label: "Custom course names", count: 3 },
          { label: "Assignments", count: 41 },
          { label: "Departments", count: 1 },
          { label: "Tombstones", count: 5 },
        ],
        notifies: false,
      };
  }
}

// Held previews, as the server keeps them (PREVIEW_TTL): a run takes one by
// its request_id and a repeat answers with the first run.
const PREVIEW_TTL_MS = 15 * 60_000;
const held = new Map<string, { studentId: string; body: InterventionBody; expiresAt: number; result?: { entry: TimelineEntry } }>();

function holdPreview(studentId: string, b: InterventionBody): InterventionPreview {
  const shown = preview(studentId, b);
  const request_id = crypto.randomUUID().replaceAll("-", "");
  const expiresAt = Date.now() + PREVIEW_TTL_MS;
  held.set(request_id, { studentId, body: b, expiresAt });
  return { ...shown, request_id, expires_at: new Date(expiresAt).toISOString() };
}

function runHeld(studentId: string, run: { request_id?: string; reason_code?: string; reason?: string }) {
  const h = (run.request_id && held.get(run.request_id)) || undefined;
  if (!h || h.studentId !== studentId) fail(404, "preview not found");
  if (h.result) return h.result;
  if (h.expiresAt <= Date.now()) fail(410, "preview expired");
  h.result = intervene(studentId, { ...h.body, reason_code: run.reason_code, reason: run.reason } as InterventionBody);
  return h.result;
}

function intervene(studentId: string, b: InterventionBody) {
  if (!b.reason?.trim()) fail(422, "reason is required");
  if (!b.reason_code) fail(422, "reason_code is required");
  const p = preview(studentId, b);
  const d = b.device_id ? deviceById(b.device_id) : undefined;
  if (b.action === "sync_switch" && d) {
    const st = stateOf(d);
    st.switches[b.switch!] = b.value!;
    st.overrides[b.switch!] = { value: b.value!, at: new Date().toISOString(), by: OPERATOR };
  }
  if (b.action === "end_session") sessions.set(studentId, sessionsOf(studentId).filter((x) => x.id !== b.session_id));
  if (b.action === "end_pen_pal") pairings = allPairings().filter((p) => p.id !== b.pairing_id);
  if (b.action === "deregister_device" && d) removeDevices(new Set([d.device_id]));
  const entry: TimelineEntry = {
    ...intervention(new Date().toISOString(), OPERATOR, b.action, d ?? null, b.reason_code, b.reason.trim(), p.rows[0].before, p.rows[0].after, b.action === "sync_switch" ? "available" : null, p.title, b.switch),
    id: `t${nextEntry++}`,
  };
  timelines.set(studentId, [entry, ...timelineOf(studentId)]);
  appendAudit({ action: ACTION_AUDIT[b.action], target_kind: "student", target_id: studentId, reason_code: b.reason_code });
  return { entry };
}

function undo(studentId: string, interventionId: string, body: { reason_code?: string; reason?: string }) {
  if (!body.reason?.trim() || !body.reason_code) fail(422, "reason_code and reason are required");
  const list = timelineOf(studentId);
  const e = list.find((x) => x.intervention?.id === interventionId) ?? fail(404, "intervention not found");
  const iv = e.intervention!;
  if (iv.action !== "sync_switch") fail(409, "Only a sync switch override can be undone.");
  if (iv.undo !== "available") fail(409, "The value changed since the override. Nothing was undone.");
  const d = e.device_id ? deviceById(e.device_id) : undefined;
  if (d) {
    const st = stateOf(d);
    if (iv.switch) {
      st.switches[iv.switch] = !st.switches[iv.switch];
      delete st.overrides[iv.switch];
    }
  }
  const undone: TimelineEntry = { ...e, status: "Undone", intervention: { ...iv, undo: "undone" } };
  const entry: TimelineEntry = {
    ...intervention(new Date().toISOString(), OPERATOR, "sync_switch", d ?? null, body.reason_code, body.reason.trim(), iv.after, iv.before, null, "Override undone"),
    id: `t${nextEntry++}`,
  };
  timelines.set(studentId, [entry, ...list.map((x) => (x === e ? undone : x))]);
  appendAudit({ action: "sync_switch.undo", target_kind: "student", target_id: studentId, reason_code: body.reason_code });
  return { entry };
}

// ---------------------------------------------------------------- tabs

function timetable() {
  const today = todayIso();
  const monday = addDays(today, 1 - (new Date(`${today}T12:00:00+08:00`).getUTCDay() || 7));
  const tue = addDays(monday, 1);
  return {
    term: "1151",
    week_start: monday,
    courses: COURSES.map(([code, name, room, meetings], i) => ({ id: i + 1, course_no: code, name, classroom: room, schedule: meetings.map(([day, , periods]) => ({ day, periods })) })),
    changes: [
      { course_no: "CS1001301", kind: "room", mode: "day", start_date: tue, end_date: tue, excluded_weekdays: [], periods: null, room: "TR-411", start_time: null, end_time: null, note_zh: null, note_en: null, class_days: [tue] },
      { course_no: "GE1501301", kind: "assessment", mode: "day", start_date: addDays(monday, 4), end_date: addDays(monday, 4), excluded_weekdays: [], periods: null, room: null, start_time: null, end_time: null, note_zh: "期中口說測驗", note_en: "Midterm speaking test", class_days: [addDays(monday, 4)] },
    ],
  };
}

function syncTab(studentId: string): SyncTab {
  const s = studentById(studentId) ?? fail(404, "student not found");
  const broken = s.account !== "signed_in";
  const rand = seeded(hash(`sync${studentId}`));
  const jobs: SyncTab["jobs"] = ["courses", "assignments", "grades", "calendar"].map((t, i) => ({
    id: 70_000 + i,
    job_type: t,
    status: broken && isDemo(studentId) && i % 2 === 1 ? "stuck" : broken ? "failed" : "idle",
    attempts: broken ? 4 : 0,
    last_success_at: minutesAgo(broken ? 60 * 50 : 60 * (2 + i)),
    last_failure_at: broken ? minutesAgo(60 * (1 + i)) : null,
    error_code: broken ? "invalid_token" : null,
    run_after: broken ? null : minutesAgo(-60 * (3 + i)),
  }));
  const runs: SyncTab["runs"] = Array.from({ length: 12 }, (_, i) => ({
    id: 990_000 - i,
    job_type: i % 3 === 1 ? "courses" : "assignments",
    started_at: minutesAgo(60 * 8 * i + 30),
    seconds: Math.round(1 + rand() * 9),
    status: broken && i < 6 ? "failed" : rand() < 0.08 ? "partial" : "ok",
    fetched: broken && i < 6 ? 0 : 3 + Math.floor(rand() * 14),
    changed: broken && i < 6 ? 0 : Math.floor(rand() * 3),
    error_code: broken && i < 6 ? "invalid_token" : null,
  }));
  return {
    jobs,
    runs,
    applies: devicesOf(studentId).map((d, i) => ({ device_id: d.device_id, at: minutesAgo(60 * (4 + i * 7)), result: isDemo(studentId) && i === 1 ? "failed" : "applied", error_code: isDemo(studentId) && i === 1 ? "merge_conflict" : null })),
    shared: { courses: 8, assignments: 41, colors: 8, names: 3, tombstones: 5 },
  };
}

function pushQueue(studentId: string): PushQueueTab {
  const devs = devicesOf(studentId);
  const next = nextClass();
  const rand = seeded(hash(`q${studentId}`));
  return {
    queued: next
      ? [
          { id: 1_200_301, kind: "live_activity", title: `課程即時動態 ${next.label}`, fire_at: next.at, recipients: devs.filter((d) => d.platform === "ios").map((d) => ({ device_id: d.device_id, token_ready: !!d.push_token })) },
          { id: 1_200_355, kind: "assignment_reminder", title: "作業提醒 資料結構 HW6", fire_at: minutesAgo(-60 * 26), recipients: devs.slice(0, 1).map((d) => ({ device_id: d.device_id, token_ready: !!d.push_token })) },
        ]
      : [],
    attempts: Array.from({ length: 10 }, (_, i) => {
      const d = devs[i % Math.max(1, devs.length)];
      const bad = rand() < 0.1;
      return {
        id: 3_400_000 - i,
        at: minutesAgo(60 * 6 * i + 12),
        kind: i % 4 === 3 ? "assignment_reminder" : "live_activity",
        device_id: d?.device_id ?? "",
        provider: d?.push_token ?? "apns",
        result: (bad ? "rejected" : "accepted") as PushQueueTab["attempts"][number]["result"],
        code: bad ? (d?.push_token === "fcm" ? "UNREGISTERED" : "BadDeviceToken") : null,
      };
    }).filter((a) => a.device_id),
  };
}

// ---------------------------------------------------------------- device page

function anonymousDevice(id: string) {
  const d = deviceById(id) ?? fail(404, "device not found");
  return {
    device: studentDevice(d),
    user_id: d.user_uuid,
    bulletin: { enabled: stateOf(d).switches.bulletin_push, subscriptions: 1 + (hash(id) % 3), last_push_at: minutesAgo(60 * 20) },
  };
}

function deviceTimeline(id: string, url: URL) {
  const d = deviceById(id) ?? fail(404, "device not found");
  const rand = seeded(hash(`dt${id}`));
  const titles = ["校園公告：期末考場地公布", "校園公告：圖書館延長開放", "校園公告：獎學金申請開始", "校園公告：停水通知"];
  const entries: TimelineEntry[] = Array.from({ length: 24 }, (_, i) => {
    const bad = rand() < 0.06;
    return {
      id: `d${i}`,
      at: minutesAgo(60 * (7 + i * 19)),
      kind: "push",
      title: `Bulletin: ${titles[i % titles.length]}`,
      detail: null,
      tone: bad ? "bad" : "ok",
      status: bad ? (d.push_token === "fcm" ? "UNREGISTERED" : "BadDeviceToken") : "Accepted",
      device_id: d.device_id,
    } satisfies TimelineEntry;
  });
  for (const c of allCrashes().filter((c) => c.device_id === id))
    entries.push({ id: c.id, at: c.at, kind: "crash", title: `Crash: ${c.exception_type}`, detail: c.top_frame, tone: "bad", status: "Crash", device_id: id, link: { label: "Crash", to: `/crashes?crash=${c.id}` } });
  return timelinePage(entries.sort((a, b) => b.at.localeCompare(a.at)), url);
}

const UUID = "([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})";
const at = (path: string) => new RegExp(`^/api/students/${UUID}${path}$`);

export const studentRoutes: Route[] = [
  ["GET", at(""), ([id]) => detail(id)],
  ["GET", at("/timeline"), ([id], _, url) => timelinePage(timelineOf(id), url)],
  ["POST", at("/push-check"), ([id], body) => pushCheck(id, body as { device_id?: string; kind?: PushKind })],
  ["POST", at("/interventions/preview"), ([id], body) => holdPreview(id, body as InterventionBody)],
  ["POST", at("/interventions"), ([id], body) => runHeld(id, body as { request_id?: string; reason_code?: string; reason?: string })],
  ["POST", at("/interventions/(iv\\d+)/undo"), ([id, iid], body) => undo(id, iid, body as { reason_code?: string; reason?: string })],
  ["GET", at("/timetable"), () => timetable()],
  ["GET", at("/sync"), ([id]) => syncTab(id)],
  ["GET", at("/push-queue"), ([id]) => pushQueue(id)],
  ["GET", at("/sessions"), ([id]) => ({ sessions: sessionsOf(id) })],
  ["GET", at("/pen-pals"), ([id]) => ({ pen_pals: penPalsOf(id), suspension: suspensionOf(id) })],
  ["GET", new RegExp(`^/api/devices/${UUID}$`), ([id]) => anonymousDevice(id)],
  ["GET", new RegExp(`^/api/devices/${UUID}/timeline$`), ([id], _, url) => deviceTimeline(id, url)],
];

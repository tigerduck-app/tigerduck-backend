// Custom push and Device lists fixtures. Targets resolve over the shared
// population (./people), so a preview's counts match the Devices page. A
// send queues for a few seconds, then records how many pushes Apple or
// Google accepted and how many failed (the proposed Q21 fields).

import type { Course } from "@/pages/course-changes/model";
import { compareNumbers, familyOf, versionNumber } from "@/lib/version";
import type { CustomPushRequest, CustomPushTargetClass, CustomPushTargetFilter, CustomPushVersionRule, CustomPushVersions, DeviceList, DeviceListMemberRow } from "@/types/api";
import { academicRoutes } from "./academic";
import { allDevices, allStudents, type Device } from "./people";
import { fail, hash, minutesAgo, seeded, type Route } from "./util";

const TERM = "1151";
const CLASS_OF: Record<string, CustomPushTargetClass | undefined> = { iphone: "iphone", ipad: "ipad", mac: "mac", android: "android" };
const QUEUE_MS = 4000;

type Filter = CustomPushTargetFilter;

/** The courses the Course changes page lists, read through academic.ts's own route so both pages agree. */
function courseOf(code: string): Course | undefined {
  const [, , handle] = academicRoutes.find(([m, p]) => m === "GET" && p.test(`/api/course-changes/terms/${TERM}/courses`))!;
  return (handle([TERM], null, new URL("http://mock.invalid")) as { courses: Course[] }).courses.find((c) => c.course_no === code);
}

/** A course's takers: `students` signed-in students picked by the course code's seed. */
function takers(course: Course): Set<string> {
  const rand = seeded(hash(course.course_no));
  const pool = allStudents().filter((s) => s.account);
  return new Set(Array.from({ length: course.students }, () => pool[Math.floor(rand() * pool.length)].id));
}

/** As `VersionRule.takes` (server/push/custom_push_targeting.py). */
function takes(rule: CustomPushVersionRule | undefined, version: string | null): boolean {
  if (!rule) return true;
  const own = version && versionNumber(version);
  if (!own) return false;
  const order = rule.versions.map((v) => compareNumbers(own, v));
  if (rule.op === "in") return order.includes(0);
  return { lt: order[0] < 0, lte: order[0] <= 0, gt: order[0] > 0, gte: order[0] >= 0 }[rule.op];
}

const reachable = (d: Device) => d.server_push_enabled && d.push_token !== null;

function targets(f: Filter): { matched: Record<string, number>; anonymous: Record<string, number>; course: { code: string; name: string; students: number } | null; versions: CustomPushVersions } {
  if (f.keeps_record && f.course_code) fail(422, "a course push cannot keep a record");
  if (f.keeps_record && (f.user_id || f.device_id || f.list_id || f.versions)) fail(422, "a targeted push cannot keep a record");
  if (!f.target_classes?.length) fail(422, "target_classes: at least one");
  const code = f.course_code?.trim().toUpperCase();
  const course = code ? courseOf(code) : undefined;
  const inCourse = course ? takers(course) : null;
  const members = f.list_id ? new Set((lists.find((l) => l.id === f.list_id)?.members ?? []).map((m) => m.device_id)) : null;
  const student = f.user_id ? allStudents().find((s) => s.student_id === f.user_id!.trim().toUpperCase() || s.id === f.user_id) : null;
  const count = (devices: Device[]) => {
    const out: Record<string, number> = Object.fromEntries(f.target_classes.map((c) => [c, 0]));
    for (const d of devices) {
      const cls = CLASS_OF[d.device_class];
      if (cls && cls in out) out[cls]++;
    }
    return { ...out, total: Object.values(out).reduce((s, n) => s + n, 0) };
  };
  const signedIn = allDevices().filter(
    (d) =>
      d.user_uuid &&
      reachable(d) &&
      (!f.user_id || d.user_uuid === student?.id) &&
      (!f.device_id || d.device_id === f.device_id) &&
      takes(f.versions?.[familyOf(d.platform)], d.app_version) &&
      (!members || members.has(d.device_id)) &&
      (!code || (inCourse?.has(d.user_uuid) ?? false)),
  );
  const anonymous = f.keeps_record ? allDevices().filter((d) => !d.user_uuid && reachable(d)) : [];
  const all = count([...signedIn, ...anonymous]);
  return {
    matched: all,
    anonymous: count(anonymous),
    course: course && code ? { code, name: course.name, students: course.students } : null,
    versions: f.versions ?? {},
  };
}

// Recent sends -----------------------------------------------------------------

type Send = {
  id: string;
  kind: "record" | "popup";
  title: string;
  target_classes: string[];
  total: number;
  /** Proposed (Q21): pushes Apple or Google accepted, and pushes that failed. */
  accepted: number | null;
  failed: number | null;
  sent_at: string;
  queued_until: number;
};

const ALL: CustomPushTargetClass[] = ["iphone", "ipad", "mac", "android", "android_tablet"];
const PAST: [kind: Send["kind"], title: string, classes: CustomPushTargetClass[], total: number, daysAgo: number][] = [
  ["record", "期末考週圖書館延長開放", ALL, 1913, 0.4],
  ["popup", "TigerDuck 4.1 已上架，請更新", ["iphone", "ipad", "mac"], 1294, 1.2],
  ["popup", "計算機概論 12/3 停課", ALL, 104, 2.6],
  ["record", "伺服器 12/2 凌晨維護", ALL, 1902, 3.1],
  ["popup", "Android 版推播修正測試", ["android", "android_tablet"], 21, 4.8],
  ["popup", "Beta 測試：新版首頁", ["iphone"], 24, 6.3],
  ["record", "選課系統開放時間調整", ALL, 1884, 9.5],
  ["popup", "資料結構教室改至 RB-108", ALL, 88, 12.2],
  ["popup", "請重新登入校園帳號", ["iphone", "ipad"], 61, 15.7],
  ["record", "宿舍熱水停機公告", ALL, 1871, 19.4],
];

let sends: Send[] = PAST.map(([kind, title, target_classes, total, days], i) => {
  const rand = seeded(9000 + i);
  const failed = Math.round(total * (0.002 + rand() * 0.012));
  return {
    id: Array.from({ length: 16 }, () => Math.floor(rand() * 16).toString(16)).join(""),
    kind,
    title,
    target_classes,
    total,
    accepted: total - failed,
    failed,
    sent_at: minutesAgo(Math.round(days * 1440)),
    queued_until: 0,
  };
});

const recentItem = ({ queued_until, ...s }: Send) => {
  const queueing = Date.now() < queued_until;
  return { ...s, is_queueing: queueing, accepted: queueing ? null : s.accepted, failed: queueing ? null : s.failed };
};

const audiences = new Map<string, { filter: Filter; expires_at: string }>();
const answers = new Map<string, { body: CustomPushRequest; result: { request_id: string; kind: Send["kind"]; matched: number; queued: number } }>();

function hold(filter: Filter) {
  const audience = targets(filter);
  if (!audience.matched.total) fail(422, "no device matches");
  const request_id = Array.from({ length: 32 }, () => Math.floor(Math.random() * 16).toString(16)).join("");
  const expires_at = minutesAgo(-10);
  audiences.set(request_id, { filter, expires_at });
  return { ...audience, term: TERM, request_id, expires_at };
}

function send(body: CustomPushRequest) {
  if (!body.title?.trim() || !body.body?.trim()) fail(422, "title and body are required");
  const { filter, expires_at } = audiences.get(body.request_id) ?? fail(404, "audience not found");
  const answered = answers.get(body.request_id);
  if (answered) {
    const changed = (Object.keys(body) as (keyof CustomPushRequest)[]).filter((k) => body[k] !== answered.body[k]);
    if (changed.length) fail(409, `already sent with a different ${changed.join(", ")}`);
    return answered.result;
  }
  if (Date.parse(expires_at) <= Date.now()) fail(410, "audience expired");
  const total = targets(filter).matched.total;
  const id = body.request_id;
  const failed = Math.min(total, Math.round(total * 0.004));
  const kind = filter.keeps_record ? "record" : "popup";
  sends = [
    { id, kind, title: body.title, target_classes: filter.target_classes, total, accepted: total - failed, failed, sent_at: new Date().toISOString(), queued_until: Date.now() + QUEUE_MS },
    ...sends,
  ];
  const result = { request_id: id, kind, matched: total, queued: total } as const;
  answers.set(id, { body, result });
  return result;
}

// Device lists -----------------------------------------------------------------

type StoredList = Omit<DeviceList, "member_count"> & { members: { device_id: string; added_at: string }[] };

let nextListId = 5;
let lists: StoredList[] = (() => {
  const rand = seeded(77_001);
  const signedIn = allDevices().filter((d) => d.user_uuid);
  const of = (filter: (d: Device) => boolean, n: number) =>
    signedIn
      .filter(filter)
      .filter(() => rand() < 0.5)
      .slice(0, n)
      .map((d) => ({ device_id: d.device_id, added_at: minutesAgo(Math.round(rand() * 60 * 24 * 40)) }));
  const list = (id: number, name: string, description: string | null, members: StoredList["members"], days: number): StoredList => ({
    id,
    name,
    description,
    members,
    created_at: minutesAgo(days * 1440),
    updated_at: minutesAgo(Math.round(days * 300)),
  });
  return [
    list(1, "beta-testers", "TestFlight and Play beta testers", of((d) => (d.app_version ?? "").startsWith("4.2") || d.app_version === "4.1.1", 14), 60),
    list(2, "ipad-qa", "iPad layout checks", of((d) => d.platform === "ipados", 9), 45),
    list(3, "android-qa", null, of((d) => d.platform === "android", 18), 32),
    list(4, "maintainers", "Our own devices", of((d) => d.platform === "ios", 4), 120),
  ];
})();

const studentsById = () => new Map(allStudents().map((s) => [s.id, s]));
const summary = ({ members, ...l }: StoredList): DeviceList => ({ ...l, member_count: members.length });
const findList = (id: string) => lists.find((l) => l.id === Number(id)) ?? fail(404, "list not found");
const saveList = (next: StoredList) => {
  lists = lists.map((l) => (l.id === next.id ? next : l));
  return summary(next);
};

function members(list: StoredList, url: URL) {
  const limit = Math.min(2000, Number(url.searchParams.get("limit") ?? 500));
  const students = studentsById();
  const devices = new Map(allDevices().map((d) => [d.device_id, d]));
  const items: DeviceListMemberRow[] = [...list.members]
    .sort((a, b) => b.added_at.localeCompare(a.added_at))
    .flatMap((m) => {
      const d = devices.get(m.device_id);
      const s = d?.user_uuid ? students.get(d.user_uuid) : undefined;
      if (!d || !s) return [];
      return [{ device_id: d.device_id, user_id: s.student_id, student_id: s.student_id, display_name: s.display_name, platform: d.platform, device_class: d.device_class, added_at: m.added_at }];
    });
  return { list_id: list.id, list_name: list.name, items: items.slice(0, limit), total: items.length };
}

function name(raw: unknown, except?: number): string {
  const n = typeof raw === "string" ? raw.trim() : "";
  if (!n) fail(400, "name required");
  if (lists.some((l) => l.name === n && l.id !== except)) fail(409, "list name already exists");
  return n;
}

export const pushRoutes: Route[] = [
  ["POST", /^\/api\/custom-push\/preview$/, (_, body) => ({ ...targets(body as Filter), term: TERM })],
  ["POST", /^\/api\/custom-push$/, (_, body) => send(body as CustomPushRequest)],
  ["POST", /^\/api\/custom-push\/audiences$/, (_, body) => hold(body as Filter)],
  ["GET", /^\/api\/custom-push\/recent$/, (_, __, url) => sends.slice(0, Math.min(100, Number(url.searchParams.get("limit") ?? 30))).map(recentItem)],

  ["GET", /^\/api\/device-lists$/, () => [...lists].sort((a, b) => a.name.localeCompare(b.name)).map(summary)],
  [
    "POST",
    /^\/api\/device-lists$/,
    (_, body) => {
      const b = body as { name?: string; description?: string | null };
      const now = new Date().toISOString();
      const created: StoredList = { id: nextListId++, name: name(b.name), description: b.description ?? null, members: [], created_at: now, updated_at: now };
      lists = [...lists, created];
      return summary(created);
    },
  ],
  ["GET", /^\/api\/device-lists\/(\d+)$/, ([id]) => summary(findList(id))],
  [
    "PATCH",
    /^\/api\/device-lists\/(\d+)$/,
    ([id], body) => {
      const old = findList(id);
      const b = body as { name?: string; description?: string | null };
      return saveList({
        ...old,
        name: b.name === undefined ? old.name : name(b.name, old.id),
        description: "description" in b ? (b.description ?? null) : old.description,
        updated_at: new Date().toISOString(),
      });
    },
  ],
  [
    "DELETE",
    /^\/api\/device-lists\/(\d+)$/,
    ([id]) => {
      findList(id);
      lists = lists.filter((l) => l.id !== Number(id));
      return null;
    },
  ],
  ["GET", /^\/api\/device-lists\/(\d+)\/members$/, ([id], _, url) => members(findList(id), url)],
  [
    "POST",
    /^\/api\/device-lists\/(\d+)\/members$/,
    ([id], body) => {
      const list = findList(id);
      const ids = [...new Set((body as { device_ids?: string[] }).device_ids ?? [])];
      if (!ids.length) fail(400, "device_ids required");
      const known = new Set(allDevices().filter((d) => d.user_uuid).map((d) => d.device_id));
      const present = new Set(list.members.map((m) => m.device_id));
      const add = ids.filter((d) => known.has(d) && !present.has(d));
      const now = new Date().toISOString();
      saveList({ ...list, members: [...list.members, ...add.map((device_id) => ({ device_id, added_at: now }))], updated_at: now });
      return { added: add.length, already_present: ids.filter((d) => present.has(d)).length, unknown: ids.filter((d) => !known.has(d)).length };
    },
  ],
  [
    "DELETE",
    /^\/api\/device-lists\/(\d+)\/members\/([^/]+)$/,
    ([id, device]) => {
      const list = findList(id);
      saveList({ ...list, members: list.members.filter((m) => m.device_id !== device), updated_at: new Date().toISOString() });
      return null;
    },
  ],
];

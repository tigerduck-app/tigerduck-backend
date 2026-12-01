// POST /api/logs/query fixtures (Q20): lines invented minute by minute from a
// seed, so a range always reads the same. Lines carry internal ids only.

import type { LogLevel, LogQuery, LogResult, LokiLine } from "@/pages/logs/types";
import { appendAudit } from "./audit";
import { allDevices, allStudents, deviceById, devicesOf } from "./people";
import { fail, hash, seeded, type Route } from "./util";

const YEAR_MS = 366 * 86_400_000;
const MINUTE = 60_000;
const MAX_SCAN = 60 * 24 * 45;

type Make = (r: () => number, user: string, device: string) => [LogLevel, string, string, [string, string][]];

const KINDS: [weight: number, make: Make][] = [
  [30, (r, _u, d) => {
    const path = ["/v4/timetable", "/v4/sync/pull", "/v4/bulletins", "/v4/assignments", "/v4/devices/register"][Math.floor(r() * 5)];
    const bad = r() < 0.01;
    return [bad ? "error" : "info", "backend", "request", [["method", path.includes("register") ? "POST" : "GET"], ["path", path], ["status", bad ? "500" : "200"], ["ms", String(12 + Math.floor(r() * 180))], ["device_id", d], ...(bad ? ([["error", "IntegrityError"]] as [string, string][]) : [])]];
  }],
  [18, (r, u) => {
    const bad = r() < 0.04;
    return [bad ? "error" : "info", "backend", "sync.run", [["job", r() < 0.5 ? "assignments" : "courses"], ["user_id", u], ["status", bad ? "failed" : "ok"], ...(bad ? ([["error", "invalid_token"]] as [string, string][]) : ([["fetched", String(Math.floor(r() * 15))], ["changed", String(Math.floor(r() * 3))]] as [string, string][])), ["ms", String(300 + Math.floor(r() * 2400))]]];
  }],
  [16, (r, _u, d) => {
    const bad = r() < 0.03;
    return [bad ? "warning" : "info", "backend", "push.send", [["kind", ["class_reminder", "assignment_reminder", "bulletin", "live_activity"][Math.floor(r() * 4)]], ["device_id", d], ["provider", r() < 0.75 ? "apns" : "fcm"], ["status", bad ? "rejected" : "accepted"], ...(bad ? ([["reason", "BadDeviceToken"]] as [string, string][]) : [])]];
  }],
  [6, (r) => ["warning", "backend", "moodle.request", [["host", "moodle.example.edu"], ["status", r() < 0.5 ? "503" : "429"], ["attempt", String(1 + Math.floor(r() * 3))]]]],
  [6, (r, u, d) => ["info", "backend", "auth.refresh", [["user_id", u], ["device_id", d], ["rotated", "true"], ...(r() < 0.02 ? ([["reuse", "true"]] as [string, string][]) : [])]]],
  [5, (r) => ["info", "backend", "job.finished", [["name", ["bulletin_poll", "class_reminders", "moodle_sync_batch", "retention_sweep"][Math.floor(r() * 4)]], ["ms", String(200 + Math.floor(r() * 4000))]]]],
  [3, (r) => ["info", "backend", "llm.extract", [["announcement", String(48_000 + Math.floor(r() * 900))], ["items", String(Math.floor(r() * 3))], ["ms", String(1800 + Math.floor(r() * 3000))]]]],
  [2, (r) => ["info", "portal", "admin.action", [["action", ["course_change.update", "course_announcement.reject", "push.custom.send"][Math.floor(r() * 3)]], ["actor", "operator@example.com"]]]],
  [8, (r, _u, d) => ["debug", "backend", "cache.hit", [["key", ["timetable", "bulletins", "calendar"][Math.floor(r() * 3)]], ["device_id", d]]]],
];
const TOTAL = KINDS.reduce((s, [w]) => s + w, 0);

function lineAt(ms: number, r: () => number, user: string, device: string): LokiLine {
  let roll = r() * TOTAL;
  const make = KINDS.find(([w]) => (roll -= w) < 0)?.[1] ?? KINDS[0][1];
  const [level, service, event, kv] = make(r, user, device);
  return { id: `${ms}-${event}`, ts: new Date(ms).toISOString(), level, service, event, kv };
}

let devicesWithAccount: ReturnType<typeof allDevices> | null = null;
const signedIn = () => (devicesWithAccount ??= allDevices().filter((d) => d.user_uuid));

/** The lines of one minute: everyone's, or only one subject's. */
function minuteLines(minute: number, subject: { user: string; devices: string[] } | null): LokiLine[] {
  const pool = signedIn();
  if (subject) {
    const r = seeded(hash(subject.user) ^ minute);
    if (r() > 0.03) return [];
    return [lineAt(minute * MINUTE + Math.floor(r() * MINUTE), r, subject.user, subject.devices[Math.floor(r() * subject.devices.length)] ?? subject.user)];
  }
  const r = seeded(minute);
  return Array.from({ length: Math.floor(r() * 4) }, () => {
    const d = pool[Math.floor(r() * pool.length)];
    return lineAt(minute * MINUTE + Math.floor(r() * MINUTE), r, d.user_uuid!, d.device_id);
  });
}

function resolve(s: LogQuery["subject"]) {
  if (!s?.text.trim()) return null;
  const t = s.text.trim().toLowerCase();
  if (s.kind === "device") {
    const d = deviceById(s.text.trim()) ?? allDevices().find((x) => x.client_device_id.toLowerCase() === t);
    return d ? { user: d.user_uuid ?? d.device_id, devices: [d.device_id] } : undefined;
  }
  const st = allStudents().find((x) => x.student_id.toLowerCase() === t || x.display_name === s.text.trim());
  return st ? { user: st.id, devices: devicesOf(st.id).map((d) => d.device_id) } : undefined;
}

function query(q: LogQuery): LogResult {
  const to = Math.min(Date.parse(q.to), Date.now());
  const from = Date.parse(q.after ?? q.from);
  if (!(from < to)) fail(422, "from must be before to");
  if (Date.now() - Date.parse(q.from) > YEAR_MS) fail(422, "Loki keeps one year of logs");
  const subject = resolve(q.subject);
  if (q.subject?.kind === "student" && subject) appendAudit({ action: "logs.search_by_student", target_kind: "student", target_id: subject.user, reason_code: null });
  const contains = q.contains.trim().toLowerCase();
  const limit = Math.min(2000, Math.max(1, q.limit));
  const levels = new Map<string, number>();
  const services = new Map<string, number>();
  const out: LokiLine[] = [];
  let truncated = false;
  if (subject !== undefined) {
    const last = Math.floor(to / MINUTE);
    const first = Math.max(Math.floor(from / MINUTE), last - MAX_SCAN);
    for (let m = last; m >= first; m--) {
      for (const l of minuteLines(m, subject).sort((a, b) => b.ts.localeCompare(a.ts))) {
        const ms = Date.parse(l.ts);
        if ((q.after ? ms <= from : ms < from) || ms > to) continue;
        const text = `${l.event} ${l.kv.map(([k, v]) => `${k}=${v}`).join(" ")}`.toLowerCase();
        if (contains && !text.includes(contains)) continue;
        const lv = !q.levels.length || q.levels.includes(l.level);
        const sv = !q.services.length || q.services.includes(l.service);
        if (sv) levels.set(l.level, (levels.get(l.level) ?? 0) + 1);
        if (lv) services.set(l.service, (services.get(l.service) ?? 0) + 1);
        if (!lv || !sv) continue;
        if (out.length >= limit) truncated = true;
        else out.push(l);
      }
      if (truncated && out.length >= limit && levels.size > 2) break;
    }
  }
  const facet = (m: Map<string, number>) => [...m].map(([value, count]) => ({ value, count })).sort((a, b) => b.count - a.count);
  return { lines: out, truncated, subject: q.subject?.text.trim() ? { kind: q.subject.kind, found: !!subject } : null, facets: { level: facet(levels), service: facet(services) } };
}

export const logRoutes: Route[] = [["POST", /^\/api\/logs\/query$/, (_, body) => query(body as LogQuery)]];

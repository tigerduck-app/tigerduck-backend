// GET /api/audit fixtures (Q21, Q57): invented rows over the shared
// population. The student page's interventions append here too.

import type { AuditRow } from "@/pages/audit/types";
import { allStudents } from "./people";
import { listBodyOf, listPage, minutesAgo, OPERATOR, seeded, type Route } from "./util";

const ACTORS = [OPERATOR, "maintainer@example.com"];
const STUDENT_ACTIONS: [string, string | null][] = [
  ["sync_switch.override", "support_case"],
  ["sync.rerun", "support_case"],
  ["sync.clear_stuck", "bug_investigation"],
  ["push.test", "test"],
  ["push.resend", "student_request"],
  ["session.end", "student_request"],
  ["device.deregister", "student_request"],
  ["moodle.reset_sign_in", "support_case"],
  ["logs.search_by_student", "bug_investigation"],
];
const OTHER_ACTIONS: [string, AuditRow["target_kind"]][] = [
  ["course_announcement.reextract", "announcement"],
  ["course_announcement.reject", "announcement"],
  ["course_change.update", "course_change"],
  ["course_change.delete", "course_change"],
  ["push.custom.send", "system"],
];

/** Internal ids of deleted accounts: their audit rows stay, their student page shows the receipt. */
export const DELETED_IDS = ["5d1e0c2a-7f3b-4a90-8c11-2b6e9d4f0a17", "9a4f7e21-0c3d-4e8b-b5a6-71d2c8e3f940"];

// The ids the Course announcements fixtures use.
const announcementId = (k: number) => `${48170 - k * 11}-${131350 - k * 37}`;

let rows: AuditRow[] | null = null;
let nextId = 5000;

function build(): AuditRow[] {
  const rand = seeded(5701);
  const students = allStudents();
  const out: AuditRow[] = [];
  for (let i = 0; i < 640; i++) {
    const at = minutesAgo(Math.round(rand() ** 1.6 * 60 * 24 * 120) + 3);
    const actor = ACTORS[rand() < 0.7 ? 0 : 1];
    if (rand() < 0.55) {
      const [action, reason] = STUDENT_ACTIONS[Math.floor(rand() * STUDENT_ACTIONS.length)];
      const deleted = rand() < 0.04;
      out.push({
        id: 0,
        at,
        actor,
        action,
        target_kind: "student",
        target_id: deleted ? DELETED_IDS[i % 2] : students[Math.floor(rand() * 1402)].id,
        target_exists: !deleted,
        reason_code: reason,
      });
    } else {
      const [action, kind] = OTHER_ACTIONS[Math.floor(rand() * OTHER_ACTIONS.length)];
      out.push({ id: 0, at, actor, action, target_kind: kind, target_id: kind === "system" ? null : kind === "announcement" ? announcementId(Math.floor(rand() * 40)) : String(1 + Math.floor(rand() * 60)), target_exists: true, reason_code: null });
    }
  }
  out.push({ id: 0, at: minutesAgo(60 * 24 * 21), actor: "system", action: "user.deregister", target_kind: "student", target_id: DELETED_IDS[0], target_exists: false, reason_code: null });
  out.push({ id: 0, at: minutesAgo(60 * 24 * 47), actor: OPERATOR, action: "user.deregister", target_kind: "student", target_id: DELETED_IDS[1], target_exists: false, reason_code: "student_request" });
  return out.sort((a, b) => b.at.localeCompare(a.at)).map((r, i) => ({ ...r, id: 4999 - i }));
}

const all = () => (rows ??= build());

export function appendAudit(row: Omit<AuditRow, "id" | "at" | "actor" | "target_exists">): AuditRow {
  const full: AuditRow = { ...row, id: nextId++, at: new Date().toISOString(), actor: OPERATOR, target_exists: true };
  rows = [full, ...all()];
  return full;
}

const FACETS = ["actor", "action", "target_kind", "reason_code"] as const;
const OPTS = {
  sorts: { at: (r: AuditRow) => r.at },
  facets: {
    actor: (r: AuditRow) => r.actor,
    action: (r: AuditRow) => r.action,
    target_kind: (r: AuditRow) => r.target_kind,
    reason_code: (r: AuditRow) => r.reason_code ?? "none",
  },
};

export const auditRoutes: Route[] = [["GET", /^\/api\/audit$/, (_, __, url) => listPage(all(), listBodyOf(url, FACETS), OPTS)]];

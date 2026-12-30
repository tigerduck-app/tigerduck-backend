// Pen pal report fixtures (/api/pen-pal-reports). The people are made up.

import type { PenPalReport, PenPalReports, PenPalSuspension, ReportedStudent } from "@/types/api";
import { allStudents } from "./people";
import { fail, minutesAgo, OPERATOR, type Route } from "./util";

const NAMES = ["王小明", "陳怡君", "Alexandria Montgomery-Fitzgerald", "林志豪", "張雅婷"];
let page: PenPalReports | undefined;

function reports(): PenPalReports {
  if (page) return page;
  const [a, b, c, d, e] = allStudents().map(
    (s, i): ReportedStudent => ({ student_id: s.student_id, name: NAMES[i % NAMES.length], user_id: s.id }),
  );
  const gone: ReportedStudent = { student_id: "B10900000", name: null, user_id: null };
  const report = (id: number, of: ReportedStudent, by: ReportedStudent, over: Partial<PenPalReport>): PenPalReport => ({
    id, reason: "harassment", details: null, created_at: minutesAgo(id * 700), handled_at: null, handled_by: null,
    outcome: null, reports: 1, suspended: false, reported: of, reporter: by, ...over,
  });
  page = {
    waiting: [
      report(2, a, b, { reports: 12, details: "每天都用不同的連結傳請求過來，拒絕之後隔天又會再收到。\n已經請對方停止，但沒有回應。".repeat(3) }),
      report(1, c, d, { reason: "impersonation" }),
    ],
    handled: [
      report(5, e, a, { reason: "other", details: "a".repeat(180), handled_at: minutesAgo(900), handled_by: OPERATOR, outcome: "dismissed" }),
      report(4, gone, c, { handled_at: minutesAgo(1200), handled_by: OPERATOR, outcome: "suspended", suspended: true }),
    ],
    suspended: [
      { ...gone, id: 1, since: minutesAgo(1200), by: OPERATOR, reason: "Kept sending requests after two warnings" },
      { ...b, id: 2, since: minutesAgo(60 * 24 * 40), by: OPERATOR, reason: "Used another student's name" },
    ],
  };
  return page;
}

export const suspensionOf = (userId: string): PenPalSuspension | null =>
  reports().suspended.find((s) => s.user_id === userId) ?? null;

export const penPalReportRoutes: Route[] = [
  ["GET", /^\/api\/pen-pal-reports$/, reports],
  [
    "POST",
    /^\/api\/pen-pal-reports\/suspensions\/(\d+)\/lift$/,
    ([id]) => {
      const at = reports().suspended.findIndex((s) => s.id === Number(id));
      if (at < 0) fail(409, "This suspension was already lifted.");
      reports().suspended.splice(at, 1);
      return { id: Number(id) };
    },
  ],
  [
    "POST",
    /^\/api\/pen-pal-reports\/(\d+)$/,
    ([id], body) => {
      const { outcome, reason } = body as { outcome: "dismissed" | "suspended"; reason: string };
      const { waiting, handled, suspended } = reports();
      const at = waiting.findIndex((r) => r.id === Number(id));
      if (at < 0) fail(409, "This report was already handled.");
      const [r] = waiting.splice(at, 1);
      const now = new Date().toISOString();
      handled.unshift({ ...r, handled_at: now, handled_by: OPERATOR, outcome, suspended: outcome === "suspended" });
      if (outcome === "suspended") suspended.unshift({ ...r.reported, id: Date.now(), since: now, by: OPERATOR, reason });
      return { id: r.id, outcome };
    },
  ],
];

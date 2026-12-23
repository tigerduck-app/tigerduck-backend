// Semester dates writes: terms and holidays change the calendar academic.ts
// serves from GET /api/academic-calendar, until a reload.

import type { Holiday, Term } from "@/lib/academic";
import { academicRoutes, calendar } from "./academic";
import { fail, type Route } from "./util";

const DAY = /^\d{4}-\d{2}-\d{2}$/;

/** Whether the term has course changes, read through academic.ts's own route. */
function hasChanges(code: string): boolean {
  const path = `/api/course-changes/terms/${code}/changes`;
  const [, , handle] = academicRoutes.find(([m, p]) => m === "GET" && p.test(path))!;
  return (handle([code], null, new URL(path, "http://mock.invalid")) as { changes: unknown[] }).changes.length > 0;
}

function range(body: Partial<Term>) {
  const start = body.start_date?.trim() ?? "";
  const end = body.end_date?.trim() ?? "";
  if (!DAY.test(start) || !DAY.test(end)) fail(400, "start_date/end_date must be YYYY-MM-DD");
  if (end < start) fail(400, "end_date must not precede start_date");
  return { start_date: start, end_date: end };
}

function names(body: Partial<Holiday>) {
  const name_zh = body.name_zh?.trim() ?? "";
  const name_en = body.name_en?.trim() ?? "";
  if (!name_zh || !name_en) fail(400, "name_zh and name_en are both required");
  return { name_zh, name_en };
}

function putTerm(code: string, body: Partial<Term> & { adding?: boolean }): Term {
  if (!code.trim()) fail(400, "code required");
  const old = calendar.terms.find((t) => t.code === code);
  if (old && body.adding) fail(409, `${code} already has dates; edit it instead`);
  const term: Term = { code, name_zh: body.name_zh ?? old?.name_zh ?? "", name_en: body.name_en ?? old?.name_en ?? "", ...range(body) };
  calendar.terms = [...calendar.terms.filter((t) => t.code !== code), term].sort((a, b) => b.code.localeCompare(a.code));
  calendar.undated_terms = calendar.undated_terms.filter((c) => c !== code);
  return term;
}

function holiday(id: number | null, body: Partial<Holiday>): Holiday {
  const old = id === null ? undefined : (calendar.holidays.find((h) => h.id === id) ?? fail(404, "holiday not found"));
  const next: Holiday = {
    id: old?.id ?? Math.max(0, ...calendar.holidays.map((h) => h.id)) + 1,
    overrides: old?.overrides ?? 0,
    ...names(body),
    ...range(body),
  };
  calendar.holidays = [...calendar.holidays.filter((h) => h.id !== next.id), next].sort((a, b) => a.start_date.localeCompare(b.start_date));
  return next;
}

export const calendarRoutes: Route[] = [
  ["PUT", /^\/api\/academic-calendar\/terms\/([^/]+)$/, ([code], body) => putTerm(code, body as Partial<Term>)],
  [
    "DELETE",
    /^\/api\/academic-calendar\/terms\/([^/]+)$/,
    ([code]) => {
      if (hasChanges(code)) fail(409, "delete the term's course changes first");
      calendar.terms = calendar.terms.filter((t) => t.code !== code);
      return { deleted: code };
    },
  ],
  ["POST", /^\/api\/academic-calendar\/holidays$/, (_, body) => holiday(null, body as Partial<Holiday>)],
  ["PUT", /^\/api\/academic-calendar\/holidays\/(\d+)$/, ([id], body) => holiday(Number(id), body as Partial<Holiday>)],
  [
    "DELETE",
    /^\/api\/academic-calendar\/holidays\/(\d+)$/,
    ([id]) => {
      if (!calendar.holidays.some((h) => h.id === Number(id))) fail(404, "holiday not found");
      calendar.holidays = calendar.holidays.filter((h) => h.id !== Number(id));
      return { deleted: Number(id) };
    },
  ],
];

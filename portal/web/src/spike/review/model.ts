// What the review inbox derives from the course announcement and course
// change routes: inbox entries, the inline form's fields, and the reject
// reason folded into the one `reason` string the API takes.

import type { ChangeBody } from "@/pages/course-changes/ChangeDialog";
import type { Change, Kind } from "@/pages/course-changes/model";
import type { DetailItem, Item, ReviewItem } from "@/pages/course-announcements/model";

export type InboxEntry = { id: string; subject: string; posted_at: string; codes: string[]; pending: number };

/** The review route's pending items, one entry per announcement, newest first. */
export function inboxOf(items: readonly ReviewItem[]): InboxEntry[] {
  const byId = new Map<string, InboxEntry>();
  for (const i of items) {
    const e = byId.get(i.announcement_id) ?? { id: i.announcement_id, subject: i.subject, posted_at: i.posted_at, codes: [], pending: 0 };
    if (!e.codes.includes(i.course_no)) e.codes.push(i.course_no);
    e.pending += 1;
    byId.set(e.id, e);
  }
  return [...byId.values()].sort((a, b) => b.posted_at.localeCompare(a.posted_at));
}

// _handoff/copy-review/portal-reject-reasons.md
export const REJECT_REASONS: [code: string, label: string][] = [
  ["partial", "Only some students"],
  ["duplicate", "Already recorded"],
  ["no_change", "No change"],
  ["wrong_kind", "Wrong kind"],
  ["not_class_day", "Not a class day"],
  ["wrong_date", "Wrong date"],
  ["superseded", "Corrected later"],
  ["unclear", "Not enough information"],
  ["other", "Other"],
];

export type Rejection = { code: string; note: string; handled: boolean };

/** The reject route takes only `{ reason }`, so the code, note and flag travel as JSON in it. */
export const encodeReason = (r: Rejection) =>
  JSON.stringify({ code: r.code, ...(r.note.trim() ? { note: r.note.trim() } : {}), handled_on_course_changes: r.handled });

/** "Wrong date · handled on Course changes · <note>", or a reason from before the codes as it is. */
export function reasonText(reason: string | null): string {
  if (!reason) return "";
  try {
    const r = JSON.parse(reason) as { code?: string; note?: string; handled_on_course_changes?: boolean };
    const label = REJECT_REASONS.find(([c]) => c === r.code)?.[1] ?? r.code;
    return [label, r.handled_on_course_changes && "handled on Course changes", r.note].filter(Boolean).join(" · ");
  } catch {
    return reason;
  }
}

/** The inline form's fields; `periods` empty means the whole day. */
export type ChangeFields = {
  course_no: string;
  kind: Kind | "";
  day: string;
  periods: string[];
  room: string;
  start: string;
  end: string;
  note_zh: string;
  note_en: string;
};

const str = (v: unknown) => (typeof v === "string" ? v : "");

export function fieldsOfItem(item: Item): ChangeFields {
  const p = item.payload;
  return {
    course_no: item.course_no,
    kind: (p.kind as Kind) ?? "",
    day: str(p.start_date),
    periods: Array.isArray(p.periods) ? (p.periods as string[]) : [],
    room: str(p.room),
    start: str(p.start_time),
    end: str(p.end_time),
    note_zh: str(p.note_zh),
    note_en: str(p.note_en),
  };
}

export function fieldsOfChange(c: Change): ChangeFields {
  return {
    course_no: c.course_no,
    kind: c.kind,
    day: c.day ?? c.from ?? "",
    periods: c.periods ?? [],
    room: c.room ?? "",
    start: c.start ?? "",
    end: c.end ?? "",
    note_zh: c.note_zh ?? "",
    note_en: c.note_en ?? "",
  };
}

export const emptyFields = (course_no: string): ChangeFields => ({
  course_no,
  kind: "",
  day: "",
  periods: [],
  room: "",
  start: "",
  end: "",
  note_zh: "",
  note_en: "",
});

const HHMM = /^([01]\d|2[0-3]):[0-5]\d$/;

/** Each field's problem, as the Course changes dialog checks them. */
export function problemsOf(f: ChangeFields): Partial<Record<keyof ChangeFields, string>> {
  const out: Partial<Record<keyof ChangeFields, string>> = {};
  if (!f.kind) out.kind = "Pick a kind.";
  if (!f.day) out.day = "Pick a day.";
  if (f.kind === "room" && !f.room.trim()) out.room = "Enter the new room.";
  if (f.kind === "start" && !HHMM.test(f.start)) out.start = "Enter a time like 09:10.";
  if (f.kind === "end" && !HHMM.test(f.end)) out.end = "Enter a time like 15:10.";
  if ((f.kind === "note" || f.kind === "assessment") && !f.note_zh.trim()) out.note_zh = "Enter the Chinese note.";
  if (f.kind === "assessment" && !f.note_en.trim()) out.note_en = "Enter the English note.";
  return out;
}

export function bodyOf(f: ChangeFields): ChangeBody {
  return {
    course_no: f.course_no,
    kind: f.kind as Kind,
    mode: "day",
    day: f.day,
    ...(f.periods.length ? { periods: f.periods } : {}),
    room: f.kind === "room" ? f.room.trim() : "",
    start: f.kind === "start" ? f.start : "",
    end: f.kind === "end" ? f.end : "",
    note_zh: f.note_zh.trim(),
    note_en: f.note_en.trim(),
  };
}

/** Items whose change can still be approved, edited or rejected here. */
export const isPending = (i: DetailItem): i is DetailItem & Item => i.kind === "course_change" && i.state === "pending";

/** Items that wrote a change that still exists, which edits and deletes act on. */
export const isLive = (i: DetailItem): i is DetailItem & Item =>
  i.kind === "course_change" && ["approved", "applied", "edited"].includes(i.state) && i.existing_change_id !== null;

// What the review inbox derives from the course announcement and course
// change routes: the inline form's fields and the reject reason's fields.

import type { ChangeBody } from "@/pages/course-changes/ChangeDialog";
import type { Change, Kind } from "@/pages/course-changes/model";
import type { DetailItem, Item } from "@/pages/course-announcements/model";
import type { InboxItem, RejectBody, RejectCode } from "./types";

// _handoff/copy-review/portal-reject-reasons.md
export const REJECT_REASONS: [code: RejectCode, label: string][] = [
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

export type Rejection = { code: RejectCode | ""; note: string; handled: boolean };

export const rejectBody = (r: Rejection): RejectBody => ({ reason_code: r.code as RejectCode, note: r.note.trim() || null, handled_manually: r.handled });

/** "Wrong date · handled on Course changes · <note>" */
export function rejectionText(r: InboxItem["rejection"]): string {
  if (!r) return "";
  const label = REJECT_REASONS.find(([c]) => c === r.reason_code)?.[1] ?? r.reason_code;
  return [label, r.handled_manually && "handled on Course changes", r.note].filter(Boolean).join(" · ");
}

/** The inline form's fields; `periods` empty means the whole day. A range's `day` is its first day. */
export type ChangeFields = {
  course_no: string;
  kind: Kind | "";
  day: string;
  /** A range's last day and the weekdays it leaves out, which the form keeps as they are; null for one day. */
  range: { to: string; excluded_weekdays: number[] } | null;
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
    range:
      p.mode === "range"
        ? { to: str(p.end_date), excluded_weekdays: Array.isArray(p.excluded_weekdays) ? (p.excluded_weekdays as number[]) : [] }
        : null,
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
    range: c.mode === "range" ? { to: c.to ?? "", excluded_weekdays: c.excluded_weekdays } : null,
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
  range: null,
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
    ...(f.range
      ? { mode: "range" as const, from: f.day, to: f.range.to, excluded_weekdays: f.range.excluded_weekdays }
      : { mode: "day" as const, day: f.day }),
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

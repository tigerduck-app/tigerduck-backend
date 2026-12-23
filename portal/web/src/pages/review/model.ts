// What the review inbox derives from the course announcement and course
// change routes: the reject reason's fields and which items can still change.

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

/** Items whose change can still be approved, edited or rejected here. */
export const isPending = (i: DetailItem): i is DetailItem & Item => i.kind === "course_change" && i.state === "pending";

/** Items that wrote a change that still exists, which edits and deletes act on. */
export const isLive = (i: DetailItem): i is DetailItem & Item =>
  i.kind === "course_change" && ["approved", "applied", "edited"].includes(i.state) && i.existing_change_id !== null;

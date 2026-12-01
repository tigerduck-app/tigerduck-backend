// The review inbox's API (Q7, Q22-Q24, Q43, Q44, Q58, Q64): what the current
// course announcement routes gain. All new.

import type { Change } from "@/pages/course-changes/model";
import type { Detail, DetailItem } from "@/pages/course-announcements/model";

/** GET /api/course-announcements/terms/{term}/inbox: announcements with undecided items, grouped by the server (Q44). */
export type Inbox = {
  term: string;
  auto_apply: boolean;
  polled_at: string | null;
  announcements: InboxEntry[];
};

export type InboxEntry = {
  id: string;
  subject: string;
  posted_at: string;
  course_codes: string[];
  /** Undecided course change items. */
  pending: number;
  removals: number;
  /** Items that fail a hard check and are approved one at a time. */
  held: number;
  /** Items that wait on a choice: an edited change re-extracted, or a deleted one brought back. */
  choices: number;
};

/** The hard checks a batch approval requires (Q58). */
export const HARD_CHECKS = ["term", "class_day", "rules", "contradiction"] as const;

/** Reject reason codes, _handoff/copy-review/portal-reject-reasons.md (Q22). */
export type RejectCode = "partial" | "duplicate" | "no_change" | "wrong_kind" | "not_class_day" | "wrong_date" | "superseded" | "unclear" | "other";

/** POST /api/course-announcements/items/{id}/reject. `note` is required for "other". */
export type RejectBody = { reason_code: RejectCode; note: string | null; handled_manually: boolean };

/** One appended decision (Q23, Q64); decisions are never overwritten. */
export type Decision = {
  at: string;
  by: string;
  action: "approved" | "approved_batch" | "rejected" | "edited" | "deleted" | "reextracted" | "kept_edited" | "took_reextracted" | "recreated" | "kept_deleted";
  /** The submitted field values, for an approval or an edit. */
  values: Record<string, unknown> | null;
  reason_code: RejectCode | null;
  note: string | null;
  handled_manually: boolean | null;
};

export type InboxItem = DetailItem & {
  /** For optimistic concurrency: a batch names the versions it saw. */
  version: number;
  /** All of HARD_CHECKS pass. */
  hard_ok: boolean;
  /** The maintainer who last edited the change by hand (Q24, Q64). */
  edited_by: string | null;
  edited_at: string | null;
  /** A re-extraction's differing payload for a hand-edited change, shown side by side for a choice (Q24). */
  reextracted: Record<string, unknown> | null;
  /** Re-extraction brought back a change that was reviewed and then deleted (Q64). */
  deleted_before: { by: string; at: string } | null;
  rejection: { reason_code: RejectCode; note: string | null; handled_manually: boolean } | null;
  history: Decision[];
};

/** GET /api/course-announcements/announcements/{id}, with the inbox's fields. */
export type InboxDetail = Omit<Detail, "items"> & {
  items: InboxItem[];
  /** Changes added by hand from this announcement (`source_announcement_id`). */
  added: Change[];
};

/** POST /api/course-announcements/announcements/{id}/approve: one transaction; on any conflict nothing is approved (Q58). */
export type BatchApprove = { item_ids: number[]; versions: Record<number, number> };
export type BatchResult = { approved: number };

/** POST /api/course-announcements/items/{id}/resolve: the explicit choice an item waits on. */
export type ResolveBody = { choice: "keep_edited" | "take_reextracted" | "recreate" | "keep_deleted" };

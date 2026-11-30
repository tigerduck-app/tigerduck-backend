// GET /api/audit: one row of the admin audit log (Q21, Q57). Kept 3 years and
// outliving the account, so it holds no free text and no before or after values.

export type AuditRow = {
  id: number;
  at: string;
  actor: string;
  action: string;
  target_kind: "student" | "device" | "course_change" | "announcement" | "system";
  /** An internal id; never a student id. */
  target_id: string | null;
  /** False once the target's account is deleted: the row stays, the link becomes a marker. */
  target_exists: boolean;
  reason_code: string | null;
};

export const ACTION_LABEL: Record<string, string> = {
  "sync_switch.override": "Sync switch overridden",
  "sync_switch.undo": "Sync override undone",
  "sync.rerun": "Sync re-run",
  "sync.clear_stuck": "Stuck sync jobs cleared",
  "push.resend": "Push resent",
  "push.test": "Test push sent",
  "session.end": "Session ended",
  "device.deregister": "Device deregistered",
  "moodle.reset_sign_in": "Moodle sign-in reset",
  "sync_data.delete": "Shared sync data deleted",
  "logs.search_by_student": "Logs searched by student",
  "course_change.edit": "Course change edited",
  "course_change.delete": "Course change deleted",
  "announcement.approve": "Announcement items approved",
  "announcement.reject": "Announcement item rejected",
  "custom_push.send": "Custom push sent",
  "account.delete": "Account deleted",
};

export const REASON_LABEL: Record<string, string> = {
  student_request: "Student request",
  support_case: "Support case",
  bug_investigation: "Bug investigation",
  data_repair: "Data repair",
  test: "Test",
};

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
  "pen_pal.end": "Pen pal pairing ended",
  "pen_pal_report.dismissed": "Pen pal report dismissed",
  "pen_pal_report.suspended": "New pen pals suspended",
  "pen_pal_suspension.lifted": "Pen pal suspension lifted",
  "logs.search_by_student": "Logs searched by student",
  "course_change.create": "Course change added",
  "course_change.update": "Course change edited",
  "course_change.delete": "Course change deleted",
  "course_announcement.reject": "Announcement item rejected",
  "course_announcement.reextract": "Announcement re-read",
  "push.custom.send": "Custom push sent",
  "push.check": "Push check run",
  "user.deregister": "Account deleted",
  "student.view": "Student viewed",
  "device.view": "Device viewed",
  "audit.list": "Audit log viewed",
};

export const REASON_LABEL: Record<string, string> = {
  student_request: "Student request",
  support_case: "Support case",
  bug_investigation: "Bug investigation",
  data_repair: "Data repair",
  test: "Test",
};

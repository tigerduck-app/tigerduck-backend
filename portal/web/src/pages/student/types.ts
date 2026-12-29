// The student page's API shapes (docs/portal/PORTAL-REQUIREMENTS.md Q8, Q9, Q18, Q19,
// Q56, Q57, Q63). Every path is keyed by the internal id; the student id
// only travels in response bodies.

import type { AccountState } from "@/types/api";

export type StudentDevice = {
  device_id: string;
  client_device_id: string;
  platform: string;
  model: string;
  app_version: string | null;
  app_build: string | null;
  os_version: string | null;
  push_token: { provider: "apns" | "fcm"; environment: string | null } | null;
  /** R18: what the app last reported, null before an app sends it. */
  notifications: "allowed" | "denied" | "provisional" | null;
  last_seen_at: string;
  created_at: string;
  /** The sync switches as stored: the app's value, or an admin override that holds (Q56). */
  switches: Record<SwitchKey, boolean>;
  overrides: Partial<Record<SwitchKey, { value: boolean; at: string; by: string }>>;
};

export type SwitchKey = "cloud_sync" | "sync_courses" | "sync_assignments" | "sync_live_activity" | "server_push" | "bulletin_push";

/** The switches an admin override can change; the server acts on the rest only as the app sets them. */
export const OVERRIDABLE_SWITCHES = ["cloud_sync", "server_push", "bulletin_push"] as const satisfies readonly SwitchKey[];
export type OverridableSwitch = (typeof OVERRIDABLE_SWITCHES)[number];

export type StudentDetail = {
  id: string;
  student_id: string;
  /** The major first; `guessed` from the student id until an app sends it. */
  departments: { kind: "major" | "double_major" | "minor"; name: string; guessed: boolean }[];
  display_name: string;
  created_at: string;
  locale: string | null;
  account: {
    state: AccountState | null;
    last_sign_in_at: string | null;
    /** R1: the last failed backend sign-in's stage and code, until a sign-in succeeds. */
    failure: { stage: string; code: string; at: string; count: number } | null;
  };
  devices: StudentDevice[];
  deleted: null;
};

/** A deleted account: the receipt only, never the student id (Q63). */
export type DeletedStudent = {
  id: string;
  deleted: { at: string; by: "student" | "admin"; receipt: string; devices: number; rows: number };
};

export type TimelineKind = "sign_in" | "sync" | "push" | "course_change" | "switch" | "session" | "crash" | "intervention";

export type TimelineEntry = {
  id: string;
  at: string;
  kind: TimelineKind;
  title: string;
  detail: string | null;
  /** "ok" | "warn" | "bad" | "off": the entry's outcome. */
  tone: "ok" | "warn" | "bad" | "off";
  status: string;
  device_id: string | null;
  /** Interventions: who, the reason, before and after (the per-student history, Q57). */
  intervention?: {
    id: string;
    action: InterventionAction;
    actor: string;
    reason_code: string;
    reason: string;
    before: string;
    after: string;
    /** Only a sync switch override can be undone, and only while it holds (Q56). */
    undo: "available" | "released" | "undone" | null;
    /** The switch a sync_switch override set. */
    switch?: SwitchKey;
  };
  /** Pushes: a resend is offered for one that went out or failed. */
  push_job_id?: number;
  link?: { label: string; to: string };
};

export type TimelinePage = { entries: TimelineEntry[]; next_before: string | null };

export type PushKind = "assignment_reminder" | "bulletin" | "live_activity" | "sync_wake";

export type PushCheck = {
  verdict: "would_send" | "blocked";
  /** The first check that fails, named. */
  blocked_by: string | null;
  checks: { id: string; label: string; ok: boolean; detail: string }[];
  /** When it would go out, if it is scheduled. */
  next_at: string | null;
};

export type InterventionAction =
  | "sync_switch"
  | "rerun_sync"
  | "clear_stuck_jobs"
  | "resend_push"
  | "test_push"
  | "end_session"
  | "deregister_device"
  | "reset_moodle_sign_in"
  | "delete_sync_data"
  | "end_pen_pal";

export type InterventionBody = {
  action: InterventionAction;
  device_id?: string;
  session_id?: string;
  pairing_id?: string;
  push_job_id?: number;
  switch?: OverridableSwitch;
  value?: boolean;
  reason_code: string;
  reason: string;
};

/** What an intervention would change, shown before it runs (Q9); `removes` lists what delete_sync_data deletes (Q32). */
export type InterventionPreview = {
  title: string;
  target: string;
  rows: { label: string; before: string; after: string }[];
  removes: { label: string; count: number }[] | null;
  notifies: boolean;
  /** The held preview a run takes, once, until `expires_at`. Absent from an undo's local preview. */
  request_id?: string;
  expires_at?: string;
};

export type Session = {
  id: string;
  device_id: string | null;
  created_at: string;
  refreshed_at: string;
  expires_at: string;
  /** R15: a refresh token presented again after it rotated. */
  reuse_detected: boolean;
};

/** Another student this one paired with. What each allows and the nicknames are the students' own and never reach the portal. */
export type PenPal = {
  id: string;
  user_id: string;
  student_id: string;
  paired_at: string;
};

export type SyncTab = {
  jobs: {
    id: number;
    job_type: string;
    status: "idle" | "queued" | "running" | "failed" | "stuck";
    attempts: number;
    last_success_at: string | null;
    last_failure_at: string | null;
    error_code: string | null;
    run_after: string | null;
  }[];
  runs: { id: number; job_type: string; started_at: string; seconds: number | null; status: "ok" | "partial" | "failed" | "running"; fetched: number | null; changed: number | null; error_code: string | null }[];
  /** R3: each device's last apply of synced data. */
  applies: { device_id: string; at: string; result: "applied" | "failed"; error_code: string | null }[];
  shared: { courses: number; assignments: number; colors: number; names: number; tombstones: number };
};

export type PushQueueTab = {
  queued: { id: number; kind: string; title: string; fire_at: string; recipients: { device_id: string; token_ready: boolean }[] }[];
  /** R20: each send attempt. */
  attempts: { id: number; at: string; kind: string; device_id: string | null; provider: string; result: "accepted" | "rejected" | "error"; code: string | null }[];
};

export const SWITCH_LABEL: Record<SwitchKey, string> = {
  cloud_sync: "Cloud sync",
  sync_courses: "Sync courses",
  sync_assignments: "Sync assignments",
  sync_live_activity: "Live Activities",
  server_push: "Server push",
  bulletin_push: "Bulletin push",
};

export const PUSH_KIND_LABEL: Record<PushKind, string> = {
  assignment_reminder: "Assignment reminder",
  bulletin: "Bulletin",
  live_activity: "Live Activity",
  sync_wake: "Sync wake",
};

export const REASON_CODES: [string, string][] = [
  ["student_request", "Student request"],
  ["support_case", "Support case"],
  ["bug_investigation", "Bug investigation"],
  ["data_repair", "Data repair"],
  ["test", "Test"],
];

// GET /api/backup/status (phase 2): what the host's backup jobs report (R10).
// The portal only reads it; it never holds the restic or GPG secrets (Q52).

export type BackupState = "ok" | "stale" | "failed" | "not_configured";

export type BackupCopy = {
  id: "offsite" | "r2" | "weekly_full" | "legacy_r2";
  state: BackupState;
  last_at: string | null;
  bytes: number | null;
  /** Snapshots in a restic repository, files otherwise. */
  items: number | null;
};

export type BackupRun = {
  id: number;
  kind: "incremental" | "full" | "legacy";
  /** The restic repository of an incremental run. */
  target: "r2" | "offsite" | null;
  started_at: string;
  duration_s: number;
  state: "ok" | "failed";
  /** Where a failed run stopped, and its fixed error code. */
  failed_stage: "start" | "dump" | "restic_r2" | "restic_offsite" | "encrypt" | "upload" | null;
  error: string | null;
  dump_bytes: number | null;
  /** What restic stored after deduplication; the file size for a full or legacy run. */
  added_bytes: number | null;
};

export type BackupCheck = {
  id: "restore_full" | "restore_snapshot" | "restic_check";
  state: BackupState;
  last_at: string | null;
  due_at: string;
  duration_s: number | null;
  error: string | null;
};

export type RetentionRule = {
  key: string;
  label: string;
  /** Null keeps rows forever. */
  keep_days: number | null;
  counted_from: "created" | "term_end" | "expiry" | null;
  /** Null until the cleanup has run. */
  deleted_last_run: number | null;
  last_at: string | null;
  /** `partial`: its last run stopped early, and the next one goes on. */
  state: BackupState | "partial";
};

export type BackupStatus = {
  checked_at: string;
  /** Taipei "HH:MM" of each daily run (Q69). */
  times: string[];
  next_at: string;
  last_success_at: string | null;
  /** The snapshot run's state by its age and failures, as the Overview reads it. */
  last_state: BackupState;
  copies: BackupCopy[];
  /** R2's free tier is 10 GB; both repositories there stay under this cap. */
  r2_cap_bytes: number;
  r2_warn_bytes: number;
  checks: BackupCheck[];
  runs: BackupRun[];
  /** Account deletions appended outside the database since the last full file, replayed after a restore (Q53). */
  deletion_log: { state: BackupState; entries: number; since: string | null; last_at: string | null };
  /** `free_bytes` is the host's free space at the last disk check. */
  disk: { budget_bytes: number; reserve_bytes: number; free_bytes: number | null; state: BackupState; parts: { name: string; bytes: number }[] };
  retention: { last_run_at: string | null; rules: RetentionRule[] };
};

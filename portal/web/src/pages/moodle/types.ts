// Shapes the /api/moodle routes answer with (portal/app/routes/moodle/).

export type MoodleStatus = {
  suspended_until: string | null;
  job_counts: {
    /** Pending jobs; the queue calls them active. */
    active: number;
    running: number;
    failed: number;
    disabled: number;
    pending_with_error: number;
    waiting_to_sign_in: number;
  };
  /** The Moodle assignments policy's interval; null before a policy exists. */
  interval_seconds: number | null;
};

export type SyncRunRow = {
  id: number;
  student_id: string;
  job_type: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  fetched_count: number | null;
  changed_count: number | null;
};

export type SyncStatsData = {
  summary: {
    succeeded_24h: number;
    failed_24h: number;
    running_now: number;
    total_24h: number;
    avg_duration_s: number;
    total_fetched: number;
  };
  /** The last 24 hours, oldest first, the current one last. */
  hourly: { hour: string; succeeded: number; failed: number }[];
  recent_runs: SyncRunRow[];
};

export type GlobalSyncJob = {
  id: number;
  student_id: string;
  job_type: string;
  status: string;
  attempts: number;
  last_success_at: string | null;
  last_failure_at: string | null;
  last_error: string | null;
  run_after: string | null;
};

/** A job the retry may take (moodle/jobs.py). */
export type RetryJob = {
  id: number;
  student_id: string;
  job_type: string;
  status: string;
  attempts: number;
  last_error: string | null;
};

type RetryCounts = { failed: number; disabled: number; pending: number };

export type RetryPreview = {
  /** The first 20,000 jobs a retry of the asked scope may take, most needed first. */
  jobs: RetryJob[];
  /** Per scope and status, every job a retry may take. */
  counts: { failed: RetryCounts; all: RetryCounts };
  /** Per scope, the jobs left out because the executor would refuse their credential. */
  invalid_credentials: { failed: number; all: number };
  spacing_seconds: number;
  /** The jobs whose students the expire notice goes to, and how many students. */
  notify_job_ids: number[];
  notify_students: number;
};

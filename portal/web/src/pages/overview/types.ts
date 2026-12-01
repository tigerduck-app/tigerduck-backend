/** GET /api/overview: the seven status lights (Q39, Q54). New. */
export type LightKey = "backend" | "moodle_queue" | "push" | "school" | "reviews" | "backup" | "tls";

/**
 * `no_data`: the record behind the light has not landed (`needs` names it).
 * `stale`: the newest measurement is older than `stale_after_s`; `last_state` is what it said.
 * `unknown`: the check itself failed.
 */
export type LightState = "ok" | "warn" | "bad" | "no_data" | "stale" | "unknown";

export type Light = {
  key: LightKey;
  state: LightState;
  value: string | null;
  detail: string | null;
  as_of: string | null;
  stale_after_s: number;
  needs: string | null;
  last_state: "ok" | "warn" | "bad" | null;
  error: string | null;
  /**
   * The series behind the light, oldest first, for a sparkline; null where there is none.
   * push: accepted per hour over 24 h.
   */
  history: { at: string; value: number }[] | null;
};

/** The review card: announcements waiting now, and the last 30 days' decisions on their items. */
export type ReviewStats = {
  pending: number;
  oldest_pending_at: string | null;
  reviewed_30d: number;
  approved_30d: number;
  rejected_30d: number;
};

/** `reviews` is null when its query failed; the reviews light is `unknown` then. */
export type Overview = { generated_at: string; lights: Light[]; reviews: ReviewStats | null };

/** Minutes per point: 10 min, 30 min, 1 h, 12 h, 1 d, 7 d. */
export const INTERVALS = [10, 30, 60, 720, 1440, 10080] as const;
export type Interval = (typeof INTERVALS)[number];

/**
 * GET /api/overview/activity?interval=10|30|60|720|1440|10080. Distinct signed-in accounts per
 * interval over the span the interval sets, and the account total at the end of each interval.
 * Points start on Taipei's clock: half days at 00:00 and 12:00, weeks on Monday.
 */
export type Activity = {
  interval_min: Interval;
  from: string;
  to: string;
  points: { at: string; active: number; total: number }[];
};

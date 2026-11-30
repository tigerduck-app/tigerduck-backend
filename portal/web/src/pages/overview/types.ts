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
   * push: accepted per hour, 24 h. school: success % per hour, 24 h. moodle_queue: oldest
   * pending minutes per hour, 24 h. reviews: waiting at the end of each day, 14 days.
   */
  history: { at: string; value: number }[] | null;
};

export type Overview = { generated_at: string; lights: Light[] };

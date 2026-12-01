// POST /api/logs/query: a Loki search (Q20). The body carries the student or
// device text, so it never reaches a URL or the access log (Q63).

export type LogLevel = "error" | "warning" | "info" | "debug";

export type LogQuery = {
  /** ISO instants; the range must lie within Loki's one-year retention. */
  from: string;
  to: string;
  levels: LogLevel[];
  services: string[];
  contains: string;
  /** Matched against the ids lines already carry; a student search is audited without its text. */
  subject: { kind: "student" | "device"; text: string } | null;
  limit: number;
  /** Live mode: the newest line shown; the answer starts 30 seconds before it, for lines that reached Loki late. */
  after?: string;
};

export type LokiLine = {
  /** The same line keeps its id across answers, so live mode drops the ones shown. */
  id: string;
  /** Nanosecond Loki timestamps, cut to milliseconds here. */
  ts: string;
  level: LogLevel;
  service: string;
  event: string;
  kv: [string, string][];
};

export type LogResult = {
  lines: LokiLine[];
  /** True when the range held more than `limit` matching lines. */
  truncated: boolean;
  /** Whether the student or device text matched one; null without a subject. */
  subject: { kind: "student" | "device"; found: boolean } | null;
  facets: { level: { value: string; count: number }[]; service: { value: string; count: number }[] };
};

/** Compose services (monitoring/alloy/config.alloy), until the counts load. */
export const SERVICES = ["backend", "portal", "postgres", "grafana", "loki", "alloy", "prometheus"] as const;

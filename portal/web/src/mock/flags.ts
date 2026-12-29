// Feature flag fixtures (/api/feature-flags).

import type { FeatureFlag } from "@/types/api";
import { fail, minutesAgo, type Route } from "./util";

const flags: FeatureFlag[] = [
  { key: "moodle_prefetch", name: "Moodle prefetch", enabled: true, percent: 100, updated_at: null },
  { key: "moodle_reports", name: "Moodle reports", enabled: true, percent: 25, updated_at: minutesAgo(60 * 30) },
  { key: "moodle_usage", name: "Moodle request counts", enabled: false, percent: 100, updated_at: null },
];

export const flagRoutes: Route[] = [
  ["GET", /^\/api\/feature-flags$/, () => ({ flags })],
  [
    "PUT",
    /^\/api\/feature-flags\/([^/]+)$/,
    ([key], body) => {
      const { enabled, percent, was } = body as FeatureFlag & { was: string | null };
      const flag = flags.find((f) => f.key === key) ?? fail(404, "flag not found");
      if (flag.updated_at !== was) fail(409, "The flag changed since the page loaded.");
      return Object.assign(flag, { enabled, percent, updated_at: new Date().toISOString() });
    },
  ],
];

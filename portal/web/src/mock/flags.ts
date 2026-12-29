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
      const { enabled, percent } = body as FeatureFlag;
      const flag = flags.find((f) => f.key === key) ?? fail(404, "flag not found");
      return Object.assign(flag as FeatureFlag, { enabled, percent, updated_at: minutesAgo(0) });
    },
  ],
];

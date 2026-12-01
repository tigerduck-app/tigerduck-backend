// Sam's readiness rule (docs/portal/PORTAL-REQUIREMENTS.md Q59), as the backend applies it.

import { compareVersions } from "@/lib/version";
import type { MinimumChannel } from "./types";

export const refreshShare = (c: MinimumChannel) => (c.refresh.active_7d ? c.refresh.refreshed_7d / c.refresh.active_7d : 0);

export const isReady = (c: MinimumChannel) => refreshShare(c) >= c.refresh.threshold;

/** A minimum the gate accepts: stored versions are fresh, or it is at or above the first release that registers after an update. */
export function allowed(c: MinimumChannel, minimum: string): boolean {
  return c.takes_minimum && (isReady(c) || (c.refresh.safe_from !== null && compareVersions(minimum, c.refresh.safe_from) >= 0));
}

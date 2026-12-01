import type { FeatureKey } from "@/types/api";

export type { AppFamily } from "@/lib/version";
import type { AppFamily } from "@/lib/version";

/** GET /api/analytics/app-versions: signed-in devices by the version stored for each (Q16, Q26). New. */
export type VersionsResponse = {
  as_of: string;
  families: {
    family: AppFamily;
    devices: number;
    /** Newest first, one per minor release; no "Older" bucket. */
    minors: {
      minor: string;
      devices: number;
      /** Newest first. An F-Droid build is its own row ("4.1.0-fdroid"). */
      versions: {
        version: string;
        devices: number;
        /** Null: the app sent no build (Q15), shown as "unknown". */
        builds: { build: string | null; devices: number }[];
        /** Watch and Wear OS count within the family and are listed here (Q66). */
        platforms: { platform: string; devices: number }[];
      }[];
    }[];
    /** Devices that reported no version. */
    not_reported: number;
  }[];
};

/** GET /api/analytics/app-versions/daily?family=&days=: active devices per Taipei day by minor (Q14, Q66). New. */
export type VersionsDaily = {
  family: AppFamily;
  /** The first day recorded; nothing before it can be rebuilt (Q14). */
  since: string;
  days: { day: string; minors: Record<string, number> }[];
};

/** GET /api/analytics/app-versions/{family}/{version}: one version's split (Q16). New. */
export type VersionDetail = {
  family: AppFamily;
  version: string;
  devices: number;
  family_devices: number;
  platforms: { platform: string; devices: number }[];
  builds: { build: string | null; devices: number }[];
  os_versions: { platform: string; os_version: string | null; devices: number }[];
  models: { model: string | null; devices: number }[];
  /** Devices with each switch on; `class_reminders` counts the devices of users who have them on. */
  features: Record<FeatureKey, number>;
  last_seen: { day: number; week: number; month: number; older: number };
};

/**
 * GET /api/app-versions/minimums (Q27, Q59). New. The channels are data: Apple,
 * Android Play and Android F-Droid today, Windows and web later, with no portal change.
 */
export type MinimumsResponse = {
  channels: MinimumChannel[];
  /** R9: requests without an app version in the last 7 days; not shown. */
  missing_version: { sign_in: number; register: number; other: number };
};

export type MinimumChannel = {
  id: string;
  name: string;
  /** The platforms it serves; the first picks the icon. */
  platforms: string[];
  minimum: string | null;
  set_at: string | null;
  set_by: string | null;
  /** The newest version seen in 14 days: the highest minimum allowed. */
  newest_14d: string;
  /** Devices active in the last 30 days. */
  active_30d: number;
  /** Each allowed minimum, newest first: the active devices it would block, on versions below it. */
  options: { version: string; blocked: number }[];
  /**
   * Active devices (last 7 days) whose stored version a register wrote in that time. A minimum is
   * allowed when the share reaches `threshold`, or when it is at or above `safe_from`, the first
   * release that registers again after an update.
   */
  refresh: { active_7d: number; refreshed_7d: number; threshold: number; safe_from: string | null };
  /**
   * Whether the app takes a 410 as final only for a request sent after its own version registered;
   * until it does, no minimum is allowed, since one would hold an updated app on the update screen.
   */
  takes_minimum: boolean;
};

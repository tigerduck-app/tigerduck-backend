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
  features: Record<FeatureKey, number>;
  last_seen: { day: number; week: number; month: number; older: number };
};

export type Channel = "apple" | "play" | "fdroid";

/** GET /api/app-versions/minimums (Q27, Q59). New. */
export type MinimumsResponse = {
  channels: {
    channel: Channel;
    minimum: string | null;
    set_at: string | null;
    set_by: string | null;
    /** The newest version seen in the last 14 days: the highest minimum allowed. */
    newest_14d: string;
    /** Versions seen in the last 30 days, newest first. */
    versions: { version: string; active_30d: number }[];
    /**
     * Whether stored versions are current enough to gate on: active devices
     * (last 7 days) whose stored version was written by a register in that time.
     */
    refresh: { active_7d: number; refreshed_7d: number; threshold: number; ready: boolean; blocker: string | null };
  }[];
  /** R9: requests without an app version in the last 7 days. */
  missing_version: { sign_in: number; register: number; other: number };
};

export type MinimumPreview = { cut_off: number; versions: { version: string; active_30d: number }[] };

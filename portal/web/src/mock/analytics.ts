// Analytics fixtures over the shared population (./people): app versions by
// minor release, one version's split, daily adoption since the record began,
// and the minimum versions per channel.

import { addDays, todayIso } from "@/lib/academic";
import { compareVersions, minorOf } from "@/lib/version";
import type { AppFamily, Channel, MinimumPreview, MinimumsResponse, VersionDetail, VersionsDaily, VersionsResponse } from "@/pages/analytics/types";
import type { FeatureKey } from "@/types/api";
import { allDevices, type Device } from "./people";
import { fail, hash, OPERATOR, seeded, type Route } from "./util";

const familyOf = (platform: string): AppFamily => (platform === "android" || platform === "wearos" ? "android" : "apple");
const signedIn = () => allDevices().filter((d) => d.user_uuid);

function groupCount<T>(items: readonly T[], key: (t: T) => string): Map<string, T[]> {
  const out = new Map<string, T[]>();
  for (const t of items) out.set(key(t), [...(out.get(key(t)) ?? []), t]);
  return out;
}

const counts = <T,>(items: readonly T[], key: (t: T) => string) =>
  [...groupCount(items, key)].map(([k, v]) => [k, v.length] as const).sort((a, b) => b[1] - a[1]);

function versions(): VersionsResponse {
  const byFamily = groupCount(signedIn(), (d) => familyOf(d.platform));
  return {
    as_of: new Date().toISOString(),
    families: (["apple", "android"] as const).map((family) => {
      const devices = byFamily.get(family) ?? [];
      const reported = devices.filter((d) => d.app_version);
      const minors = [...groupCount(reported, (d) => minorOf(d.app_version!))]
        .sort(([a], [b]) => compareVersions(b, a))
        .map(([minor, own]) => ({
          minor,
          devices: own.length,
          versions: [...groupCount(own, (d) => d.app_version!)]
            .sort(([a], [b]) => compareVersions(b, a))
            .map(([version, vs]) => ({
              version,
              devices: vs.length,
              builds: counts(vs, (d) => d.app_build ?? "").map(([build, n]) => ({ build: build || null, devices: n })),
              platforms: counts(vs, (d) => d.platform).map(([platform, n]) => ({ platform, devices: n })),
            })),
        }));
      return { family, devices: devices.length, minors, not_reported: devices.length - reported.length };
    }),
  };
}

const FEATURE_SHARE: Record<FeatureKey, number> = {
  class_reminders: 0.86,
  bulletin_push: 0.71,
  live_activity: 0.58,
  assignment_reminders: 0.64,
  cloud_sync: 0.47,
  course_name_sync: 0.33,
};

function detail(family: string, version: string): VersionDetail {
  const all = signedIn().filter((d) => familyOf(d.platform) === family);
  const rows = all.filter((d) => d.app_version === version);
  if (!rows.length) fail(404, "version not found");
  const minutes = (d: Device) => (Date.now() - Date.parse(d.last_seen_at)) / 60_000;
  const rand = seeded(hash(`${family} ${version}`));
  return {
    family: family as AppFamily,
    version,
    devices: rows.length,
    family_devices: all.length,
    platforms: counts(rows, (d) => d.platform).map(([platform, n]) => ({ platform, devices: n })),
    builds: counts(rows, (d) => d.app_build ?? "").map(([b, n]) => ({ build: b || null, devices: n })),
    os_versions: counts(rows, (d) => `${d.platform} ${d.os_version}`).map(([k, n]) => {
      const [platform, os] = k.split(" ");
      return { platform, os_version: os, devices: n };
    }),
    models: counts(rows, (d) => d.model).map(([model, n]) => ({ model, devices: n })),
    features: Object.fromEntries(
      Object.entries(FEATURE_SHARE).map(([k, s]) => [k, Math.min(rows.length, Math.round(rows.length * s * (0.85 + rand() * 0.3)))]),
    ) as Record<FeatureKey, number>,
    last_seen: {
      day: rows.filter((d) => minutes(d) < 1440).length,
      week: rows.filter((d) => minutes(d) >= 1440 && minutes(d) < 10_080).length,
      month: rows.filter((d) => minutes(d) >= 10_080 && minutes(d) < 43_200).length,
      older: rows.filter((d) => minutes(d) >= 43_200).length,
    },
  };
}

/** The record started this many days ago (Q14); the range buttons reach further. */
const RECORDED_DAYS = 45;
/** Days before today each minor shipped; older ones shipped before the record began. */
const RELEASED: Record<AppFamily, Record<string, number>> = {
  apple: { "4.2": 3, "4.1": 12, "4.0": 41, "2.9": 75 },
  android: { "4.1": 9, "4.0": 38, "2.6": 80 },
};

function daily(family: AppFamily, days: number): VersionsDaily {
  const fam = versions().families.find((f) => f.family === family)!;
  const minors = fam.minors.map((m) => m.minor);
  const rand = seeded(hash(`daily ${family}`));
  const today = todayIso();
  const since = addDays(today, -(RECORDED_DAYS - 1));
  const shown = Math.min(days, RECORDED_DAYS);
  // Each device group upgrades from the minor before its own once its own ships.
  const adopted = (minor: string, ago: number) => {
    const released = RELEASED[family][minor];
    if (released === undefined) return 1;
    const t = released - ago;
    return t < 0 ? 0 : 1 / (1 + Math.exp(-(t - 4) / 2.2));
  };
  return {
    family,
    since,
    days: Array.from({ length: shown }, (_, i) => {
      const ago = shown - 1 - i;
      const day = addDays(today, -ago);
      const on = new Map<string, number>();
      fam.minors.forEach((m, idx) => {
        // The group on `m` today: some share still sits on older minors.
        let left = m.devices;
        for (let j = idx; j < minors.length && left > 0; j++) {
          const a = j === minors.length - 1 ? 1 : adopted(minors[j], ago);
          const here = Math.round(left * a);
          on.set(minors[j], (on.get(minors[j]) ?? 0) + here);
          left -= here;
        }
      });
      const weekend = [0, 6].includes(new Date(`${day}T00:00:00Z`).getUTCDay());
      const activity = (weekend ? 0.52 : 0.71) + rand() * 0.06;
      return { day, minors: Object.fromEntries(minors.map((m) => [m, Math.round((on.get(m) ?? 0) * activity)])) };
    }),
  };
}

// Minimum versions: Apple, Play and F-Droid each have their own (Q59, Sam 2026-11-30).
const channelOf = (d: Device): Channel => (familyOf(d.platform) === "apple" ? "apple" : d.app_version?.endsWith("-fdroid") ? "fdroid" : "play");
const minimums: Record<Channel, { minimum: string | null; set_at: string | null; set_by: string | null }> = {
  apple: { minimum: "2.6.0", set_at: "2026-10-30T10:12:00+08:00", set_by: OPERATOR },
  play: { minimum: null, set_at: null, set_by: null },
  fdroid: { minimum: null, set_at: null, set_by: null },
};
// Share of a channel's active devices that registered in the last 7 days. iOS registers at every launch and the Mac passively;
// Android registers again after an update only from 4.2.0 on.
const REFRESHED: Record<Channel, number> = { apple: 0.996, play: 0.64, fdroid: 0.42 };
const BLOCKER: Record<Channel, string | null> = {
  apple: null,
  play: "Waits for Android 4.2.0, the first build that registers again after an update, to be the minimum",
  fdroid: "F-Droid devices have not yet refreshed their stored version",
};
const THRESHOLD = 0.95;

function minimumsOf(): MinimumsResponse {
  const devices = signedIn().filter((d) => d.app_version);
  const ago = (d: Device) => (Date.now() - Date.parse(d.last_seen_at)) / 86_400_000;
  return {
    channels: (["apple", "play", "fdroid"] as const).map((channel) => {
      const own = devices.filter((d) => channelOf(d) === channel);
      const seen14 = own.filter((d) => ago(d) <= 14).map((d) => d.app_version!);
      const active7 = own.filter((d) => ago(d) <= 7).length;
      const refreshed = Math.round(active7 * REFRESHED[channel]);
      return {
        channel,
        ...minimums[channel],
        newest_14d: seen14.sort(compareVersions).at(-1) ?? "",
        versions: counts(
          own.filter((d) => ago(d) <= 30),
          (d) => d.app_version!,
        )
          .map(([version, n]) => ({ version, active_30d: n }))
          .sort((a, b) => compareVersions(b.version, a.version)),
        refresh: { active_7d: active7, refreshed_7d: refreshed, threshold: THRESHOLD, ready: refreshed / Math.max(1, active7) >= THRESHOLD, blocker: BLOCKER[channel] },
      };
    }),
    missing_version: { sign_in: 0, register: 3, other: 1_284 },
  };
}

function preview(channel: string, minimum: string | null): MinimumPreview {
  const c = minimumsOf().channels.find((x) => x.channel === channel);
  if (!c) fail(404, "channel not found");
  const below = minimum ? c.versions.filter((v) => compareVersions(v.version.replace(/-fdroid$/, ""), minimum) < 0) : [];
  return { cut_off: below.reduce((s, v) => s + v.active_30d, 0), versions: below };
}

function save(channel: string, body: { minimum?: string | null; reason?: string }) {
  const c = minimumsOf().channels.find((x) => x.channel === channel);
  if (!c) fail(404, "channel not found");
  const minimum = body.minimum ?? null;
  if (!body.reason?.trim()) fail(422, "A reason is required.");
  if (minimum && !c.refresh.ready) fail(409, `Gate refused: ${c.refresh.blocker}.`);
  if (minimum && compareVersions(minimum, c.newest_14d.replace(/-fdroid$/, "")) > 0)
    fail(409, `The minimum cannot be above ${c.newest_14d}, the newest version seen in the last 14 days.`);
  minimums[channel as Channel] = { minimum, set_at: new Date().toISOString(), set_by: OPERATOR };
  return minimumsOf().channels.find((x) => x.channel === channel);
}

export const analyticsRoutes: Route[] = [
  ["GET", /^\/api\/analytics\/app-versions$/, () => versions()],
  [
    "GET",
    /^\/api\/analytics\/app-versions\/daily$/,
    (_, __, url) => daily((url.searchParams.get("family") as AppFamily) ?? "apple", Number(url.searchParams.get("days")) || 30),
  ],
  ["GET", /^\/api\/analytics\/app-versions\/(apple|android)\/([^/]+)$/, ([family, version]) => detail(family, version)],
  ["GET", /^\/api\/app-versions\/minimums$/, () => minimumsOf()],
  ["POST", /^\/api\/app-versions\/minimums\/(\w+)\/preview$/, ([channel], body) => preview(channel, (body as { minimum?: string | null }).minimum ?? null)],
  ["PUT", /^\/api\/app-versions\/minimums\/(\w+)$/, ([channel], body) => save(channel, body as { minimum?: string | null; reason?: string })],
];

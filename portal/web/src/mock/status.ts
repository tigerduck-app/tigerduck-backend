// Status page fixtures: /api/users/stats, the user list and the proposed
// per-version detail. Invented devices; the release history only looks real.

import { addDays, mondayOf, todayIso } from "@/lib/academic";
import { APPLE_PLATFORMS } from "@/lib/platform";
import type { FeatureKey, UserRow, UserStats, VersionDetail } from "@/types/api";
import type { Route } from "./index";
import { daysAgo, fail, hash, minutesAgo, seeded, split } from "./util";

// platform, app version ("-" for none), build ("-" for none), devices
const VERSION_ROWS = `
ios 4.2.0 140 3
ipados 4.2.0 140 1
macos 4.2.0 140 1
ios 4.1.0 134 683
ios 4.1.0 135 4
ipados 4.1.0 134 88
macos 4.1.0 134 31
watchos 4.1.0 134 52
ios 4.0.3 133 182
ipados 4.0.3 133 21
macos 4.0.3 133 6
watchos 4.0.3 133 11
ios 4.0.2 132 64
ipados 4.0.2 132 6
watchos 4.0.2 132 3
ios 4.0.1 131 38
ipados 4.0.1 131 2
macos 4.0.1 131 1
ios 4.0.0 130 21
ios 2.9.1 128 44
ipados 2.9.1 128 7
macos 2.9.1 128 3
watchos 2.9.1 128 4
ios 2.9.0 127 9
ios 2.8.2 125 12
ipados 2.8.2 125 2
ios 2.8.1 124 3
ios 2.8.0 123 2
macos 2.8.0 123 1
ios 2.7.2 121 6
watchos 2.7.2 121 1
ios 2.7.1 120 1
ios 2.7.0 119 1
ios 2.6.6 117 4
ipados 2.6.6 117 1
ios 2.6.5 116 2
ios 2.6.3 114 1
ios 2.6.0 110 1
ios 2.5.3 107 3
ipados 2.5.3 107 1
ios 2.5.1 105 1
ios 2.4.0 98 2
ios 2.3.0 92 1
ios 2.2.0 85 1
ios 2.1.4 80 2
ios 2.1.2 78 1
ios - - 3
android 2.6.1 20601 214
android 2.6.1-fdroid 20601 9
android 2.6.0 20600 61
android 2.5.2 20502 33
android 2.5.1 20501 8
android 2.5.0 20500 4
android 2.4.3 20403 12
android 2.4.2 20402 2
android 2.4.0 20400 1
android 2.3.1 20301 5
android 2.3.0 20300 2
android 2.2.0 20200 3
android 2.1.1 20101 1
android 2.0.3 20003 2
android 1.9.0 10900 1
android - - 2
wearos 2.6.1 20601 7
wearos 2.6.0 20600 2
wearos 2.5.2 20502 1
`;

const VERSIONS: UserStats["devices"]["versions"] = VERSION_ROWS.trim()
  .split("\n")
  .map((line) => {
    const [platform, version, build, devices] = line.split(" ");
    return {
      platform,
      app_version: version === "-" ? "" : version,
      app_build: build === "-" ? null : build,
      devices: Number(devices),
    };
  });

const DEVICES = VERSIONS.reduce((s, v) => s + v.devices, 0);
const DEVICE_USERS = 1402;
const FEATURE_SHARE: Record<FeatureKey, number> = {
  class_reminders: 0.86,
  bulletin_push: 0.71,
  live_activity: 0.58,
  assignment_reminders: 0.64,
  cloud_sync: 0.47,
  course_name_sync: 0.33,
};

function stats(): UserStats {
  const rand = seeded(1151);
  const today = todayIso();
  const weekly = [96, 142, 88, 61, 54, 47, 39, 52, 44, 37, 33, 41];
  const thisMonday = mondayOf(today);
  const daily = Array.from({ length: 90 }, (_, i) => {
    const day = addDays(today, i - 89);
    const weekend = [0, 6].includes(new Date(`${day}T00:00:00Z`).getUTCDay());
    // The term starts 90 days back, so use climbs in its first weeks.
    const ramp = Math.min(1, 0.55 + i / 60);
    return { day, users: Math.round((weekend ? 640 : 930) * ramp + rand() * 70) };
  });
  return {
    users: {
      total: 1618,
      new_7d: 41,
      weekly: weekly.map((users, i) => ({ week: addDays(thisMonday, (i - 11) * 7), users })),
    },
    active: { last_7d: 1104, daily },
    devices: {
      versions: VERSIONS,
      users: DEVICE_USERS,
      features: Object.fromEntries(
        Object.entries(FEATURE_SHARE).map(([k, share]) => [
          k,
          Math.round((k === "class_reminders" ? DEVICE_USERS : DEVICES) * share),
        ]),
      ) as Record<FeatureKey, number>,
      daily: Array.from({ length: 20 }, (_, i) => ({ day: daysAgo(19 - i), devices: DEVICES - (19 - i) * 6 - Math.round(rand() * 4) })),
    },
    anonymous_devices: 412,
    accounts: { signed_in: 1318, needs_sign_in: 74, failing: 10 },
    pushes: {
      channels: [
        { channel: "schedule", sent: 3912, failed: 14 },
        { channel: "course", sent: 2206, failed: 9 },
        { channel: "bulletin", sent: 1688, failed: 3 },
        { channel: "assignment", sent: 1140, failed: 6 },
        { channel: "custom", sent: 236, failed: 1 },
        { channel: "system", sent: 12, failed: 0 },
      ],
      daily: Array.from({ length: 7 }, (_, i) => ({
        day: daysAgo(6 - i),
        sent: 8200 + Math.round(rand() * 1600),
        failed: 20 + Math.round(rand() * 25),
      })),
    },
  };
}

const OS_VERSIONS: Record<string, [string, number][]> = {
  ios: [["27.1", 46], ["27.0.1", 18], ["27.0", 6], ["26.6", 14], ["26.5.1", 6], ["18.7", 7], ["18.6.2", 3]],
  ipados: [["27.1", 40], ["27.0.1", 16], ["26.6", 22], ["18.7", 12], ["17.7", 4]],
  macos: [["27.1", 52], ["27.0", 14], ["26.6", 26], ["26.5", 8]],
  watchos: [["13.1", 58], ["13.0", 21], ["12.6", 21]],
  android: [["16", 41], ["15", 33], ["14", 17], ["13", 7], ["12", 2]],
  wearos: [["6", 60], ["5", 40]],
};
const MODELS: Record<string, [string, number][]> = {
  ios: [["iPhone18,2", 14], ["iPhone18,1", 12], ["iPhone18,3", 9], ["iPhone17,3", 15], ["iPhone17,1", 10], ["iPhone16,2", 11], ["iPhone15,4", 9], ["iPhone14,7", 7], ["iPhone14,5", 6], ["iPhone13,2", 4], ["iPhone12,8", 3]],
  ipados: [["iPad16,3", 30], ["iPad14,8", 24], ["iPad13,18", 22], ["iPad12,1", 24]],
  macos: [["Mac16,1", 32], ["Mac15,3", 30], ["Mac14,2", 22], ["MacBookAir10,1", 16]],
  watchos: [["Watch7,5", 30], ["Watch7,3", 28], ["Watch6,16", 24], ["Watch6,2", 18]],
  android: [["Google Pixel 9", 16], ["Samsung SM-S9310", 14], ["Samsung SM-A5560", 13], ["Xiaomi 2312DRA50G", 10], ["ASUS ASUS_AI2401", 8], ["Google Pixel 8a", 9], ["OPPO CPH2581", 7], ["Sony XQ-EC72", 5], ["Motorola edge 50", 4]],
  wearos: [["Google Pixel Watch 3", 55], ["Samsung SM-R960", 45]],
};

const familyOf = (platform: string) => (APPLE_PLATFORMS.has(platform) ? "apple" : "android");

function versionDetail(family: string, version: string): VersionDetail {
  const rows = VERSIONS.filter((v) => familyOf(v.platform) === family && v.app_version === version);
  if (!rows.length) fail(404, "version not found");
  const rand = seeded(hash(`${family} ${version}`));
  const sum = <T,>(items: T[], key: (t: T) => string, n: (t: T) => number) => {
    const out = new Map<string, number>();
    for (const t of items) out.set(key(t), (out.get(key(t)) ?? 0) + n(t));
    return [...out];
  };
  const devices = rows.reduce((s, r) => s + r.devices, 0);
  const platforms = sum(rows, (r) => r.platform, (r) => r.devices).map(([platform, n]) => ({ platform, devices: n }));
  // Older app versions run on older systems.
  const age = version.startsWith("4.") ? 0 : 1;
  const os_versions = platforms.flatMap(({ platform, devices: n }) => {
    const list = OS_VERSIONS[platform] ?? [];
    const weights = list.map(([, w], i) => w * (age && i < 2 ? 0.35 : 1) * (0.8 + rand() * 0.4));
    return split(n, weights)
      .map((count, i) => ({ platform, os_version: list[i][0], devices: count }))
      .filter((r) => r.devices > 0);
  });
  const models = platforms
    .flatMap(({ platform, devices: n }) => {
      const list = MODELS[platform] ?? [];
      return split(n, list.map(([, w]) => w * (0.7 + rand() * 0.6))).map((count, i) => ({ model: list[i][0], devices: count }));
    })
    .filter((r) => r.devices > 0)
    .sort((a, b) => b.devices - a.devices);
  const fresh = age ? [0.08, 0.17, 0.22, 0.53] : [0.62, 0.24, 0.09, 0.05];
  const [day, week, month, older] = split(devices, fresh);
  return {
    family: family as VersionDetail["family"],
    version,
    devices,
    family_devices: VERSIONS.filter((v) => familyOf(v.platform) === family).reduce((s, v) => s + v.devices, 0),
    platforms: platforms.sort((a, b) => b.devices - a.devices),
    builds: sum(rows, (r) => r.app_build ?? "", (r) => r.devices)
      .map(([build, n]) => ({ build: build || null, devices: n }))
      .sort((a, b) => b.devices - a.devices),
    os_versions: os_versions.sort((a, b) => b.devices - a.devices),
    models,
    features: Object.fromEntries(
      Object.entries(FEATURE_SHARE).map(([k, share]) => [k, Math.round(devices * share * (age ? 0.8 : 1))]),
    ) as Record<FeatureKey, number>,
    last_seen: { day, week, month, older },
  };
}

const SURNAMES = ["王", "陳", "林", "張", "李", "黃", "吳", "劉", "蔡", "楊", "許", "鄭", "謝", "郭", "洪"];
const GIVEN = ["小明", "怡君", "志豪", "雅婷", "承恩", "品妤", "柏翰", "家瑜", "宇軒", "詠晴", "冠宇", "思妤", "子豪", "佳穎", "彥廷"];
const PLATFORM_SETS = [["ios"], ["ios"], ["ios", "watchos"], ["android"], ["ios", "ipados"], ["ios", "macos"], [], ["android", "wearos"], ["ios"]];

function users(): { items: UserRow[]; limit: number } {
  const rand = seeded(77);
  const items = Array.from({ length: 64 }, (_, i): UserRow => {
    const platforms = PLATFORM_SETS[i % PLATFORM_SETS.length];
    const device = platforms.length > 0;
    const prefix = i % 5 === 4 ? "M99" : "B99";
    return {
      id: `00000000-0000-4000-8000-${String(i + 1).padStart(12, "0")}`,
      student_id: `${prefix}0${String(10 + (i % 7)).padStart(2, "0")}${String(100 + i).padStart(3, "0")}`,
      display_name: SURNAMES[i % SURNAMES.length] + GIVEN[(i * 7) % GIVEN.length],
      created_at: minutesAgo(60 * 24 * (3 + Math.round(rand() * 80))),
      platforms,
      last_active_at: device ? minutesAgo(Math.round(rand() ** 3 * 60 * 24 * 20)) : null,
      cloud_sync: device ? rand() < 0.5 : null,
      account: !device ? null : i % 23 === 5 ? "failing" : i % 11 === 3 ? "needs_sign_in" : "signed_in",
    };
  });
  return { items, limit: 5000 };
}

export const statusRoutes: Route[] = [
  ["GET", /^\/api\/users\/stats$/, () => stats()],
  ["GET", /^\/api\/users\/stats\/versions\/([^/]+)\/([^/]+)$/, ([family, version]) => versionDetail(family, version)],
  ["GET", /^\/api\/users$/, () => users()],
];

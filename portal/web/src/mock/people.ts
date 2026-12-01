// The invented population every fixture shares: students, their signed-in
// devices and the devices with no account. App versions, Students, Devices,
// the student page and the overview all count from these, so a number on one
// page matches the list behind it. Student ids start with B990 or M990, which
// no real cohort uses; names are common placeholders.

import { minutesAgo, seeded } from "./util";

/** platform, app version ("-" for none), build ("-" for none), devices. The release history only looks real. */
export const VERSION_ROWS = `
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
android 4.1.1 40101 6
android 4.1.0 40100 168
android 4.1.0 - 41
android 4.1.0-fdroid 40100 7
android 4.1.0-fdroid - 2
android 4.0.3 - 52
android 4.0.2 - 9
android 4.0.0 - 4
android 2.6.1 - 38
android 2.6.1-fdroid - 3
android 2.6.0 - 11
android 2.5.2 - 9
android 2.5.1 - 3
android 2.4.3 - 6
android 2.4.0 - 2
android 2.3.1 - 2
android 2.2.0 - 1
android 2.0.3 - 1
android - - 2
wearos 4.1.0 40100 6
wearos 4.0.3 - 3
wearos 2.6.1 - 1
`;

export type VersionRow = { platform: string; app_version: string; app_build: string | null; devices: number };

export const VERSIONS: VersionRow[] = VERSION_ROWS.trim()
  .split("\n")
  .map((line) => {
    const [platform, version, build, devices] = line.split(" ");
    return { platform, app_version: version === "-" ? "" : version, app_build: build === "-" ? null : build, devices: Number(devices) };
  });

export type AccountState = "signed_in" | "needs_sign_in" | "failing";

export type Student = {
  /** Internal id: the only one URLs and API paths carry (Q63). */
  id: string;
  student_id: string;
  display_name: string;
  created_at: string;
  account: AccountState | null;
  class_reminders: boolean;
};

export type Device = {
  device_id: string;
  client_device_id: string;
  /** Null for a device that never signed in: bulletins only. */
  user_uuid: string | null;
  platform: string;
  device_class: string;
  model: string;
  app_version: string | null;
  app_build: string | null;
  os_version: string | null;
  server_push_enabled: boolean;
  push_token: "apns" | "fcm" | null;
  has_pts_token: boolean;
  cloud_sync_enabled: boolean | null;
  last_seen_at: string;
  created_at: string;
};

export const STUDENT_COUNT = 1618;
const WITH_DEVICES = 1402;
const ANONYMOUS = 412;

const SURNAMES = "王陳林張李黃吳劉蔡楊許鄭謝郭洪曾邱廖賴周葉蘇莊呂江何蕭羅高潘簡朱鍾彭游詹胡施沈余盧梁趙顏柯翁魏孫戴";
const GIVEN = ["小明", "怡君", "志豪", "雅婷", "承恩", "品妤", "柏翰", "家瑜", "宇軒", "詠晴", "冠宇", "思妤", "子豪", "佳穎", "彥廷", "書豪", "芷若", "俊傑", "語彤", "冠廷", "宥辰", "芊卉", "昱翔", "沛涵"];
const OS: Record<string, string[]> = {
  ios: ["27.1", "27.1", "27.0.1", "26.6", "26.5.1", "18.7"],
  ipados: ["27.1", "27.0.1", "26.6", "18.7"],
  macos: ["27.1", "27.0", "26.6"],
  watchos: ["13.1", "13.0", "12.6"],
  android: ["16", "16", "15", "14", "13"],
  wearos: ["6", "5"],
};
const MODELS: Record<string, string[]> = {
  ios: ["iPhone18,2", "iPhone18,1", "iPhone18,3", "iPhone17,3", "iPhone17,1", "iPhone16,2", "iPhone15,4", "iPhone14,7"],
  ipados: ["iPad16,3", "iPad14,8", "iPad13,18"],
  macos: ["Mac16,1", "Mac15,3", "MacBookAir10,1"],
  watchos: ["Watch7,5", "Watch7,3", "Watch6,16"],
  android: ["Google Pixel 9", "Samsung SM-S9310", "Samsung SM-A5560", "Xiaomi 2312DRA50G", "ASUS ASUS_AI2401", "OPPO CPH2581"],
  wearos: ["Google Pixel Watch 3", "Samsung SM-R960"],
};
const CLASS: Record<string, string> = { ios: "iphone", ipados: "ipad", macos: "mac", android: "android" };

const pick = <T,>(rand: () => number, list: readonly T[]) => list[Math.floor(rand() * list.length)];
const hex = (rand: () => number, n: number) => Array.from({ length: n }, () => Math.floor(rand() * 16).toString(16)).join("");
const uuid = (rand: () => number) => {
  const h = hex(rand, 32);
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-4${h.slice(13, 16)}-8${h.slice(17, 20)}-${h.slice(20)}`;
};
/** Last seen: most devices today, a long tail back to two months. */
const seenMinutes = (rand: () => number) => Math.round(rand() ** 2.5 * 60 * 24 * 60);

function buildStudents(): Student[] {
  const rand = seeded(1618);
  return Array.from({ length: STUDENT_COUNT }, (_, i) => {
    const grad = i % 6 === 5;
    const account: AccountState | null = i >= WITH_DEVICES ? null : i % 140 === 7 ? "failing" : i % 19 === 4 ? "needs_sign_in" : "signed_in";
    return {
      id: uuid(rand),
      student_id: `${grad ? "M990" : "B990"}${String(11 + (i % 4))}${String(100 + i).padStart(4, "0")}`,
      display_name: pick(rand, [...SURNAMES]) + pick(rand, GIVEN),
      created_at: minutesAgo(60 * 24 * (2 + Math.round(rand() ** 1.5 * 420))),
      account,
      class_reminders: rand() < 0.86,
    };
  });
}

function device(rand: () => number, platform: string, version: string, build: string | null, user: string | null): Device {
  const apple = !["android", "wearos"].includes(platform);
  const seen = seenMinutes(rand);
  const watch = platform === "watchos" || platform === "wearos";
  return {
    device_id: uuid(rand),
    client_device_id: `${apple ? "A" : "G"}${hex(rand, 11).toUpperCase()}`,
    user_uuid: user,
    platform,
    device_class: CLASS[platform] ?? "",
    model: pick(rand, MODELS[platform] ?? ["Unknown"]),
    app_version: version || null,
    app_build: build,
    os_version: pick(rand, OS[platform] ?? ["?"]),
    server_push_enabled: !watch && rand() > 0.08,
    push_token: watch || platform === "macos" ? null : rand() < 0.04 ? null : apple ? "apns" : "fcm",
    has_pts_token: platform === "ios" && rand() > 0.3,
    cloud_sync_enabled: user ? rand() < 0.47 : null,
    last_seen_at: minutesAgo(seen),
    created_at: minutesAgo(seen + Math.round(rand() * 60 * 24 * 200)),
  };
}

function buildDevices(students: Student[]): Device[] {
  const rand = seeded(1708);
  const primary = (p: string) => p === "ios" || p === "android";
  const rows = VERSIONS.flatMap((v) => Array.from({ length: v.devices }, () => v));
  const out: Device[] = [];
  const ownerOf = new Map<string, number[]>([["apple", []], ["android", []]]);
  let next = 0;
  // Phones first, one per student until every student with devices has one, then second phones.
  for (const v of rows.filter((r) => primary(r.platform))) {
    const s = next++ % WITH_DEVICES;
    ownerOf.get(v.platform === "ios" ? "apple" : "android")!.push(s);
    out.push(device(rand, v.platform, v.app_version, v.app_build, students[s].id));
  }
  // Tablets, Macs and watches join a student who owns a phone of the same family.
  for (const v of rows.filter((r) => !primary(r.platform))) {
    const owners = ownerOf.get(v.platform === "wearos" ? "android" : "apple")!;
    out.push(device(rand, v.platform, v.app_version, v.app_build, students[pick(rand, owners)].id));
  }
  for (let i = 0; i < ANONYMOUS; i++) {
    const android = rand() < 0.27;
    out.push(device(rand, android ? "android" : "ios", android ? pick(rand, ["4.1.0", "4.0.3", "2.6.1"]) : pick(rand, ["4.1.0", "4.0.3", "4.1.0"]), null, null));
  }
  return out.sort((a, b) => b.last_seen_at.localeCompare(a.last_seen_at));
}

let students: Student[] | null = null;
let devices: Device[] | null = null;
let byStudent: Map<string, Device[]> | null = null;

export const allStudents = () => (students ??= buildStudents());
export const allDevices = () => (devices ??= buildDevices(allStudents()));

export const studentById = (id: string) => allStudents().find((s) => s.id === id);
export const deviceById = (id: string) => allDevices().find((d) => d.device_id === id || d.client_device_id === id);

export function devicesOf(studentId: string): Device[] {
  if (!byStudent) {
    byStudent = new Map();
    for (const d of allDevices()) if (d.user_uuid) byStudent.set(d.user_uuid, [...(byStudent.get(d.user_uuid) ?? []), d]);
  }
  return byStudent.get(studentId) ?? [];
}

/** Deregistering removes devices until a reload, as the real route soft-deletes them. */
export function removeDevices(ids: ReadonlySet<string>): number {
  const before = allDevices().length;
  devices = allDevices().filter((d) => !ids.has(d.device_id));
  byStudent = null;
  return before - devices.length;
}

/** Clears the push token of apps that never signed in, as deregistering one does. */
export function clearPushTokens(ids: ReadonlySet<string>): number {
  let cleared = 0;
  devices = allDevices().map((d) => (ids.has(d.device_id) && !d.user_uuid ? (cleared++, { ...d, push_token: null }) : d));
  byStudent = null;
  return cleared;
}

/** The fixture student every walkthrough opens: several devices, a failing sync and a recent crash. */
export const DEMO_STUDENT_INDEX = 4;

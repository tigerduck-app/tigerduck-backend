// /api/devices fixtures: 10,000 invented signed-in devices, the route's own
// cap, so tables are tried at the size the real page loads. Deregistering
// removes rows until a reload.

import type { DeviceRow, DevicesPayload } from "@/types/api";
import type { Route } from "./index";
import { minutesAgo, seeded } from "./util";

const COUNT = 10_000;
const SURNAMES = "王陳林張李黃吳劉蔡楊許鄭謝郭洪曾邱廖賴周";
const GIVEN = ["小明", "怡君", "志豪", "雅婷", "承恩", "品妤", "柏翰", "家瑜", "宇軒", "詠晴", "冠宇", "思妤", "子豪", "佳穎", "彥廷", "書豪", "芷若", "俊傑"];
// platform, device class, weight, app versions newest first, OS versions
const PLATFORMS: [string, string, number, string[], string[]][] = [
  ["ios", "iphone", 62, ["4.1.0", "4.1.0", "4.1.0", "4.0.3", "4.0.2", "2.9.1", "2.8.2", "2.6.6"], ["27.1", "27.0.1", "26.6", "18.7"]],
  ["ipados", "ipad", 8, ["4.1.0", "4.0.3", "2.9.1"], ["27.1", "26.6", "18.7"]],
  ["macos", "mac", 3, ["4.1.0", "4.0.3"], ["27.1", "26.6"]],
  ["watchos", "", 4, ["4.1.0", "4.0.3"], ["13.1", "12.6"]],
  ["android", "android", 21, ["2.6.1", "2.6.1", "2.6.0", "2.5.2", "2.4.3", "2.6.1-fdroid"], ["16", "15", "14", "13"]],
  ["android", "android_tablet", 2, ["2.6.1", "2.5.2"], ["15", "14"]],
];

function pick<T>(rand: () => number, list: readonly T[]): T {
  return list[Math.floor(rand() * list.length)];
}

function build(): DeviceRow[] {
  const rand = seeded(10_000);
  const totalWeight = PLATFORMS.reduce((s, p) => s + p[2], 0);
  return Array.from({ length: COUNT }, (_, i) => {
    let roll = rand() * totalWeight;
    const [platform, deviceClass, , versions, systems] = PLATFORMS.find((p) => (roll -= p[2]) < 0) ?? PLATFORMS[0];
    // About 1.6 devices per student.
    const student = Math.floor(i / 1.6);
    const apple = platform !== "android";
    const seen = Math.round(rand() ** 4 * 60 * 24 * 60);
    const created = seen + Math.round(rand() * 60 * 24 * 90);
    const hex = (n: number) => n.toString(16).padStart(12, "0");
    const id = Array.from({ length: 32 }, () => Math.floor(rand() * 16).toString(16)).join("");
    return {
      device_id: `${id.slice(0, 8)}-${id.slice(8, 12)}-4${id.slice(13, 16)}-8${id.slice(17, 20)}-${id.slice(20)}`,
      user_id: `B990${String(student).padStart(5, "0")}`,
      user_uuid: `00000000-0000-4000-8000-${hex(student + 1)}`,
      client_device_id: `${apple ? "A" : "G"}${hex(i * 7919 + 17).toUpperCase()}`,
      student_id: `B990${String(student).padStart(5, "0")}`,
      display_name: pick(rand, [...SURNAMES]) + pick(rand, GIVEN),
      platform,
      device_class: deviceClass,
      bundle_id: apple ? "app.tigerduck.ios" : "",
      apns_env: apple ? "production" : "",
      server_push_enabled: rand() > 0.08,
      has_pts_token: apple && platform !== "macos" && rand() > 0.3,
      has_device_token: apple && platform !== "macos" && rand() > 0.05,
      has_fcm_token: !apple && rand() > 0.04,
      app_version: rand() < 0.003 ? null : pick(rand, versions),
      os_version: pick(rand, systems),
      cloud_sync_enabled: rand() < 0.47,
      last_seen_at: minutesAgo(seen),
      created_at: minutesAgo(created),
      updated_at: minutesAgo(seen),
    };
  });
}

let devices: DeviceRow[] | null = null;
const all = () => (devices ??= build());

function list(url: URL): DevicesPayload {
  const limit = Math.min(10_000, Math.max(1, Number(url.searchParams.get("limit") ?? 200)));
  const offset = Math.max(0, Number(url.searchParams.get("offset") ?? 0));
  const s = (url.searchParams.get("search") ?? "").trim().toLowerCase();
  // As the route: newest update first, a search across ids and names.
  const found = all()
    .filter(
      (d) =>
        !s ||
        d.client_device_id.toLowerCase().includes(s) ||
        d.student_id?.toLowerCase().includes(s) ||
        d.display_name?.toLowerCase().includes(s) ||
        d.device_id.includes(s),
    )
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at) || a.device_id.localeCompare(b.device_id));
  return { items: found.slice(offset, offset + limit), total: found.length };
}

function deregister(body: unknown) {
  const ids = new Set((body as { device_ids?: string[] } | null)?.device_ids ?? []);
  const before = all().length;
  devices = all().filter((d) => !ids.has(d.device_id));
  return { deleted: before - devices.length };
}

export const deviceRoutes: Route[] = [
  ["GET", /^\/api\/devices$/, (_, __, url) => list(url)],
  ["POST", /^\/api\/devices\/deregister$/, (_, body) => deregister(body)],
];

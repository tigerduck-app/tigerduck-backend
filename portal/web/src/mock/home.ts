// The App > Home page's fixtures: greetings and the default icon order. They
// picture a time after Apple 4.2.0 and Android 2.7.0 ship the feature, with
// Apple 4.3.0 in TestFlight carrying a new icon; Status shows today's versions.

import type { AppHome, Greeting } from "@/types/api";
import type { Route } from "./index";
import { fail, OPERATOR } from "./util";

const at = "2026-11-28T14:20:00+08:00";
const g = (id: number, enabled: boolean, start: string, end: string, weekdays: number[], weight: number, zh: string, en: string): Greeting => ({
  id,
  enabled,
  start,
  end,
  weekdays,
  weight,
  text_zh: zh,
  text_en: en,
  updated_at: at,
  updated_by: OPERATOR,
});
const WEEKDAYS = [1, 2, 3, 4, 5];

let greetings: Greeting[] = [
  g(1, true, "07:00", "10:00", WEEKDAYS, 3, "早安，今天也加油", "Morning, you've got this"),
  g(2, true, "05:00", "12:00", [], 1, "早安", "Good morning"),
  g(3, true, "11:30", "13:30", WEEKDAYS, 2, "吃午餐了嗎？", "Had lunch yet?"),
  g(4, true, "12:00", "18:00", [], 1, "午安", "Good afternoon"),
  g(5, true, "09:00", "21:00", [6, 7], 2, "週末愉快", "Happy weekend"),
  g(6, true, "23:00", "02:00", [], 1, "晚安，早點休息", "Good night, rest well"),
  g(7, true, "02:00", "05:00", [], 1, "還不睡？", "Still up?"),
  g(8, false, "00:00", "00:00", [], 1, "期末加油！", "Good luck with finals!"),
];
let nextId = 9;
let iconOrder = ["TigerDuckLunarNewYear", "TigerDuckChristmas", "Naihu"];
let updated = { updated_at: at, updated_by: OPERATOR };

const APPLE_ICONS = ["Naihu", "TigerDuck", "TigerDuckChristmas"];
const VERSIONS: AppHome["versions"] = [
  { family: "apple", app_version: "4.3.0", devices: 4, icons: [...APPLE_ICONS, "TigerDuckLunarNewYear"] },
  { family: "apple", app_version: "4.2.1", devices: 1046, icons: APPLE_ICONS },
  { family: "apple", app_version: "4.2.0", devices: 138, icons: APPLE_ICONS },
  { family: "apple", app_version: "4.1.0", devices: 214, icons: [] },
  { family: "apple", app_version: "4.0.3", devices: 41, icons: [] },
  { family: "apple", app_version: "2.9.1", devices: 13, icons: [] },
  { family: "android", app_version: "2.7.0", devices: 231, icons: ["Naihu", "TigerDuck"] },
  { family: "android", app_version: "2.6.1", devices: 87, icons: [] },
  { family: "android", app_version: "2.5.2", devices: 11, icons: [] },
];

const HHMM = /^([01][0-9]|2[0-3]):[0-5][0-9]$/;

function parse(body: Partial<Greeting>): Omit<Greeting, "id" | "updated_at" | "updated_by"> {
  const zh = body.text_zh?.trim() ?? "";
  const en = body.text_en?.trim() ?? "";
  if (!HHMM.test(body.start ?? "") || !HHMM.test(body.end ?? "")) fail(422, "start and end must be HH:MM");
  if (!zh || !en) fail(422, "text_zh and text_en are required");
  if (!Number.isInteger(body.weight) || body.weight! < 1 || body.weight! > 100) fail(422, "weight must be 1 to 100");
  return {
    enabled: body.enabled ?? true,
    start: body.start!,
    end: body.end!,
    weekdays: [...new Set(body.weekdays ?? [])].filter((d) => d >= 1 && d <= 7).sort(),
    weight: body.weight!,
    text_zh: zh,
    text_en: en,
  };
}

const stamp = () => (updated = { updated_at: new Date().toISOString(), updated_by: OPERATOR });

function home(): AppHome {
  return { greetings, icon_order: iconOrder, versions: VERSIONS, min_versions: { apple: "4.2.0", android: "2.7.0" }, ...updated };
}

export const homeRoutes: Route[] = [
  ["GET", /^\/api\/app-home$/, () => home()],
  [
    "POST",
    /^\/api\/app-home\/greetings$/,
    (_, body) => {
      const created = { ...parse(body as Partial<Greeting>), id: nextId++, ...stamp() };
      greetings = [...greetings, created];
      return created;
    },
  ],
  [
    "PUT",
    /^\/api\/app-home\/greetings\/(\d+)$/,
    ([id], body) => {
      if (!greetings.some((x) => x.id === Number(id))) fail(404, "greeting not found");
      const next = { ...parse(body as Partial<Greeting>), id: Number(id), ...stamp() };
      greetings = greetings.map((x) => (x.id === next.id ? next : x));
      return next;
    },
  ],
  [
    "DELETE",
    /^\/api\/app-home\/greetings\/(\d+)$/,
    ([id]) => {
      greetings = greetings.filter((x) => x.id !== Number(id));
      stamp();
      return { deleted: Number(id) };
    },
  ],
  [
    "PUT",
    /^\/api\/app-home\/icon-order$/,
    (_, body) => {
      const order = (body as { order?: unknown }).order;
      const known = new Set(VERSIONS.flatMap((v) => v.icons));
      if (!Array.isArray(order) || order.some((n) => typeof n !== "string" || !known.has(n))) fail(422, "order must list known icons");
      iconOrder = [...new Set(order as string[])];
      stamp();
      return { icon_order: iconOrder };
    },
  ],
];

// The Home page's fixtures: greeting rules and the default icon order. Device
// counts come from the shared population, so they match App versions. Apple
// 4.2.0 and Android 4.1.1 are the first releases that read these settings and
// report the icons they ship.

import { compareVersions, familyOf } from "@/lib/version";
import type { AppFamily, AppHome, AppVersion, Greeting, GreetingBody } from "@/pages/home/types";
import { VERSIONS } from "./people";
import { fail, OPERATOR, type Route } from "./util";

const AT = "2026-11-28T14:20:00+08:00";
const FLOORS: Record<AppFamily, string> = { apple: "4.2.0", android: "4.1.1" };
const WEEKDAYS = [1, 2, 3, 4, 5];

type Seed = [enabled: boolean, start: string, end: string, weekdays: number[], dates: [string, string] | null, weight: number, zh: string, en: string, app?: [AppFamily, string | null]];
const SEEDS: Seed[] = [
  [true, "07:00", "10:00", WEEKDAYS, null, 3, "早安，今天也加油", "Morning, you've got this"],
  [true, "05:00", "12:00", [], null, 1, "早安", "Good morning"],
  [true, "11:30", "13:30", WEEKDAYS, null, 2, "吃午餐了嗎？", "Had lunch yet?"],
  [true, "12:00", "18:00", [], null, 1, "午安", "Good afternoon"],
  [true, "09:00", "21:00", [6, 7], null, 2, "週末愉快", "Happy weekend"],
  [true, "23:00", "02:00", [], null, 1, "晚安，早點休息", "Good night, rest well"],
  [true, "02:00", "05:00", [], null, 1, "還不睡？", "Still up?"],
  [true, "00:00", "00:00", [], ["2026-12-24", "2026-12-25"], 5, "聖誕快樂", "Merry Christmas", ["apple", "4.2.0"]],
  [true, "00:00", "00:00", [], ["2027-01-01", "2027-01-01"], 10, "新年快樂", "Happy New Year"],
  [true, "00:00", "00:00", WEEKDAYS, ["2027-01-04", "2027-01-08"], 4, "期末加油！", "Good luck with finals!"],
  [false, "00:00", "00:00", [], ["2026-09-07", "2026-09-13"], 3, "開學第一週，加油", "First week of term, you've got this"],
];

let greetings: Greeting[] = SEEDS.map(([enabled, start, end, weekdays, dates, weight, zh, en, app], i) => ({
  id: i + 1,
  enabled,
  start,
  end,
  weekdays,
  date_from: dates?.[0] ?? null,
  date_to: dates?.[1] ?? null,
  family: app?.[0] ?? null,
  min_version: app?.[1] ?? null,
  weight,
  text_zh: zh,
  text_en: en,
  updated_at: AT,
  updated_by: OPERATOR,
}));
let nextId = greetings.length + 1;
let iconOrder = ["TigerDuckChristmas", "TigerDuck"];
let updated = { updated_at: AT, updated_by: OPERATOR };

const atLeast = (v: string, floor: string) => compareVersions(v, floor) >= 0;
const ICONS: Record<AppFamily, string[]> = {
  apple: ["TigerDuck", "Naihu", "TigerDuckChristmas"],
  android: ["TigerDuck", "Naihu"],
};

function versions(): AppVersion[] {
  const out = new Map<string, AppVersion>();
  for (const row of VERSIONS) {
    if (!row.app_version) continue;
    const family = familyOf(row.platform);
    const key = `${family} ${row.app_version}`;
    const v = out.get(key) ?? {
      family,
      app_version: row.app_version,
      platforms: {},
      icons: atLeast(row.app_version, FLOORS[family]) ? ICONS[family] : null,
    };
    v.platforms[row.platform] = (v.platforms[row.platform] ?? 0) + row.devices;
    out.set(key, v);
  }
  return [...out.values()];
}

const HHMM = /^([01]\d|2[0-3]):[0-5]\d$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const VERSION = /^\d+\.\d+(\.\d+)?$/;

function parse(raw: unknown): GreetingBody {
  const b = (raw ?? {}) as Partial<GreetingBody>;
  const zh = b.text_zh?.trim() ?? "";
  const en = b.text_en?.trim() ?? "";
  if (!HHMM.test(b.start ?? "") || !HHMM.test(b.end ?? "")) fail(422, "start and end must be HH:MM");
  if (!zh || !en) fail(422, "text_zh and text_en are required");
  if (zh.length > 24 || en.length > 48) fail(422, "text_zh is at most 24 characters and text_en at most 48");
  if (/[{}<>]/.test(zh + en)) fail(422, "greetings are plain text");
  if (!Number.isInteger(b.weight) || b.weight! < 1 || b.weight! > 100) fail(422, "weight must be 1 to 100");
  const from = b.date_from || null;
  const to = b.date_to || null;
  if ((from && !DAY.test(from)) || (to && !DAY.test(to))) fail(422, "dates must be YYYY-MM-DD");
  if (from && to && from > to) fail(422, "date_from must not be after date_to");
  const family = b.family ?? null;
  if (family !== null && family !== "apple" && family !== "android") fail(422, "family must be apple, android or null");
  const min = b.min_version || null;
  if (min && (!family || !VERSION.test(min))) fail(422, "min_version needs a family and a version like 4.2.0");
  return {
    enabled: b.enabled ?? true,
    start: b.start!,
    end: b.end!,
    weekdays: [...new Set(b.weekdays ?? [])].filter((d) => d >= 1 && d <= 7).sort(),
    date_from: from,
    date_to: to,
    family,
    min_version: min,
    weight: b.weight!,
    text_zh: zh,
    text_en: en,
  };
}

const stamp = () => (updated = { updated_at: new Date().toISOString(), updated_by: OPERATOR });

let snow = false;

const home = (): AppHome => ({ greetings, icon_order: iconOrder, snow, floors: FLOORS, versions: versions(), ...updated });

export const homeRoutes: Route[] = [
  ["GET", /^\/api\/app-home$/, () => home()],
  [
    "POST",
    /^\/api\/app-home\/greetings$/,
    (_, body) => {
      const created: Greeting = { ...parse(body), id: nextId++, ...stamp() };
      greetings = [...greetings, created];
      return created;
    },
  ],
  [
    "PUT",
    /^\/api\/app-home\/greetings\/(\d+)$/,
    ([id], body) => {
      if (!greetings.some((x) => x.id === Number(id))) fail(404, "greeting not found");
      const next: Greeting = { ...parse(body), id: Number(id), ...stamp() };
      greetings = greetings.map((x) => (x.id === next.id ? next : x));
      return next;
    },
  ],
  [
    "DELETE",
    /^\/api\/app-home\/greetings\/(\d+)$/,
    ([id]) => {
      if (!greetings.some((x) => x.id === Number(id))) fail(404, "greeting not found");
      greetings = greetings.filter((x) => x.id !== Number(id));
      stamp();
      return { deleted: Number(id) };
    },
  ],
  [
    "PUT",
    /^\/api\/app-home\/icon-order$/,
    (_, body) => {
      const { order, expected_updated_at } = (body ?? {}) as { order?: unknown; expected_updated_at?: string };
      const known = new Set(Object.values(ICONS).flat());
      if (!Array.isArray(order) || order.length > 10 || order.some((n) => typeof n !== "string" || !known.has(n)))
        fail(422, "order must list icons a version ships");
      if (expected_updated_at && expected_updated_at !== updated.updated_at) fail(409, "the order changed since it was loaded");
      iconOrder = [...new Set(order as string[])];
      stamp();
      return home();
    },
  ],
  [
    "PUT",
    /^\/api\/app-home\/snow$/,
    (_, body) => {
      const next = (body as { snow?: unknown } | undefined)?.snow;
      if (typeof next !== "boolean") fail(422, "snow must be true or false");
      snow = next;
      stamp();
      return home();
    },
  ],
];

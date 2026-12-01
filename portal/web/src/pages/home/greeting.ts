// What a phone shows at a moment (docs/portal/PORTAL-REQUIREMENTS.md Q38, Q62): the rules
// that match, one drawn by weight and kept for that day while the same rules
// match, or the app's built-in greeting. The apps implement the same steps.

import { addDays, isoWeekday } from "@/lib/academic";
import type { AppFamily, Greeting } from "./types";
import { compareVersions } from "@/lib/version";

export type Lang = "zh" | "en" | "other";
export type Moment = { date: string; time: string };
export type App = { family: AppFamily; version: string };

const minutes = (hhmm: string) => Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3, 5));

/** The day the rule's window began, which its weekdays and dates are checked on; null when the time is outside it. */
export function windowDay(rule: Pick<Greeting, "start" | "end">, m: Moment): string | null {
  const s = minutes(rule.start);
  const e = minutes(rule.end);
  const t = minutes(m.time);
  if (s === e) return m.date;
  if (s < e) return t >= s && t < e ? m.date : null;
  if (t >= s) return m.date;
  return t < e ? addDays(m.date, -1) : null;
}

export function matches(rule: Greeting, m: Moment, app: App): boolean {
  const day = windowDay(rule, m);
  if (!rule.enabled || !day) return false;
  if (rule.weekdays.length && !rule.weekdays.includes(isoWeekday(day))) return false;
  if ((rule.date_from && day < rule.date_from) || (rule.date_to && day > rule.date_to)) return false;
  if (rule.family && rule.family !== app.family) return false;
  return !rule.min_version || compareVersions(app.version, rule.min_version) >= 0;
}

/** The app's own greeting: Date.greetingText() in the iOS app, by the Taipei hour. */
export function builtIn(time: string, lang: "zh" | "en"): string {
  const h = Number(time.slice(0, 2));
  const [zh, en] = h >= 5 && h < 12 ? ["早安", "Good morning"] : h >= 12 && h < 18 ? ["午安", "Good afternoon"] : ["晚安", "Good evening"];
  return lang === "zh" ? zh : en;
}

/** FNV-1a, so the same device, day and rules always draw the same one. */
function hash(s: string): number {
  let h = 0x811c9dc5;
  for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 0x01000193) >>> 0;
  return h;
}

export type Outcome =
  | { kind: "rule"; rule: Greeting; text: string; chances: { rule: Greeting; share: number }[] }
  | { kind: "builtin"; reason: "too_old" | "language" | "no_match"; text: string; chances: { rule: Greeting; share: number }[] };

export function resolve(rules: readonly Greeting[], m: Moment, app: App, lang: Lang, floor: string, device: string): Outcome {
  const fallback = builtIn(m.time, lang === "zh" ? "zh" : "en");
  if (compareVersions(app.version, floor) < 0) return { kind: "builtin", reason: "too_old", text: fallback, chances: [] };
  const found = rules.filter((r) => matches(r, m, app));
  const total = found.reduce((s, r) => s + r.weight, 0);
  const chances = found.map((rule) => ({ rule, share: rule.weight / total }));
  if (lang === "other") return { kind: "builtin", reason: "language", text: fallback, chances };
  if (!found.length) return { kind: "builtin", reason: "no_match", text: fallback, chances };
  const ids = found.map((r) => r.id).sort((a, b) => a - b);
  const day = found.map((r) => windowDay(r, m)!).sort()[0];
  let roll = hash(`${device}|${day}|${ids.join(",")}`) % total;
  const rule = found.find((r) => (roll -= r.weight) < 0)!;
  return { kind: "rule", rule, text: lang === "zh" ? rule.text_zh : rule.text_en, chances };
}

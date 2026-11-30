import { rangeText, WEEKDAYS } from "@/lib/academic";
import { compareVersions } from "@/lib/version";
import type { AppFamily, AppVersion, Greeting } from "./types";

export const FAMILY: Record<AppFamily, string> = { apple: "Apple", android: "Android" };

export function daysText(days: readonly number[]): string {
  const key = [...days].sort().join("");
  if (!key || key === "1234567") return "Every day";
  if (key === "12345") return "Mon–Fri";
  if (key === "67") return "Sat–Sun";
  return [...days].sort().map((d) => WEEKDAYS[d]).join(", ");
}

export const timeText = (g: Pick<Greeting, "start" | "end">) => (g.start === g.end ? "All day" : `${g.start}–${g.end}`);

export const datesText = (g: Pick<Greeting, "date_from" | "date_to">) =>
  g.date_from && g.date_to ? rangeText(g.date_from, g.date_to) : g.date_from ? `From ${rangeText(g.date_from, g.date_from)}` : g.date_to ? `Until ${rangeText(g.date_to, g.date_to)}` : null;

export const appText = (g: Pick<Greeting, "family" | "min_version">) =>
  g.family ? `${FAMILY[g.family]}${g.min_version ? ` ${g.min_version}+` : ""}` : null;

/** A family's versions, newest first. */
export const versionsOf = (versions: readonly AppVersion[], family: AppFamily) =>
  versions.filter((v) => v.family === family).sort((a, b) => compareVersions(b.app_version, a.app_version) || b.app_version.localeCompare(a.app_version));

export const deviceCount = (v: AppVersion, platforms?: readonly string[]) =>
  Object.entries(v.platforms).reduce((s, [p, n]) => s + (!platforms || platforms.includes(p) ? n : 0), 0);

export const num = (n: number) => n.toLocaleString("en-US");

/** Taipei's date and minute now. */
export function taipeiNow(): { date: string; time: string } {
  const d = new Date();
  return {
    date: d.toLocaleDateString("en-CA", { timeZone: "Asia/Taipei" }),
    time: d.toLocaleTimeString("en-GB", { timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit" }),
  };
}

export const HOME_KEY = ["app-home"];

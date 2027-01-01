// GET /api/app-home and its writes: what the apps' Home tab reads. New in phase 2.

export type { AppFamily } from "@/lib/version";
import type { AppFamily } from "@/lib/version";

/** One greeting rule. Times are Taipei's "HH:MM"; dates are Taipei days, both ends included. */
export type Greeting = {
  id: number;
  enabled: boolean;
  /** `end` before `start` runs past midnight; equal means the whole day. */
  start: string;
  end: string;
  /** ISO weekdays, 1 (Monday) to 7 (Sunday); empty for every day. */
  weekdays: number[];
  date_from: string | null;
  date_to: string | null;
  /** Null for every app, Windows and Linux too. */
  family: AppFamily | null;
  /** Only with `family`: the oldest version of that app that shows the rule. */
  min_version: string | null;
  /** Among the rules that match a moment, each is drawn in proportion to its weight. */
  weight: number;
  text_zh: string;
  text_en: string;
  updated_at: string;
  updated_by: string;
};

export type GreetingBody = Omit<Greeting, "id" | "updated_at" | "updated_by">;

/** Signed-in devices on one app version, by platform, with the icons that version reports shipping. */
export type AppVersion = {
  family: AppFamily;
  app_version: string;
  platforms: Record<string, number>;
  /** Null for a version that does not report its icons: one older than `floors`. */
  icons: string[] | null;
};

export type AppHome = {
  greetings: Greeting[];
  /** Asset names, first choice first; a device on the Default option shows the first one its build ships. */
  icon_order: string[];
  /** Whether the apps' Home tab snows. */
  snow: boolean;
  /** The first release of each app that reads this page's settings. */
  floors: Record<AppFamily, string>;
  versions: AppVersion[];
  updated_at: string;
  updated_by: string;
};

/** The fields a save sends: the rule without what the server stamps. */
export const bodyOf = ({ id: _id, updated_at: _at, updated_by: _by, ...body }: Greeting): GreetingBody => body;

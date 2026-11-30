// The seven status lights (Q39, Q54): each one's name, the page that fixes it,
// its group, and how its history reads.

import type { Tone } from "@/components/page";
import { cn } from "@/lib/cn";
import { ago, monthDay } from "@/lib/format";
import type { Point } from "@/pages/status/charts";
import { num } from "@/pages/status/format";
import type { Light, LightKey, LightState } from "./types";

export type Group = "Services" | "Content" | "Infrastructure";
export const GROUPS: Group[] = ["Services", "Content", "Infrastructure"];

type Def = { title: string; short: string; to: string; group: Group; unit?: (v: number) => string; daily?: boolean };

export const LIGHTS: Record<LightKey, Def> = {
  backend: { title: "Backend and jobs", short: "Backend", to: "/stack", group: "Services" },
  moodle_queue: { title: "Moodle sync queue", short: "Moodle queue", to: "/moodle", group: "Services", unit: (v) => `${v} min` },
  push: { title: "Push, last 24 h", short: "Push", to: "/analytics/push", group: "Services", unit: (v) => `${num(v)} accepted` },
  school: { title: "School servers", short: "School servers", to: "/analytics/sync", group: "Services", unit: (v) => `${v}%` },
  reviews: { title: "Announcements to review", short: "To review", to: "/course-announcements", group: "Content", unit: (v) => `${num(v)} waiting`, daily: true },
  backup: { title: "Last backup", short: "Backup", to: "/backup", group: "Infrastructure" },
  tls: { title: "TLS pin expiry", short: "TLS pins", to: "/tls-pins", group: "Infrastructure" },
};

export const STATE: Record<LightState, { word: string; tone: Tone; dot: string; text: string }> = {
  ok: { word: "OK", tone: "success", dot: "bg-dot-ok", text: "" },
  warn: { word: "Attention", tone: "warning", dot: "bg-dot-warn", text: "text-badge-warning-fg" },
  bad: { word: "Problem", tone: "danger", dot: "bg-dot-bad", text: "text-badge-danger-fg" },
  no_data: { word: "No data", tone: "neutral", dot: "bg-dot-off", text: "text-ink-3" },
  stale: { word: "Stale", tone: "neutral", dot: "border-2 border-dot-off bg-transparent", text: "text-ink-3" },
  unknown: { word: "Unknown", tone: "neutral", dot: "border-2 border-dashed border-dot-off bg-transparent", text: "text-ink-3" },
};

export const isAlert = (l: Light) => l.state === "warn" || l.state === "bad";
export const valueOf = (l: Light) => l.value ?? STATE[l.state].word;
/** The line under a value: the detail, or why there is none. */
export const lineOf = (l: Light) => (l.state === "unknown" ? l.error : l.state === "no_data" ? null : l.detail);
export const whenOf = (l: Light) => (l.as_of && l.state !== "no_data" ? ago(l.as_of) : null);

export const pointsOf = (l: Light): Point[] =>
  (l.history ?? []).map((p) => ({
    label: LIGHTS[l.key].daily ? monthDay(p.at) : new Date(p.at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }),
    value: p.value,
  }));

/** The dot carries color only, so a hidden word goes with it. */
export function StateDot({ state, className }: { state: LightState; className?: string }) {
  return (
    <>
      <span aria-hidden="true" className={cn("size-2.5 shrink-0 rounded-full", STATE[state].dot, className)} />
      <span className="sr-only">{STATE[state].word}:</span>
    </>
  );
}

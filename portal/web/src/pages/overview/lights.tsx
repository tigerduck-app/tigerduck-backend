// The seven status lights (Q39, Q54): each one's name, the page that fixes it,
// and how its state reads.

import { cn } from "@/lib/cn";
import { ago } from "@/lib/format";
import type { Light, LightKey, LightState } from "./types";

export const LIGHTS: Record<LightKey, { title: string; to: string }> = {
  backend: { title: "Backend and jobs", to: "/stack" },
  moodle_queue: { title: "Moodle sync queue", to: "/moodle" },
  push: { title: "Push, last 24 h", to: "/analytics/push" },
  school: { title: "School servers", to: "/analytics/sync" },
  reviews: { title: "Announcements to review", to: "/course-announcements" },
  backup: { title: "Last backup", to: "/backup" },
  tls: { title: "TLS pin expiry", to: "/tls-pins" },
};

export const STATE: Record<LightState, { word: string; dot: string; text: string }> = {
  ok: { word: "OK", dot: "bg-dot-ok", text: "" },
  warn: { word: "Attention", dot: "bg-dot-warn", text: "text-badge-warning-fg" },
  bad: { word: "Problem", dot: "bg-dot-bad", text: "text-badge-danger-fg" },
  no_data: { word: "No data", dot: "bg-dot-off", text: "text-ink-3" },
  stale: { word: "Stale", dot: "border-2 border-dot-off bg-transparent", text: "text-ink-3" },
  unknown: { word: "Unknown", dot: "border-2 border-dashed border-dot-off bg-transparent", text: "text-ink-3" },
};

export const isAlert = (l: Light) => l.state === "warn" || l.state === "bad";
export const valueOf = (l: Light) => l.value ?? STATE[l.state].word;
/** The line under a value: the detail, or why there is none. */
export const lineOf = (l: Light) => (l.state === "unknown" ? l.error : l.state === "no_data" ? null : l.detail);
export const whenOf = (l: Light) => (l.as_of && l.state !== "no_data" ? ago(l.as_of) : null);

/** The dot carries color only, so a hidden word goes with it. */
export function StateDot({ state, className }: { state: LightState; className?: string }) {
  return (
    <>
      <span aria-hidden="true" className={cn("size-2.5 shrink-0 rounded-full", STATE[state].dot, className)} />
      <span className="sr-only">{STATE[state].word}:</span>
    </>
  );
}

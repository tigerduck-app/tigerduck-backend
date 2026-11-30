// Links fixtures (/api/links): the redirects the apps follow and their checks.
// Targets are example hosts; one link fails its check so the alert shows.

import type { LinkRow, LinkTestResult } from "@/types/api";
import { fail, minutesAgo, OPERATOR, type Route } from "./util";

const NAME = /^[a-z0-9-]{1,64}$/;

const link = (name: string, target_url: string, expectations: Record<string, unknown>[], ok: boolean, detail: string): LinkRow => ({
  name,
  target_url,
  enabled: true,
  expectations,
  check_interval_minutes: 60,
  last_check_at: minutesAgo(23),
  last_check_ok: ok,
  last_check_detail: detail,
  alert_state: ok ? "ok" : "failing",
  updated_at: minutesAgo(60 * 24 * 12),
  updated_by: OPERATOR,
});

let links: LinkRow[] = [
  link(
    "ntust-calendar",
    "https://academic.example.edu/p/calendar.php",
    [
      { type: "status", equals: 200 },
      { type: "final_host", in: ["academic.example.edu"] },
      { type: "href_suffix_count", suffix: ".ics", min: 1 },
    ],
    true,
    "200 · 3 links ending .ics",
  ),
  link("course-search", "https://courses.example.edu/query", [{ type: "status", equals: 200 }], true, "200"),
  link(
    "dorm-guide",
    "https://housing.example.edu/guide",
    [
      { type: "status", equals: 200 },
      { type: "contains", text: "宿舍" },
    ],
    false,
    "404 Not Found",
  ),
  { ...link("moodle-help", "https://moodle.example.edu/help", [{ type: "status", equals: 200 }], true, "200"), enabled: false },
];

const find = (name: string) => links.find((l) => l.name === name) ?? fail(404, "link not found");
const save = (next: LinkRow) => {
  links = [...links.filter((l) => l.name !== next.name), next].sort((a, b) => a.name.localeCompare(b.name));
  return next;
};

function target(url: unknown): string {
  if (typeof url !== "string" || !/^https:\/\/[^/\s]+/.test(url)) fail(422, "invalid target: must be an https URL");
  return url as string;
}

export const linkRoutes: Route[] = [
  ["GET", /^\/api\/links$/, () => ({ links: [...links].sort((a, b) => a.name.localeCompare(b.name)) })],
  [
    "POST",
    /^\/api\/links$/,
    (_, body) => {
      const b = body as Partial<LinkRow>;
      if (!NAME.test(b.name ?? "")) fail(422, "name must be lowercase letters, digits and dashes");
      if (links.some((l) => l.name === b.name)) fail(409, "a link with this name exists");
      return save({
        ...link(b.name!, target(b.target_url), b.expectations ?? [], true, ""),
        enabled: b.enabled ?? true,
        check_interval_minutes: b.check_interval_minutes ?? 60,
        last_check_at: null,
        last_check_ok: null,
        last_check_detail: null,
        updated_at: new Date().toISOString(),
      });
    },
  ],
  [
    "PATCH",
    /^\/api\/links\/([a-z0-9-]+)$/,
    ([name], body) => {
      const b = body as Partial<LinkRow>;
      const old = find(name);
      return save({
        ...old,
        ...b,
        target_url: b.target_url === undefined ? old.target_url : target(b.target_url),
        name: old.name,
        updated_at: new Date().toISOString(),
        updated_by: OPERATOR,
      });
    },
  ],
  [
    "POST",
    /^\/api\/links\/([a-z0-9-]+)\/test$/,
    ([name]): LinkTestResult => {
      const old = find(name);
      const ok = old.name !== "dorm-guide";
      const detail = ok ? "200" : "404 Not Found";
      save({ ...old, last_check_at: new Date().toISOString(), last_check_ok: ok, last_check_detail: detail, alert_state: ok ? "ok" : "failing" });
      return { ok, detail };
    },
  ],
];

// Mock mode's backend: `api()` hands every /api call here when Vite runs with
// `--mode mock`, so the portal works with no server. A path no fixture
// answers fails with 404, which the page shows as its load error.

import { ApiError, type RequestInitJson } from "@/lib/api";
import type { BackendVersion } from "@/types/api";
import type { Route } from "./util";

const LATENCY_MS = 150;

const shellRoutes: Route[] = [
  ["GET", /^\/api\/version$/, (): BackendVersion => ({ ok: true, version: "4.8.0", api_base_path: "/v4" })],
];

// Every fixture module here is loaded; each export named `...Routes` joins the table. The first match wins.
const modules = import.meta.glob<Record<string, unknown>>(["./*.ts", "!./index.ts", "!./util.ts"], { eager: true });
const ROUTES: Route[] = [
  ...shellRoutes,
  ...Object.values(modules).flatMap((m) =>
    Object.entries(m).flatMap(([name, value]) => (name.endsWith("Routes") ? (value as Route[]) : [])),
  ),
];

export async function mockApi<T>(path: string, init: RequestInitJson = {}): Promise<T> {
  const url = new URL(path, "http://mock.invalid");
  const method = (init.method ?? "GET").toUpperCase();
  await new Promise((resolve) => setTimeout(resolve, LATENCY_MS));
  for (const [m, pattern, handle] of ROUTES) {
    const match = m === method ? url.pathname.match(pattern) : null;
    if (match) return structuredClone(handle(match.slice(1).map(decodeURIComponent), init.json, url)) as T;
  }
  throw new ApiError(404, `Not in the mock: ${method} ${url.pathname}`, null);
}

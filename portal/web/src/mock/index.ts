// Mock mode's backend: `api()` hands every /api call here when Vite runs with
// `--mode mock`, so the portal works with no server. A path no fixture
// answers fails with 404, which the page shows as its load error.

import { ApiError, type RequestInitJson } from "@/lib/api";
import type { BackendVersion, EnvInfo, StatusPayload } from "@/types/api";
import { OPERATOR } from "./util";

import type { Route } from "./util";

const LATENCY_MS = 150;

const env: EnvInfo = {
  env: "mock",
  apns_env: "production",
  log_level: "info",
  llm_base_url: "http://llm.invalid",
  skip_llm_probe: true,
  backend_public_url: "https://api.example.app",
  portal_public_url: "https://portal.example.app",
  host_lan_ips: [],
  fcm_config: { state: "ok", project_id: "tigerduck-mock" },
  apns_config: { state: "ok", apns_env: "production" },
  access: { email: OPERATOR, logout_url: "#" },
};

const CONTAINERS = ["backend", "portal", "postgres", "worker", "scheduler", "llm"];

const shellRoutes: Route[] = [
  ["GET", /^\/api\/env$/, () => env],
  ["GET", /^\/api\/version$/, (): BackendVersion => ({ ok: true, version: "4.8.0", api_base_path: "/v4" })],
  [
    "GET",
    /^\/api\/status$/,
    (): Partial<StatusPayload> => ({
      containers: CONTAINERS.map((name) => ({ name, state: "running", health: "healthy" })),
    }),
  ],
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

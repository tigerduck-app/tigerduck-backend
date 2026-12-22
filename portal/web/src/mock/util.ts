// Helpers the mock fixtures share. Every number comes from a fixed seed, so a
// reload and every screenshot show the same data.

import { ApiError } from "@/lib/api";
import { addDays, todayIso } from "@/lib/academic";

/** One fixture route: a method, a path pattern whose groups become `params`, and its handler. */
export type Route = [method: string, pattern: RegExp, handle: (params: string[], body: unknown, url: URL) => unknown];

export function seeded(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export const hash = (s: string) => [...s].reduce((h, c) => (Math.imul(h, 31) + c.charCodeAt(0)) >>> 0, 7);

/** `total` cut in proportion to `weights`, in whole numbers that add up to it. */
export function split(total: number, weights: readonly number[]): number[] {
  const sum = weights.reduce((s, w) => s + w, 0) || 1;
  const exact = weights.map((w) => (w / sum) * total);
  const out = exact.map(Math.floor);
  const order = exact.map((v, i) => [v - Math.floor(v), i] as const).sort((a, b) => b[0] - a[0]);
  for (let k = 0; k < total - out.reduce((s, v) => s + v, 0); k++) out[order[k % order.length][1]]++;
  return out;
}

/** Today in Taipei, `n` days back. */
export const daysAgo = (n: number) => addDays(todayIso(), -n);

/** An ISO time `minutes` before now. */
export const minutesAgo = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();

export function fail(status: number, detail: string, extra: Record<string, unknown> = {}): never {
  throw new ApiError(status, detail, { detail, ...extra });
}

export const OPERATOR = "operator@example.com";

type ListBody = { page?: number; per_page?: number; sort?: string; filters?: Record<string, string[]>; q?: string };

/** A GET list's query string in the shape a POST list sends: page, sort, and each facet key as a comma list. */
export function listBodyOf(url: URL, facetKeys: readonly string[]): ListBody {
  const p = url.searchParams;
  return {
    page: Number(p.get("page")) || 1,
    per_page: Number(p.get("per_page")) || 50,
    sort: p.get("sort") ?? undefined,
    filters: Object.fromEntries(facetKeys.map((k) => [k, p.getAll(k).flatMap((v) => v.split(",")).filter(Boolean)])),
    q: p.get("q") ?? undefined,
  };
}

/**
 * One page of `rows` as a server-paged list answers it (src/components/list-table.tsx):
 * filtered by each facet and the search, counted per facet under the other
 * filters, sorted by `sort` ("-key" descending), then sliced.
 */
export function listPage<R>(
  rows: readonly R[],
  body: ListBody | null | undefined,
  opts: {
    sorts: Record<string, (r: R) => string | number>;
    facets: Record<string, (r: R) => string>;
    facetOrder?: Record<string, (a: string, b: string) => number>;
    match?: (r: R, q: string) => boolean;
  },
  maxPerPage = 200,
) {
  const b = body ?? {};
  const perPage = Math.min(maxPerPage, Math.max(1, b.per_page ?? 50));
  const filters = b.filters ?? {};
  const q = (b.q ?? "").trim().toLowerCase();
  const passes = (r: R, except?: string) =>
    (!q || !opts.match || opts.match(r, q)) &&
    Object.entries(filters).every(([k, vs]) => k === except || !vs?.length || !opts.facets[k] || vs.includes(opts.facets[k](r)));
  const found = rows.filter((r) => passes(r));
  const sort = b.sort ?? "";
  const key = opts.sorts[sort.replace(/^-/, "")];
  const dir = sort.startsWith("-") ? -1 : 1;
  const sorted = key
    ? [...found].sort((x, y) => {
        const a = key(x);
        const c = key(y);
        // As the server orders them: names by stroke count, and what is missing last either way.
        if (a === "" || c === "") return Number(a === "") - Number(c === "");
        return dir * (typeof a === "number" && typeof c === "number" ? a - c : String(a).localeCompare(String(c), "zh-Hant-u-co-stroke", { numeric: true }));
      })
    : found;
  const pages = Math.max(1, Math.ceil(sorted.length / perPage));
  const page = Math.min(Math.max(1, b.page ?? 1), pages);
  const facets = Object.fromEntries(
    Object.entries(opts.facets).map(([k, value]) => {
      const counts = new Map<string, number>();
      for (const r of rows) if (passes(r, k)) counts.set(value(r), (counts.get(value(r)) ?? 0) + 1);
      const order = opts.facetOrder?.[k];
      return [k, [...counts].map(([v, count]) => ({ value: v, count })).sort((a, c) => (order ? order(a.value, c.value) : c.count - a.count))];
    }),
  );
  return { items: sorted.slice((page - 1) * perPage, page * perPage), total: sorted.length, page, per_page: perPage, facets };
}

/** The rows a "select all matching" action reaches: every row the same filters and search keep. */
export function listMatching<R>(rows: readonly R[], body: ListBody | null | undefined, opts: Parameters<typeof listPage<R>>[2]): R[] {
  return listPage(rows, { ...body, page: 1, per_page: Number.MAX_SAFE_INTEGER }, opts, Number.MAX_SAFE_INTEGER).items;
}

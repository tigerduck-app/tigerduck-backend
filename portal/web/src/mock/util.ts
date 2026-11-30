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

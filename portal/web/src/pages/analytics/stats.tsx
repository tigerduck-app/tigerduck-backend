// The parts of the old Status page that Activity, Push and Sync share, over
// today's GET /api/users/stats.

import { useQuery } from "@tanstack/react-query";
import { Check, TriangleAlert, X } from "lucide-react";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { monthDay } from "@/lib/format";
import { Spark } from "@/pages/status/charts";
import { ACCOUNT, num } from "@/pages/status/format";
import { Card } from "@/pages/status/Card";
import type { AccountState, UserStats } from "@/types/api";

export const FEATURES: [keyof UserStats["devices"]["features"], string][] = [
  ["class_reminders", "Class reminders"],
  ["bulletin_push", "Bulletin pushes"],
  ["live_activity", "Live Activities"],
  ["assignment_reminders", "Assignment reminders"],
  ["cloud_sync", "Cloud sync"],
  ["course_name_sync", "Course name sync"],
];
const CHANNELS: [string, string][] = [
  ["schedule", "Live Activities"],
  ["course", "Class reminders"],
  ["bulletin", "Bulletins"],
  ["assignment", "Assignment reminders"],
  ["custom", "Custom pushes"],
  ["system", "System"],
];
const ACCOUNT_ICON: Record<AccountState, typeof Check> = { signed_in: Check, needs_sign_in: TriangleAlert, failing: X };
const ACCOUNT_COLOR: Record<AccountState, string> = { signed_in: "bg-dot-ok", needs_sign_in: "bg-dot-warn", failing: "bg-dot-bad" };
const ACCOUNT_TEXT: Record<AccountState, string> = { signed_in: "text-dot-ok", needs_sign_in: "text-dot-warn", failing: "text-dot-bad" };

export const day = (iso: string) => monthDay(iso, true);

export function useStats() {
  return useQuery<UserStats>({
    queryKey: ["user-stats"],
    queryFn: () => api<UserStats>("/api/users/stats"),
    refetchInterval: 60_000,
  });
}

export type Tile = { label: string; value: string; note?: string; spark?: number[] };

export function Tiles({ tiles }: { tiles: Tile[] }) {
  return (
    <div className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3 phone:grid-cols-2">
      {tiles.map((t) => (
        <div key={t.label} className="flex min-w-0 flex-col gap-1 rounded-[14px] border border-line bg-surface px-[18px] pt-4 pb-3.5">
          <span className="text-xs font-medium text-ink-3">{t.label}</span>
          <span className="text-[26px] font-semibold tracking-[-0.01em] tabular-nums">{t.value}</span>
          {t.note && (
            <span title={t.note} className="truncate text-xs text-ink-2">
              {t.note}
            </span>
          )}
          {t.spark && <Spark values={t.spark} />}
        </div>
      ))}
    </div>
  );
}

export function Features({ devices }: { devices: UserStats["devices"] }) {
  const deviceTotal = devices.versions.reduce((s, v) => s + v.devices, 0);
  return (
    <Card title="Turned on, share of signed-in devices" className="flex-[1_1_400px]">
      <div className="flex flex-col gap-2.5">
        {FEATURES.map(([key, label]) => {
          const n = devices.features[key];
          const perUser = key === "class_reminders";
          const base = perUser ? devices.users : deviceTotal;
          const pct = base ? Math.round((n / base) * 100) : 0;
          return (
            <div key={key} title={`${label}: ${num(n)} of ${num(base)} ${perUser ? "users" : "devices"}`} className="flex items-center gap-3">
              <span className="w-[150px] shrink-0 text-[13px] phone:w-[104px]">{label}</span>
              <div aria-hidden="true" className="h-2.5 flex-1 rounded-full bg-divider">
                <div className="h-2.5 rounded-full bg-chart-1" style={{ width: `${pct}%` }} />
              </div>
              <span className="w-10 shrink-0 text-right text-[13px] font-medium tabular-nums">{pct}%</span>
            </div>
          );
        })}
      </div>
    </Card>
  );
}

export function Accounts({ accounts }: { accounts: UserStats["accounts"] }) {
  const states = Object.keys(ACCOUNT) as AccountState[];
  const total = states.reduce((s, k) => s + accounts[k], 0);
  const shown = states.filter((k) => accounts[k] > 0);
  return (
    <Card title="School accounts" className="flex-[1_1_400px]">
      <div
        role="img"
        aria-label={states.map((k) => `${ACCOUNT[k].label} ${accounts[k]}`).join(", ")}
        className="flex h-[26px] gap-0.5 rounded-[4px] bg-divider"
      >
        {shown.map((k, i) => (
          <span
            key={k}
            className={cn(
              "h-full",
              ACCOUNT_COLOR[k],
              i === 0 && "rounded-l-[4px]",
              i === shown.length - 1 && "rounded-r-[4px]",
            )}
            style={{ width: `calc(${((accounts[k] / total) * 100).toFixed(2)}% - 2px)` }}
          />
        ))}
      </div>
      <div className="flex flex-wrap gap-x-6 gap-y-2.5">
        {states.map((k) => {
          const Icon = ACCOUNT_ICON[k];
          return (
            <div key={k} className="flex items-center gap-2 text-[13px]">
              <Icon className={cn("h-4 w-4", ACCOUNT_TEXT[k])} strokeWidth={2.2} />
              {ACCOUNT[k].label}
              <span className="font-semibold tabular-nums">{num(accounts[k])}</span>
            </div>
          );
        })}
      </div>
    </Card>
  );
}

// Every channel, sent or not, in a fixed order; one the page does not know goes last.
export function Channels({ channels }: { channels: UserStats["pushes"]["channels"] }) {
  const known = new Set(CHANNELS.map(([c]) => c));
  const rows = [
    ...CHANNELS.map(([key, label]) => {
      const c = channels.find((x) => x.channel === key);
      return { key, label, sent: c?.sent ?? 0, failed: c?.failed ?? 0 };
    }),
    ...channels.filter((c) => !known.has(c.channel)).map((c) => ({ key: c.channel, label: c.channel, ...c })),
  ];
  const max = Math.max(1, ...rows.map((r) => r.sent));
  return (
    <div className="flex flex-col gap-2">
      {rows.map((r) => (
        <div
          key={r.key}
          title={`${r.label}: ${num(r.sent)} sent, ${num(r.failed)} failed`}
          className="flex items-center gap-3"
        >
          <span className="w-[150px] shrink-0 text-[13px] phone:w-[104px]">{r.label}</span>
          <div aria-hidden="true" className="h-3.5 flex-1">
            <div
              className="h-3.5 rounded-r-[4px] bg-chart-1"
              style={{ width: `${Math.max(1, (r.sent / max) * 100).toFixed(1)}%` }}
            />
          </div>
          <span className="w-14 shrink-0 text-right text-[13px] font-medium tabular-nums">{num(r.sent)}</span>
          <span
            className={cn(
              "w-10 shrink-0 text-right text-[13px] tabular-nums",
              r.failed ? "text-badge-danger-fg" : "text-ink-3",
            )}
          >
            {num(r.failed)}
          </span>
        </div>
      ))}
    </div>
  );
}

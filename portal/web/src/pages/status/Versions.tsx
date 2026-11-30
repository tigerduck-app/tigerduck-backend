// Signed-in devices by app version: one app at a time, each minor release a
// row that opens into its versions, every platform a segment no narrower than
// 3px. A version opens its detail: platforms, builds, systems, models, last
// seen and switches, from /api/users/stats/versions/{family}/{version}.

import * as React from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight } from "lucide-react";
import { api } from "@/lib/api";
import { PLATFORM_COLOR } from "@/lib/chart";
import { cn } from "@/lib/cn";
import { APPLE_PLATFORMS, ANDROID_PLATFORMS, platformLabel } from "@/lib/platform";
import { ErrorAlert, FormDialog } from "@/components/page";
import { MockNote } from "@/components/mock-note";
import { Skeleton } from "@/components/ui/skeleton";
import type { AppFamily, FeatureKey, UserStats, VersionDetail } from "@/types/api";
import { BarList, share, type Bar } from "./charts";
import { Card } from "./Card";
import { num } from "./format";

type VersionRow = UserStats["devices"]["versions"][number];

const FAMILIES: [AppFamily, string, ReadonlySet<string>][] = [
  ["apple", "Apple", APPLE_PLATFORMS],
  ["android", "Android", ANDROID_PLATFORMS],
];
const PLATFORM_ORDER = ["ios", "ipados", "macos", "watchos", "android", "wearos"];
const FEATURE_LABELS: [FeatureKey, string][] = [
  ["class_reminders", "Class reminders"],
  ["bulletin_push", "Bulletin pushes"],
  ["live_activity", "Live Activities"],
  ["assignment_reminders", "Assignment reminders"],
  ["cloud_sync", "Cloud sync"],
  ["course_name_sync", "Course name sync"],
];
const TOP = 6;

export function compareVersions(a: string, b: string): number {
  const x = a.split(/[.-]/);
  const y = b.split(/[.-]/);
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const d = (Number(x[i]) || 0) - (Number(y[i]) || 0);
    if (d) return d;
  }
  return a.localeCompare(b);
}

/** "2.6.1-fdroid" -> "2.6" */
const minorOf = (v: string) => v.match(/^\d+(\.\d+)?/)?.[0] ?? v;

type Group = { key: string; label: string; devices: number; platforms: Map<string, number> };
type Minor = Group & { versions: Group[] };

function group(key: string, rows: VersionRow[]): Group {
  const platforms = new Map<string, number>();
  for (const r of rows) platforms.set(r.platform, (platforms.get(r.platform) ?? 0) + r.devices);
  return { key, label: key, devices: rows.reduce((s, r) => s + r.devices, 0), platforms };
}

function groupBy<T>(items: T[], key: (t: T) => string): Map<string, T[]> {
  const out = new Map<string, T[]>();
  for (const t of items) out.set(key(t), [...(out.get(key(t)) ?? []), t]);
  return out;
}

function minors(rows: VersionRow[]): { list: Minor[]; unknown: Group | null } {
  const reported = rows.filter((r) => r.app_version);
  const byMinor = groupBy(reported, (r) => minorOf(r.app_version));
  const list = [...byMinor]
    .map(([minor, own]) => ({
      ...group(minor, own),
      versions: [...groupBy(own, (r) => r.app_version)]
        .map(([v, vs]) => group(v, vs))
        .sort((a, b) => compareVersions(b.key, a.key)),
    }))
    .sort((a, b) => compareVersions(b.key, a.key));
  const missing = rows.filter((r) => !r.app_version);
  return { list, unknown: missing.length ? { ...group("", missing), label: "Not reported" } : null };
}

export function Versions({ versions }: { versions: VersionRow[] }) {
  const [family, setFamily] = React.useState<AppFamily>("apple");
  const [open, setOpen] = React.useState<Set<string>>(new Set());
  const [hover, setHover] = React.useState<string | null>(null);
  const [detail, setDetail] = React.useState<{ family: AppFamily; version: string } | null>(null);
  const totals = new Map(FAMILIES.map(([f, , set]) => [f, versions.filter((v) => set.has(v.platform)).reduce((s, v) => s + v.devices, 0)]));
  const platforms = FAMILIES.find(([f]) => f === family)![2];
  const rows = versions.filter((v) => platforms.has(v.platform));
  const { list, unknown } = minors(rows);
  const total = totals.get(family) ?? 0;
  const shown = PLATFORM_ORDER.filter((p) => rows.some((r) => r.platform === p));
  // The minor with the most devices starts open, the rest closed.
  const biggest = list.reduce<Minor | undefined>((a, m) => (a && a.devices >= m.devices ? a : m), undefined)?.key;
  const isOpen = (key: string) => open.has(`${family} ${key}`) !== (key === biggest);
  const toggle = (key: string) =>
    setOpen((s) => {
      const next = new Set(s);
      const id = `${family} ${key}`;
      if (!next.delete(id)) next.add(id);
      return next;
    });
  const max = Math.max(1, ...list.map((m) => m.devices), unknown?.devices ?? 0);

  return (
    <Card
      title="Signed-in devices by app version"
      className="flex-[1_1_520px]"
      aside={
        <div role="radiogroup" aria-label="App" className="flex gap-1 rounded-[10px] bg-soft p-1">
          {FAMILIES.map(([f, label]) => (
            <button
              key={f}
              type="button"
              role="radio"
              aria-checked={family === f}
              onClick={() => setFamily(f)}
              className={cn(
                "flex min-h-[30px] items-center gap-1.5 rounded-[7px] px-3 text-[13px]",
                family === f ? "bg-surface font-semibold text-ink shadow-[0_1px_2px_rgba(20,22,26,0.12)]" : "text-ink-2",
              )}
            >
              {label}
              <span className="font-normal tabular-nums text-ink-3">{num(totals.get(f) ?? 0)}</span>
            </button>
          ))}
        </div>
      }
    >
      <div className="flex flex-wrap gap-x-3.5 gap-y-1.5 text-xs text-ink-2">
        {shown.map((p) => (
          <span key={p} className="flex items-center gap-1.5">
            <span aria-hidden="true" className="size-3 rounded-[3px]" style={{ background: PLATFORM_COLOR[p] }} />
            {platformLabel(p)}
          </span>
        ))}
      </div>
      <div className="flex flex-col gap-0.5">
        {list.map((m) => {
          const expanded = isOpen(m.key);
          return (
            <React.Fragment key={m.key}>
              <VersionLine
                group={m}
                total={total}
                max={max}
                platforms={shown}
                hover={hover}
                onHover={setHover}
                icon={expanded ? ChevronDown : ChevronRight}
                label={`${m.label} · ${m.versions.length} ${m.versions.length === 1 ? "version" : "versions"}`}
                expanded={expanded}
                onClick={() => toggle(m.key)}
              />
              {expanded &&
                m.versions.map((v) => (
                  <VersionLine
                    key={v.key}
                    group={v}
                    total={total}
                    max={max}
                    platforms={shown}
                    hover={hover}
                    onHover={setHover}
                    nested
                    label={`Open ${v.label}`}
                    onClick={() => setDetail({ family, version: v.key })}
                  />
                ))}
            </React.Fragment>
          );
        })}
        {unknown && (
          <VersionLine group={unknown} total={total} max={max} platforms={shown} hover={hover} onHover={setHover} />
        )}
      </div>
      <div aria-live="polite" className="min-h-[26px]">
        {hover && (
          <span className="inline-block rounded-lg bg-[#15171A] px-2.5 py-1.5 text-xs font-semibold text-white">{hover}</span>
        )}
      </div>
      {detail && (
        <VersionDialog
          family={detail.family}
          version={detail.version}
          onClose={() => setDetail(null)}
        />
      )}
    </Card>
  );
}

function VersionLine({
  group: g,
  total,
  max,
  platforms,
  hover,
  onHover,
  icon: Icon,
  label,
  expanded,
  nested = false,
  onClick,
}: {
  group: Group;
  total: number;
  max: number;
  platforms: string[];
  hover: string | null;
  onHover: (tip: string | null) => void;
  icon?: typeof ChevronRight;
  label?: string;
  expanded?: boolean;
  nested?: boolean;
  onClick?: () => void;
}) {
  const segs = platforms.filter((p) => g.platforms.get(p));
  const content = (
    <>
      <span className={cn("flex w-[92px] shrink-0 items-center gap-1 text-left phone:w-[76px]", nested ? "pl-5 font-mono text-xs" : "font-medium")}>
        {Icon && <Icon className="h-3.5 w-3.5 shrink-0 text-ink-3" />}
        <span className="truncate">{g.label}</span>
      </span>
      <span className="relative flex h-5 min-w-0 flex-1 items-center">
        <span className="flex h-full gap-0.5" style={{ width: `${(g.devices / max) * 100}%` }}>
          {segs.map((p, i) => {
            const n = g.platforms.get(p)!;
            const tip = `${platformLabel(p)} ${g.label} · ${num(n)} ${n === 1 ? "device" : "devices"}`;
            return (
              <span
                key={p}
                onMouseEnter={() => onHover(tip)}
                onMouseLeave={() => onHover(null)}
                className={cn(
                  "h-full min-w-[3px]",
                  i === 0 && "rounded-l-[4px]",
                  i === segs.length - 1 && "rounded-r-[4px]",
                  hover === tip && "shadow-[inset_0_0_0_2px_#15171A]",
                )}
                style={{ flex: `${n} 1 0`, background: PLATFORM_COLOR[p] ?? "var(--color-dot-off)" }}
              />
            );
          })}
        </span>
      </span>
      <span className="w-[52px] shrink-0 text-right text-[13px] tabular-nums">{num(g.devices)}</span>
      <span className="w-[44px] shrink-0 text-right text-xs tabular-nums text-ink-3">{share(g.devices, total)}</span>
      <span className="w-4 shrink-0">{nested && <ChevronRight className="h-3.5 w-3.5 text-ink-3" />}</span>
    </>
  );
  const row = "flex min-h-9 w-full items-center gap-3 rounded-lg px-2 text-[13px] phone:gap-2";
  if (!onClick) return <div className={cn(row, "text-ink-3")}>{content}</div>;
  return (
    <button
      type="button"
      onClick={onClick}
      aria-expanded={expanded}
      aria-label={`${label}, ${num(g.devices)} devices, ${share(g.devices, total)}`}
      className={cn(row, "hover:bg-row-hover")}
    >
      {content}
    </button>
  );
}

/** The `top` largest rows, the rest summed into "Other". */
function topRows(rows: Bar[], top = TOP): Bar[] {
  if (rows.length <= top + 1) return rows;
  const rest = rows.slice(top).reduce((s, r) => s + r.value, 0);
  return [...rows.slice(0, top), { key: "other", label: "Other", value: rest, color: "var(--color-dot-off)" }];
}

function VersionDialog({ family, version, onClose }: { family: AppFamily; version: string; onClose: () => void }) {
  const q = useQuery({
    queryKey: ["user-stats", "version", family, version],
    queryFn: () =>
      api<VersionDetail>(`/api/users/stats/versions/${family}/${encodeURIComponent(version)}`),
  });
  const d = q.data;
  const familyName = FAMILIES.find(([f]) => f === family)![1];
  return (
    <FormDialog
      open
      onOpenChange={(o) => !o && onClose()}
      width={820}
      title={`${familyName} ${version}`}
      meta={d ? `${num(d.devices)} devices · ${share(d.devices, d.family_devices)} of ${familyName} devices` : " "}
    >
      {q.isLoading && <Skeleton className="h-72 w-full rounded-xl" />}
      {q.isError && (
        <ErrorAlert className="items-center" onRetry={() => q.refetch()}>
          Failed to load the version: {(q.error as Error).message}
        </ErrorAlert>
      )}
      {d && (
        <div className="grid grid-cols-2 gap-x-8 gap-y-6 max-[720px]:grid-cols-1">
          <Section title="Platforms">
            <BarList
              total={d.devices}
              rows={d.platforms.map((p) => ({ key: p.platform, label: platformLabel(p.platform), value: p.devices, color: PLATFORM_COLOR[p.platform] }))}
            />
          </Section>
          <Section title="Builds" note="app_build">
            <BarList
              total={d.devices}
              rows={d.builds.map((b) => ({ key: b.build ?? "none", label: <span className="font-mono text-xs">{b.build ?? "Not reported"}</span>, value: b.devices }))}
            />
          </Section>
          <Section title="System versions" note="os_versions">
            <BarList
              total={d.devices}
              rows={topRows(
                d.os_versions.map((o) => ({
                  key: `${o.platform} ${o.os_version}`,
                  label: `${platformLabel(o.platform)} ${o.os_version ?? "?"}`,
                  value: o.devices,
                  color: PLATFORM_COLOR[o.platform],
                })),
              )}
            />
          </Section>
          <Section title="Models" note="models">
            <BarList
              total={d.devices}
              rows={topRows(d.models.map((m) => ({ key: m.model ?? "none", label: <span className="font-mono text-xs">{m.model ?? "Not reported"}</span>, value: m.devices })))}
            />
          </Section>
          <Section title="Last seen" note="last_seen">
            <BarList
              total={d.devices}
              rows={[
                { key: "day", label: "< 1 day", value: d.last_seen.day },
                { key: "week", label: "1–7 days", value: d.last_seen.week },
                { key: "month", label: "7–30 days", value: d.last_seen.month },
                { key: "older", label: "30+ days", value: d.last_seen.older, color: "var(--color-dot-off)" },
              ]}
            />
          </Section>
          <Section title="Turned on" note="features">
            <BarList
              total={d.devices}
              max={d.devices}
              rows={FEATURE_LABELS.map(([k, label]) => ({ key: k, label, value: d.features[k] }))}
            />
          </Section>
        </div>
      )}
    </FormDialog>
  );
}

function Section({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
  return (
    <section className="flex min-w-0 flex-col gap-2.5">
      <h3 className="flex items-center gap-2 text-[13px] font-semibold">
        {title}
        {note && <MockNote>{note}</MockNote>}
      </h3>
      {children}
    </section>
  );
}

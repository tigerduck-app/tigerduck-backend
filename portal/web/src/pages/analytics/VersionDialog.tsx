// One app version's split by platform, build, OS version, model and last
// seen, from GET /api/analytics/app-versions/{family}/{version} (Q16).

import * as React from "react";
import { useQuery } from "@tanstack/react-query";
import { ErrorAlert, FormDialog } from "@/components/page";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { PLATFORM_COLOR } from "@/lib/chart";
import { modelLabel, platformLabel } from "@/lib/platform";
import { versionLabel } from "@/lib/version";
import { BarList, share, type Bar } from "@/pages/status/charts";
import { num } from "@/pages/status/format";
import type { FeatureKey } from "@/types/api";
import type { AppFamily, VersionDetail } from "./types";

const FEATURE_LABELS: [FeatureKey, string][] = [
  ["bulletin_push", "Bulletin pushes"],
  ["live_activity", "Live Activities"],
  ["assignment_reminders", "Assignment reminders"],
  ["cloud_sync", "Cloud sync"],
  ["course_name_sync", "Course name sync"],
];
const TOP = 6;
export const FAMILY_NAME: Record<AppFamily, string> = { apple: "Apple", android: "Android" };

/** Identifiers of one product ("iPad16,3", "iPad16,4") are one row. */
function byModelName(models: VersionDetail["models"]): Bar[] {
  const devices = new Map<string, number>();
  for (const m of models) {
    const name = m.model ? modelLabel(m.model) : "Not reported";
    devices.set(name, (devices.get(name) ?? 0) + m.devices);
  }
  return [...devices].sort((a, b) => b[1] - a[1]).map(([name, value]) => ({ key: name, label: name, value }));
}

/** The `top` largest rows, the rest summed into "Other". */
function topRows(rows: Bar[], top = TOP): Bar[] {
  if (rows.length <= top + 1) return rows;
  const rest = rows.slice(top).reduce((s, r) => s + r.value, 0);
  return [...rows.slice(0, top), { key: "other", label: "Other", value: rest, color: "var(--color-dot-off)" }];
}

export function VersionDialog({ family, version, onClose }: { family: AppFamily; version: string; onClose: () => void }) {
  const q = useQuery({
    queryKey: ["app-versions", family, version],
    queryFn: () => api<VersionDetail>(`/api/analytics/app-versions/${family}/${encodeURIComponent(version)}`),
  });
  const d = q.data;
  const familyName = FAMILY_NAME[family];
  return (
    <FormDialog
      open
      onOpenChange={(o) => !o && onClose()}
      width={820}
      title={`${familyName} ${versionLabel(version)}`}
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
          <Section title="Builds">
            <BarList
              total={d.devices}
              rows={d.builds.map((b) => ({ key: b.build ?? "none", label: <span className="font-mono text-xs">{b.build ?? "unknown"}</span>, value: b.devices }))}
            />
          </Section>
          <Section title="System versions">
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
          <Section title="Models">
            <BarList
              total={d.devices}
              rows={topRows(byModelName(d.models))}
            />
          </Section>
          <Section title="Last seen">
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
          <Section title="Turned on">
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

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex min-w-0 flex-col gap-2.5">
      <h3 className="text-[13px] font-semibold">{title}</h3>
      {children}
    </section>
  );
}

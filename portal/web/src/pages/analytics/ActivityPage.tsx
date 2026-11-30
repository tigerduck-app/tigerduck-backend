// Activity: who uses the app, from today's /api/users/stats. "Active" is a
// signed-in request on that Taipei day (Q66).

import * as React from "react";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ErrorAlert, PageHeading } from "@/components/page";
import { errorText } from "@/lib/api";
import { fullDate } from "@/lib/format";
import { platformLabel } from "@/lib/platform";
import { ColumnChart } from "@/pages/status/charts";
import { Card } from "@/pages/status/Card";
import { num } from "@/pages/status/format";
import { PageFrame } from "@/shell/Page";
import { day, Features, Tiles, useStats } from "./stats";

const RANGES = ["7", "30", "90"] as const;

export function ActivityPage() {
  const stats = useStats();
  const [range, setRange] = React.useState<(typeof RANGES)[number]>("30");
  const s = stats.data;
  const series = s?.active.daily.slice(-Number(range)) ?? [];
  const values = series.map((d) => d.users);
  const deviceTotal = s ? s.devices.versions.reduce((t, v) => t + v.devices, 0) : 0;
  const byPlatform = new Map<string, number>();
  for (const v of s?.devices.versions ?? []) byPlatform.set(v.platform, (byPlatform.get(v.platform) ?? 0) + v.devices);
  const cumulative = s ? s.users.weekly.map((_, i) => s.users.total - s.users.weekly.slice(i + 1).reduce((t, w) => t + w.users, 0)) : [];

  return (
    <PageFrame>
      <PageHeading group="Analytics" title="Activity" />
      {stats.isError && <ErrorAlert onRetry={() => stats.refetch()}>{errorText(stats.error)}</ErrorAlert>}
      {!s ? (
        <Skeleton className="h-[480px] w-full rounded-[14px]" />
      ) : (
        <>
          <Tiles
            tiles={[
              { label: "Students", value: num(s.users.total), note: `+${num(s.users.new_7d)} this week`, spark: cumulative },
              { label: "Active, last 7 days", value: num(s.active.last_7d), note: `${Math.round((s.active.last_7d / s.users.total) * 100)}% of students`, spark: s.active.daily.slice(-20).map((d) => d.users) },
              {
                label: "Signed-in devices",
                value: num(deviceTotal),
                note: [...byPlatform].sort((a, b) => b[1] - a[1]).map(([p, n]) => `${platformLabel(p)} ${num(n)}`).join(" · "),
                spark: s.devices.daily.map((d) => d.devices),
              },
              { label: "Devices without an account", value: num(s.anonymous_devices), note: "Bulletins only" },
            ]}
          />
          <div className="flex flex-wrap items-stretch gap-6">
            <Card
              title="Daily active students"
              className="flex-[2_1_560px]"
              aside={
                <ToggleGroup type="single" variant="outline" size="sm" value={range} onValueChange={(v) => v && setRange(v as typeof range)} aria-label="Range">
                  {RANGES.map((r) => (
                    <ToggleGroupItem key={r} value={r} aria-label={`Last ${r} days`}>
                      {r} d
                    </ToggleGroupItem>
                  ))}
                </ToggleGroup>
              }
            >
              <p className="-mt-2 text-[13px] text-ink-3">Signed-in request that Taipei day · data since {fullDate(s.active.daily[0].day, true)}</p>
              <ColumnChart
                axis
                className="gap-0.5"
                points={series.map((d) => ({ label: day(d.day), value: d.users }))}
                aria={`Daily active students, last ${range} days, between ${Math.min(...values)} and ${Math.max(...values)}`}
                tip={(p) => [`${num(p.value)} students`, p.label]}
              />
            </Card>
            <Card title="New students per week" className="flex-[1_1_320px]">
              <ColumnChart
                className="gap-1"
                points={s.users.weekly.map((w) => ({ label: day(w.week), value: w.users }))}
                aria={`New students per week for ${s.users.weekly.length} weeks`}
                tip={(p) => [`${num(p.value)} new`, `week of ${p.label}`]}
              />
            </Card>
          </div>
          <Features devices={s.devices} />
        </>
      )}
    </PageFrame>
  );
}

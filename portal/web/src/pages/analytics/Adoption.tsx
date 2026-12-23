// Daily adoption by version (Q14, Q66): devices that made a signed-in
// request on each Taipei day, stacked newest on top. History starts when the
// record did; the chart says so.

import * as React from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Area, AreaChart, CartesianGrid, XAxis, YAxis } from "recharts";
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ErrorAlert } from "@/components/page";
import { useTheme } from "@/hooks/use-theme";
import { api, errorText } from "@/lib/api";
import { compareVersions, versionLabel } from "@/lib/version";
import { fullDate, monthDay } from "@/lib/format";
import { Card } from "@/pages/status/Card";
import { versionColor } from "./VersionsPage";
import { FAMILY_NAME } from "./VersionDialog";
import type { AppFamily, VersionsDaily } from "./types";

const RANGES = ["7", "30", "90"] as const;

export function Adoption() {
  const [family, setFamily] = React.useState<AppFamily>("apple");
  const [range, setRange] = React.useState<(typeof RANGES)[number]>("30");
  const dark = useTheme().resolved === "dark";
  const daily = useQuery({
    queryKey: ["app-versions", "daily", family, range],
    queryFn: () => api<VersionsDaily>(`/api/analytics/app-versions/daily?family=${family}&days=${range}`),
    placeholderData: keepPreviousData,
  });
  const d = daily.data;
  const versions = d ? Object.keys(d.days[0]?.versions ?? {}).sort((a, b) => compareVersions(b, a)) : [];
  // Keyed by position: a version is whatever an app reported.
  const key = (i: number) => `v${i}`;
  const config = Object.fromEntries(versions.map((v, i) => [key(i), { label: versionLabel(v), color: versionColor(family, i, versions.length, dark) }])) satisfies ChartConfig;
  const data = d?.days.map((x) => ({ day: x.day, ...Object.fromEntries(versions.map((v, i) => [key(i), x.versions[v] ?? 0])) })) ?? [];
  const last = d?.days.at(-1);
  const total = last ? Object.values(last.versions).reduce((s, n) => s + n, 0) : 0;

  return (
    <Card
      title="Active devices by version"
      aside={
        <div className="flex flex-wrap items-center gap-2">
          <ToggleGroup type="single" variant="outline" size="sm" value={family} onValueChange={(v) => v && setFamily(v as AppFamily)} aria-label="App">
            <ToggleGroupItem value="apple">Apple</ToggleGroupItem>
            <ToggleGroupItem value="android">Android</ToggleGroupItem>
          </ToggleGroup>
          <ToggleGroup type="single" variant="outline" size="sm" value={range} onValueChange={(v) => v && setRange(v as typeof range)} aria-label="Range">
            {RANGES.map((r) => (
              <ToggleGroupItem key={r} value={r} aria-label={`Last ${r} days`}>
                {r} d
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        </div>
      }
    >
      <p className="-mt-2 text-[13px] text-ink-3">
        Since {d ? fullDate(d.since, true) : "…"}
      </p>
      {daily.isError && <ErrorAlert onRetry={() => daily.refetch()}>{errorText(daily.error)}</ErrorAlert>}
      {d ? (
        <ChartContainer
          config={config}
          className="aspect-auto h-[280px] w-full"
          role="img"
          aria-label={`${FAMILY_NAME[family]} active devices per day by version since ${d.since}; ${total} on ${last?.day}`}
        >
          <AreaChart data={data} margin={{ left: 0, right: 8, top: 8 }}>
            <CartesianGrid vertical={false} />
            <XAxis dataKey="day" tickLine={false} axisLine={false} tickMargin={8} minTickGap={32} tickFormatter={(v: string) => monthDay(v, true)} />
            <YAxis tickLine={false} axisLine={false} width={40} />
            <ChartTooltip content={<ChartTooltipContent indicator="dot" labelFormatter={(v) => monthDay(String(v), true)} />} />
            {versions.map((_, i) => key(i)).reverse().map((k) => (
              <Area key={k} dataKey={k} stackId="v" type="monotone" fill={config[k].color} stroke={config[k].color} fillOpacity={0.85} isAnimationActive={false} />
            ))}
          </AreaChart>
        </ChartContainer>
      ) : (
        <Skeleton className="h-[280px] w-full rounded-xl" />
      )}
      {d && (
        <ul aria-label="Legend" className="flex flex-wrap gap-x-3.5 gap-y-1.5 text-xs text-ink-2">
          {versions.map((v, i) => (
            <li key={v} className="flex items-center gap-1.5">
              <span aria-hidden="true" className="size-3 rounded-[3px]" style={{ background: config[key(i)].color }} />
              {versionLabel(v)}
              <span className="tabular-nums text-ink-3">{last?.versions[v]?.toLocaleString("en-US")}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

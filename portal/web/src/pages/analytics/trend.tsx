// A daily trend from GET /api/analytics/trends/{metric}?days= (phase 2:
// R11, R12, R24): stacked columns, or lines for percentages, with the date
// the record starts (Q66).

import { live } from "@/shell/live";
import * as React from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Bar, BarChart, CartesianGrid, Line, LineChart, XAxis, YAxis } from "recharts";
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ErrorAlert } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { CHART } from "@/lib/chart";
import { fullDate, monthDay } from "@/lib/format";
import { Card } from "@/pages/status/Card";

/** New. `since` is the first day recorded, null before the first count. */
export type Trend = {
  since: string | null;
  series: { key: string; label: string }[];
  days: { day: string; values: Record<string, number> }[];
};

const RANGES = ["7", "30", "90"] as const;

type TrendProps = {
  title: string;
  metric: "push" | "sync" | "school";
  colors?: readonly string[];
  percent?: boolean;
};

/** Shown once phase 2's daily aggregates exist. */
export const TrendCard = (props: TrendProps) => (live("phase2") ? <Trend {...props} /> : null);

function Trend({
  title,
  metric,
  colors = CHART,
  percent = false,
}: TrendProps) {
  const [range, setRange] = React.useState<(typeof RANGES)[number]>("30");
  const q = useQuery({
    queryKey: ["trend", metric, range],
    queryFn: () => api<Trend>(`/api/analytics/trends/${metric}?days=${range}`),
    placeholderData: keepPreviousData,
  });
  const t = q.data;
  const config = Object.fromEntries((t?.series ?? []).map((s, i) => [s.key, { label: s.label, color: colors[i % colors.length] }])) satisfies ChartConfig;
  const data = t?.days.map((d) => ({ day: d.day, ...d.values })) ?? [];
  const axis = (
    <>
      <CartesianGrid vertical={false} />
      <XAxis dataKey="day" tickLine={false} axisLine={false} tickMargin={8} minTickGap={32} tickFormatter={(v: string) => monthDay(v, true)} />
      <YAxis tickLine={false} axisLine={false} width={44} domain={percent ? [(low: number) => Math.min(85, Math.floor(low)), 100] : undefined} unit={percent ? "%" : undefined} />
      <ChartTooltip content={<ChartTooltipContent indicator="dot" labelFormatter={(v) => monthDay(String(v), true)} />} />
    </>
  );
  return (
    <Card
      title={title}
      aside={
        <div className="flex items-center gap-2">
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
        {t && !t.since ? "No data yet" : `Since ${t?.since ? fullDate(t.since, true) : "…"}`}
      </p>
      {q.isError && <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>}
      {t ? (
        <ChartContainer config={config} className="aspect-auto h-[240px] w-full" role="img" aria-label={t.days.length ? `${title}, ${t.days.length} days since ${t.days[0].day}` : `${title}, no data`}>
          {percent ? (
            <LineChart data={data} margin={{ left: 0, right: 8, top: 8 }}>
              {axis}
              {t.series.map((s) => (
                <Line key={s.key} dataKey={s.key} type="monotone" stroke={`var(--color-${s.key})`} strokeWidth={2} dot={false} isAnimationActive={false} />
              ))}
            </LineChart>
          ) : (
            <BarChart data={data} margin={{ left: 0, right: 8, top: 8 }}>
              {axis}
              {t.series.map((s) => (
                <Bar key={s.key} dataKey={s.key} stackId="a" fill={`var(--color-${s.key})`} isAnimationActive={false} />
              ))}
            </BarChart>
          )}
        </ChartContainer>
      ) : (
        <Skeleton className="h-[240px] w-full rounded-xl" />
      )}
      {t && (
        <ul aria-label="Legend" className="flex flex-wrap gap-x-4 gap-y-1.5 text-xs text-ink-2">
          {t.series.map((s, i) => (
            <li key={s.key} className="flex items-center gap-1.5">
              <span aria-hidden="true" className="size-3 rounded-[3px]" style={{ background: colors[i % colors.length] }} />
              {s.label}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

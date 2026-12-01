// Signed-in accounts: active per interval as bars, the account total as a line.

import * as React from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Bar, CartesianGrid, ComposedChart, Line, XAxis, YAxis } from "recharts";
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ErrorAlert } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { num } from "@/pages/status/format";
import { INTERVALS, type Activity, type Interval } from "./types";

const config = {
  active: { label: "Active", color: "var(--color-chart-1)" },
  total: { label: "Total", color: "var(--color-ink-2)" },
} satisfies ChartConfig;

// On Taipei's clock, where the backend starts each point.
const TZ = "Asia/Taipei";
const clock = (iso: string) => new Date(iso).toLocaleTimeString("en-GB", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
const day = (iso: string) => new Date(iso).toLocaleDateString("en-GB", { timeZone: TZ, month: "short", day: "numeric" });
const stamp = (iso: string) =>
  new Date(iso).toLocaleString("en-GB", { timeZone: TZ, month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

const LABEL: Record<Interval, string> = { 10: "10 min", 30: "30 min", 60: "1 h", 720: "12 h", 1440: "1 d", 10080: "7 d" };
const SHORT: Record<Interval, string> = { 10: "10 m", 30: "30 m", 60: "1 h", 720: "12 h", 1440: "1 d", 10080: "7 d" };
// A card too narrow for the legend and every interval on one row drops 7 d, then 12 h, then
// 30 m, but never the one selected; 1 d then ends the group unless 7 d stays.
const NARROW: Partial<Record<Interval, string>> = {
  10080: "@max-[470px]/activity:hidden",
  720: "@max-[425px]/activity:hidden",
  30: "@max-[370px]/activity:hidden",
};
const ENDS_NARROW = "@max-[470px]/activity:data-[spacing=0]:rounded-r-md";

export function ActivityCard() {
  const [interval, setStep] = React.useState<Interval>(60);
  const q = useQuery({
    queryKey: ["overview", "activity", interval],
    queryFn: () => api<Activity>(`/api/overview/activity?interval=${interval}`),
    placeholderData: keepPreviousData,
    // A point of 12 h or more ends at most twice a day.
    refetchInterval: interval >= 720 ? 600_000 : 60_000,
  });
  const a = q.data;
  const last = a?.points.at(-1);
  const id = React.useId();
  const activeLabel = `Active · ${LABEL[interval]}`;

  return (
    <section aria-labelledby={id} className="@container/activity flex min-w-0 flex-1 flex-col gap-4 rounded-[14px] border border-line bg-surface px-6 pt-4 pb-4 phone:px-4">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="flex flex-col gap-1">
          <h2 id={id} className="text-[13px] font-medium text-ink-2">
            Students
          </h2>
          <dl className="flex flex-wrap gap-x-7 gap-y-1">
            <Figure label="Total" value={last ? num(last.total) : "…"} marker={false} />
            <Figure label={activeLabel} value={last ? num(last.active) : "…"} accent />
          </dl>
        </div>
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
          <ul aria-label="Legend" className="flex items-center gap-4 text-xs text-ink-2">
            <li className="flex items-center gap-1.5">
              <Marker />
              Total
            </li>
            <li className="flex items-center gap-1.5">
              <Marker accent />
              {activeLabel}
            </li>
          </ul>
          <ToggleGroup
          type="single"
          variant="outline"
          size="sm"
          value={String(interval)}
          onValueChange={(v) => v && setStep(Number(v) as Interval)}
          aria-label="Interval"
        >
          {INTERVALS.map((i) => (
            <ToggleGroupItem
              key={i}
              value={String(i)}
              className={cn("tabular-nums", i !== interval && NARROW[i], i === 1440 && interval !== 10080 && ENDS_NARROW)}
            >
              {SHORT[i]}
            </ToggleGroupItem>
          ))}
          </ToggleGroup>
        </div>
      </div>
      {q.isError && <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>}
      {a ? (
        <ChartContainer
          config={config}
          className="aspect-auto min-h-0 w-full flex-1"
          role="img"
          aria-label={`Active students per ${LABEL[interval]} from ${stamp(a.from)} to ${stamp(a.to)}, ${last?.active ?? 0} in the last; ${last?.total ?? 0} in total`}
        >
          <ComposedChart data={a.points} margin={{ left: 0, right: 0, top: 8 }} barCategoryGap={2}>
            <CartesianGrid vertical={false} />
            <XAxis dataKey="at" tickLine={false} axisLine={false} tickMargin={8} minTickGap={40} tickFormatter={interval >= 720 ? day : clock} />
            <YAxis yAxisId="active" tickLine={false} axisLine={false} width={40} />
            <YAxis yAxisId="total" orientation="right" tickLine={false} axisLine={false} width={48} domain={["dataMin - 10", "dataMax + 10"]} allowDecimals={false} />
            <ChartTooltip content={<ChartTooltipContent indicator="dot" labelFormatter={(v) => stamp(String(v))} />} />
            <Bar yAxisId="active" dataKey="active" fill="var(--color-active)" radius={[3, 3, 0, 0]} isAnimationActive={false} />
            <Line yAxisId="total" dataKey="total" type="monotone" stroke="var(--color-total)" strokeWidth={2} dot={false} isAnimationActive={false} />
          </ComposedChart>
        </ChartContainer>
      ) : (
        <Skeleton className="min-h-0 w-full flex-1 rounded-xl" />
      )}
    </section>
  );
}

const Marker = ({ accent }: { accent?: boolean }) => (
  <span aria-hidden="true" className={accent ? "size-2.5 shrink-0 rounded-[3px] bg-chart-1" : "h-0.5 w-3 shrink-0 rounded-full bg-ink-2"} />
);

/** A headline number, with the legend's marker where the series needs tying to it. */
function Figure({ label, value, accent, marker = true }: { label: string; value: string; accent?: boolean; marker?: boolean }) {
  return (
    <div>
      <dt className="sr-only">{label}</dt>
      <dd className="flex items-center gap-2 text-[30px] leading-[1.2] font-semibold tracking-[-0.01em] tabular-nums">
        {marker && <Marker accent={accent} />}
        {value}
      </dd>
    </div>
  );
}

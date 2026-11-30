import { useState } from "react";
import { Area, AreaChart, CartesianGrid, XAxis, YAxis } from "recharts";
import { Card, CardContent, CardDescription, CardHeader } from "@/components/ui/card";
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { CHART } from "@/lib/chart";
import { monthDay } from "@/lib/format";

const RANGES = ["7", "30", "90"] as const;
const config = { users: { label: "Active users", color: CHART[0] } } satisfies ChartConfig;

export function ActiveUsersChart({ daily }: { daily: { day: string; users: number }[] }) {
  const [range, setRange] = useState<(typeof RANGES)[number]>("30");
  const data = daily.slice(-Number(range));
  const last = data.at(-1);
  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start gap-3">
        <div className="flex flex-1 flex-col gap-1.5">
          <h2 className="text-base leading-none font-semibold">Daily active users</h2>
          <CardDescription>
            {last ? `${last.users.toLocaleString("en-US")} on ${monthDay(last.day, true)}` : "No data"}
          </CardDescription>
        </div>
        <ToggleGroup
          type="single"
          variant="outline"
          size="sm"
          value={range}
          onValueChange={(v) => v && setRange(v as typeof range)}
          aria-label="Range"
        >
          {RANGES.map((r) => (
            <ToggleGroupItem key={r} value={r} aria-label={`Last ${r} days`}>
              {r} d
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
      </CardHeader>
      <CardContent className="px-2 pt-0 sm:px-6">
        <ChartContainer
          config={config}
          className="aspect-auto h-[260px] w-full"
          role="img"
          aria-label={`Daily active users, last ${range} days${last ? `, latest ${last.users}` : ""}`}
        >
          <AreaChart data={data} margin={{ left: 0, right: 8 }}>
            <defs>
              <linearGradient id="fillUsers" x1="0" y1="0" x2="0" y2="1">
                <stop offset="5%" stopColor="var(--color-users)" stopOpacity={0.6} />
                <stop offset="95%" stopColor="var(--color-users)" stopOpacity={0.05} />
              </linearGradient>
            </defs>
            <CartesianGrid vertical={false} />
            <XAxis
              dataKey="day"
              tickLine={false}
              axisLine={false}
              tickMargin={8}
              minTickGap={32}
              tickFormatter={(d: string) => monthDay(d, true)}
            />
            <YAxis tickLine={false} axisLine={false} width={40} />
            <ChartTooltip
              cursor={false}
              content={<ChartTooltipContent indicator="dot" labelFormatter={(d) => monthDay(String(d), true)} />}
            />
            <Area dataKey="users" type="monotone" fill="url(#fillUsers)" stroke="var(--color-users)" />
          </AreaChart>
        </ChartContainer>
      </CardContent>
    </Card>
  );
}

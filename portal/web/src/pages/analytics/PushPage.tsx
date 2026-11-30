// Push: what Apple and Google accepted, from today's /api/users/stats. A
// push accepted by APNs or FCM is not known to be delivered (Q54); the
// outcome trend with skip reasons is R11, phase 2.

import { Skeleton } from "@/components/ui/skeleton";
import { ErrorAlert, PageHeading } from "@/components/page";
import { errorText } from "@/lib/api";
import { ColumnChart } from "@/pages/status/charts";
import { Card } from "@/pages/status/Card";
import { num } from "@/pages/status/format";
import { PageFrame } from "@/shell/Page";
import { Channels, day, Tiles, useStats } from "./stats";
import { TrendCard } from "./trend";

const pct = (n: number, of: number) => (of ? `${((n / of) * 100).toFixed(1)}%` : "—");

export function PushPage() {
  const stats = useStats();
  const s = stats.data;
  const sent = s?.pushes.channels.reduce((t, c) => t + c.sent, 0) ?? 0;
  const failed = s?.pushes.channels.reduce((t, c) => t + c.failed, 0) ?? 0;
  return (
    <PageFrame>
      <PageHeading group="Analytics" title="Push" />
      {stats.isError && <ErrorAlert onRetry={() => stats.refetch()}>{errorText(stats.error)}</ErrorAlert>}
      {!s ? (
        <Skeleton className="h-[420px] w-full rounded-[14px]" />
      ) : (
        <>
          <Tiles
            tiles={[
              { label: "Accepted, last 24 h", value: pct(sent, sent + failed), note: `${num(sent)} of ${num(sent + failed)} by Apple or Google` },
              { label: "Failed, last 24 h", value: num(failed), note: "Refused by Apple or Google" },
              { label: "Accepted, last 7 days", value: num(s.pushes.daily.reduce((t, d) => t + d.sent, 0)), note: "Per day below", spark: s.pushes.daily.map((d) => d.sent) },
            ]}
          />
          <div className="flex flex-wrap items-stretch gap-6">
            <Card title="Last 24 hours by kind" className="flex-[1_1_520px] gap-3" aside={<span className="text-xs text-ink-3">accepted · failed</span>}>
              <Channels channels={s.pushes.channels} />
            </Card>
            <Card title="Accepted per day" className="flex-[1_1_360px]">
              <ColumnChart
                axis
                className="gap-1.5"
                points={s.pushes.daily.map((d) => ({ label: day(d.day), value: d.sent }))}
                aria={`Pushes accepted per day, last ${s.pushes.daily.length} days`}
                tip={(p) => [`${num(p.value)} accepted`, p.label]}
              />
            </Card>
          </div>
        </>
      )}
      <TrendCard title="Outcomes per day" metric="push" record="R11" colors={["#2a78d6", "#e34948", "#eda100", "#9aa0a8"]} />
    </PageFrame>
  );
}

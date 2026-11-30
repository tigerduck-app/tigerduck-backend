// Sync: school account states and cloud sync from today's /api/users/stats;
// the daily sync-run outcomes (R12) and school server health (R24) are
// phase 2. Queue controls stay on Operations > Moodle sync.

import { Link } from "react-router-dom";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorAlert, PageHeading } from "@/components/page";
import { errorText } from "@/lib/api";
import { Card } from "@/pages/status/Card";
import { num } from "@/pages/status/format";
import { PageFrame } from "@/shell/Page";
import { Accounts, useStats } from "./stats";
import { TrendCard } from "./trend";

export function SyncPage() {
  const stats = useStats();
  const s = stats.data;
  const devices = s ? s.devices.versions.reduce((t, v) => t + v.devices, 0) : 0;
  return (
    <PageFrame>
      <PageHeading
        group="Analytics"
        title="Sync"
        actions={
          <Link to="/moodle" className="text-[13px] text-link hover:underline">
            Moodle sync queue
          </Link>
        }
      />
      {stats.isError && <ErrorAlert onRetry={() => stats.refetch()}>{errorText(stats.error)}</ErrorAlert>}
      {!s ? (
        <Skeleton className="h-[200px] w-full rounded-[14px]" />
      ) : (
        <div className="flex flex-wrap items-stretch gap-6">
          <Accounts accounts={s.accounts} />
          <Card title="Cloud sync" className="flex-[1_1_320px]">
            <p className="text-[26px] font-semibold tabular-nums">
              {num(s.devices.features.cloud_sync)} <span className="text-[15px] font-normal text-ink-3">of {num(devices)} signed-in devices</span>
            </p>
          </Card>
        </div>
      )}
      <TrendCard title="Sync runs per day" metric="sync" record="R12" colors={["#1baf7a", "#eda100", "#e34948", "#6250d6"]} />
      <TrendCard title="School servers, daily success" metric="school" record="R24" percent />
    </PageFrame>
  );
}

// App versions (Q16, Q26, Q66): per app family, one bar segment and one row per
// version, shaded newest (strongest) to oldest, with its builds;
// either opens the version's full split. Below, daily adoption since the record
// began, and the minimum versions.

import * as React from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorAlert, PageHeading } from "@/components/page";
import { useTheme } from "@/hooks/use-theme";
import { api, errorText } from "@/lib/api";
import { versionLabel } from "@/lib/version";
import { Card } from "@/pages/status/Card";
import { share } from "@/pages/status/charts";
import { num } from "@/pages/status/format";
import { PageFrame } from "@/shell/Page";
import { Adoption } from "./Adoption";
import { MinimumVersions } from "./MinimumVersions";
import { FAMILY_NAME, VersionDialog } from "./VersionDialog";
import type { AppFamily, VersionsResponse } from "./types";

type Family = VersionsResponse["families"][number];

const HUE: Record<AppFamily, number> = { apple: 214, android: 24 };

/**
 * The i-th of n versions, newest first: strongest in the theme's direction, so the newest stands out on either
 * background. Among many, every other one is a step off that scale, which tells neighbours apart.
 */
export function versionColor(family: AppFamily, i: number, n: number, dark: boolean): string {
  const t = n > 1 ? i / (n - 1) : 0;
  const step = n > 8 ? 11 : 0;
  const off = t * ((dark ? 44 : 52) - step) + (i % 2) * step;
  const light = dark ? 72 - off : 30 + off;
  return `hsl(${HUE[family]} ${dark ? 70 : 68}% ${light.toFixed(1)}%)`;
}

export function VersionsPage() {
  const versions = useQuery({
    queryKey: ["app-versions"],
    queryFn: () => api<VersionsResponse>("/api/analytics/app-versions"),
    refetchInterval: 300_000,
  });
  return (
    <PageFrame>
      <PageHeading
        title="App versions"
        meta={versions.data ? `${new Date(versions.data.as_of).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })}` : undefined}
      />
      {versions.isError && <ErrorAlert onRetry={() => versions.refetch()}>{errorText(versions.error)}</ErrorAlert>}
      <div className="grid gap-6 min-[1180px]:grid-cols-2">
        {versions.data
          ? versions.data.families.map((f) => <FamilyCard key={f.family} family={f} />)
          : [0, 1].map((i) => <Skeleton key={i} className="h-[420px] rounded-[14px]" />)}
      </div>
      <Adoption />
      <MinimumVersions />
    </PageFrame>
  );
}

function FamilyCard({ family: f }: { family: Family }) {
  const dark = useTheme().resolved === "dark";
  const [detail, setDetail] = React.useState<string | null>(null);
  const color = (i: number) => versionColor(f.family, i, f.versions.length, dark);

  return (
    <Card
      title={FAMILY_NAME[f.family]}
      aside={
        <span className="text-[13px] text-ink-3">
          <span className="font-semibold text-ink tabular-nums">{num(f.devices)}</span> devices
        </span>
      }
    >
      {/* One segment per version, each at least 6px wide however few devices it has, or less where they would not fit. */}
      <div role="group" aria-label={`${FAMILY_NAME[f.family]} by version`} className="flex h-9 w-full gap-[2px]">
        {f.versions.map((v, i) => {
          const text = `${versionLabel(v.version)}: ${num(v.devices)} devices, ${share(v.devices, f.devices)}`;
          return (
            <button
              key={v.version}
              type="button"
              aria-label={text}
              title={text}
              onClick={() => setDetail(v.version)}
              className="h-full first:rounded-l-md last:rounded-r-md hover:brightness-110 focus-visible:z-[1]"
              style={{ flex: `${v.devices} 1 0`, minWidth: `min(6px, ${100 / f.versions.length}% - 2px)`, background: color(i) }}
            />
          );
        })}
      </div>
      <ul className="flex flex-col">
        {f.versions.map((v, i) => (
          <li
            key={v.version}
            className="flex items-center gap-3 border-b border-divider px-1 py-1.5 text-[13px] last:border-b-0"
          >
            <span aria-hidden="true" className="size-3 shrink-0 rounded-[3px]" style={{ background: color(i) }} />
            <span className="min-w-0 flex-1 tabular-nums">
              <span className="font-semibold">{versionLabel(v.version)}</span>{" "}
              <span className="text-ink-3">({v.builds.map((b) => b.build ?? "unknown").join(", ")})</span>
            </span>
            <span className="w-10 text-right font-medium tabular-nums">{num(v.devices)}</span>
            <span className="w-12 text-right text-xs text-ink-3 tabular-nums">{share(v.devices, f.devices)}</span>
            <Button variant="line" size="sm" className="h-7" onClick={() => setDetail(v.version)} aria-label={`Details for ${versionLabel(v.version)}`}>
              Details
            </Button>
          </li>
        ))}
        {f.not_reported > 0 && (
          <li className="flex min-h-10 items-center gap-3 px-1 text-[13px] text-ink-3">
            <span aria-hidden="true" className="size-3 shrink-0 rounded-[3px] border border-dashed border-dot-off" />
            <span className="flex-1">Not reported</span>
            <span className="w-10 text-right tabular-nums">{num(f.not_reported)}</span>
            <span className="w-12 text-right text-xs tabular-nums">{share(f.not_reported, f.devices)}</span>
            <span className="w-16" />
          </li>
        )}
      </ul>
      {detail && <VersionDialog family={f.family} version={detail} onClose={() => setDetail(null)} />}
    </Card>
  );
}

// App versions (Q16, Q26, Q66): per app family, one bar segment per minor
// release with its exact count, shaded newest (strongest) to oldest, each
// opening its patch versions, builds and platforms; a version opens its full
// split. Below, daily adoption since the record began, and the minimum
// versions (phase 2).

import * as React from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorAlert, PageHeading } from "@/components/page";
import { useTheme } from "@/hooks/use-theme";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { platformLabel } from "@/lib/platform";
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
const PLATFORMS: Record<AppFamily, string> = { apple: "iOS, iPadOS, macOS, watchOS", android: "Android, Wear OS" };

/** The i-th of n minors, newest first: strongest in the theme's direction, so the newest stands out on either background. */
export function minorColor(family: AppFamily, i: number, n: number, dark: boolean): string {
  const t = n > 1 ? i / (n - 1) : 0;
  const light = dark ? 72 - t * 44 : 30 + t * 52;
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
        group="Analytics"
        title="App versions"
        meta={versions.data ? `Signed-in devices by the version each last reported · ${new Date(versions.data.as_of).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })}` : undefined}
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
  const [open, setOpen] = React.useState<string | null>(() => [...f.minors].sort((a, b) => b.devices - a.devices)[0]?.minor ?? null);
  const [detail, setDetail] = React.useState<string | null>(null);
  const n = f.minors.length;
  const color = (i: number) => minorColor(f.family, i, n, dark);
  const listId = React.useId();

  return (
    <Card
      title={FAMILY_NAME[f.family]}
      aside={
        <span className="text-[13px] text-ink-3">
          <span className="font-semibold text-ink tabular-nums">{num(f.devices)}</span> devices · {PLATFORMS[f.family]}
        </span>
      }
    >
      {/* One segment per minor, each at least 6px wide however few devices it has. */}
      <div role="group" aria-label={`${FAMILY_NAME[f.family]} by minor release`} className="flex h-9 w-full gap-[2px]">
        {f.minors.map((m, i) => (
          <button
            key={m.minor}
            type="button"
            aria-pressed={open === m.minor}
            aria-controls={`${listId}-${m.minor}`}
            aria-label={`${m.minor}: ${num(m.devices)} devices, ${share(m.devices, f.devices)}`}
            title={`${m.minor}: ${num(m.devices)} · ${share(m.devices, f.devices)}`}
            onClick={() => setOpen(open === m.minor ? null : m.minor)}
            className={cn(
              "h-full min-w-[6px] first:rounded-l-md last:rounded-r-md hover:brightness-110 focus-visible:z-[1]",
              open === m.minor && "outline-2 outline-offset-2 outline-ink",
            )}
            style={{ flex: `${m.devices} 1 0`, background: color(i) }}
          />
        ))}
      </div>
      <ul className="flex flex-col">
        {f.minors.map((m, i) => {
          const expanded = open === m.minor;
          return (
            <li key={m.minor} id={`${listId}-${m.minor}`} className="border-b border-divider last:border-b-0">
              <button
                type="button"
                aria-expanded={expanded}
                onClick={() => setOpen(expanded ? null : m.minor)}
                className="flex min-h-10 w-full items-center gap-3 rounded-md px-1 text-left text-[13px] hover:bg-row-hover"
              >
                {expanded ? <ChevronDown aria-hidden="true" className="size-4 text-ink-3" /> : <ChevronRight aria-hidden="true" className="size-4 text-ink-3" />}
                <span aria-hidden="true" className="size-3 shrink-0 rounded-[3px]" style={{ background: color(i) }} />
                <span className="w-12 font-semibold tabular-nums">{m.minor}</span>
                <span className="flex-1 text-ink-3">
                  {m.versions.length} {m.versions.length === 1 ? "version" : "versions"}
                </span>
                <span className="w-14 text-right font-medium tabular-nums">{num(m.devices)}</span>
                <span className="w-12 text-right text-xs text-ink-3 tabular-nums">{share(m.devices, f.devices)}</span>
              </button>
              {expanded && (
                <ul aria-label={`${m.minor} versions`} className="mb-2 ml-7 flex flex-col gap-1.5">
                  {m.versions.map((v) => (
                    <li key={v.version} className="grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-x-3 gap-y-1.5 rounded-lg bg-ground px-3 py-2 text-[13px] min-[560px]:grid-cols-[104px_minmax(0,1fr)_auto_auto]">
                      <span className="font-mono text-xs font-medium">{versionLabel(v.version)}</span>
                      <span className="col-span-3 row-start-2 flex flex-wrap gap-1.5 text-xs whitespace-nowrap text-ink-2 min-[560px]:col-span-1 min-[560px]:row-start-1 min-[560px]:col-start-2">
                        {v.builds.map((b) => (
                          <span key={b.build ?? "none"} className="rounded-md border border-line bg-surface px-1.5 py-0.5 tabular-nums">
                            <span className="text-ink-3">build</span> {b.build ?? "unknown"} · {num(b.devices)}
                          </span>
                        ))}
                        {v.platforms.length > 1 &&
                          v.platforms.map((p) => (
                            <span key={p.platform} className="rounded-md px-1.5 py-0.5 tabular-nums">
                              {platformLabel(p.platform)} {num(p.devices)}
                            </span>
                          ))}
                      </span>
                      <span className="w-12 text-right font-medium tabular-nums">{num(v.devices)}</span>
                      <Button variant="line" size="sm" className="h-7" onClick={() => setDetail(v.version)} aria-label={`Details for ${versionLabel(v.version)}`}>
                        Details
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </li>
          );
        })}
        {f.not_reported > 0 && (
          <li className="flex min-h-10 items-center gap-3 px-1 text-[13px] text-ink-3">
            <span className="size-4" />
            <span aria-hidden="true" className="size-3 shrink-0 rounded-[3px] border border-dashed border-dot-off" />
            <span className="flex-1">Not reported</span>
            <span className="w-14 text-right tabular-nums">{num(f.not_reported)}</span>
            <span className="w-12 text-right text-xs tabular-nums">{share(f.not_reported, f.devices)}</span>
          </li>
        )}
      </ul>
      {detail && <VersionDialog family={f.family} version={detail} onClose={() => setDetail(null)} />}
    </Card>
  );
}

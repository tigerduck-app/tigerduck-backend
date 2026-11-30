// Overview: "is everything OK" (Q2) as a bento of seven status lights (Q39),
// each with the states a light can be in when its data is missing, old or
// failed to load (Q54), under the students activity chart. Infrastructure
// stays in Grafana (Q13), linked from the sidebar.

import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ErrorAlert, PageHeading } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { usePendingCount } from "@/shell/AppSidebar";
import { PageFrame } from "@/shell/Page";
import { ActivityCard } from "./ActivityCard";
import { isAlert } from "./lights";
import { LightTile, ReviewTile } from "./tiles";
import type { LightKey, Overview } from "./types";

const MOCK = import.meta.env.MODE === "mock";

// After the activity chart: the review card, push across two columns, five single cells (two full rows).
const CELLS: [LightKey, string][] = [
  ["reviews", ""],
  ["push", "col-span-2 phone:col-span-1"],
  ["backend", ""],
  ["moodle_queue", ""],
  ["school", ""],
  ["backup", ""],
  ["tls", ""],
];

const VARIANTS = [
  ["today", "Today"],
  ["later", "All records"],
  ["degraded", "Degraded"],
] as const;

export function OverviewPage() {
  const [params, setParams] = useSearchParams();
  const setVariant = (v: string) => setParams(v === "today" ? {} : { variant: v }, { replace: true });
  const variant = VARIANTS.find(([v]) => v === params.get("variant"))?.[0] ?? "today";
  const overview = useQuery({
    queryKey: ["overview", variant],
    queryFn: () => api<Overview>(`/api/overview${MOCK ? `?variant=${variant}` : ""}`),
    refetchInterval: 60_000,
  });
  const pending = usePendingCount();
  const live = pending !== undefined && variant === "today";
  const lights = overview.data?.lights.map((l) => (l.key === "reviews" && live ? { ...l, value: String(pending) } : l));
  const reviews = overview.data && (live ? { ...overview.data.reviews, pending } : overview.data.reviews);
  const attention = lights?.filter(isAlert).length ?? 0;
  const missing = lights?.filter((l) => l.state === "no_data" || l.state === "stale" || l.state === "unknown").length ?? 0;

  return (
    <PageFrame>
      <PageHeading
        title="Overview"
        actions={
          MOCK && (
            <ToggleGroup type="single" variant="outline" size="sm" value={variant} onValueChange={(v) => v && setVariant(v)} aria-label="Mock data">
                {VARIANTS.map(([v, label]) => (
                  <ToggleGroupItem key={v} value={v}>
                    {label}
                  </ToggleGroupItem>
                ))}
            </ToggleGroup>
          )
        }
      />
      {lights && (
        <p aria-live="polite" className="-mt-3 text-[13px] text-ink-3">
          {attention ? `${attention} need${attention === 1 ? "s" : ""} attention` : "Nothing needs attention"}
          {missing > 0 && ` · ${missing} no data`}
          {overview.data && ` · updated ${new Date(overview.data.generated_at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}`}
        </p>
      )}
      {overview.isError && <ErrorAlert onRetry={() => overview.refetch()}>{errorText(overview.error)}</ErrorAlert>}
      <ul
        aria-label="Status"
        className="grid flex-1 grid-flow-row-dense grid-cols-2 grid-rows-[minmax(min(250px,28svh),1fr)] auto-rows-auto gap-3 phone:grid-cols-1 phone:grid-rows-[380px] @4xl/app:grid-cols-4"
      >
        <li className="col-span-full flex">
          <ActivityCard />
        </li>
        {CELLS.map(([key, span]) => {
          const l = lights?.find((x) => x.key === key);
          return (
            <li key={key} className={cn("flex min-w-0", span)}>
              {!l || !reviews ? (
                <Skeleton className="h-[148px] flex-1 rounded-[14px]" />
              ) : key === "reviews" ? (
                <ReviewTile light={l} stats={reviews} />
              ) : (
                <LightTile light={l} wide={key === "push"} />
              )}
            </li>
          );
        })}
      </ul>
    </PageFrame>
  );
}

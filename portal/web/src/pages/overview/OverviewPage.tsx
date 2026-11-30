// Overview: "is everything OK" (Q2) as seven status lights (Q39), each with
// the states a light can be in when its data is missing, old or failed to
// load (Q54). Infrastructure stays in Grafana (Q13). The mock offers four
// layouts of the same lights; the owner keeps one.

import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { ExternalLink } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ErrorAlert, PageHeading, Panel } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { usePendingCount } from "@/shell/AppSidebar";
import { GRAFANA_URL } from "@/shell/nav";
import { PageFrame } from "@/shell/Page";
import { isAlert } from "./lights";
import { LAYOUTS, OverviewLayout, type Layout } from "./layouts";
import type { Overview } from "./types";

const MOCK = import.meta.env.MODE === "mock";

const VARIANTS = [
  ["today", "Today"],
  ["later", "All records"],
  ["degraded", "Degraded"],
] as const;

export function OverviewPage() {
  const [params, setParams] = useSearchParams();
  const pick = (key: string, value: string, fallback: string) =>
    setParams((old) => {
      const p = new URLSearchParams(old);
      if (value === fallback) p.delete(key);
      else p.set(key, value);
      return p;
    }, { replace: true });
  const layout: Layout = LAYOUTS.find((l) => l === params.get("layout")) ?? "a";
  const variant = VARIANTS.find(([v]) => v === params.get("variant"))?.[0] ?? "today";
  const overview = useQuery({
    queryKey: ["overview", variant],
    queryFn: () => api<Overview>(`/api/overview${MOCK ? `?variant=${variant}` : ""}`),
    refetchInterval: 60_000,
  });
  const pending = usePendingCount();
  const lights = overview.data?.lights.map((l) => (l.key === "reviews" && pending !== undefined && variant === "today" ? { ...l, value: String(pending) } : l));
  const attention = lights?.filter(isAlert).length ?? 0;
  const missing = lights?.filter((l) => l.state === "no_data" || l.state === "stale" || l.state === "unknown").length ?? 0;

  return (
    <PageFrame>
      <PageHeading
        title="Overview"
        actions={
          MOCK && (
            <div className="flex flex-wrap gap-2">
              <ToggleGroup type="single" variant="outline" size="sm" value={layout} onValueChange={(v) => v && pick("layout", v, "a")} aria-label="Layout">
                {LAYOUTS.map((l) => (
                  <ToggleGroupItem key={l} value={l} className="w-9">
                    {l.toUpperCase()}
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
              <ToggleGroup type="single" variant="outline" size="sm" value={variant} onValueChange={(v) => v && pick("variant", v, "today")} aria-label="Mock data">
                {VARIANTS.map(([v, label]) => (
                  <ToggleGroupItem key={v} value={v}>
                    {label}
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
            </div>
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
      {lights ? <OverviewLayout layout={layout} lights={lights} /> : <Skeleton className="h-[320px] rounded-[14px]" />}
      <Panel title="Grafana">
        <div className="flex flex-wrap gap-2 px-6 py-4 phone:px-4">
          {[
            ["Servers", "d/node"],
            ["Database", "d/postgres"],
            ["Containers", "d/cadvisor"],
            ["Logs", "explore"],
          ].map(([name, path]) => (
            <a
              key={name}
              href={`${GRAFANA_URL}${path}`}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-[9px] border border-field bg-surface px-3 py-1.5 text-[13px] hover:bg-row-hover"
            >
              {name}
              <ExternalLink aria-label="Grafana, opens in a new tab" className="size-3.5 text-ink-3" />
            </a>
          ))}
        </div>
      </Panel>
    </PageFrame>
  );
}

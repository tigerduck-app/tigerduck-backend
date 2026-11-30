// Overview: "is everything OK" (Q2) as seven status lights (Q39), each with
// written thresholds and the states a light can be in when its data is
// missing, old or failed to load (Q54). Infrastructure stays in Grafana (Q13).

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ChevronRight, ExternalLink } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ErrorAlert, PageHeading, Panel, Pill, type Tone } from "@/components/page";
import { MockNote } from "@/components/mock-note";
import { api, errorText } from "@/lib/api";
import { ago } from "@/lib/format";
import { cn } from "@/lib/cn";
import { usePendingCount } from "@/shell/AppSidebar";
import { GRAFANA_URL } from "@/shell/nav";
import { PageFrame } from "@/shell/Page";
import type { Light, LightKey, LightState, Overview } from "./types";

type Def = { title: string; to: string; thresholds: [green: string, amber: string, red: string] };

/** The written thresholds (Q54); the backend evaluates the same numbers. */
const LIGHTS: Record<LightKey, Def> = {
  backend: {
    title: "Backend and jobs",
    to: "/stack",
    thresholds: ["Every container up; every job succeeded on time", "A job late (over 2× its interval) or failed once", "A container down, or a job failed 3 runs in a row"],
  },
  moodle_queue: {
    title: "Moodle sync queue",
    to: "/moodle",
    thresholds: ["Oldest pending under 10 min; under 1% failing", "Oldest pending 10–60 min, or 1–5% failing", "Oldest pending over 60 min, over 5% failing, or paused"],
  },
  push: {
    title: "Push, last 24 h",
    to: "/analytics/push",
    thresholds: ["99% or more accepted by Apple or Google", "97–99% accepted", "Under 97% accepted"],
  },
  school: {
    title: "School servers",
    to: "/analytics/sync",
    thresholds: ["Moodle, course system and bulletins each 98%+ in the last hour, p95 under 3 s", "Any of them 90–98%, or p95 3–10 s", "Any under 90%, or none succeeded for 15 min"],
  },
  reviews: {
    title: "Announcements to review",
    to: "/course-announcements",
    thresholds: ["Nothing waiting over 24 h", "Oldest waiting 1–3 d, or over 20 waiting", "Oldest waiting over 3 d"],
  },
  backup: {
    title: "Last backup",
    to: "/backup",
    thresholds: ["Succeeded within 8 h 30 min (daily backup: 26 h)", "8 h 30 min–16 h 30 min ago, or the last run failed (daily backup: 26–50 h)", "Over 16 h 30 min ago, or the last two runs failed (daily backup: over 50 h)"],
  },
  tls: {
    title: "TLS pin expiry",
    to: "/tls-pins",
    thresholds: ["Every pin set valid for over 60 d", "A pin set expires in 30–60 d", "Under 30 d, or a host's chain matches no pin"],
  },
};

const STATE: Record<LightState, { word: string; tone: Tone; dot: string }> = {
  ok: { word: "OK", tone: "success", dot: "bg-dot-ok" },
  warn: { word: "Attention", tone: "warning", dot: "bg-dot-warn" },
  bad: { word: "Problem", tone: "danger", dot: "bg-dot-bad" },
  no_data: { word: "No data", tone: "neutral", dot: "bg-dot-off" },
  stale: { word: "Stale", tone: "neutral", dot: "border-2 border-dot-off bg-transparent" },
  unknown: { word: "Unknown", tone: "neutral", dot: "border-2 border-dashed border-dot-off bg-transparent" },
};

const VARIANTS = [
  ["today", "Today"],
  ["later", "All records"],
  ["degraded", "Degraded"],
] as const;

export function OverviewPage() {
  const [variant, setVariant] = useState<string>("today");
  const overview = useQuery({
    queryKey: ["overview", variant],
    queryFn: () => api<Overview>(`/api/overview${import.meta.env.MODE === "mock" ? `?variant=${variant}` : ""}`),
    refetchInterval: 60_000,
  });
  const pending = usePendingCount();
  const lights = overview.data?.lights.map((l) => (l.key === "reviews" && pending !== undefined && variant === "today" ? { ...l, value: String(pending) } : l));
  const attention = lights?.filter((l) => l.state === "warn" || l.state === "bad").length ?? 0;
  const missing = lights?.filter((l) => l.state === "no_data" || l.state === "stale" || l.state === "unknown").length ?? 0;

  return (
    <PageFrame>
      <PageHeading
        group="Portal"        title="Overview"
        actions={
          import.meta.env.MODE === "mock" && (
            <div className="flex items-center gap-2">
              <MockNote>variant</MockNote>
              <ToggleGroup type="single" variant="outline" size="sm" value={variant} onValueChange={(v) => v && setVariant(v)} aria-label="Mock data">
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
          {missing > 0 && ` · ${missing} without current data`}
          {overview.data && ` · updated ${new Date(overview.data.generated_at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}`}
        </p>
      )}
      {overview.isError && <ErrorAlert onRetry={() => overview.refetch()}>{errorText(overview.error)}</ErrorAlert>}
      <ul aria-label="Status lights" className="grid grid-cols-[repeat(auto-fill,minmax(250px,1fr))] gap-4">
        {lights
          ? lights.map((l) => (
              <li key={l.key}>
                <LightCard light={l} />
              </li>
            ))
          : Array.from({ length: 7 }, (_, i) => (
              <li key={i}>
                <Skeleton className="h-[188px] rounded-[14px]" />
              </li>
            ))}
      </ul>
      <Panel title="Infrastructure">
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

function LightCard({ light }: { light: Light }) {
  const def = LIGHTS[light.key];
  const s = STATE[light.state];
  const quiet = light.state === "no_data" || light.state === "unknown";
  return (
    <article
      className={cn(
        "relative flex h-full flex-col gap-2 rounded-[14px] border border-line bg-surface px-5 pt-4 pb-3 transition-colors hover:bg-row-hover",
        light.state === "bad" && "border-dot-bad/50",
      )}
    >
      <header className="flex items-center gap-2">
        <span aria-hidden="true" className={cn("size-2.5 shrink-0 rounded-full", s.dot)} />
        <h2 className="flex-1 text-[13px] font-medium text-ink-2">
          <Link to={def.to} className="after:absolute after:inset-0 after:rounded-[14px] focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:outline-link">
            {def.title}
          </Link>
        </h2>
        <ChevronRight aria-hidden="true" className="size-4 text-ink-3" />
      </header>
      <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1">
        <p className={cn("text-[28px] leading-tight font-semibold tabular-nums", quiet && "text-[20px] text-ink-3", light.state === "stale" && "text-ink-3")}>
          {light.value ?? s.word}
        </p>
        {light.value !== null && <Pill tone={s.tone}>{s.word}</Pill>}
      </div>
      <p className="min-h-[2.6em] text-[13px] text-ink-2">
        {light.state === "no_data" ? `Needs ${light.needs}` : light.state === "unknown" ? light.error : light.detail}
      </p>
      <p className="text-xs text-ink-3">
        {light.state === "stale" && light.as_of
          ? `As of ${ago(light.as_of)}, then ${STATE[light.last_state ?? "ok"].word}`
          : light.as_of
            ? `Measured ${ago(light.as_of)}`
            : " "}
      </p>
      <details className="relative z-[1] mt-auto border-t border-divider pt-2 text-xs text-ink-3 [&[open]>summary]:mb-1.5">
        <summary className="w-fit cursor-pointer rounded hover:text-ink">Thresholds</summary>
        <dl className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-1">
          {(["ok", "warn", "bad"] as const).map((k, i) => (
            <div key={k} className="contents">
              <dt className="flex items-center gap-1.5 text-ink-2">
                <span aria-hidden="true" className={cn("size-2 rounded-full", STATE[k].dot)} />
                {["Green", "Amber", "Red"][i]}
              </dt>
              <dd>{def.thresholds[i]}</dd>
            </div>
          ))}
          <dt className="flex items-center gap-1.5 text-ink-2">
            <span aria-hidden="true" className={cn("size-2 rounded-full", STATE.stale.dot)} />
            Stale
          </dt>
          <dd>Measured over {light.stale_after_s >= 3600 ? `${Math.round(light.stale_after_s / 3600)} h` : `${Math.round(light.stale_after_s / 60)} min`} ago</dd>
        </dl>
      </details>
    </article>
  );
}

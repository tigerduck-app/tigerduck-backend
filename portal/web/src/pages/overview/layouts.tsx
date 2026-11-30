// Four layouts of the same lights, for the owner to compare in the mock.

import { Link } from "react-router-dom";
import { ChevronRight, CircleCheck } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, Panel } from "@/components/page";
import { cn } from "@/lib/cn";
import { day, useStats } from "@/pages/analytics/stats";
import { Card } from "@/pages/status/Card";
import { ColumnChart, Spark } from "@/pages/status/charts";
import { GROUPS, isAlert, LIGHTS, lineOf, pointsOf, STATE, StateDot, valueOf, whenOf } from "./lights";
import type { Light, LightKey } from "./types";

export const LAYOUTS = ["a", "b", "c", "d"] as const;
export type Layout = (typeof LAYOUTS)[number];

export function OverviewLayout({ layout, lights }: { layout: Layout; lights: Light[] }) {
  if (layout === "b") return <Bento lights={lights} />;
  if (layout === "c") return <StatusList lights={lights} />;
  if (layout === "d") return <TodayAndHealth lights={lights} />;
  return <StripAndAttention lights={lights} />;
}

const ROW_LINK = "outline-link -outline-offset-2 hover:bg-row-hover focus-visible:outline-2";
const NoData = () => <p className="py-12 text-center text-[13px] text-ink-3">No data</p>;
const byKey = (lights: Light[], key: LightKey) => lights.find((l) => l.key === key);

function LightChart({ light }: { light: Light }) {
  const unit = LIGHTS[light.key].unit ?? String;
  return (
    <ColumnChart
      points={pointsOf(light)}
      aria={`${LIGHTS[light.key].title}, ${light.history?.length ?? 0} ${LIGHTS[light.key].daily ? "days" : "hours"}`}
      tip={(p) => [unit(p.value), p.label]}
      className="gap-0.5"
    />
  );
}

/** A: the seven lights in one strip, then what needs attention beside two charts. */
function StripAndAttention({ lights }: { lights: Light[] }) {
  const stats = useStats();
  const push = byKey(lights, "push");
  const alerts = lights.filter(isAlert).sort((a, b) => Number(b.state === "bad") - Number(a.state === "bad"));
  return (
    <>
      <ul aria-label="Status lights" className="flex flex-wrap gap-px overflow-hidden rounded-[14px] border border-line bg-line">
        {lights.map((l) => (
          <li key={l.key} className="flex min-w-0 flex-[1_1_148px] bg-surface">
            <Link to={LIGHTS[l.key].to} className={cn("flex min-w-0 flex-1 flex-col gap-1.5 px-4 py-3.5", ROW_LINK)}>
              <span className="flex items-center gap-2 text-[13px] text-ink-2">
                <StateDot state={l.state} />
                <span className="truncate">{LIGHTS[l.key].short}</span>
              </span>
              <span className={cn("truncate text-[22px] leading-tight font-semibold tabular-nums", STATE[l.state].text)}>{valueOf(l)}</span>
            </Link>
          </li>
        ))}
      </ul>
      <div className="grid grid-cols-2 items-start gap-6 tablet:grid-cols-1">
        <Panel title="Needs attention">
          {alerts.length ? (
            <ul className="divide-y divide-divider">
              {alerts.map((l) => (
                <li key={l.key}>
                  <Link to={LIGHTS[l.key].to} className={cn("flex items-center gap-3 px-6 py-3.5 phone:px-4", ROW_LINK)}>
                    <StateDot state={l.state} />
                    <span className="min-w-0 flex-1">
                      <span className="block text-[14px] font-medium">{LIGHTS[l.key].title}</span>
                      {lineOf(l) && <span className="block truncate text-[13px] text-ink-2">{lineOf(l)}</span>}
                    </span>
                    <span className={cn("shrink-0 text-[17px] font-semibold tabular-nums", STATE[l.state].text)}>{valueOf(l)}</span>
                    <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-ink-3" />
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState icon={CircleCheck} title="Nothing needs attention" />
          )}
        </Panel>
        <div className="flex min-w-0 flex-col gap-6">
          <Card title="Push accepted, last 24 h">{push?.history ? <LightChart light={push} /> : <NoData />}</Card>
          <Card title="Active, last 30 days">
            {stats.data ? (
              <ColumnChart
                points={stats.data.active.daily.slice(-30).map((d) => ({ label: day(d.day), value: d.users }))}
                aria="Active students per day, last 30 days"
                tip={(p) => [`${p.value.toLocaleString("en-US")} active`, p.label]}
                className="gap-0.5"
              />
            ) : (
              <Skeleton className="h-[187px]" />
            )}
          </Card>
        </div>
      </div>
    </>
  );
}

// B: reviews 2x2, push and school 2x1, four single cells: twelve cells, no orphan.
const BENTO: [LightKey, "lg" | "wide" | "sm", string][] = [
  ["reviews", "lg", "col-span-2 row-span-2 tablet:row-span-1 phone:col-span-1"],
  ["push", "wide", "col-span-2 phone:col-span-1"],
  ["school", "wide", "col-span-2 phone:col-span-1"],
  ["backend", "sm", ""],
  ["moodle_queue", "sm", ""],
  ["backup", "sm", ""],
  ["tls", "sm", ""],
];

function Bento({ lights }: { lights: Light[] }) {
  return (
    <ul aria-label="Status lights" className="grid grid-cols-4 gap-4 tablet:grid-cols-2 phone:grid-cols-1">
      {BENTO.map(([key, size, span]) => {
        const l = byKey(lights, key);
        return l ? (
          <li key={key} className={cn("flex min-w-0", span)}>
            <Tile light={l} size={size} />
          </li>
        ) : null;
      })}
    </ul>
  );
}

function Tile({ light: l, size }: { light: Light; size: "lg" | "wide" | "sm" }) {
  const when = whenOf(l);
  return (
    <article
      className={cn(
        "relative flex min-h-[148px] min-w-0 flex-1 flex-col gap-2 rounded-[14px] border border-line bg-surface px-5 pt-4 pb-4 transition-colors hover:bg-row-hover",
        l.state === "bad" && "border-dot-bad/50",
      )}
    >
      <header className="flex items-center gap-2">
        <StateDot state={l.state} />
        <h2 className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink-2">
          <Link
            to={LIGHTS[l.key].to}
            className="after:absolute after:inset-0 after:rounded-[14px] focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:outline-link"
          >
            {LIGHTS[l.key].title}
          </Link>
        </h2>
        {when && (
          <time dateTime={l.as_of!} className="shrink-0 text-xs text-ink-3">
            {when}
          </time>
        )}
      </header>
      <p
        className={cn(
          "font-semibold leading-none tracking-[-0.01em] tabular-nums",
          size === "lg" ? "text-[64px]" : size === "wide" ? "text-[36px]" : "text-[28px]",
          STATE[l.state].text,
        )}
      >
        {valueOf(l)}
      </p>
      {lineOf(l) && <p className="text-[13px] text-ink-2">{lineOf(l)}</p>}
      {size === "lg" && l.history && (
        <div className="relative z-[1] mt-auto pt-2">
          <LightChart light={l} />
        </div>
      )}
      {size === "wide" && l.history && <Spark values={l.history.map((p) => p.value)} className="mt-auto h-10" />}
    </article>
  );
}

/** C: a status page, grouped, one row per light. */
function StatusList({ lights }: { lights: Light[] }) {
  return GROUPS.map((group) => {
    const rows = lights.filter((l) => LIGHTS[l.key].group === group);
    return rows.length ? (
      <Panel key={group} title={group}>
        <ul className="divide-y divide-divider">
          {rows.map((l) => {
            const when = whenOf(l);
            return (
              <li key={l.key}>
                <Link to={LIGHTS[l.key].to} className={cn("flex min-h-14 items-center gap-3 px-6 py-2.5 phone:px-4", ROW_LINK)}>
                  <StateDot state={l.state} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[14px] font-medium">{LIGHTS[l.key].title}</span>
                    {l.state === "unknown" && <span className="block truncate text-xs text-ink-3">{l.error}</span>}
                    {when && <span className="hidden text-xs text-ink-3 phone:block">{when}</span>}
                  </span>
                  <span className={cn("w-24 shrink-0 text-right text-[15px] font-semibold tabular-nums", STATE[l.state].text)}>{valueOf(l)}</span>
                  <span className="w-24 shrink-0 text-right text-xs text-ink-3 phone:hidden">
                    {when && <time dateTime={l.as_of!}>{when}</time>}
                  </span>
                  <span className="w-32 shrink-0 phone:hidden">{l.history && <Spark values={l.history.map((p) => p.value)} className="mt-0 h-6" />}</span>
                </Link>
              </li>
            );
          })}
        </ul>
      </Panel>
    ) : null;
  });
}

/** D: what to act on today in large type, the seven lights in a column beside it. */
function TodayAndHealth({ lights }: { lights: Light[] }) {
  const today = [
    byKey(lights, "reviews"),
    byKey(lights, "tls"),
    ...lights.filter((l) => l.state === "bad" && l.key !== "reviews" && l.key !== "tls"),
  ].filter((l): l is Light => !!l);
  return (
    <div className="grid grid-cols-[minmax(0,2fr)_minmax(0,1fr)] items-start gap-6 tablet:grid-cols-1">
      <Panel title="Today" className="overflow-hidden">
        <ul className="grid grid-cols-2 gap-px bg-divider phone:grid-cols-1">
          {today.map((l, i) => (
            <li key={l.key} className={cn("flex bg-surface", i === 0 && today.length % 2 === 1 && "col-span-2 phone:col-span-1")}>
              <Link to={LIGHTS[l.key].to} className={cn("flex min-w-0 flex-1 flex-col gap-1 px-6 py-5 phone:px-4", ROW_LINK)}>
                <span className={cn("text-[44px] leading-none font-semibold tracking-[-0.01em] tabular-nums", STATE[l.state].text)}>{valueOf(l)}</span>
                <span className="mt-2 flex items-center gap-2 text-[15px] font-medium">
                  <StateDot state={l.state} />
                  {LIGHTS[l.key].title}
                </span>
                {lineOf(l) && <span className="text-[13px] text-ink-2">{lineOf(l)}</span>}
              </Link>
            </li>
          ))}
        </ul>
      </Panel>
      <Panel title="Status">
        <ul className="divide-y divide-divider">
          {lights.map((l) => (
            <li key={l.key}>
              <Link to={LIGHTS[l.key].to} className={cn("flex items-center gap-2.5 px-5 py-2.5 text-[13px] phone:px-4", ROW_LINK)}>
                <StateDot state={l.state} />
                <span className="min-w-0 flex-1 truncate">{LIGHTS[l.key].short}</span>
                <span className={cn("shrink-0 font-semibold tabular-nums", STATE[l.state].text)}>{valueOf(l)}</span>
              </Link>
            </li>
          ))}
        </ul>
      </Panel>
    </div>
  );
}

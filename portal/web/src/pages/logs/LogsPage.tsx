// Logs over Loki (Q20): a range within Loki's one year, level and service
// filters, a text filter, and a filter by student or device on the ids lines
// already carry. The range, levels and services are in the URL; the text and
// the student or device stay in the POST body (Q63). Live mode polls.

import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { useVirtualizer } from "@tanstack/react-virtual";
import { ExternalLink, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { FacetFilter } from "@/components/list-table";
import { ErrorAlert, PageHeading, Pill, Switch } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { useGrafanaUrl } from "@/shell/nav";
import { PageFrame } from "@/shell/Page";
import { SERVICES, type LogLevel, type LogQuery, type LogResult, type LokiLine } from "./types";

const RANGES: [string, string, number][] = [
  ["15m", "Last 15 minutes", 15],
  ["1h", "Last hour", 60],
  ["6h", "Last 6 hours", 360],
  ["24h", "Last 24 hours", 1440],
  ["7d", "Last 7 days", 10_080],
  ["30d", "Last 30 days", 43_200],
  ["90d", "Last 90 days", 129_600],
  ["1y", "Last year", 525_600],
];
const LEVELS: LogLevel[] = ["error", "warning", "info", "debug"];
const LEVEL_TONE = { error: "danger", warning: "warning", info: "info", debug: "neutral" } as const;
const POLL_MS = 2000;
const ROW = 34;
const LIMIT = 1000;

const listParam = (p: URLSearchParams, key: string) => (p.get(key) ?? "").split(",").filter(Boolean);
const clock = (iso: string) => {
  const d = new Date(iso);
  return `${d.toLocaleDateString("en-US", { month: "short", day: "numeric" })} ${d.toLocaleTimeString("en-GB")}.${String(d.getMilliseconds()).padStart(3, "0")}`;
};

/** Loki's `detected_level` values per level, as portal/app/logs.py reads them. */
const DETECTED: Record<LogLevel, string> = { error: "error|critical|fatal", warning: "warn|warning", info: "info|unknown", debug: "debug|trace" };

/** Grafana Explore on the same range and labels; the text filters stay out of the URL. */
function exploreUrl(grafana: string, minutes: number, levels: LogLevel[], services: string[]) {
  const selector = `{service=~"${services.join("|") || ".+"}"}${levels.length ? ` | detected_level=~"${levels.map((l) => DETECTED[l]).join("|")}"` : ""}`;
  const left = JSON.stringify({ datasource: "loki", queries: [{ refId: "A", expr: selector }], range: { from: `now-${minutes}m`, to: "now" } });
  return `${grafana}explore?left=${encodeURIComponent(left)}`;
}

export function LogsPage() {
  const grafana = useGrafanaUrl() ?? "";
  const [params, setParams] = useSearchParams();
  const range = RANGES.find(([k]) => k === params.get("range")) ?? RANGES[1];
  const levels = listParam(params, "level");
  const services = listParam(params, "service");
  const [draft, setDraft] = useState({ contains: "", kind: "student" as "student" | "device", subject: "" });
  const [sent, setSent] = useState(draft);
  const [live, setLive] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  const set = (key: string, value: string | null) =>
    setParams(
      (old) => {
        const p = new URLSearchParams(old);
        if (value) p.set(key, value);
        else p.delete(key);
        return p;
      },
      { replace: true },
    );

  const body: LogQuery = {
    from: new Date(now - range[2] * 60_000).toISOString(),
    to: new Date(now).toISOString(),
    levels: levels as LogLevel[],
    services,
    contains: sent.contains,
    subject: sent.subject.trim() ? { kind: sent.kind, text: sent.subject.trim() } : null,
    limit: LIMIT,
  };
  const q = useQuery({
    queryKey: ["logs", range[0], levels, services, sent, now],
    queryFn: () => api<LogResult>("/api/logs/query", { method: "POST", json: body }),
  });

  // Live mode appends what arrived since the newest line, newest first.
  const [fresh, setFresh] = useState<LokiLine[]>([]);
  const [liveError, setLiveError] = useState<unknown>(null);
  useEffect(() => setFresh([]), [q.data]);
  useEffect(() => {
    if (!live || !q.data) return;
    const t = setInterval(async () => {
      const newest = fresh[0]?.ts ?? q.data.lines[0]?.ts ?? body.from;
      try {
        const r = await api<LogResult>("/api/logs/query", { method: "POST", json: { ...body, to: new Date().toISOString(), after: newest } });
        setLiveError(null);
        if (r.lines.length) setFresh((old) => [...r.lines, ...old].slice(0, LIMIT));
      } catch (e) {
        setLiveError(e);
      }
    }, POLL_MS);
    return () => clearInterval(t);
  });
  const lines = [...fresh, ...(q.data?.lines ?? [])];

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setSent(draft);
    setNow(Date.now());
  };

  return (
    <PageFrame>
      <PageHeading
        title="Logs"
        actions={
          <Button asChild variant="line" size="form">
            <a href={exploreUrl(grafana, range[2], levels as LogLevel[], services)} target="_blank" rel="noreferrer">
              Grafana Explore
              <ExternalLink aria-label="opens in a new tab" />
            </a>
          </Button>
        }
      />
      <form onSubmit={submit} className="flex flex-col gap-3 rounded-[14px] border border-line bg-surface p-4" aria-label="Log search">
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex min-w-[170px] flex-col gap-1.5 text-[13px] font-medium">
            Range
            <Select value={range[0]} onValueChange={(v) => set("range", v === "1h" ? null : v)}>
              <SelectTrigger aria-label="Range">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {RANGES.map(([k, label]) => (
                  <SelectItem key={k} value={k}>
                    {label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </label>
          <label className="flex min-w-0 flex-[1_1_220px] flex-col gap-1.5 text-[13px] font-medium">
            Contains
            <Input value={draft.contains} onChange={(e) => setDraft({ ...draft, contains: e.target.value })} placeholder="Text in the line" />
          </label>
          <div className="flex min-w-0 flex-[1_1_300px] flex-col gap-1.5">
            <span id="subject-label" className="flex items-center gap-2 text-[13px] font-medium">
              Student or device
              {draft.kind === "student" && draft.subject.trim() && (
                <Pill tone="neutral" className="px-[7px] py-px text-[11px]" title="Recorded in the audit log without the search text">
                  Audited
                </Pill>
              )}
            </span>
            <div className="flex gap-2">
              <Select value={draft.kind} onValueChange={(v) => setDraft({ ...draft, kind: v as "student" | "device" })}>
                <SelectTrigger aria-label="Search by" className="w-[120px] shrink-0">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="student">Student</SelectItem>
                  <SelectItem value="device">Device</SelectItem>
                </SelectContent>
              </Select>
              <Input
                aria-labelledby="subject-label"
                value={draft.subject}
                onChange={(e) => setDraft({ ...draft, subject: e.target.value })}
                placeholder={draft.kind === "student" ? "Student ID or name" : "Either device ID"}
              />
            </div>
          </div>
          <Button type="submit" variant="ink" size="form">
            <Search />
            Search
          </Button>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <FacetFilter label="Level" values={q.data?.facets.level ?? LEVELS.map((value) => ({ value, count: 0 }))} selected={levels} onChange={(v) => set("level", v.join(",") || null)} format={(v) => v[0].toUpperCase() + v.slice(1)} />
          <FacetFilter label="Service" values={q.data?.facets.service ?? SERVICES.map((value) => ({ value, count: 0 }))} selected={services} onChange={(v) => set("service", v.join(",") || null)} />
          <Switch checked={live} onCheckedChange={setLive} className="ml-auto">
            Live
          </Switch>
        </div>
      </form>

      {q.isError && <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>}
      {live && liveError !== null && <ErrorAlert>Live update failed: {errorText(liveError)}</ErrorAlert>}
      {q.data?.subject && !q.data.subject.found && <ErrorAlert>No {q.data.subject.kind} matches that text.</ErrorAlert>}
      <p aria-live="polite" className="text-[13px] text-ink-3">
        {q.isFetching && !q.data ? "Searching…" : q.data ? `${lines.length.toLocaleString("en-US")} lines${q.data.truncated ? `, the newest ${LIMIT.toLocaleString("en-US")} shown` : ""}${live ? " · live" : ""}` : ""}
      </p>
      {q.isPending ? <Skeleton className="h-[480px] w-full rounded-[14px]" /> : <Lines lines={lines} />}
    </PageFrame>
  );
}

function Lines({ lines }: { lines: LokiLine[] }) {
  const box = useRef<HTMLDivElement>(null);
  const v = useVirtualizer({ count: lines.length, getScrollElement: () => box.current, estimateSize: () => ROW, overscan: 20 });
  if (lines.length === 0) return <p className="rounded-[14px] border border-line bg-surface px-6 py-10 text-center text-[13px] text-ink-3">No line matches.</p>;
  return (
    <div
      ref={box}
      tabIndex={0}
      role="region"
      aria-label="Log lines"
      className="relative h-[calc(100dvh-22rem)] min-h-[360px] overflow-auto rounded-[14px] border border-line bg-surface font-mono text-xs"
    >
      <ol aria-label="Log lines, newest first" className="relative" style={{ height: v.getTotalSize() }}>
        {v.getVirtualItems().map((item) => {
          const l = lines[item.index];
          return (
            <li
              key={item.key}
              aria-setsize={lines.length}
              aria-posinset={item.index + 1}
              className={cn("absolute inset-x-0 flex items-center gap-3 border-b border-divider px-4 whitespace-nowrap", l.level === "error" && "bg-badge-danger/40")}
              style={{ height: ROW, transform: `translateY(${item.start}px)` }}
            >
              <span className="w-[150px] shrink-0 tabular-nums text-ink-3">{clock(l.ts)}</span>
              <Pill tone={LEVEL_TONE[l.level]} className="w-[62px] shrink-0 justify-center px-1.5 py-px font-sans text-[11px]">
                {l.level}
              </Pill>
              <span className="w-[72px] shrink-0 text-ink-2">{l.service}</span>
              <span className="font-semibold text-ink">{l.event}</span>
              <span className="text-ink-2">
                {l.kv.map(([k, val]) => (
                  <span key={k} className="mr-2">
                    <span className="text-ink-3">{k}=</span>
                    {val}
                  </span>
                ))}
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

// Recent crashes (Q45, Q60): what the apps uploaded from MetricKit and
// ApplicationExitInfo or Android's own handler, server-paged with the page,
// sort and filters in the URL. The open crash is `?crash=` in the URL too.

import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { PiiToggle } from "@/components/data-table";
import { FacetFilter, ListTable, Pager, Private, useListQuery, useListTable, type ListColumn, type ListPage } from "@/components/list-table";
import { ErrorAlert, FormDialog, PageHeading, Pill } from "@/components/page";
import { Skeleton } from "@/components/ui/skeleton";
import { api, errorText } from "@/lib/api";
import { fullDate, monthDayTime } from "@/lib/format";
import { platformLabel } from "@/lib/platform";
import { PageFrame, PhaseBadge } from "@/shell/Page";
import { SOURCE_LABEL, type CrashDetail, type CrashRow, type CrashSource, type CrashSummary } from "./types";

const FILTERS = ["platform", "app_version", "exception_type", "source"] as const;
const FILTER_LABEL: Record<(typeof FILTERS)[number], string> = { platform: "Platform", app_version: "App version", exception_type: "Exception", source: "Source" };
const fmt = (n: number) => n.toLocaleString("en-US");

function columns(shown: boolean): ListColumn<CrashRow>[] {
  return [
    { accessorKey: "at", header: "Time", cell: (c) => <span className="tabular-nums">{monthDayTime(c.row.original.at)}</span> },
    { accessorKey: "exception_type", header: "Exception", enableSorting: false, cell: (c) => <span className="block max-w-[200px] truncate font-medium" title={c.row.original.exception_type}>{c.row.original.exception_type}</span> },
    { accessorKey: "top_frame", header: "Top frame", enableSorting: false, cell: (c) => <span className="block max-w-[220px] truncate font-mono text-xs" title={c.row.original.top_frame}>{c.row.original.top_frame}</span> },
    {
      accessorKey: "app_version",
      header: "App",
      cell: ({ row: { original: r } }) => (
        <span className="tabular-nums">
          {r.app_version} <span className="text-ink-3">({r.app_build ?? "unknown"})</span>
        </span>
      ),
    },
    { accessorKey: "platform", header: "Platform", cell: (c) => platformLabel(c.row.original.platform) },
    {
      id: "student",
      header: "Student",
      enableSorting: false,
      cell: ({ row: { original: r } }) =>
        r.user_id ? (
          <Link to={`/students/${r.user_id}`} className="text-link hover:underline" onClick={(e) => e.stopPropagation()}>
            <Private value={r.student_id} shown={shown} />
          </Link>
        ) : (
          <Link to={`/devices/${r.device_id}`} className="text-ink-2 hover:underline" onClick={(e) => e.stopPropagation()}>
            Device only
          </Link>
        ),
    },
    { accessorKey: "os_version", header: "OS", enableSorting: false, cell: (c) => <span className="tabular-nums">{c.row.original.os_version}</span> },
    { accessorKey: "source", header: "Source", enableSorting: false, cell: (c) => <span className="text-ink-2">{SOURCE_LABEL[c.row.original.source]}</span> },
  ];
}

export function CrashesPage() {
  const list = useListQuery(FILTERS, "-at");
  const [params, setParams] = useSearchParams();
  const [shown, setShown] = useState(false);
  const qs = new URLSearchParams({ page: String(list.query.page), per_page: String(list.query.per_page), sort: list.query.sort, ...Object.fromEntries(Object.entries(list.query.filters).map(([k, v]) => [k, v.join(",")])) });
  const crashes = useQuery({
    queryKey: ["crashes", qs.toString()],
    queryFn: () => api<ListPage<CrashRow>>(`/api/crashes?${qs}`),
    placeholderData: keepPreviousData,
  });
  const summary = useQuery({ queryKey: ["crashes", "summary"], queryFn: () => api<CrashSummary>("/api/crashes/summary") });
  const table = useListTable({ columns: columns(shown), data: crashes.data?.items ?? [], sort: list.query.sort, onSort: list.setSort, getRowId: (c) => c.id });
  const open = params.get("crash");
  const hrefOf = (c: CrashRow) => {
    const p = new URLSearchParams(params);
    p.set("crash", c.id);
    return `/crashes?${p}`;
  };
  const close = () =>
    setParams(
      (old) => {
        const p = new URLSearchParams(old);
        p.delete("crash");
        return p;
      },
      { replace: true },
    );
  const s = summary.data;

  return (
    <PageFrame>
      <PageHeading group="Diagnostics" title="Recent crashes" badge={<PhaseBadge />} meta={s ? `Since ${fullDate(s.starts_at)}` : undefined} actions={<PiiToggle shown={shown} onToggle={() => setShown((v) => !v)} />} />
      <div className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3 phone:grid-cols-2">
        <Tile label="Crashes, last 7 days" value={s ? fmt(s.last_7d) : null} note={s ? `${fmt(s.previous_7d)} the 7 days before` : ""} />
        <Tile label="Devices affected" value={s ? fmt(s.devices_7d) : null} note="Last 7 days" />
        {s?.top.slice(0, 2).map((t) => (
          <Tile key={t.exception_type + t.top_frame} label={t.exception_type} value={fmt(t.count)} note={t.top_frame} mono />
        ))}
      </div>
      <div role="group" aria-label="Filters" className="relative flex flex-wrap gap-2">
        {FILTERS.map((key) => (
          <FacetFilter
            key={key}
            label={FILTER_LABEL[key]}
            values={crashes.data?.facets?.[key] ?? []}
            selected={list.query.filters[key] ?? []}
            format={key === "platform" ? platformLabel : key === "source" ? (v) => SOURCE_LABEL[v as CrashSource] ?? v : undefined}
            onChange={(v) => list.setFilter(key, v)}
          />
        ))}
      </div>
      {crashes.isError && <ErrorAlert onRetry={() => crashes.refetch()}>{errorText(crashes.error)}</ErrorAlert>}
      <div className="flex flex-col gap-3">
        <ListTable table={table} label="Crashes" loading={crashes.isFetching} rowHref={hrefOf} linkColumn="exception_type" empty="No crash matches." />
        <Pager page={crashes.data?.page ?? list.query.page} perPage={list.query.per_page} total={crashes.data?.total ?? 0} onPage={list.setPage} />
      </div>
      {open && <CrashDialog id={open} shown={shown} onClose={close} />}
    </PageFrame>
  );
}

function Tile({ label, value, note, mono = false }: { label: string; value: string | null; note: string; mono?: boolean }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5 rounded-[14px] border border-line bg-surface px-[18px] py-3.5">
      <span className="truncate text-xs font-medium text-ink-3" title={label}>
        {label}
      </span>
      {value === null ? <Skeleton className="h-8 w-16" /> : <span className="text-2xl font-semibold tabular-nums">{value}</span>}
      <span className={mono ? "truncate font-mono text-[11px] text-ink-2" : "truncate text-xs text-ink-2"} title={note}>
        {note}
      </span>
    </div>
  );
}

function CrashDialog({ id, shown, onClose }: { id: string; shown: boolean; onClose: () => void }) {
  const q = useQuery({ queryKey: ["crashes", "detail", id], queryFn: () => api<CrashDetail>(`/api/crashes/${encodeURIComponent(id)}`) });
  const c = q.data;
  return (
    <FormDialog open onOpenChange={(o) => !o && onClose()} title={c?.exception_type ?? "Crash"} meta={c ? `${monthDayTime(c.at)} · received ${monthDayTime(c.received_at)}` : undefined} width={680}>
      {q.isPending && <Skeleton className="h-48 w-full" />}
      {q.isError && <ErrorAlert>{errorText(q.error)}</ErrorAlert>}
      {c && (
        <>
          <dl className="grid grid-cols-[120px_1fr] gap-x-4 gap-y-1.5 text-[13px]">
            <dt className="text-ink-3">App</dt>
            <dd className="tabular-nums">
              {platformLabel(c.platform)} {c.app_version} ({c.app_build ?? "unknown"})
            </dd>
            <dt className="text-ink-3">System</dt>
            <dd>
              {c.os_version} · {c.model}
            </dd>
            <dt className="text-ink-3">Source</dt>
            <dd>{SOURCE_LABEL[c.source]}</dd>
            <dt className="text-ink-3">Student</dt>
            <dd>
              {c.user_id ? (
                <Link to={`/students/${c.user_id}`} className="text-link hover:underline">
                  <Private value={c.display_name} shown={shown} />
                </Link>
              ) : (
                "Unknown: signed out"
              )}
            </dd>
            <dt className="text-ink-3">Device</dt>
            <dd>
              <Link to={c.user_id ? `/students/${c.user_id}` : `/devices/${c.device_id}`} className="font-mono text-xs text-link hover:underline">
                {c.client_device_id}
              </Link>
            </dd>
            <dt className="text-ink-3">Same crash</dt>
            <dd className="tabular-nums">{c.same_signature} in 30 days</dd>
          </dl>
          <section aria-labelledby={`${id}-frames`} className="flex flex-col gap-2">
            <h3 id={`${id}-frames`} className="flex items-center gap-2 text-[13px] font-semibold">
              Top frames
              {!c.symbolicated && <Pill tone="warning">Not symbolicated</Pill>}
            </h3>
            <ol tabIndex={0} aria-label="Top frames" className="relative flex flex-col overflow-x-auto rounded-[10px] border border-line bg-ground font-mono text-xs">
              {c.frames.map((f) => (
                <li key={f.index} className="flex gap-3 border-b border-divider px-3 py-2 whitespace-nowrap last:border-b-0">
                  <span className="w-4 shrink-0 text-right text-ink-3">{f.index}</span>
                  <span className="w-40 shrink-0 truncate text-ink-2" title={f.image}>
                    {f.image}
                  </span>
                  <span className="text-ink">{f.symbol}</span>
                  {f.location && <span className="text-ink-3">{f.location}</span>}
                </li>
              ))}
            </ol>
          </section>
        </>
      )}
    </FormDialog>
  );
}

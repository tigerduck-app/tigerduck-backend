// Students (Q40, Q44, Q63, Q68): the diagnostics search and the server-paged
// student list in one. The search matches a student id, a name or either
// device id and travels in the POST body; page, sort and filters live in the URL.

import { useState } from "react";
import { useLocation } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { PiiToggle } from "@/components/data-table";
import { useReveal } from "@/lib/reveal";
import {
  FacetFilter,
  ListSearch,
  ListTable,
  Pager,
  Private,
  useListQuery,
  useListTable,
  type ListColumn,
  type ListPage,
} from "@/components/list-table";
import { Button } from "@/components/ui/button";
import { Dot, ErrorAlert, PageHeading } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { ago, monthDay } from "@/lib/format";
import { platformLabel } from "@/lib/platform";
import { ACCOUNT, PLATFORM_ICON } from "@/pages/status/format";
import { PageFrame } from "@/shell/Page";
import type { StudentRow } from "./types";

const FILTERS = ["account", "active", "family", "cloud_sync"] as const;
const FILTER_LABEL: Record<(typeof FILTERS)[number], string> = { account: "Account", active: "Last active", family: "App", cloud_sync: "Cloud sync" };
const VALUE_LABEL: Record<string, Record<string, string>> = {
  account: { signed_in: "Signed in", needs_sign_in: "Needs sign-in", failing: "Failing", no_device: "No device" },
  active: { today: "Today", week: "This week", older: "Earlier", never: "Never" },
  family: { apple: "Apple", android: "Android", both: "Both", none: "None" },
  cloud_sync: { on: "On", off: "Off", none: "No device" },
};
const fmt = (n: number) => n.toLocaleString("en-US");

function Platforms({ platforms }: { platforms: string[] }) {
  if (!platforms.length) return <span className="text-ink-3">None</span>;
  const counts = [...platforms.reduce((m, p) => m.set(p, (m.get(p) ?? 0) + 1), new Map<string, number>())];
  return (
    <span className="flex items-center gap-1.5">
      <span className="sr-only">{counts.map(([p, n]) => `${n} ${platformLabel(p)}`).join(", ")}</span>
      {counts.map(([p, n]) => {
        const Icon = PLATFORM_ICON[p];
        return (
          <span key={p} title={platformLabel(p)} aria-hidden="true" className="inline-flex items-center gap-0.5 rounded-md bg-soft px-1.5 py-0.5 text-[11px] text-ink-2">
            {Icon && <Icon className="size-3.5" />}
            {n > 1 && <span className="tabular-nums">{n}</span>}
          </span>
        );
      })}
    </span>
  );
}

function columns(shown: boolean): ListColumn<StudentRow>[] {
  return [
    { accessorKey: "student_id", header: "Student", cell: (c) => <Private value={c.row.original.student_id} shown={shown} /> },
    { accessorKey: "display_name", header: "Name", cell: (c) => <Private value={c.row.original.display_name} shown={shown} /> },
    { id: "devices", accessorFn: (s) => s.platforms.length, header: "Devices", cell: (c) => <Platforms platforms={c.row.original.platforms} /> },
    {
      id: "account",
      header: "School account",
      enableSorting: false,
      cell: ({ row: { original: s } }) =>
        s.account ? (
          <span className="flex items-center gap-2">
            <Dot tone={ACCOUNT[s.account].tone} />
            {ACCOUNT[s.account].label}
          </span>
        ) : (
          <span className="text-ink-3">—</span>
        ),
    },
    {
      id: "cloud_sync",
      header: "Cloud sync",
      enableSorting: false,
      cell: ({ row: { original: s } }) => (s.cloud_sync === null ? <span className="text-ink-3">—</span> : s.cloud_sync ? "On" : "Off"),
    },
    { accessorKey: "last_active_at", header: "Last active", cell: (c) => (c.row.original.last_active_at ? ago(c.row.original.last_active_at) : <span className="text-ink-3">Never</span>) },
    { accessorKey: "created_at", header: "Joined", cell: (c) => monthDay(c.row.original.created_at) },
  ];
}

export function StudentsPage() {
  const list = useListQuery(FILTERS, "-last_active_at");
  // Another page's link names the student to look for in the history entry, not the address.
  const linked = (useLocation().state as { q?: string } | null)?.q ?? "";
  const [q, setQ] = useState(linked);
  const shown = useReveal();
  const body = { ...list.query, q };
  const students = useQuery({
    queryKey: ["students", "query", body],
    queryFn: () => api<ListPage<StudentRow>>("/api/students/query", { method: "POST", json: body }),
    placeholderData: keepPreviousData,
  });
  const table = useListTable({
    columns: columns(shown),
    data: students.data?.items ?? [],
    sort: list.query.sort,
    onSort: list.setSort,
    getRowId: (s) => s.id,
  });
  const facets = students.data?.facets ?? {};
  const total = students.data?.total ?? 0;

  return (
    <PageFrame>
      <PageHeading title="Students" />
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <ListSearch
            label="Find a student"
            placeholder="Student ID, name or device ID"
            initial={linked}
            onSearch={(text) => {
              setQ(text);
              list.setPage(1);
            }}
          />
          <PiiToggle />
        </div>
        <div role="group" aria-label="Filters" className="relative flex max-w-full flex-wrap gap-2">
          {FILTERS.map((key) => (
            <FacetFilter
              key={key}
              label={FILTER_LABEL[key]}
              values={facets[key] ?? []}
              selected={list.query.filters[key] ?? []}
              format={(v) => VALUE_LABEL[key][v] ?? v}
              onChange={(v) => list.setFilter(key, v)}
            />
          ))}
          {Object.keys(list.query.filters).length > 0 && (
            <Button variant="quiet" size="sm" onClick={list.clearFilters}>
              Clear filters
            </Button>
          )}
        </div>
        <p aria-live="polite" className="sr-only">
          {students.data && `${fmt(total)} ${total === 1 ? "student" : "students"} match`}
        </p>
        {students.isError && <ErrorAlert onRetry={() => students.refetch()}>{errorText(students.error)}</ErrorAlert>}
        <ListTable
          table={table}
          label="Students"
          loading={students.isFetching}
          linkColumn="student_id"
          rowHref={(s) => `/students/${s.id}`}
          rowLabel={(s) => (shown ? `${s.display_name} ${s.student_id}` : "Open student")}
          empty="No student matches."
        />
        <Pager page={students.data?.page ?? list.query.page} perPage={list.query.per_page} total={total} onPage={list.setPage} onPerPage={list.setPerPage} />
      </div>
    </PageFrame>
  );
}

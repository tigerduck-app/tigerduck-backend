// The admin audit log (Q21, Q57): who did what to which internal id, and
// the reason code. Rows outlive the account; the free-text reason and the
// before and after values are on the student's timeline instead.

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { FacetFilter, ListTable, Pager, useListQuery, useListTable, type ListColumn, type ListPage } from "@/components/list-table";
import { ErrorAlert, PageHeading, Pill } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { monthDayTime } from "@/lib/format";
import { PageFrame } from "@/shell/Page";
import { ACTION_LABEL, REASON_LABEL, type AuditRow } from "./types";

const FILTERS = ["actor", "action", "target_kind", "reason_code"] as const;
const FILTER_LABEL: Record<(typeof FILTERS)[number], string> = { actor: "Actor", action: "Action", target_kind: "Target", reason_code: "Reason" };
const TARGET_LABEL: Record<AuditRow["target_kind"], string> = { student: "Student", device: "Device", course_change: "Course change", announcement: "Announcement", system: "System" };
// Only a deleted account keeps a page: the student page shows its receipt.
const DELETED_LABEL: Record<AuditRow["target_kind"], string> = { student: "Deleted account", device: "Deleted device", course_change: "Deleted", announcement: "Deleted", system: "Deleted" };
const FORMAT: Record<(typeof FILTERS)[number], (v: string) => string> = {
  actor: (v) => v,
  action: (v) => ACTION_LABEL[v] ?? v,
  target_kind: (v) => TARGET_LABEL[v as AuditRow["target_kind"]] ?? v,
  reason_code: (v) => (v === "none" ? "None" : (REASON_LABEL[v] ?? v)),
};

function target(r: AuditRow) {
  if (!r.target_id) return <span className="text-ink-3">—</span>;
  const short = r.target_id.slice(0, 8);
  if (!r.target_exists)
    return (
      <span className="flex items-center gap-2">
        <Pill tone="neutral" className="px-[7px] py-px text-[11px]">
          {DELETED_LABEL[r.target_kind]}
        </Pill>
        {r.target_kind === "student" ? (
          <Link to={`/students/${r.target_id}`} className="font-mono text-xs text-link hover:underline">
            {short}
          </Link>
        ) : (
          <span className="font-mono text-xs text-ink-3">{short}</span>
        )}
      </span>
    );
  if (r.target_kind === "student" || r.target_kind === "device")
    return (
      <Link to={`/${r.target_kind === "student" ? "students" : "devices"}/${r.target_id}`} className="font-mono text-xs text-link hover:underline">
        {TARGET_LABEL[r.target_kind]} {short}
      </Link>
    );
  if (r.target_kind === "announcement")
    return (
      <Link to={`/course-announcements/${r.target_id}`} className="font-mono text-xs text-link hover:underline">
        Announcement {r.target_id}
      </Link>
    );
  return (
    <span className="font-mono text-xs">
      {TARGET_LABEL[r.target_kind]} {r.target_id}
    </span>
  );
}

const columns: ListColumn<AuditRow>[] = [
  { accessorKey: "at", header: "Time", cell: (c) => <span className="tabular-nums">{monthDayTime(c.row.original.at)}</span> },
  { accessorKey: "actor", header: "Actor", enableSorting: false },
  { accessorKey: "action", header: "Action", enableSorting: false, cell: (c) => <span className="font-medium">{ACTION_LABEL[c.row.original.action] ?? c.row.original.action}</span> },
  { id: "target", header: "Target", enableSorting: false, cell: (c) => target(c.row.original) },
  {
    accessorKey: "reason_code",
    header: "Reason",
    enableSorting: false,
    cell: (c) => (c.row.original.reason_code ? REASON_LABEL[c.row.original.reason_code] ?? c.row.original.reason_code : <span className="text-ink-3">—</span>),
  },
];

export function AuditPage() {
  const list = useListQuery(FILTERS, "-at");
  const qs = new URLSearchParams({ page: String(list.query.page), per_page: String(list.query.per_page), sort: list.query.sort, ...Object.fromEntries(Object.entries(list.query.filters).map(([k, v]) => [k, v.join(",")])) });
  const audit = useQuery({ queryKey: ["audit", qs.toString()], queryFn: () => api<ListPage<AuditRow>>(`/api/audit?${qs}`), placeholderData: keepPreviousData });
  const table = useListTable({ columns, data: audit.data?.items ?? [], sort: list.query.sort, onSort: list.setSort, getRowId: (r) => String(r.id) });
  return (
    <PageFrame>
      <PageHeading title="Audit log" />
      <div role="group" aria-label="Filters" className="relative flex flex-wrap gap-2">
        {FILTERS.map((key) => (
          <FacetFilter
            key={key}
            label={FILTER_LABEL[key]}
            values={audit.data?.facets?.[key] ?? []}
            selected={list.query.filters[key] ?? []}
            format={FORMAT[key]}
            onChange={(v) => list.setFilter(key, v)}
          />
        ))}
      </div>
      {audit.isError && <ErrorAlert onRetry={() => audit.refetch()}>{errorText(audit.error)}</ErrorAlert>}
      <div className="flex flex-col gap-3">
        <ListTable table={table} label="Audit log" loading={audit.isFetching} empty="No entry matches." />
        <Pager page={audit.data?.page ?? list.query.page} perPage={list.query.per_page} total={audit.data?.total ?? 0} onPage={list.setPage} onPerPage={list.setPerPage} />
      </div>
    </PageFrame>
  );
}

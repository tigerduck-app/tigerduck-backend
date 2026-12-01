// Devices (Q44, Q68): the server pages, sorts and filters; page, sort and
// filters live in the URL, the search text only in a POST body (Q63).
// Changing what the list shows clears the selection, so a deregister never
// reaches rows the operator cannot see.

import { useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Trash2 } from "lucide-react";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { PiiToggle } from "@/components/data-table";
import { useReveal } from "@/lib/reveal";
import {
  ColumnsMenu,
  FacetFilter,
  ListSearch,
  ListTable,
  NO_SELECTION,
  Pager,
  Private,
  SelectionBar,
  selectColumn,
  selectedCount,
  useListQuery,
  useListTable,
  type ListColumn,
  type ListPage,
  type Selection,
} from "@/components/list-table";
import { ErrorAlert, PageHeading, Pill } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { ago, monthDayTime } from "@/lib/format";
import { platformLabel } from "@/lib/platform";
import { PageFrame } from "@/shell/Page";
import { live } from "@/shell/live";
import type { DeregisterBody, DeviceListRow, DeviceQuery } from "./types";

const FILTERS = ["account", "platform", "app_version", "push", "cloud_sync"] as const;
const DEFAULT_SORT = "-last_seen_at";
const fmt = (n: number) => n.toLocaleString("en-US");
const plural = (n: number) => `${fmt(n)} ${n === 1 ? "device" : "devices"}`;

const LABELS: Record<string, Record<string, string>> = {
  account: { signed_in: "Signed in", none: "No account" },
  push: { on: "On", off: "Off", no_token: "No token" },
  cloud_sync: { on: "On", off: "Off", none: "No account" },
  app_version: { none: "Not reported" },
};
// Own keys only: a reported version may be "__proto__".
const label = (key: string) => (v: string) =>
  key === "platform" ? platformLabel(v) : LABELS[key] && Object.hasOwn(LABELS[key], v) ? LABELS[key][v] : v;

export const DEVICES_KEY = ["devices", "query"];

function columns(shown: boolean): ListColumn<DeviceListRow>[] {
  return [
    selectColumn((d) => d.client_device_id),
    { accessorKey: "client_device_id", header: "Device", enableSorting: false, enableHiding: false, cell: (c) => <span className="font-mono text-xs">{c.row.original.client_device_id}</span> },
    { id: "student_id", header: "Student", enableSorting: false, cell: (c) => <Private value={c.row.original.student_id} shown={shown} /> },
    { id: "display_name", header: "Name", enableSorting: false, cell: (c) => <Private value={c.row.original.display_name} shown={shown} /> },
    { accessorKey: "platform", header: "Platform", cell: (c) => platformLabel(c.row.original.platform) },
    { accessorKey: "model", header: "Model", cell: (c) => <span className="text-ink-2">{c.row.original.model}</span> },
    {
      accessorKey: "app_version",
      header: "App",
      cell: ({ row: { original: d } }) =>
        d.app_version ? (
          <span className="tabular-nums">
            {d.app_version} <span className="text-ink-3">({d.app_build ?? "unknown"})</span>
          </span>
        ) : (
          <span className="text-ink-3">Not reported</span>
        ),
    },
    { accessorKey: "os_version", header: "OS", cell: (c) => <span className="tabular-nums">{c.row.original.os_version ?? "—"}</span> },
    {
      id: "push",
      header: "Push",
      enableSorting: false,
      cell: ({ row: { original: d } }) => (
        <Pill tone={d.push === "on" ? "success" : d.push === "off" ? "neutral" : "warning"}>{LABELS.push[d.push]}</Pill>
      ),
    },
    {
      id: "cloud_sync",
      header: "Cloud sync",
      enableSorting: false,
      cell: ({ row: { original: d } }) => (d.cloud_sync === null ? <span className="text-ink-3">—</span> : d.cloud_sync ? "On" : "Off"),
    },
    { accessorKey: "last_seen_at", header: "Last seen", cell: (c) => <span title={monthDayTime(c.row.original.last_seen_at)}>{ago(c.row.original.last_seen_at)}</span> },
    { accessorKey: "created_at", header: "Registered", cell: (c) => monthDayTime(c.row.original.created_at) },
  ];
}

export function DevicesPage() {
  const list = useListQuery(FILTERS, DEFAULT_SORT);
  const [q, setQ] = useState("");
  const shown = useReveal();
  const body: DeviceQuery = { ...list.query, q };
  // A selection belongs to the search, filters and sort it was made under, whatever changes them
  // (Back included); paging keeps it.
  const selectionKey = JSON.stringify({ ...body, page: 1, per_page: 0 });
  const [picked, setPicked] = useState<{ key: string; selection: Selection }>({ key: selectionKey, selection: NO_SELECTION });
  if (picked.key !== selectionKey) setPicked({ key: selectionKey, selection: NO_SELECTION });
  const selection = picked.key === selectionKey ? picked.selection : NO_SELECTION;
  const setSelection = (s: Selection) => setPicked({ key: selectionKey, selection: s });
  const devices = useQuery({
    queryKey: [...DEVICES_KEY, body],
    queryFn: () => api<ListPage<DeviceListRow>>("/api/devices/query", { method: "POST", json: body }),
    placeholderData: keepPreviousData,
  });
  const clear = () => setSelection(NO_SELECTION);
  const table = useListTable({
    columns: columns(shown),
    data: devices.data?.items ?? [],
    sort: list.query.sort,
    onSort: list.setSort,
    getRowId: rowId,
    selection: selection.kind === "ids" ? selection.ids : Object.fromEntries((devices.data?.items ?? []).map((d) => [rowId(d), true])),
    // Rows kept from the previous query while the next loads are not what a bulk action would reach.
    onSelectionChange: devices.isPlaceholderData ? undefined : (ids) => setSelection({ kind: "ids", ids }),
    hidden: { model: false, created_at: false },
  });
  const total = devices.data?.total ?? 0;
  const facets = devices.data?.facets ?? {};

  return (
    <PageFrame>
      <PageHeading title="Devices" />
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <ListSearch
            label="Search devices"
            placeholder="Device ID, student ID or name"
            onSearch={(text) => {
              setQ(text);
              list.setPage(1);
            }}
          />
          <PiiToggle />
          <ColumnsMenu table={table} />
        </div>
        <div role="group" aria-label="Filters" className="relative flex max-w-full flex-wrap gap-2">
          {FILTERS.map((key) => (
            <FacetFilter
              key={key}
              label={{ account: "Account", platform: "Platform", app_version: "App version", push: "Push", cloud_sync: "Cloud sync" }[key]}
              values={facets[key] ?? []}
              selected={list.query.filters[key] ?? []}
              format={label(key)}
              onChange={(v) => list.setFilter(key, v)}
            />
          ))}
          {Object.keys(list.query.filters).length > 0 && (
            <Button
              variant="quiet"
              size="sm"
              onClick={list.clearFilters}
            >
              Clear filters
            </Button>
          )}
        </div>
        <p aria-live="polite" className="sr-only">
          {devices.data && `${plural(total)} match${selectedCount(selection) ? `, ${fmt(selectedCount(selection))} selected` : ""}`}
        </p>
        <SelectionBar selection={selection} total={total} noun={plural} onChange={setSelection}>
          <DeregisterButton selection={selection} body={body} onDone={clear} />
        </SelectionBar>
        {devices.isError && <ErrorAlert onRetry={() => devices.refetch()}>{errorText(devices.error)}</ErrorAlert>}
        <ListTable
          table={table}
          label="Devices"
          loading={devices.isFetching}
          linkColumn="client_device_id"
          rowHref={(d) => (d.user_id ? `/students/${d.user_id}` : live("phase2") ? `/devices/${d.device_id}` : undefined)}
          empty="No device matches."
        />
        <Pager page={devices.data?.page ?? list.query.page} perPage={list.query.per_page} total={total} onPage={list.setPage} onPerPage={list.setPerPage} />
      </div>
    </PageFrame>
  );
}

// Signed-in devices and apps with no account are separate tables whose ids can coincide.
const rowId = (d: DeviceListRow) => `${d.user_id ? "device" : "registration"}:${d.device_id}`;

function pickedIds(rowIds: string[]): DeregisterBody {
  const of = (kind: string) => rowIds.filter((id) => id.startsWith(`${kind}:`)).map((id) => id.slice(kind.length + 1));
  return { device_ids: of("device"), registration_ids: of("registration") };
}

function DeregisterButton({ selection, body, onDone }: { selection: Selection; body: DeviceQuery; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const qc = useQueryClient();
  const n = selectedCount(selection);
  const mutation = useMutation({
    mutationFn: () => {
      const json: DeregisterBody =
        selection.kind === "matching" ? { match: { ...body, page: 1 }, expect: selection.total } : pickedIds(Object.keys(selection.ids));
      return api<{ deleted: number }>("/api/devices/deregister", { method: "POST", json });
    },
    onSuccess: async (r) => {
      toast.success(`Deregistered ${plural(r.deleted)}`);
      setOpen(false);
      onDone();
      await qc.invalidateQueries({ queryKey: ["devices"] });
    },
  });
  return (
    <AlertDialog
      open={open}
      onOpenChange={(o) => {
        if (mutation.isPending) return;
        mutation.reset();
        setOpen(o);
      }}
    >
      <Button variant="danger" size="sm" onClick={() => setOpen(true)}>
        <Trash2 />
        Deregister
      </Button>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Deregister {plural(n)}?</AlertDialogTitle>
          <AlertDialogDescription>
            Devices are signed out and their push tokens invalidated.
          </AlertDialogDescription>
        </AlertDialogHeader>
        {mutation.isError && <ErrorAlert>{errorText(mutation.error)}</ErrorAlert>}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={mutation.isPending}>Cancel</AlertDialogCancel>
          <Button variant="danger" disabled={mutation.isPending} onClick={() => mutation.mutate()}>
            {mutation.isPending ? "Deregistering…" : `Deregister ${plural(n)}`}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

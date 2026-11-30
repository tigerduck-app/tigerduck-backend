// Devices: all 10,000 devices the route returns, loaded once; sorting,
// filtering and selection run in the browser on TanStack Table v9.

import { useDeferredValue, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTable } from "@tanstack/react-table";
import { toast } from "sonner";
import { Columns3, Eye, EyeOff, Search, Trash2 } from "lucide-react";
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
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorAlert } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { platformName } from "@/pages/devices/format";
import type { DevicesPayload, DeviceRow } from "@/types/api";
import { columns, features, HIDDEN_AT_FIRST, RevealContext, searchDevices } from "./columns";
import { DeviceGrid, type DeviceTable } from "./DeviceGrid";

const NO_DEVICES: DeviceRow[] = [];
const fmt = (n: number) => n.toLocaleString("en-US");
const plural = (n: number) => `${fmt(n)} ${n === 1 ? "device" : "devices"}`;
const getRowId = (d: DeviceRow) => d.device_id;
const getColumnCanGlobalFilter = (column: { id: string }) => column.id === "client_device_id";

export function DevicesPage() {
  const devices = useQuery({
    queryKey: ["devices"],
    // shortcut: the route's cap is 10,000 per call; page on the server past that.
    queryFn: () => api<DevicesPayload>("/api/devices?limit=10000"),
  });
  const [search, setSearch] = useState("");
  const globalFilter = useDeferredValue(search);
  const [revealed, setRevealed] = useState(false);
  const table = useTable({
    features,
    columns,
    data: devices.data?.items ?? NO_DEVICES,
    getRowId,
    globalFilterFn: searchDevices,
    getColumnCanGlobalFilter,
    state: { globalFilter },
    onGlobalFilterChange: setSearch,
    initialState: { sorting: [{ id: "updated_at", desc: true }], columnVisibility: HIDDEN_AT_FIRST },
  });

  const shown = table.getRowModel().rows.length;
  const selected = Object.keys(table.state.rowSelection).length;
  const total = devices.data?.items.length ?? 0;

  return (
    <RevealContext.Provider value={revealed}>
      <div className="flex min-w-0 flex-1 flex-col gap-3 p-4 md:p-6">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-0 flex-[1_1_240px]">
            <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              type="search"
              aria-label="Search devices"
              placeholder="Device ID, student ID or name"
              className="pl-8"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                table.resetRowSelection();
              }}
            />
          </div>
          <div role="group" aria-label="Filters and view" className="relative flex max-w-full gap-2 overflow-x-auto p-px">
            <FacetFilter table={table} id="platform" label="Platform" format={platformName} />
            <FacetFilter table={table} id="app_version" label="App version" />
            <FacetFilter table={table} id="push" label="Push" />
            <FacetFilter table={table} id="cloud_sync" label="Cloud sync" />
            <Button
              variant="outline"
              aria-pressed={revealed}
              onClick={() => setRevealed((v) => !v)}
              title="Show student ids and names"
            >
              {revealed ? <EyeOff /> : <Eye />}
              <span className="sr-only sm:not-sr-only">Show names</span>
            </Button>
            <ColumnMenu table={table} />
          </div>
        </div>

        <div className="flex min-h-9 flex-wrap items-center gap-x-3 gap-y-1 text-sm">
          <p aria-live="polite" className="text-muted-foreground">
            {devices.isPending ? "Loading devices…" : `${fmt(shown)} of ${plural(total)}`}
            {selected > 0 && ` · ${fmt(selected)} selected`}
          </p>
          {selected > 0 && (
            <>
              {selected < shown && (
                <Button variant="link" size="sm" className="h-auto px-0" onClick={() => table.toggleAllRowsSelected(true)}>
                  Select all {fmt(shown)} matching
                </Button>
              )}
              <Button variant="link" size="sm" className="h-auto px-0" onClick={() => table.resetRowSelection()}>
                Clear
              </Button>
              <DeregisterButton table={table} count={selected} />
            </>
          )}
        </div>

        {devices.isError && <ErrorAlert onRetry={() => devices.refetch()}>{errorText(devices.error)}</ErrorAlert>}
        {devices.isPending ? <Skeleton className="h-[480px] w-full rounded-lg" /> : <DeviceGrid table={table} />}
      </div>
    </RevealContext.Provider>
  );
}

const ALL = "all";

function FacetFilter({ table, id, label, format = (v) => v }: { table: DeviceTable; id: string; label: string; format?: (v: string) => string }) {
  const column = table.getColumn(id);
  if (!column) return null;
  const value = (column.getFilterValue() as string | undefined) ?? ALL;
  const options = [...column.getFacetedUniqueValues().entries()].sort(([a], [b]) =>
    b.localeCompare(a, "en", { numeric: true }),
  );
  return (
    <Select
      value={value}
      onValueChange={(v) => {
        column.setFilterValue(v === ALL ? undefined : v);
        table.resetRowSelection();
      }}
    >
      <SelectTrigger aria-label={label} className="w-auto shrink-0 justify-start gap-1.5">
        <span className="text-muted-foreground">{label}:</span>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>All</SelectItem>
        {/* A selected value no row has left still needs its item, or the trigger shows nothing. */}
        {value !== ALL && !options.some(([v]) => v === value) && <SelectItem value={value}>{format(value)} (0)</SelectItem>}
        {options.map(([v, n]) => (
          <SelectItem key={v} value={String(v)}>
            {format(String(v))} ({fmt(n)})
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function ColumnMenu({ table }: { table: DeviceTable }) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline">
          <Columns3 />
          <span className="sr-only sm:not-sr-only">Columns</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-48">
        <DropdownMenuLabel>Columns</DropdownMenuLabel>
        <DropdownMenuSeparator />
        {table
          .getAllLeafColumns()
          .filter((c) => c.getCanHide())
          .map((c) => (
            <DropdownMenuCheckboxItem
              key={c.id}
              checked={c.getIsVisible()}
              onCheckedChange={(v) => c.toggleVisibility(v === true)}
              onSelect={(e) => e.preventDefault()}
            >
              {String(c.columnDef.header)}
            </DropdownMenuCheckboxItem>
          ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function DeregisterButton({ table, count }: { table: DeviceTable; count: number }) {
  const [open, setOpen] = useState(false);
  const qc = useQueryClient();
  const mutation = useMutation({
    mutationFn: () =>
      api<{ deleted: number }>("/api/devices/deregister", {
        method: "POST",
        json: { device_ids: Object.keys(table.state.rowSelection) },
      }),
    onSuccess: async (r) => {
      toast.success(`Deregistered ${plural(r.deleted)}`);
      table.resetRowSelection();
      setOpen(false);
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
      <Button variant="danger" size="sm" className="ml-auto" onClick={() => setOpen(true)}>
        <Trash2 />
        Deregister
      </Button>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Deregister {plural(count)}?</AlertDialogTitle>
          <AlertDialogDescription>Soft delete · push tokens invalidated</AlertDialogDescription>
        </AlertDialogHeader>
        {mutation.isError && <ErrorAlert>{errorText(mutation.error)}</ErrorAlert>}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={mutation.isPending}>Cancel</AlertDialogCancel>
          <Button variant="danger" disabled={mutation.isPending} onClick={() => mutation.mutate()}>
            {mutation.isPending ? "Deregistering…" : `Deregister ${plural(count)}`}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

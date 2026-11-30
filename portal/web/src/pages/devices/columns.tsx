// The Devices table's TanStack Table v9 features and columns. Both live at
// module scope: v9 rebuilds its row models when either changes identity.

import { createContext, useContext } from "react";
import {
  columnFacetingFeature,
  columnFilteringFeature,
  columnSizingFeature,
  columnVisibilityFeature,
  createColumnHelper,
  createFacetedRowModel,
  createFacetedUniqueValues,
  createFilteredRowModel,
  createSortedRowModel,
  filterFn_equalsString,
  globalFilteringFeature,
  rowSelectionFeature,
  rowSortingFeature,
  sortFn_alphanumeric,
  sortFn_basic,
  tableFeatures,
  type FilterFn,
} from "@tanstack/react-table";
import { Checkbox } from "@/components/ui/checkbox";
import { ago, monthDayTime } from "@/lib/format";
import { classLabel, osName, platformName, tokensLabel } from "@/pages/devices/format";
import type { DeviceRow } from "@/types/api";

export const features = tableFeatures({
  columnFilteringFeature,
  globalFilteringFeature,
  columnFacetingFeature,
  rowSortingFeature,
  rowSelectionFeature,
  columnVisibilityFeature,
  columnSizingFeature,
  filteredRowModel: createFilteredRowModel(),
  sortedRowModel: createSortedRowModel(),
  facetedRowModel: createFacetedRowModel(),
  facetedUniqueValues: createFacetedUniqueValues(),
  filterFns: { equalsString: filterFn_equalsString },
  sortFns: { alphanumeric: sortFn_alphanumeric, basic: sortFn_basic },
});

/** Student ids and names stay hidden until the operator shows them (the portal's privacy rule). */
export const RevealContext = createContext(false);

function Private({ value }: { value: string | null }) {
  const shown = useContext(RevealContext);
  if (!value) return <span className="text-muted-foreground">—</span>;
  if (shown) return <>{value}</>;
  return (
    <span className="tracking-widest text-muted-foreground">
      <span aria-hidden="true">••••••</span>
      <span className="sr-only">hidden</span>
    </span>
  );
}

const onOff = (v: boolean | null) => (v === null ? "unknown" : v ? "on" : "off");

/** The search box: device ids, student id and name. Runs once per row, on the device column only. */
export const searchDevices: FilterFn<typeof features, DeviceRow> = (row, _columnId, value: string) => {
  const d = row.original;
  const s = value.trim().toLowerCase();
  return (
    !s ||
    d.device_id.includes(s) ||
    d.client_device_id.toLowerCase().includes(s) ||
    (d.student_id ?? "").toLowerCase().includes(s) ||
    (d.display_name ?? "").toLowerCase().includes(s)
  );
};

const helper = createColumnHelper<typeof features, DeviceRow>();

export const columns = helper.columns([
  helper.display({
    id: "select",
    size: 44,
    enableHiding: false,
    enableSorting: false,
    header: ({ table }) => {
      const n = table.getFilteredRowModel().rows.length;
      return (
        <Checkbox
          tabIndex={-1}
          aria-label={`Select all ${n.toLocaleString("en-US")} matching devices`}
          checked={table.getIsAllRowsSelected() ? true : table.getIsSomeRowsSelected() ? "indeterminate" : false}
          onCheckedChange={(v) => table.toggleAllRowsSelected(v === true)}
        />
      );
    },
    cell: ({ row }) => (
      <Checkbox
        tabIndex={-1}
        aria-label={`Select ${row.original.client_device_id}`}
        checked={row.getIsSelected()}
        onCheckedChange={(v) => row.toggleSelected(v === true)}
        onClick={(e) => e.stopPropagation()}
      />
    ),
  }),
  helper.accessor("client_device_id", {
    header: "Device",
    size: 170,
    enableHiding: false,
    sortFn: "alphanumeric",
    cell: (info) => (
      <span className="truncate font-mono text-xs" title={info.row.original.device_id}>
        {info.getValue()}
      </span>
    ),
  }),
  helper.accessor((d) => d.student_id ?? "", {
    id: "student_id",
    header: "Student",
    size: 120,
    sortFn: "alphanumeric",
    cell: (info) => <Private value={info.row.original.student_id} />,
  }),
  helper.accessor((d) => d.display_name ?? "", {
    id: "display_name",
    header: "Name",
    size: 110,
    sortFn: "basic",
    cell: (info) => <Private value={info.row.original.display_name} />,
  }),
  helper.accessor("platform", {
    header: "Platform",
    size: 100,
    sortFn: "basic",
    filterFn: "equalsString",
    cell: (info) => platformName(info.getValue()),
  }),
  helper.accessor((d) => d.app_version ?? "none", {
    id: "app_version",
    header: "App",
    size: 110,
    sortFn: "alphanumeric",
    filterFn: "equalsString",
    cell: (info) => <span className="tabular-nums">{info.getValue()}</span>,
  }),
  helper.accessor((d) => osName(d), {
    id: "os",
    header: "OS",
    size: 120,
    sortFn: "alphanumeric",
  }),
  helper.accessor((d) => classLabel(d.device_class), {
    id: "device_class",
    header: "Class",
    size: 120,
    sortFn: "basic",
  }),
  helper.accessor((d) => onOff(d.server_push_enabled), {
    id: "push",
    header: "Push",
    size: 80,
    sortFn: "basic",
    filterFn: "equalsString",
  }),
  helper.accessor((d) => tokensLabel(d), {
    id: "tokens",
    header: "Tokens",
    size: 120,
    sortFn: "basic",
  }),
  helper.accessor((d) => onOff(d.cloud_sync_enabled), {
    id: "cloud_sync",
    header: "Cloud sync",
    size: 100,
    sortFn: "basic",
    filterFn: "equalsString",
  }),
  helper.accessor((d) => d.last_seen_at ?? "", {
    id: "last_seen_at",
    header: "Last seen",
    size: 110,
    sortFn: "basic",
    sortDescFirst: true,
    cell: (info) => (info.getValue() ? ago(info.getValue()) : "—"),
  }),
  helper.accessor("created_at", {
    header: "Created",
    size: 130,
    sortFn: "basic",
    sortDescFirst: true,
    cell: (info) => monthDayTime(info.getValue()),
  }),
  helper.accessor("updated_at", {
    header: "Updated",
    size: 130,
    sortFn: "basic",
    sortDescFirst: true,
    cell: (info) => monthDayTime(info.getValue()),
  }),
]);

export const HIDDEN_AT_FIRST = { device_class: false, tokens: false, created_at: false };

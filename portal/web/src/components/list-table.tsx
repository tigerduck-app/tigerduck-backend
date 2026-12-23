// The shared list for server-paged tables (docs/portal/PORTAL-REQUIREMENTS.md Q44, Q68):
// the page, the sort and the filters live in the URL; the server sorts,
// filters and pages; TanStack Table v9 only lays out the page it gets.
// Search text never goes in the URL (Q63): pages keep it in state and send it
// in a POST body.

import * as React from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  columnVisibilityFeature,
  rowSelectionFeature,
  rowSortingFeature,
  tableFeatures,
  useTable,
  type ColumnDef,
  type ReactTable,
  type RowData,
  type RowSelectionState,
  type SortingState,
} from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, ChevronsUpDown, ListFilter, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/cn";
import { readStored, writeStored } from "@/lib/storage";

export const listFeatures = tableFeatures({ rowSortingFeature, rowSelectionFeature, columnVisibilityFeature });
export type ListFeatures = typeof listFeatures;
export type ListColumn<R extends RowData> = ColumnDef<ListFeatures, R, any>;
export type ListTableModel<R extends RowData> = ReactTable<ListFeatures, R>;

/** What a server-paged list sends: a body for POST lists, or query params for GET ones. */
export type ListQuery = {
  page: number;
  per_page: number;
  /** "-last_seen_at" sorts descending. */
  sort: string;
  filters: Record<string, string[]>;
};

/** What a server-paged list answers. `facets` counts each filter value under the other filters. */
export type ListPage<R> = {
  items: R[];
  total: number;
  page: number;
  per_page: number;
  facets?: Record<string, { value: string; count: number }[]>;
};

export const PER_PAGE = 50;
export const PER_PAGE_OPTIONS = [10, 25, 50, 100, 200];

/** The list's page, sort and filters, read from and written to the URL. Any change but the page returns to page 1. */
export function useListQuery(filterKeys: readonly string[], defaultSort: string) {
  const [params, setParams] = useSearchParams();
  const page = Math.max(1, Number(params.get("page")) || 1);
  const sort = params.get("sort") ?? defaultSort;
  const filters = Object.fromEntries(
    filterKeys.map((k) => [k, params.getAll(k)] as const).filter(([, v]) => v.length),
  );
  const update = (change: (p: URLSearchParams) => void, keepPage = false) =>
    setParams(
      (old) => {
        const p = new URLSearchParams(old);
        change(p);
        if (!keepPage) p.delete("page");
        return p;
      },
      { replace: true },
    );
  const asked = Number(params.get("per_page"));
  const perPage = PER_PAGE_OPTIONS.includes(asked) ? asked : PER_PAGE;
  const query: ListQuery = { page, per_page: perPage, sort, filters };
  return {
    query,
    setPage: (n: number) => update((p) => (n > 1 ? p.set("page", String(n)) : p.delete("page")), true),
    setPerPage: (n: number) => update((p) => (n === PER_PAGE ? p.delete("per_page") : p.set("per_page", String(n)))),
    setSort: (s: string) => update((p) => (s === defaultSort ? p.delete("sort") : p.set("sort", s))),
    // One parameter per value: an app version may hold a comma.
    setFilter: (key: string, values: string[]) =>
      update((p) => {
        p.delete(key);
        values.forEach((v) => p.append(key, v));
      }),
    clearFilters: () => update((p) => filterKeys.forEach((k) => p.delete(k))),
  };
}

const toSorting = (sort: string): SortingState => [{ id: sort.replace(/^-/, ""), desc: sort.startsWith("-") }];
const fromSorting = (s: SortingState) => (s[0] ? `${s[0].desc ? "-" : ""}${s[0].id}` : "");

/** A TanStack table over one server page: sorting is the server's, selection is by id across pages. */
export function useListTable<R extends RowData>({
  columns,
  data,
  sort,
  onSort,
  getRowId,
  selection,
  onSelectionChange,
  hidden,
  columnsKey,
}: {
  columns: ListColumn<R>[];
  data: R[];
  sort: string;
  onSort: (sort: string) => void;
  getRowId: (row: R) => string;
  selection?: RowSelectionState;
  onSelectionChange?: (s: RowSelectionState) => void;
  hidden?: Record<string, boolean>;
  /** Names the table in this browser, which then keeps the columns shown and hidden in it. */
  columnsKey?: string;
}): ListTableModel<R> {
  const storageKey = columnsKey && `tigerduck.portal.columns.${columnsKey}`;
  const [visibility, setVisibility] = React.useState<Record<string, boolean>>(() => {
    const stored = storageKey ? readStored(storageKey) : null;
    return stored === null ? (hidden ?? {}) : Object.fromEntries(stored.split(",").map((id) => [id, false]));
  });
  return useTable({
    features: listFeatures,
    columns,
    data,
    getRowId,
    manualSorting: true,
    enableSortingRemoval: false,
    enableRowSelection: !!onSelectionChange,
    state: { sorting: toSorting(sort), rowSelection: selection ?? {}, columnVisibility: visibility },
    onSortingChange: (updater) => onSort(fromSorting(typeof updater === "function" ? updater(toSorting(sort)) : updater)),
    onRowSelectionChange: (updater) => onSelectionChange?.(typeof updater === "function" ? updater(selection ?? {}) : updater),
    onColumnVisibilityChange: (updater) => {
      const next = typeof updater === "function" ? updater(visibility) : updater;
      setVisibility(next);
      if (storageKey) writeStored(storageKey, Object.keys(next).filter((id) => !next[id]).join(","));
    },
  });
}

/** The select column: a page checkbox in the header and one per row. */
export function selectColumn<R extends RowData>(label: (row: R) => string): ListColumn<R> {
  return {
    id: "select",
    enableSorting: false,
    enableHiding: false,
    header: ({ table }) => (
      <Checkbox
        aria-label="Select every row on this page"
        disabled={!table.options.enableRowSelection}
        checked={table.getIsAllPageRowsSelected() ? true : table.getIsSomePageRowsSelected() ? "indeterminate" : false}
        onCheckedChange={(v) => table.toggleAllPageRowsSelected(v === true)}
      />
    ),
    cell: ({ row }) => (
      <Checkbox
        aria-label={`Select ${label(row.original)}`}
        disabled={!row.getCanSelect()}
        checked={row.getIsSelected()}
        onCheckedChange={(v) => row.toggleSelected(v === true)}
        onClick={(e) => e.stopPropagation()}
      />
    ),
  };
}

const fmt = (n: number) => n.toLocaleString("en-US");

/**
 * The table of one page. A row whose `rowHref` is set links its first text
 * cell, so the keyboard reaches it; a click anywhere on the row follows it too.
 * The scroll box is positioned so its screen-reader text cannot escape it
 * sideways (docs/portal/SPIKE-COMPARISON.md, a8add66).
 */
export function ListTable<R extends RowData>({
  table,
  label,
  loading,
  rowHref,
  linkColumn,
  rowLabel,
  empty = "Nothing matches.",
  className,
}: {
  table: ListTableModel<R>;
  label: string;
  loading: boolean;
  rowHref?: (row: R) => string | undefined;
  /** The column whose cell carries the row's link. */
  linkColumn?: string;
  /** The link's name, when the cell's text does not say where it goes. */
  rowLabel?: (row: R) => string;
  empty?: string;
  className?: string;
}) {
  const rows = table.getRowModel().rows;
  return (
    <div className={cn("relative overflow-x-auto rounded-[14px] border border-line bg-surface", className)}>
      <table aria-label={label} aria-busy={loading} className="w-full min-w-max border-collapse text-[13px]">
        <thead className="sticky top-0 z-[1] bg-surface">
          {table.getHeaderGroups().map((group) => (
            <tr key={group.id} className="border-b border-line">
              {group.headers.map((header) => {
                const sorted = header.column.getIsSorted();
                const canSort = header.column.getCanSort();
                return (
                  <th
                    key={header.id}
                    scope="col"
                    aria-sort={sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : undefined}
                    className={cn(
                      "h-10 px-3 text-left font-medium whitespace-nowrap text-ink-3 first:pl-4 last:pr-4",
                      header.column.id === "select" && "w-10",
                    )}
                  >
                    {canSort ? (
                      <button
                        type="button"
                        onClick={header.column.getToggleSortingHandler()}
                        className="-mx-1.5 inline-flex items-center gap-1 rounded px-1.5 py-1 hover:text-ink"
                      >
                        <table.FlexRender header={header} />
                        {sorted === "asc" ? (
                          <ArrowUp aria-hidden="true" className="size-3.5" />
                        ) : sorted === "desc" ? (
                          <ArrowDown aria-hidden="true" className="size-3.5" />
                        ) : (
                          <ChevronsUpDown aria-hidden="true" className="size-3.5 opacity-40" />
                        )}
                      </button>
                    ) : (
                      <table.FlexRender header={header} />
                    )}
                  </th>
                );
              })}
            </tr>
          ))}
        </thead>
        <tbody>
          {loading && rows.length === 0
            ? Array.from({ length: 8 }, (_, i) => (
                <tr key={i} className="border-b border-divider">
                  <td colSpan={table.getVisibleLeafColumns().length} className="px-4 py-2.5">
                    <Skeleton className="h-5 w-full" />
                  </td>
                </tr>
              ))
            : rows.map((row) => {
                const href = rowHref?.(row.original);
                return (
                  <tr
                    key={row.id}
                    aria-selected={row.getCanSelect() ? row.getIsSelected() : undefined}
                    onClick={(e) => {
                      if (!href || (e.target as HTMLElement).closest("a,button,[role=checkbox]")) return;
                      (e.currentTarget.querySelector("a[data-row-link]") as HTMLAnchorElement | null)?.click();
                    }}
                    className={cn(
                      "border-b border-divider last:border-b-0",
                      href && "cursor-pointer hover:bg-row-hover",
                      row.getIsSelected() && "bg-selected",
                      loading && "opacity-60",
                    )}
                  >
                    {row.getVisibleCells().map((cell) => (
                      <td key={cell.id} className="h-11 px-3 whitespace-nowrap first:pl-4 last:pr-4">
                        {href && cell.column.id === linkColumn ? (
                          <Link data-row-link to={href} aria-label={rowLabel?.(row.original)} className="font-medium text-ink hover:text-link hover:underline">
                            <table.FlexRender cell={cell} />
                          </Link>
                        ) : (
                          <table.FlexRender cell={cell} />
                        )}
                      </td>
                    ))}
                  </tr>
                );
              })}
        </tbody>
      </table>
      {!loading && rows.length === 0 && <p className="px-4 py-10 text-center text-ink-3">{empty}</p>}
    </div>
  );
}

/** "1 2 … 7 8 9 … 40": the first, the last, and two either side of the current page. */
export function pageItems(page: number, pages: number): (number | "gap")[] {
  const shown = [...new Set([1, pages, page - 2, page - 1, page, page + 1, page + 2])]
    .filter((n) => n >= 1 && n <= pages)
    .sort((a, b) => a - b);
  return shown.flatMap((n, i) => (i > 0 && n - shown[i - 1] > 1 ? (["gap", n] as const) : [n]));
}

/** The range shown, rows per page, the numbered pages and a page box. */
export function Pager({
  page,
  perPage,
  total,
  onPage,
  onPerPage,
}: {
  page: number;
  perPage: number;
  total: number;
  onPage: (page: number) => void;
  /** Without it the page size is fixed and no size picker shows. */
  onPerPage?: (perPage: number) => void;
}) {
  const pages = Math.max(1, Math.ceil(total / perPage));
  const first = total ? (page - 1) * perPage + 1 : 0;
  const last = Math.min(total, page * perPage);
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 text-[13px] text-ink-3">
      <div className="flex items-center gap-3">
        <span className="tabular-nums">
          {fmt(first)}–{fmt(last)} of {fmt(total)}
        </span>
        {onPerPage && (
          <Select value={String(perPage)} onValueChange={(v) => onPerPage(Number(v))}>
            <SelectTrigger aria-label="Rows per page" className="h-8 w-auto gap-1 px-2 text-[13px] tabular-nums">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {[...new Set([...PER_PAGE_OPTIONS, perPage])].sort((a, b) => a - b).map((n) => (
                <SelectItem key={n} value={String(n)} className="tabular-nums">
                  {n} / page
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
      </div>
      {pages > 1 && (
        <nav aria-label="Pages" className="flex items-center gap-1">
          <Button variant="ghost" size="icon" aria-label="Previous page" disabled={page <= 1} onClick={() => onPage(page - 1)}>
            <ChevronLeft />
          </Button>
          {pageItems(page, pages).map((n, i) =>
            n === "gap" ? (
              <span key={`gap-${i}`} aria-hidden="true" className="px-1 max-sm:hidden">
                …
              </span>
            ) : (
              <Button
                key={n}
                variant={n === page ? "default" : "ghost"}
                size="sm"
                aria-current={n === page ? "page" : undefined}
                aria-label={`Page ${n}`}
                className="min-w-8 px-2 tabular-nums max-sm:hidden"
                onClick={() => onPage(n)}
              >
                {n}
              </Button>
            ),
          )}
          <Button variant="ghost" size="icon" aria-label="Next page" disabled={page >= pages} onClick={() => onPage(page + 1)}>
            <ChevronRight />
          </Button>
          <PageBox key={page} page={page} pages={pages} onPage={onPage} />
        </nav>
      )}
    </div>
  );
}

/** Goes to the typed page on Enter or when it loses focus. */
function PageBox({ page, pages, onPage }: { page: number; pages: number; onPage: (page: number) => void }) {
  const [text, setText] = React.useState(String(page));
  const go = () => {
    const n = Math.min(pages, Math.max(1, Math.round(Number(text)) || page));
    setText(String(n));
    if (n !== page) onPage(n);
  };
  return (
    <label className="ml-1 flex items-center gap-1.5 tabular-nums">
      <input
        aria-label="Go to page"
        inputMode="numeric"
        value={text}
        onChange={(e) => setText(e.target.value.replace(/\D/g, ""))}
        onKeyDown={(e) => e.key === "Enter" && go()}
        onBlur={go}
        className="h-8 w-12 rounded-md border border-field bg-surface px-1.5 text-center text-[13px] text-ink outline-link focus-visible:outline-2"
      />
      <span aria-hidden="true">/ {fmt(pages)}</span>
    </label>
  );
}

/** A filter menu of one column's values with the server's counts; several may be picked. */
export function FacetFilter({
  label,
  values,
  selected,
  onChange,
  format = (v) => v,
}: {
  label: string;
  values: { value: string; count: number }[];
  selected: string[];
  onChange: (values: string[]) => void;
  format?: (value: string) => string;
}) {
  // A picked value the other filters left with no rows still shows, at 0.
  const listed = [...values, ...selected.filter((s) => !values.some((v) => v.value === s)).map((value) => ({ value, count: 0 }))];
  const summary = selected.length === 0 ? "All" : selected.length === 1 ? format(selected[0]) : `${format(selected[0])} +${selected.length - 1}`;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm" className={cn("shrink-0 gap-1.5", selected.length > 0 && "border-link/50 bg-selected")}>
          <ListFilter aria-hidden="true" className="text-ink-3" />
          <span className="text-ink-3">{label}:</span>
          <span>{summary}</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="max-h-80 w-56 overflow-y-auto">
        <DropdownMenuLabel>{label}</DropdownMenuLabel>
        <DropdownMenuSeparator />
        {listed.map((v) => (
          <DropdownMenuCheckboxItem
            key={v.value}
            checked={selected.includes(v.value)}
            onSelect={(e) => e.preventDefault()}
            onCheckedChange={(on) => onChange(on ? [...selected, v.value] : selected.filter((s) => s !== v.value))}
          >
            <span className="flex-1">{format(v.value)}</span>
            <span className="ml-3 text-xs text-ink-3 tabular-nums">{fmt(v.count)}</span>
          </DropdownMenuCheckboxItem>
        ))}
        {selected.length > 0 && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={() => onChange([])}>Clear</DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** What is selected: ids picked by hand, or every row the filters match, which the server resolves (Q68). */
export type Selection = { kind: "ids"; ids: RowSelectionState } | { kind: "matching"; total: number };

export const NO_SELECTION: Selection = { kind: "ids", ids: {} };

export const selectedCount = (s: Selection) => (s.kind === "matching" ? s.total : Object.keys(s.ids).length);

/** "12 selected · Select all 1,708 matching · Clear", then the page's actions. */
export function SelectionBar({
  selection,
  total,
  noun,
  onChange,
  children,
}: {
  selection: Selection;
  total: number;
  noun: (n: number) => string;
  onChange: (s: Selection) => void;
  children: React.ReactNode;
}) {
  const n = selectedCount(selection);
  if (n === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-[10px] bg-selected px-4 py-2 text-[13px]">
      <span className="font-medium tabular-nums">
        {selection.kind === "matching" ? `All ${noun(n)} matching the filters` : `${noun(n)} selected`}
      </span>
      {selection.kind === "ids" && n < total && (
        <Button variant="link" size="sm" className="h-auto px-0" onClick={() => onChange({ kind: "matching", total })}>
          Select all {fmt(total)} matching
        </Button>
      )}
      <Button variant="link" size="sm" className="h-auto px-0" onClick={() => onChange(NO_SELECTION)}>
        Clear
      </Button>
      <div className="ml-auto flex flex-wrap items-center gap-2">{children}</div>
    </div>
  );
}

/** The columns menu: which optional columns show. */
export function ColumnsMenu<R extends RowData>({ table }: { table: ListTableModel<R> }) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm" className="shrink-0">
          Columns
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
              onSelect={(e) => e.preventDefault()}
              onCheckedChange={(v) => c.toggleVisibility(v === true)}
            >
              {String(c.columnDef.header)}
            </DropdownMenuCheckboxItem>
          ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** A student id or name, dotted out until the operator reveals them (the portal's privacy rule). */
export function Private({ value, shown }: { value: string | null; shown: boolean }) {
  if (!value) return <span className="text-ink-3">—</span>;
  if (shown) return <>{value}</>;
  return (
    <span className="tracking-widest text-ink-3">
      <span aria-hidden="true">••••••</span>
      <span className="sr-only">hidden</span>
    </span>
  );
}

/** The search box of a server-paged list: its text waits 300 ms, then goes to the page's state, not the URL. */
export function ListSearch({
  label,
  placeholder,
  initial = "",
  onSearch,
}: {
  label: string;
  placeholder: string;
  /** What the list already searches for when it opens. */
  initial?: string;
  onSearch: (q: string) => void;
}) {
  const [text, setText] = React.useState(initial);
  const sent = React.useRef(initial);
  React.useEffect(() => {
    if (text.trim() === sent.current) return;
    const t = setTimeout(() => {
      sent.current = text.trim();
      onSearch(sent.current);
    }, 300);
    return () => clearTimeout(t);
  });
  return (
    <div className="relative min-w-0 flex-[1_1_260px]">
      <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-ink-3" />
      <input
        type="search"
        aria-label={label}
        placeholder={placeholder}
        value={text}
        onChange={(e) => setText(e.target.value)}
        className="h-9 w-full rounded-[9px] border border-field bg-surface pr-2.5 pl-8 text-sm text-ink placeholder:text-ink-3"
      />
    </div>
  );
}

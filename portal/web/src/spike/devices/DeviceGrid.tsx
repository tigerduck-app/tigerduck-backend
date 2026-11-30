// The virtualized devices grid. Only the rows in view (plus overscan and the
// focused row) are in the DOM; aria-rowcount and aria-rowindex tell a screen
// reader where each one sits among all of them.

import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { defaultRangeExtractor, useVirtualizer, type Range } from "@tanstack/react-virtual";
import type { ReactTable } from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ChevronsUpDown } from "lucide-react";
import { cn } from "@/lib/cn";
import type { DeviceRow } from "@/types/api";
import type { features } from "./columns";

const ROW_HEIGHT = 40;
const PAGE_ROWS = 10;

export type DeviceTable = ReactTable<typeof features, DeviceRow>;

export function DeviceGrid({ table }: { table: DeviceTable }) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const rows = table.getRowModel().rows;
  const [active, setActive] = useState(0);
  const activeIndex = Math.min(active, Math.max(0, rows.length - 1));
  // Set while the keyboard moves the active row, so it takes focus once rendered.
  const pendingFocus = useRef(false);

  // The active row stays rendered while scrolled away, so a focused row is never recycled.
  const rangeExtractor = useCallback(
    (range: Range) => {
      const out = defaultRangeExtractor(range);
      return out.includes(activeIndex) || rows.length === 0 ? out : [...out, activeIndex].sort((a, b) => a - b);
    },
    [activeIndex, rows.length],
  );
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_HEIGHT,
    getItemKey: (i) => rows[i].id,
    overscan: 12,
    rangeExtractor,
  });

  useEffect(() => {
    if (!pendingFocus.current) return;
    const el = scrollRef.current?.querySelector<HTMLElement>(`[data-index="${activeIndex}"]`);
    if (el) {
      el.focus({ preventScroll: true });
      pendingFocus.current = false;
    }
  });

  const columns = table.getVisibleLeafColumns();
  const template = columns.map((c) => `${c.getSize()}px`).join(" ");
  const width = columns.reduce((s, c) => s + c.getSize(), 0);

  const move = (to: number) => {
    const next = Math.max(0, Math.min(rows.length - 1, to));
    pendingFocus.current = true;
    setActive(next);
    virtualizer.scrollToIndex(next, { align: "auto" });
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const row = rows[activeIndex];
    const keys: Record<string, () => void> = {
      ArrowDown: () => move(activeIndex + 1),
      ArrowUp: () => move(activeIndex - 1),
      PageDown: () => move(activeIndex + PAGE_ROWS),
      PageUp: () => move(activeIndex - PAGE_ROWS),
      Home: () => move(0),
      End: () => move(rows.length - 1),
      " ": () => row?.toggleSelected(),
    };
    const run = keys[e.key];
    const onRow = (e.target as HTMLElement).getAttribute("role") === "row";
    if (!run || !onRow || e.altKey || e.metaKey || e.ctrlKey) return;
    e.preventDefault();
    run();
  };

  return (
    <div
      ref={scrollRef}
      role="grid"
      aria-label="Devices"
      aria-rowcount={rows.length + 1}
      aria-colcount={columns.length}
      aria-multiselectable="true"
      className="relative h-[calc(100dvh-14rem)] min-h-[320px] overflow-auto rounded-lg border bg-card text-sm"
      onKeyDown={onKeyDown}
    >
      <div style={{ width, minWidth: "100%" }}>
        <div role="rowgroup" className="sticky top-0 z-10 border-b bg-muted/95 backdrop-blur">
          {table.getHeaderGroups().map((group) => (
            <div key={group.id} role="row" aria-rowindex={1} className="grid" style={{ gridTemplateColumns: template }}>
              {group.headers.map((header) => {
                const sorted = header.column.getIsSorted();
                return (
                  <div
                    key={header.id}
                    role="columnheader"
                    aria-sort={sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : undefined}
                    className="flex h-10 items-center px-3 font-medium whitespace-nowrap text-muted-foreground"
                  >
                    {header.column.getCanSort() ? (
                      <button
                        type="button"
                        className="-mx-1.5 inline-flex items-center gap-1 rounded px-1.5 py-1 hover:text-foreground focus-visible:outline-2"
                        onClick={header.column.getToggleSortingHandler()}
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
                  </div>
                );
              })}
            </div>
          ))}
        </div>
        <div role="rowgroup" className="relative" style={{ height: virtualizer.getTotalSize() }}>
          {virtualizer.getVirtualItems().map((item) => {
            const row = rows[item.index];
            const selected = row.getIsSelected();
            return (
              <div
                key={row.id}
                role="row"
                data-index={item.index}
                aria-rowindex={item.index + 2}
                aria-selected={selected}
                tabIndex={item.index === activeIndex ? 0 : -1}
                onFocus={() => setActive(item.index)}
                onClick={() => setActive(item.index)}
                className={cn(
                  "absolute inset-x-0 grid items-center border-b outline-none hover:bg-accent/50 focus-visible:bg-accent focus-visible:shadow-[inset_2px_0_0_var(--color-link)]",
                  selected && "bg-selected",
                )}
                style={{ height: ROW_HEIGHT, transform: `translateY(${item.start}px)`, gridTemplateColumns: template }}
              >
                {row.getVisibleCells().map((cell) => (
                  <div key={cell.id} role="gridcell" className="flex min-w-0 items-center truncate px-3">
                    <table.FlexRender cell={cell} />
                  </div>
                ))}
              </div>
            );
          })}
        </div>
        {rows.length === 0 && <p className="p-6 text-center text-muted-foreground">No device matches.</p>}
      </div>
    </div>
  );
}

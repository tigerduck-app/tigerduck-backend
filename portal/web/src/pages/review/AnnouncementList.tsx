// The inbox's announcement list: a listbox with one tab stop, arrow keys,
// Home and End moving the selection, which opens that announcement.

import { useEffect, useRef, type KeyboardEvent } from "react";
import { Pill, type Tone } from "@/components/page";
import { monthDay } from "@/lib/format";
import { cn } from "@/lib/cn";

export type ListEntry = { id: string; subject: string; posted_at: string; codes: string[]; badge: [string, Tone]; flags?: string[] };

export function AnnouncementList({
  label,
  entries,
  selected,
  onSelect,
}: {
  label: string;
  entries: readonly ListEntry[];
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const list = useRef<HTMLUListElement>(null);
  const index = entries.findIndex((e) => e.id === selected);
  // Keeps focus on the selection when j or k moves it while the list has focus.
  useEffect(() => {
    if (list.current?.contains(document.activeElement)) list.current.querySelector<HTMLElement>('[aria-selected="true"]')?.focus();
  }, [selected]);

  const onKeyDown = (e: KeyboardEvent) => {
    const to: Record<string, number> = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: entries.length - 1 };
    if (!(e.key in to) || entries.length === 0) return;
    e.preventDefault();
    const next = entries[Math.max(0, Math.min(entries.length - 1, to[e.key]))];
    onSelect(next.id);
  };

  if (entries.length === 0) return <p className="p-4 text-sm text-muted-foreground">Nothing to review.</p>;
  return (
    <ul ref={list} role="listbox" aria-label={label} className="flex flex-col" onKeyDown={onKeyDown}>
      {entries.map((e, i) => {
        const isSelected = e.id === selected;
        return (
          <li
            key={e.id}
            role="option"
            aria-selected={isSelected}
            tabIndex={isSelected || (index < 0 && i === 0) ? 0 : -1}
            onClick={() => onSelect(e.id)}
            onKeyDown={(k) => k.key === "Enter" && onSelect(e.id)}
            className={cn(
              "flex cursor-pointer flex-col gap-1 border-b border-l-2 border-l-transparent px-4 py-3 text-sm outline-none hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
              isSelected && "border-l-primary bg-selected",
            )}
          >
            <span className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate font-mono text-xs text-ink-3">{e.codes.join(" · ")}</span>
              <span className="shrink-0 text-xs text-ink-3">{monthDay(e.posted_at)}</span>
            </span>
            <span className="line-clamp-2 font-medium" lang="zh-Hant">
              {e.subject}
            </span>
            <span className="flex flex-wrap gap-1">
              <Pill tone={e.badge[1]} className="px-[7px] py-px text-[11px]">
                {e.badge[0]}
              </Pill>
              {e.flags?.map((f) => (
                <Pill key={f} className="px-[7px] py-px text-[11px]">
                  {f}
                </Pill>
              ))}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

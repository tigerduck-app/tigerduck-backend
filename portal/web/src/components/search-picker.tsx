// Picks one student or device from a search, so an id is never typed whole.
// The text goes in the request's body, never in its address.

import * as React from "react";
import { useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { modelLabel, platformLabel } from "@/lib/platform";
import { ago } from "@/lib/format";
import { fieldClass } from "./page";
import type { DeviceListRow } from "@/pages/devices/types";
import type { ListPage } from "./list-table";
import type { StudentRow } from "@/pages/students/types";

type Picked = { value: string; label: string };
type Hit = Picked & { id: string; name: string; detail: string };

const KINDS = {
  student: {
    placeholder: "Student ID or name",
    none: "No student matches",
    filters: {},
    path: "/api/students/query",
    hit: (s: StudentRow): Hit => ({
      value: s.student_id,
      label: s.student_id,
      id: s.student_id,
      name: s.display_name,
      detail: s.last_active_at ? ago(s.last_active_at) : "",
    }),
    sort: "-last_active_at",
  },
  device: {
    placeholder: "Device ID, student ID or name",
    none: "No device matches",
    // A push is aimed at a signed-in device; the others only get what everyone gets.
    filters: { account: ["signed_in"] },
    path: "/api/devices/query",
    hit: (d: DeviceListRow): Hit => ({
      value: d.device_id,
      label: d.device_id,
      id: d.device_id.slice(0, 8),
      name: [d.display_name || d.student_id, modelLabel(d.model) || platformLabel(d.platform)].filter(Boolean).join(" · "),
      detail: ago(d.last_seen_at),
    }),
    sort: "-last_seen_at",
  },
} as const;

/** The value is the picked id, or null while the text names nobody yet. */
export function SearchPicker({
  kind,
  text,
  picked,
  onChange,
  labelledBy,
}: {
  kind: keyof typeof KINDS;
  text: string;
  picked: string | null;
  onChange: (text: string, picked: string | null) => void;
  labelledBy: string;
}) {
  const k = KINDS[kind];
  const listId = React.useId();
  const [open, setOpen] = React.useState(false);
  const [active, setActive] = React.useState(0);
  const [term, setTerm] = React.useState("");
  // Waits for a pause in typing before asking the server.
  React.useEffect(() => {
    const t = setTimeout(() => setTerm(text.trim()), 250);
    return () => clearTimeout(t);
  }, [text]);

  const q = useQuery({
    queryKey: ["search-picker", kind, term],
    queryFn: async () => {
      const page = await api<ListPage<StudentRow & DeviceListRow>>(k.path, {
        method: "POST",
        json: { page: 1, per_page: 8, sort: k.sort, filters: k.filters, q: term },
      });
      return page.items.map(k.hit);
    },
    enabled: open && term.length > 0,
    staleTime: 30_000,
  });
  const shown = open && !picked && text.trim() !== "";
  // Until the pause in typing the hits are for an older text; Enter there would pick the wrong one.
  const searching = term !== text.trim() || q.isPending;
  const hits = (!searching && q.data) || [];
  const pick = (h: Hit) => {
    setOpen(false);
    onChange(h.label, h.value);
  };
  React.useEffect(() => {
    document.getElementById(`${listId}-${active}`)?.scrollIntoView({ block: "nearest" });
  }, [active, listId]);
  const onKeyDown = (e: React.KeyboardEvent) => {
    // Keys that choose the characters of a Chinese name belong to the input method.
    if (!shown || e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") {
      setOpen(false);
    } else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && hits.length) {
      e.preventDefault();
      setActive((i) => (i + (e.key === "ArrowDown" ? 1 : hits.length - 1)) % hits.length);
    } else if (e.key === "Enter" && hits.length) {
      e.preventDefault();
      pick(hits[Math.min(active, hits.length - 1)]);
    }
  };
  const unknown = text.trim() !== "" && !picked && !open;

  return (
    <div className="relative">
      <Search aria-hidden="true" className="pointer-events-none absolute top-3 left-3 size-4 text-ink-3" />
      <input
        type="text"
        role="combobox"
        autoComplete="off"
        aria-labelledby={labelledBy}
        aria-expanded={shown}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={shown && hits.length ? `${listId}-${active}` : undefined}
        aria-invalid={unknown}
        aria-describedby={unknown ? `${listId}-unknown` : undefined}
        placeholder={k.placeholder}
        value={text}
        maxLength={64}
        onChange={(e) => {
          setOpen(true);
          setActive(0);
          onChange(e.target.value, null);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={onKeyDown}
        className={cn(fieldClass, "pl-9 font-mono text-[13px] font-normal placeholder:font-sans", unknown && "border-dot-bad")}
      />
      {unknown && <span id={`${listId}-unknown`} className="mt-1.5 block text-xs text-badge-danger-fg">Pick one from the list</span>}
      {shown && (
        <div
          id={listId}
          role="listbox"
          aria-labelledby={labelledBy}
          className="absolute inset-x-0 top-[46px] z-40 max-h-64 overflow-y-auto rounded-xl border border-line bg-surface p-1.5 font-normal shadow-[0_12px_32px_rgba(20,22,26,0.16)]"
        >
          {q.isError && !searching ? (
            <p role="alert" className="px-2.5 py-2 text-[13px] text-badge-danger-fg">
              {errorText(q.error)}
            </p>
          ) : (
            hits.length === 0 && <p className="px-2.5 py-2 text-[13px] text-ink-3">{searching ? "Searching…" : k.none}</p>
          )}
          {hits.map((h, i) => (
            <div
              key={h.value}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === active}
              // Keeps the field's focus, so its blur does not close the list first.
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => pick(h)}
              onMouseEnter={() => setActive(i)}
              className={cn("flex min-h-11 cursor-pointer items-center gap-3 rounded-lg px-2.5 text-[13px]", i === active && "bg-selected")}
            >
              <span className="shrink-0 font-mono">{h.id}</span>
              <span className="min-w-0 flex-1 truncate font-medium">{h.name || "—"}</span>
              <span className="shrink-0 text-xs text-ink-3 tabular-nums">{h.detail}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

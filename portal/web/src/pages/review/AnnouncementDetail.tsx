// The open announcement: its codes, subject, hidden text and every change it
// produced, each editable in place, plus "Add change" and "Done".

import { useEffect, useId, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { CheckCheck, ExternalLink, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorAlert } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { monthDayTime } from "@/lib/format";
import { changeError, type Change, type Course, type Kind } from "@/pages/course-changes/model";
import { KEY, markRuns, type Detail } from "@/pages/course-announcements/model";
import { ChangeForm } from "./ChangeForm";
import { ChangeRow, type Row } from "./ChangeRow";
import { bodyOf, emptyFields, isPending, type ChangeFields } from "./model";

export const detailKey = (id: string) => [KEY, "announcement", id];

export function AnnouncementDetail({
  id,
  term,
  courses,
  changes,
  focusOnMount,
  onChanged,
  onDone,
}: {
  id: string;
  term: string;
  courses: ReadonlyMap<string, Course>;
  changes: readonly Change[];
  focusOnMount: boolean;
  onChanged: () => Promise<unknown>;
  onDone: () => void;
}) {
  const detail = useQuery({
    queryKey: detailKey(id),
    queryFn: () => api<Detail>(`/api/course-announcements/announcements/${encodeURIComponent(id)}`),
  });
  const heading = useRef<HTMLHeadingElement>(null);
  const focused = useRef(false);
  useEffect(() => {
    if (!focusOnMount || !detail.data || focused.current) return;
    focused.current = true;
    heading.current?.focus();
  });

  const [doneErrors, setDoneErrors] = useState<Record<number, string>>({});
  const done = useMutation({
    mutationFn: async (d: Detail) => {
      const errors: Record<number, string> = {};
      // One at a time, as an operator would: a later item may clash with an earlier one.
      for (const item of d.items.filter(isPending)) {
        try {
          await api(`/api/course-announcements/items/${item.id}/approve`, { method: "POST" });
        } catch (e) {
          errors[item.id] = changeError(e, item.payload.kind as Kind);
        }
      }
      return errors;
    },
    onSuccess: async (errors) => {
      setDoneErrors(errors);
      await onChanged();
      if (Object.keys(errors).length === 0) onDone();
    },
  });

  // Ctrl or Cmd + Enter is Done, except inside a form, where it belongs to the form.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey) || !detail.data || done.isPending) return;
      if (e.target instanceof HTMLElement && e.target.closest("form,[role=dialog],[role=alertdialog]")) return;
      e.preventDefault();
      done.mutate(detail.data);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  if (detail.isPending) return <Skeleton className="m-4 h-64 rounded-lg md:m-6" />;
  if (detail.isError) return <ErrorAlert className="m-4" onRetry={() => detail.refetch()}>{errorText(detail.error)}</ErrorAlert>;
  const d = detail.data;
  const byId = new Map(changes.map((c) => [c.id, c]));
  const added = changes.filter((c) => c.source_announcement_id === d.id && !d.items.some((i) => i.existing_change_id === c.id));
  const rows: Row[] = [...d.items.map((item): Row => ({ type: "item", item })), ...added.map((change): Row => ({ type: "added", change }))];
  const pendingCount = d.items.filter(isPending).length;

  return (
    <article aria-labelledby={`${id}-subject`} className="flex flex-col gap-5 p-4 md:p-6">
      <header className="flex flex-wrap items-start gap-3">
        <div className="flex min-w-0 flex-[1_1_16rem] flex-col gap-1.5">
          <div className="flex flex-wrap gap-1.5">
            {d.course_codes.map((c) => (
              <span key={c} className="rounded-md bg-muted px-2 py-0.5 font-mono text-xs">
                {c}
                {courses.get(c) && <span className="ml-1.5 font-sans text-ink-3">{courses.get(c)!.name_en}</span>}
              </span>
            ))}
          </div>
          <h2 id={`${id}-subject`} ref={heading} tabIndex={-1} className="text-lg font-semibold outline-none" lang="zh-Hant">
            {d.subject}
          </h2>
          <p className="flex flex-wrap items-center gap-x-3 text-sm text-muted-foreground">
            <span>Posted {monthDayTime(d.posted_at)}</span>
            <a href={d.moodle_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-link hover:underline">
              Moodle
              <ExternalLink aria-label="opens in a new tab" className="size-3.5" />
            </a>
          </p>
        </div>
        <Button
          onClick={() => done.mutate(d)}
          disabled={done.isPending}
          aria-keyshortcuts="Control+Enter Meta+Enter"
          title={pendingCount ? `Approve ${pendingCount} pending and open the next` : "Open the next"}
        >
          <CheckCheck />
          {done.isPending ? "Approving…" : "Done"}
          <Kbd className="hidden bg-primary-foreground/20 text-primary-foreground sm:inline-flex">⌘↵</Kbd>
        </Button>
      </header>

      <AnnouncementText detail={d} />

      <section aria-labelledby={`${id}-changes`} className="flex flex-col gap-3">
        <h3 id={`${id}-changes`} className="text-sm font-semibold">
          Changes {pendingCount > 0 && <span className="font-normal text-muted-foreground">· {pendingCount} pending</span>}
        </h3>
        {rows.length === 0 && <p className="text-sm text-muted-foreground">No change extracted.</p>}
        <ul className="flex flex-col gap-2">
          {rows.map((row) => (
            <ChangeRow
              key={row.type === "item" ? `item-${row.item.id}` : `change-${row.change.id}`}
              row={row}
              term={term}
              courses={courses}
              changes={byId}
              doneError={row.type === "item" ? (doneErrors[row.item.id] ?? null) : null}
              onChanged={onChanged}
            />
          ))}
        </ul>
        <AddChange detail={d} term={term} courses={courses} onChanged={onChanged} />
      </section>
    </article>
  );
}

function AnnouncementText({ detail }: { detail: Detail }) {
  // Announcement text can name students, so it opens hidden on every load.
  const [shown, setShown] = useState(false);
  const panel = useId();
  const evidence = detail.items.map((i) => i.evidence ?? "");
  return (
    <section className="flex flex-col items-start gap-2">
      <Button variant="outline" size="sm" aria-expanded={shown} aria-controls={panel} onClick={() => setShown((v) => !v)}>
        {shown ? "Hide text" : "Show text"}
      </Button>
      <div id={panel} hidden={!shown} className="w-full rounded-lg border bg-muted/30 p-4 text-sm leading-relaxed whitespace-pre-wrap" lang="zh-Hant">
        {shown &&
          markRuns(detail.text ?? "", evidence).map((r, i) =>
            r.mark ? (
              <mark key={i} className="rounded bg-badge-warning px-0.5 text-badge-warning-fg">
                {r.text}
              </mark>
            ) : (
              <span key={i}>{r.text}</span>
            ),
          )}
      </div>
    </section>
  );
}

function AddChange({
  detail,
  term,
  courses,
  onChanged,
}: {
  detail: Detail;
  term: string;
  courses: ReadonlyMap<string, Course>;
  onChanged: () => Promise<unknown>;
}) {
  const [open, setOpen] = useState(false);
  const add = useMutation({
    mutationFn: (f: ChangeFields) =>
      api(`/api/course-changes/terms/${term}/changes`, { method: "POST", json: { ...bodyOf(f), announcement_id: detail.id } }),
    onSuccess: async () => {
      await onChanged();
      setOpen(false);
    },
  });
  const first = detail.course_codes.find((c) => courses.has(c)) ?? detail.course_codes[0] ?? "";
  if (!open) {
    return (
      <Button variant="outline" size="sm" className="self-start" onClick={() => {
          add.reset();
          setOpen(true);
        }}>
        <Plus />
        Add change
      </Button>
    );
  }
  return (
    <ChangeForm
      initial={emptyFields(first)}
      codes={detail.course_codes}
      courses={courses}
      submitLabel="Add change"
      pending={add.isPending}
      error={add.error ? changeError(add.error, (add.variables?.kind as Kind) || null) : null}
      onSubmit={(f) => add.mutate(f)}
      onCancel={() => setOpen(false)}
    />
  );
}

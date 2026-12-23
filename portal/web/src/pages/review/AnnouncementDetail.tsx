// The open announcement: its codes, subject, hidden text and every change it
// produced, each editable, plus "Add change" and the button that
// approves the undecided items as shown and opens the next (Q7, Q43, Q58).

import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { ArrowRight, CheckCheck, ExternalLink, Plus, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorAlert } from "@/components/page";
import { ApiError, api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { monthDayTime } from "@/lib/format";
import type { ChangeBody } from "@/pages/course-changes/ChangeDialog";
import { changeError, type Change, type Course } from "@/pages/course-changes/model";
import { KEY, markRuns } from "@/pages/course-announcements/model";
import { ChangeRow, type Row } from "./ChangeRow";
import { TermChangeDialog } from "./TermChangeDialog";
import { isPending } from "./model";
import type { BatchApprove, BatchResult, InboxDetail, InboxItem } from "./types";

export const detailKey = (id: string) => [KEY, "announcement", id];
export const detailQuery = (id: string) => ({
  queryKey: detailKey(id),
  queryFn: () => api<InboxDetail>(`/api/course-announcements/announcements/${encodeURIComponent(id)}`),
});

const MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
const EXTRACTING_POLL_MS = 3000;
const extracting = (d: InboxDetail | undefined) => d?.extraction?.status === "queued" || d?.extraction?.status === "running";

/** What the primary button approves: undecided items that pass every hard check and wait on no choice (Q58). */
export function batchOf(items: readonly InboxItem[]) {
  const pending = items.filter((i): i is InboxItem & { kind: "course_change" } => isPending(i));
  const waits = (i: InboxItem) => !!(i.reextracted || i.deleted_before);
  const ready = pending.filter((i) => i.hard_ok && !waits(i));
  const removals = ready.filter((i) => i.action === "remove").length;
  const label = ready.length === 0 ? "Next" : `Approve ${ready.length}${removals ? ` (${removals} removal${removals === 1 ? "" : "s"})` : ""} and next`;
  return { ready, held: pending.filter((i) => !i.hard_ok && !waits(i)).length, choices: pending.filter(waits).length, label };
}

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
  const detail = useQuery({ ...detailQuery(id), refetchInterval: (q) => (extracting(q.state.data) ? EXTRACTING_POLL_MS : false) });
  // The extraction the page waited on ended: its items reach the inbox and, applied, the term's changes.
  const awaited = useRef(false);
  useEffect(() => {
    if (!detail.data) return;
    if (extracting(detail.data)) awaited.current = true;
    else if (awaited.current) {
      awaited.current = false;
      void onChanged();
    }
  }, [detail.data, onChanged]);
  const heading = useRef<HTMLHeadingElement>(null);
  const focused = useRef(false);
  useEffect(() => {
    if (!focusOnMount || !detail.data || focused.current) return;
    focused.current = true;
    heading.current?.focus();
  });
  const done = useMutation({
    mutationFn: async (d: InboxDetail) => {
      const { ready } = batchOf(d.items);
      if (ready.length === 0) return { approved: 0 };
      const body: BatchApprove = { item_ids: ready.map((i) => i.id), versions: Object.fromEntries(ready.map((i) => [i.id, i.version])) };
      return api<BatchResult>(`/api/course-announcements/announcements/${encodeURIComponent(d.id)}/approve`, { method: "POST", json: body });
    },
    onSuccess: async (r) => {
      if (r.approved) await onChanged();
      onDone();
    },
    onError: () => onChanged(),
  });
  const reextract = useMutation({
    mutationFn: () => api(`/api/course-announcements/announcements/${encodeURIComponent(id)}/reextract`, { method: "POST" }),
    onSuccess: () => onChanged(),
  });
  const failedItem = done.error instanceof ApiError ? ((done.error.body as { item_id?: number } | null)?.item_id ?? null) : null;

  // Ctrl or Cmd + Enter runs the primary button, except while a form or a dialog is open for it.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey) || !detail.data || done.isPending) return;
      if (document.querySelector("[role=dialog],[role=alertdialog]") || (e.target instanceof HTMLElement && e.target.closest("form"))) return;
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
  const rows: Row[] = [...d.items.map((item): Row => ({ type: "item", item })), ...d.added.map((change): Row => ({ type: "added", change }))];
  const batch = batchOf(d.items);
  const pendingCount = batch.ready.length + batch.held + batch.choices;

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
            {d.modified_at !== d.posted_at && <span>Edited {monthDayTime(d.modified_at)}</span>}
            <a href={d.moodle_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-link hover:underline">
              Moodle
              <ExternalLink aria-label="opens in a new tab" className="size-3.5" />
            </a>
            <button
              type="button"
              onClick={() => reextract.mutate()}
              disabled={reextract.isPending || extracting(d) || d.route === "unclassified"}
              className="inline-flex items-center gap-1 text-link hover:underline disabled:text-muted-foreground disabled:no-underline"
            >
              <RefreshCw aria-hidden="true" className={cn("size-3.5", (reextract.isPending || extracting(d)) && "motion-safe:animate-spin")} />
              Re-extract
            </button>
          </p>
        </div>
        <div className="flex flex-col items-end gap-1">
          <Button
            variant="ink"
            onClick={() => done.mutate(d)}
            disabled={done.isPending}
            aria-keyshortcuts="Control+Enter Meta+Enter"
          >
            {batch.ready.length ? <CheckCheck /> : <ArrowRight />}
            {done.isPending ? "Approving…" : batch.label}
            <Kbd className="hidden bg-on-ink/20 text-on-ink sm:inline-flex">{MAC ? "⌘↵" : "Ctrl ↵"}</Kbd>
          </Button>
        </div>
      </header>
      {reextract.isError && <ErrorAlert>{errorText(reextract.error)}</ErrorAlert>}
      {done.isError && (
        <ErrorAlert>
          Nothing was approved. {errorText(done.error)}
        </ErrorAlert>
      )}

      <AnnouncementText detail={d} />

      {/* Its items give way to the extraction's when it ends, so none opens a form meanwhile. */}
      <section
        aria-labelledby={`${id}-changes`}
        aria-busy={extracting(d)}
        inert={extracting(d)}
        className={cn("flex flex-col gap-3", extracting(d) && "opacity-60")}
      >
        <h3 id={`${id}-changes`} className="text-sm font-semibold">
          Changes{" "}
          {pendingCount > 0 && (
            <span className="font-normal text-muted-foreground">
              · {pendingCount} undecided{batch.held > 0 && `, ${batch.held} one at a time`}
              {batch.choices > 0 && `, ${batch.choices} to choose`}
            </span>
          )}
        </h3>
        {rows.length === 0 && <p className="text-sm text-muted-foreground">No change extracted.</p>}
        <ul className="flex flex-col gap-2">
          {rows.map((row) => {
            const key = row.type === "item" ? `item-${row.item.id}` : `change-${row.change.id}`;
            return (
              <ChangeRow
                key={key}
                row={row}
                term={term}
                courses={courses}
                changes={byId}
                batchError={row.type === "item" && row.item.id === failedItem ? errorText(done.error) : null}
                onChanged={onChanged}
              />
            );
          })}
        </ul>
        <AddChange detail={d} term={term} courses={courses} changes={changes} onChanged={onChanged} />
      </section>
    </article>
  );
}

function AnnouncementText({ detail }: { detail: InboxDetail }) {
  const evidence = detail.items.map((i) => i.evidence ?? "");
  return (
    <section className="w-full rounded-lg border bg-muted/30 p-4 text-sm leading-relaxed whitespace-pre-wrap" lang="zh-Hant">
      {markRuns(detail.text ?? "", evidence).map((r, i) =>
        r.mark ? (
          <mark key={i} className="rounded bg-badge-warning px-0.5 text-badge-warning-fg">
            {r.text}
          </mark>
        ) : (
          <span key={i}>{r.text}</span>
        ),
      )}
    </section>
  );
}

function AddChange({
  detail,
  term,
  courses,
  changes,
  onChanged,
}: {
  detail: InboxDetail;
  term: string;
  courses: ReadonlyMap<string, Course>;
  changes: readonly Change[];
  onChanged: () => Promise<unknown>;
}) {
  const [open, setOpen] = useState(false);
  const add = useMutation({
    mutationFn: (body: ChangeBody) =>
      api(`/api/course-changes/terms/${term}/changes`, { method: "POST", json: { ...body, announcement_id: detail.id } }),
    onSuccess: async () => {
      await onChanged();
      setOpen(false);
    },
  });
  // A course no student has class times for takes no change.
  const choices = detail.course_codes.flatMap((c) => courses.get(c) ?? []).filter((c) => c.meetings.length);
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        className="self-start"
        disabled={!choices.length}
        title={choices.length ? undefined : "No class times for this course"}
        onClick={() => {
          add.reset();
          setOpen(true);
        }}
      >
        <Plus />
        Add change
      </Button>
      {open && choices[0] && (
        <TermChangeDialog
          term={term}
          course={choices[0]}
          courses={choices}
          existing={changes}
          change={null}
          pending={add.isPending}
          error={add.error ? changeError(add.error, add.variables?.kind ?? null) : null}
          onClose={() => !add.isPending && setOpen(false)}
          onSave={(body) => add.mutate(body)}
        />
      )}
    </>
  );
}

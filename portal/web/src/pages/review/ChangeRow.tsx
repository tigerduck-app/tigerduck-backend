// One extracted item or hand-added change in the announcement's detail, with
// its actions and, in place, the form an action opens. An item a check holds
// back is approved here, one at a time; an item waiting on a choice shows
// both versions (Q24) or the earlier deletion (Q64) and takes the choice.

import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Check, Pencil, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { FieldError } from "@/components/ui/field";
import { Pill } from "@/components/page";
import { CALENDAR_KEY, fetchCalendar, holidayNames, todayIso } from "@/lib/academic";
import { api } from "@/lib/api";
import { monthDayTime } from "@/lib/format";
import { ChangeDialog, type ChangeBody } from "@/pages/course-changes/ChangeDialog";
import { DetailCell } from "@/pages/course-changes/tables";
import { changeError, dateText, KIND, type Change, type Course, type Kind } from "@/pages/course-changes/model";
import { CheckPills, ChangeDetail, KindPills } from "@/pages/course-announcements/items";
import { asChange, STATE_PILL, type Item } from "@/pages/course-announcements/model";
import { ChangeForm } from "./ChangeForm";
import { RejectForm } from "./RejectForm";
import { bodyOf, fieldsOfChange, fieldsOfItem, isLive, isPending, rejectBody, rejectionText, REJECT_REASONS, type ChangeFields } from "./model";
import type { Decision, InboxItem, ResolveBody } from "./types";

export type Row = { type: "item"; item: InboxItem } | { type: "added"; change: Change };

type Mode = "view" | "edit" | "reject" | "delete";

const changeUrl = (id: number) => `/api/course-changes/changes/${id}`;

export function ChangeRow({
  row,
  term,
  courses,
  changes,
  batchError,
  onFormOpen,
  onChanged,
}: {
  row: Row;
  term: string;
  courses: ReadonlyMap<string, Course>;
  changes: ReadonlyMap<number, Change>;
  /** Why the batch approved nothing, when this item was the cause. */
  batchError: string | null;
  onFormOpen: (open: boolean) => void;
  onChanged: () => Promise<unknown>;
}) {
  const [mode, setModeState] = useState<Mode>("view");
  const setMode = (m: Mode) => {
    setModeState(m);
    onFormOpen(m === "edit");
  };
  // A row that unmounts with its form open must not keep the batch waiting.
  useEffect(() => () => onFormOpen(false), []);
  const run = useMutation({
    mutationFn: (send: () => Promise<unknown>) => send(),
    // The form stays, busy, until the refetched detail can replace it.
    onSuccess: async () => {
      await onChanged();
      setMode("view");
    },
  });
  const open = (next: Mode) => {
    run.reset();
    setMode(next);
  };

  const item = row.type === "item" ? row.item : null;
  const pending = item !== null && isPending(item);
  const live = item !== null && isLive(item);
  const target = row.type === "added" ? row.change : live ? changes.get(item.existing_change_id!) : undefined;
  const courseNo = row.type === "added" ? row.change.course_no : item?.course_no;
  const course = courseNo ? courses.get(courseNo) : undefined;
  const kind = item?.kind === "course_change" ? (item.payload.kind as Kind) : (target?.kind ?? null);
  const error = run.error ? changeError(run.error, kind) : null;
  const choosing = pending && item && (item.reextracted !== null || item.deleted_before !== null);
  const held = pending && item && !item.hard_ok;

  const send = (body: ChangeBody) =>
    run.mutate(() => {
      if (pending && item.action === "replace") return api(changeUrl(item.existing_change_id!), { method: "PUT", json: { ...body, item_id: item.id } });
      if (pending) return api(`/api/course-changes/terms/${term}/changes`, { method: "POST", json: { ...body, item_id: item.id } });
      return api(changeUrl(target!.id), { method: "PUT", json: body });
    });
  const save = (f: ChangeFields) => send(bodyOf(f));
  // A range is edited in the Course changes dialog, which has its last day and the weekdays it leaves out.
  const calendar = useQuery({ queryKey: CALENDAR_KEY, queryFn: fetchCalendar });
  const termRow = calendar.data?.terms.find((t) => t.code === term);
  const editFields = mode === "edit" ? (target ? fieldsOfChange(target) : fieldsOfItem(item as Item)) : null;
  const replaced = target ?? (item?.existing_change_id ? (changes.get(item.existing_change_id) ?? null) : null);
  const resolve = (choice: ResolveBody["choice"]) =>
    run.mutate(() => api(`/api/course-announcements/items/${item!.id}/resolve`, { method: "POST", json: { choice } }));

  if (item && item.kind !== "course_change") {
    return (
      <li className="flex flex-col gap-1 rounded-lg border px-4 py-3 text-sm">
        <Pill tone="info" className="self-start">
          {item.kind === "exam" ? "Exam" : "Make-up class"}
        </Pill>
        <span className="text-muted-foreground">{infoText(item.payload)}</span>
      </li>
    );
  }

  const state = item ? STATE_PILL[item.state] : null;
  const label = course ? `${course.course_no} ${course.name_en ?? course.name}` : courseNo;
  return (
    <li className="flex flex-col gap-3 rounded-lg border bg-surface px-4 py-3 text-sm" aria-label={`${label}, ${item ? item.state : "added by hand"}`}>
      <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
        <div className="flex min-w-0 flex-[1_1_16rem] flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-mono text-xs text-muted-foreground">{label}</span>
            {item?.kind === "course_change" ? <KindPills item={item} term={term} /> : row.type === "added" && <Pill tone={KIND[row.change.kind].tone}>{KIND[row.change.kind].label}</Pill>}
            {state && <Pill tone={state[1]}>{state[0]}</Pill>}
            {row.type === "added" && <Pill>Added by hand</Pill>}
            {item?.edited_by && <Pill tone="violet">Edited by {item.edited_by}</Pill>}
            {held && (
              <Pill tone="warning" title="Not in the batch; approve it on its own">
                One at a time
              </Pill>
            )}
          </div>
          {choosing ? null : target ? (
            <div className="flex flex-col items-start gap-1">
              <span className="font-medium">{dateText(target)}</span>
              <DetailCell change={target} course={course} />
            </div>
          ) : (
            item?.kind === "course_change" && (
              <ChangeDetail item={item as Item} term={term} course={course} existing={item.existing_change_id ? changes.get(item.existing_change_id) : undefined} />
            )
          )}
          {item?.state === "rejected" && item.rejection && <span className="text-xs text-muted-foreground">{rejectionText(item.rejection)}</span>}
          {pending && !choosing && <CheckPills item={item as Item} />}
        </div>
        {mode === "view" && !choosing && (
          <div className="flex flex-wrap items-center gap-1">
            {pending && (
              <Button
                size="sm"
                variant={held ? "outline" : "default"}
                disabled={run.isPending}
                onClick={() => run.mutate(() => api(`/api/course-announcements/items/${item.id}/approve`, { method: "POST", json: { version: item.version } }))}
              >
                <Check />
                Approve
              </Button>
            )}
            {((pending && item.action !== "remove") || target) && (
              <Button variant="outline" size="sm" disabled={run.isPending} onClick={() => open("edit")}>
                <Pencil />
                Edit
              </Button>
            )}
            {pending && (
              <Button variant="ghost" size="sm" disabled={run.isPending} onClick={() => open("reject")}>
                <X />
                Reject
              </Button>
            )}
            {target && (
              <Button variant="ghost" size="sm" disabled={run.isPending} onClick={() => open("delete")}>
                <Trash2 />
                Delete
              </Button>
            )}
          </div>
        )}
      </div>

      {choosing && item.reextracted && (
        <Compare
          course={course}
          edited={item.existing_change_id ? changes.get(item.existing_change_id) : undefined}
          editedBy={item.edited_by}
          reextracted={asChange({ ...(item as Item), payload: item.reextracted }, term)}
          busy={run.isPending}
          onChoose={resolve}
        />
      )}
      {choosing && item.deleted_before && (
        <div role="group" aria-label="Deleted before" className="flex flex-col gap-2 rounded-lg border border-dashed bg-ground p-3">
          <ChangeDetail item={item as Item} term={term} course={course} existing={undefined} />
          <span className="text-xs text-ink-3">
            Deleted by {item.deleted_before.by} on {monthDayTime(item.deleted_before.at)}; the announcement brought it back.
          </span>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" disabled={run.isPending} onClick={() => resolve("recreate")}>
              Re-create
            </Button>
            <Button variant="outline" size="sm" disabled={run.isPending} onClick={() => resolve("keep_deleted")}>
              Keep deleted
            </Button>
          </div>
        </div>
      )}

      {editFields?.range && course && termRow ? (
        <ChangeDialog
          course={course}
          term={termRow}
          holidays={holidayNames(calendar.data?.holidays ?? [])}
          today={todayIso()}
          existing={[...changes.values()].filter((c) => c.course_no === courseNo && c.id !== replaced?.id)}
          change={replaced}
          prefill={target ? undefined : asChange(item as Item, term)}
          initDay={null}
          pending={run.isPending}
          error={error}
          onClose={() => !run.isPending && open("view")}
          onSave={send}
        />
      ) : editFields && (
        <ChangeForm
          initial={editFields}
          codes={[courseNo ?? ""]}
          courses={courses}
          submitLabel={pending ? "Save and approve" : "Save"}
          pending={run.isPending}
          error={error}
          onSubmit={save}
          onCancel={() => open("view")}
        />
      )}
      {mode === "reject" && pending && (
        <RejectForm
          pending={run.isPending}
          error={error}
          onSubmit={(r) => run.mutate(() => api(`/api/course-announcements/items/${item.id}/reject`, { method: "POST", json: rejectBody(r) }))}
          onCancel={() => open("view")}
        />
      )}
      {mode === "delete" && target && (
        <div role="group" aria-label="Delete change" className="flex flex-wrap items-center gap-2 rounded-lg border border-destructive/30 bg-muted/40 p-3">
          <span className="flex-1">Delete this change?</span>
          <Button variant="danger" size="sm" autoFocus disabled={run.isPending} onClick={() => run.mutate(() => api(changeUrl(target.id), { method: "DELETE" }))}>
            {run.isPending ? "Deleting…" : "Delete"}
          </Button>
          <Button variant="ghost" size="sm" disabled={run.isPending} onClick={() => open("view")}>
            Cancel
          </Button>
        </div>
      )}
      {(mode === "view" || mode === "delete") && (error ?? batchError) && (
        <FieldError className="rounded-md bg-badge-danger px-3 py-2 text-badge-danger-fg">{error ?? batchError}</FieldError>
      )}
      {item && item.history.length > 0 && <History history={item.history} />}
    </li>
  );
}

/** The hand-edited change and the re-extracted one side by side (Q24). */
function Compare({
  course,
  edited,
  editedBy,
  reextracted,
  busy,
  onChoose,
}: {
  course: Course | undefined;
  edited: Change | undefined;
  editedBy: string | null;
  reextracted: Change;
  busy: boolean;
  onChoose: (choice: ResolveBody["choice"]) => void;
}) {
  return (
    <div role="group" aria-label="Choose a version" className="grid gap-2 sm:grid-cols-2">
      {[
        { title: `Edited by ${editedBy ?? "a maintainer"}`, change: edited, choice: "keep_edited" as const, action: "Keep edit" },
        { title: "Re-extracted", change: reextracted, choice: "take_reextracted" as const, action: "Use re-extracted" },
      ].map((v) => (
        <section key={v.choice} aria-label={v.title} className="flex flex-col gap-2 rounded-lg border bg-ground p-3">
          <span className="text-xs font-semibold text-ink-2">{v.title}</span>
          {v.change ? (
            <div className="flex flex-col items-start gap-1">
              <span className="font-medium">{dateText(v.change)}</span>
              <DetailCell change={v.change} course={course} />
            </div>
          ) : (
            <span className="text-ink-3">—</span>
          )}
          <Button size="sm" variant={v.choice === "keep_edited" ? "outline" : "default"} className="mt-auto self-start" disabled={busy} onClick={() => onChoose(v.choice)}>
            {v.action}
          </Button>
        </section>
      ))}
    </div>
  );
}

const ACTION: Record<Decision["action"], string> = {
  approved: "Approved",
  approved_batch: "Approved with the announcement",
  rejected: "Rejected",
  edited: "Edited",
  deleted: "Deleted",
  reextracted: "Re-extracted",
  kept_edited: "Kept the edit",
  took_reextracted: "Took the re-extracted version",
  recreated: "Re-created",
  kept_deleted: "Kept deleted",
};

/** The item's decisions, oldest first; appended, never overwritten (Q23, Q64). */
function History({ history }: { history: Decision[] }) {
  return (
    <details className="text-xs text-ink-3">
      <summary className="w-fit cursor-pointer rounded hover:text-ink">History ({history.length})</summary>
      <ol className="mt-1.5 flex flex-col gap-1 border-l border-line pl-3">
        {history.map((h, i) => (
          <li key={i}>
            <span className="text-ink-2">{ACTION[h.action]}</span> by {h.by} · {monthDayTime(h.at)}
            {h.reason_code && ` · ${REJECT_REASONS.find(([c]) => c === h.reason_code)?.[1] ?? h.reason_code}`}
            {h.handled_manually && " · handled on Course changes"}
            {h.note && (
              <span lang="zh-Hant">
                {" · "}
                {h.note}
              </span>
            )}
          </li>
        ))}
      </ol>
    </details>
  );
}

function infoText(p: Record<string, unknown>): string {
  const periods = Array.isArray(p.periods) ? `periods ${(p.periods as string[]).join(", ")}` : "";
  const time = p.start_time ? `${p.start_time}–${p.end_time ?? ""}` : "";
  return [p.date, time, periods, p.room, p.scope].filter(Boolean).join(" · ");
}

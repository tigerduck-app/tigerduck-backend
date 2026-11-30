// One extracted item or hand-added change in the announcement's detail, with
// its actions and, in place, the form an action opens.

import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Check, Pencil, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { FieldError } from "@/components/ui/field";
import { Pill } from "@/components/page";
import { api } from "@/lib/api";
import { DetailCell } from "@/pages/course-changes/tables";
import { changeError, dateText, KIND, type Change, type Course, type Kind } from "@/pages/course-changes/model";
import { CheckPills, ChangeDetail, KindPills } from "@/pages/course-announcements/items";
import { STATE_PILL, type DetailItem } from "@/pages/course-announcements/model";
import { ChangeForm } from "./ChangeForm";
import { RejectForm } from "./RejectForm";
import { bodyOf, encodeReason, fieldsOfChange, fieldsOfItem, isLive, isPending, reasonText, type ChangeFields } from "./model";

export type Row = { type: "item"; item: DetailItem } | { type: "added"; change: Change };

type Mode = "view" | "edit" | "reject" | "delete";

const changeUrl = (id: number) => `/api/course-changes/changes/${id}`;

export function ChangeRow({
  row,
  term,
  courses,
  changes,
  doneError,
  onChanged,
}: {
  row: Row;
  term: string;
  courses: ReadonlyMap<string, Course>;
  changes: ReadonlyMap<number, Change>;
  /** Why "Done" could not approve this item. */
  doneError: string | null;
  onChanged: () => Promise<unknown>;
}) {
  const [mode, setMode] = useState<Mode>("view");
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
  // The change an edit or delete acts on: a live item's, or the hand-added one.
  const target = row.type === "added" ? row.change : live ? changes.get(item.existing_change_id!) : undefined;
  const courseNo = row.type === "added" ? row.change.course_no : item?.course_no;
  const course = courseNo ? courses.get(courseNo) : undefined;
  const kind = item?.kind === "course_change" ? (item.payload.kind as Kind) : (target?.kind ?? null);
  const error = run.error ? changeError(run.error, kind) : null;

  const save = (f: ChangeFields) =>
    run.mutate(() => {
      const body = bodyOf(f);
      if (pending && item.action === "replace") return api(changeUrl(item.existing_change_id!), { method: "PUT", json: { ...body, item_id: item.id } });
      if (pending) return api(`/api/course-changes/terms/${term}/changes`, { method: "POST", json: { ...body, item_id: item.id } });
      return api(changeUrl(target!.id), { method: "PUT", json: body });
    });

  if (item && item.kind !== "course_change") {
    return (
      <li className="flex flex-col gap-1 rounded-lg border px-4 py-3 text-sm">
        <Pill tone="info">{item.kind === "exam" ? "Exam" : "Make-up class"}</Pill>
        <span className="text-muted-foreground">{infoText(item.payload)}</span>
      </li>
    );
  }

  const state = item ? STATE_PILL[item.state] : null;
  const label = course ? `${course.course_no} ${course.name_en ?? course.name}` : courseNo;
  return (
    <li className="flex flex-col gap-3 rounded-lg border px-4 py-3 text-sm" aria-label={`${label}, ${item ? item.state : "added by hand"}`}>
      <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
        <div className="flex min-w-0 flex-[1_1_16rem] flex-col gap-1.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-mono text-xs text-muted-foreground">{label}</span>
            {item?.kind === "course_change" ? <KindPills item={item} term={term} /> : row.type === "added" && <Pill tone={KIND[row.change.kind].tone}>{KIND[row.change.kind].label}</Pill>}
            {state && <Pill tone={state[1]}>{state[0]}</Pill>}
            {row.type === "added" && <Pill>Added by hand</Pill>}
          </div>
          {target ? (
            <div className="flex flex-col items-start gap-1">
              <span className="font-medium">{dateText(target)}</span>
              <DetailCell change={target} course={course} />
            </div>
          ) : (
            item?.kind === "course_change" && (
              <ChangeDetail item={item} term={term} course={course} existing={item.existing_change_id ? changes.get(item.existing_change_id) : undefined} />
            )
          )}
          {item?.state === "rejected" && item.reason && <span className="text-xs text-muted-foreground">{reasonText(item.reason)}</span>}
          {pending && item.kind === "course_change" && <CheckPills item={item} />}
        </div>
        {mode === "view" && (
          <div className="flex flex-wrap items-center gap-1">
            {pending && (
              <Button size="sm" disabled={run.isPending} onClick={() => run.mutate(() => api(`/api/course-announcements/items/${item.id}/approve`, { method: "POST" }))}>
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

      {mode === "edit" && (
        <ChangeForm
          initial={target ? fieldsOfChange(target) : fieldsOfItem(item as Extract<DetailItem, { kind: "course_change" }>)}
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
          onSubmit={(r) => run.mutate(() => api(`/api/course-announcements/items/${item.id}/reject`, { method: "POST", json: { reason: encodeReason(r) } }))}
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
      {(mode === "view" || mode === "delete") && (error ?? doneError) && (
        <FieldError className="rounded-md bg-badge-danger px-3 py-2 text-badge-danger-fg">{error ?? doneError}</FieldError>
      )}
    </li>
  );
}

function infoText(p: Record<string, unknown>): string {
  const periods = Array.isArray(p.periods) ? `periods ${(p.periods as string[]).join(", ")}` : "";
  const time = p.start_time ? `${p.start_time}–${p.end_time ?? ""}` : "";
  return [p.date, time, periods, p.room, p.scope].filter(Boolean).join(" · ");
}

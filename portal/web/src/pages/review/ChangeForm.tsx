// The inline course change form: plain controlled inputs laid out with
// shadcn's Field. The API's own error shows under the buttons that sent it.

import { useId, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Field, FieldError, FieldGroup, FieldLabel, FieldLegend, FieldSet } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { isoWeekday, WEEKDAYS } from "@/lib/academic";
import { KINDS, type Course } from "@/pages/course-changes/model";
import { problemsOf, type ChangeFields } from "./model";

export function ChangeForm({
  initial,
  codes,
  courses,
  submitLabel,
  pending,
  error,
  onSubmit,
  onCancel,
}: {
  initial: ChangeFields;
  /** More than one lets the course be picked; only a new change passes several. */
  codes: string[];
  courses: ReadonlyMap<string, Course>;
  submitLabel: string;
  pending: boolean;
  error: string | null;
  onSubmit: (fields: ChangeFields) => void;
  onCancel: () => void;
}) {
  const id = useId();
  const [f, setF] = useState(initial);
  const [tried, setTried] = useState(false);
  const set = <K extends keyof ChangeFields>(key: K, value: ChangeFields[K]) => setF((old) => ({ ...old, [key]: value }));
  const problems = tried ? problemsOf(f) : {};
  const course = courses.get(f.course_no);
  const meeting = f.day ? course?.meetings.find((m) => m.day === isoWeekday(f.day)) : undefined;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTried(true);
    if (Object.keys(problemsOf(f)).length === 0) onSubmit(f);
  };
  const field = (key: keyof ChangeFields, label: string, input: React.ReactNode) => (
    <Field>
      <FieldLabel htmlFor={`${id}-${key}`}>{label}</FieldLabel>
      {input}
      <FieldError id={`${id}-${key}-error`} className="text-badge-danger-fg">{problems[key]}</FieldError>
    </Field>
  );
  const describedBy = (key: keyof ChangeFields) => (problems[key] ? `${id}-${key}-error` : undefined);

  return (
    <form
      onSubmit={submit}
      onKeyDown={(e) => e.key === "Escape" && !pending && onCancel()}
      className="flex flex-col gap-4 rounded-lg border bg-muted/40 p-4"
      aria-label={submitLabel}
    >
      <FieldGroup className="grid gap-4 sm:grid-cols-2">
        {codes.length > 1 &&
          field(
            "course_no",
            "Course",
            <Select value={f.course_no} onValueChange={(v) => set("course_no", v)}>
              <SelectTrigger id={`${id}-course_no`}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {codes.map((c) => (
                  <SelectItem key={c} value={c}>
                    {c} {courses.get(c)?.name_en ?? ""}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>,
          )}
        {field(
          "kind",
          "Kind",
          <Select value={f.kind} onValueChange={(v) => set("kind", v as ChangeFields["kind"])}>
            <SelectTrigger id={`${id}-kind`} aria-invalid={!!problems.kind} aria-describedby={describedBy("kind")}>
              <SelectValue placeholder="Pick a kind" />
            </SelectTrigger>
            <SelectContent>
              {KINDS.map((k) => (
                <SelectItem key={k.id} value={k.id}>
                  {k.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>,
        )}
        {field(
          "day",
          "Day",
          <Input
            id={`${id}-day`}
            type="date"
            value={f.day}
            aria-invalid={!!problems.day}
            aria-describedby={describedBy("day")}
            onChange={(e) => {
              set("day", e.target.value);
              set("periods", []);
            }}
          />,
        )}
      </FieldGroup>

      <FieldSet>
        <FieldLegend variant="label">Periods</FieldLegend>
        {meeting ? (
          <ToggleGroup
            type="multiple"
            variant="outline"
            size="sm"
            value={f.periods}
            onValueChange={(v) => set("periods", meeting.periods.filter((p) => v.includes(p)))}
            aria-label={`Periods on ${WEEKDAYS[meeting.day]}; none picked means every period`}
          >
            {meeting.periods.map((p) => (
              <ToggleGroupItem key={p} value={p} aria-label={`Period ${p}`}>
                {p}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        ) : (
          <p className="text-sm text-muted-foreground">
            {f.day ? `${f.course_no} has no class on ${WEEKDAYS[isoWeekday(f.day)]}.` : "Pick a day first."}
          </p>
        )}
      </FieldSet>

      <FieldGroup className="grid gap-4 sm:grid-cols-2">
        {f.kind === "room" &&
          field(
            "room",
            "New room",
            <Input id={`${id}-room`} value={f.room} aria-invalid={!!problems.room} aria-describedby={describedBy("room")} onChange={(e) => set("room", e.target.value)} />,
          )}
        {f.kind === "start" &&
          field(
            "start",
            "New start",
            <Input id={`${id}-start`} type="time" value={f.start} aria-invalid={!!problems.start} aria-describedby={describedBy("start")} onChange={(e) => set("start", e.target.value)} />,
          )}
        {f.kind === "end" &&
          field(
            "end",
            "New end",
            <Input id={`${id}-end`} type="time" value={f.end} aria-invalid={!!problems.end} aria-describedby={describedBy("end")} onChange={(e) => set("end", e.target.value)} />,
          )}
        {field(
          "note_zh",
          "Note (zh)",
          <Input id={`${id}-note_zh`} lang="zh-Hant" value={f.note_zh} aria-invalid={!!problems.note_zh} aria-describedby={describedBy("note_zh")} onChange={(e) => set("note_zh", e.target.value)} />,
        )}
        {field(
          "note_en",
          "Note (en)",
          <Input id={`${id}-note_en`} value={f.note_en} aria-invalid={!!problems.note_en} aria-describedby={describedBy("note_en")} onChange={(e) => set("note_en", e.target.value)} />,
        )}
      </FieldGroup>

      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" size="sm" disabled={pending}>
          {pending ? "Saving…" : submitLabel}
        </Button>
        <Button type="button" variant="ghost" size="sm" disabled={pending} onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {error && <FieldError className="rounded-md bg-badge-danger px-3 py-2 text-badge-danger-fg">{error}</FieldError>}
    </form>
  );
}

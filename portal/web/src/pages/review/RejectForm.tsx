import { useId, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldError, FieldLabel, FieldLegend, FieldSet } from "@/components/ui/field";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Textarea } from "@/components/ui/textarea";
import { REJECT_REASONS, type Rejection } from "./model";

export function RejectForm({
  pending,
  error,
  onSubmit,
  onCancel,
}: {
  pending: boolean;
  error: string | null;
  onSubmit: (r: Rejection) => void;
  onCancel: () => void;
}) {
  const id = useId();
  const [r, setR] = useState<Rejection>({ code: "", note: "", handled: false });
  const [tried, setTried] = useState(false);
  const missingCode = tried && !r.code;
  const missingNote = tried && r.code === "other" && !r.note.trim();
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTried(true);
    if (r.code && (r.code !== "other" || r.note.trim())) onSubmit(r);
  };
  return (
    <form
      onSubmit={submit}
      onKeyDown={(e) => e.key === "Escape" && !pending && onCancel()}
      aria-label="Reject change"
      className="flex flex-col gap-4 rounded-lg border border-destructive/30 bg-muted/40 p-4"
    >
      <FieldSet>
        <FieldLegend variant="label">Reason</FieldLegend>
        <RadioGroup
          value={r.code}
          onValueChange={(code) => setR((o) => ({ ...o, code: code as Rejection["code"] }))}
          aria-invalid={missingCode}
          aria-describedby={missingCode ? `${id}-code-error` : undefined}
          className="grid gap-2 sm:grid-cols-3"
        >
          {REJECT_REASONS.map(([code, label]) => (
            <Field key={code} orientation="horizontal">
              <RadioGroupItem id={`${id}-${code}`} value={code} />
              <FieldLabel htmlFor={`${id}-${code}`} className="font-normal">
                {label}
              </FieldLabel>
            </Field>
          ))}
        </RadioGroup>
        <FieldError id={`${id}-code-error`} className="text-badge-danger-fg">{missingCode && "Pick a reason."}</FieldError>
      </FieldSet>
      <Field>
        <FieldLabel htmlFor={`${id}-note`}>{r.code === "other" ? "Note" : "Note (optional)"}</FieldLabel>
        <Textarea
          id={`${id}-note`}
          rows={2}
          value={r.note}
          aria-invalid={missingNote}
          aria-describedby={missingNote ? `${id}-note-error` : undefined}
          onChange={(e) => setR((o) => ({ ...o, note: e.target.value }))}
        />
        <FieldError id={`${id}-note-error`} className="text-badge-danger-fg">{missingNote && "Enter a note for Other."}</FieldError>
      </Field>
      <Field orientation="horizontal">
        <Checkbox id={`${id}-handled`} checked={r.handled} onCheckedChange={(v) => setR((o) => ({ ...o, handled: v === true }))} />
        <FieldLabel htmlFor={`${id}-handled`} className="font-normal">
          Handled on Course changes
        </FieldLabel>
      </Field>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" variant="danger" size="sm" disabled={pending}>
          {pending ? "Rejecting…" : "Reject"}
        </Button>
        <Button type="button" variant="ghost" size="sm" disabled={pending} onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {error && <FieldError className="rounded-md bg-badge-danger px-3 py-2 text-badge-danger-fg">{error}</FieldError>}
    </form>
  );
}

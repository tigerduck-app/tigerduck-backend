import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { ErrorAlert, FormDialog, Switch, fieldClass } from "@/components/page";
import { WEEKDAYS } from "@/lib/academic";
import { cn } from "@/lib/cn";
import { FAMILY } from "./format";
import { bodyOf, type AppFamily, type AppVersion, type Greeting, type GreetingBody } from "./types";

const VERSION = /^\d+\.\d+(\.\d+)?$/;
const EMPTY: GreetingBody = {
  enabled: true,
  start: "00:00",
  end: "00:00",
  weekdays: [],
  date_from: null,
  date_to: null,
  family: null,
  min_version: null,
  weight: 1,
  text_zh: "",
  text_en: "",
};

const chip = (on: boolean) =>
  cn(
    "min-h-[34px] rounded-full border px-3 text-[13px]",
    on ? "border-ink bg-ink text-on-ink" : "border-field bg-surface text-ink hover:bg-row-hover",
  );

/** A new rule when `rule` is null, otherwise edits it. */
export function RuleDialog({
  rule,
  versions,
  pending,
  error,
  onClose,
  onSave,
}: {
  rule: Greeting | null;
  versions: readonly AppVersion[];
  pending: boolean;
  error: string | null;
  onClose: () => void;
  onSave: (body: GreetingBody) => void;
}) {
  const id = useId();
  const [f, setF] = useState<GreetingBody>(rule ? bodyOf(rule) : EMPTY);
  const set = <K extends keyof GreetingBody>(key: K, value: GreetingBody[K]) => setF((old) => ({ ...old, [key]: value }));
  const badDates = !!(f.date_from && f.date_to && f.date_from > f.date_to);
  const badVersion = !!f.min_version && !VERSION.test(f.min_version);
  const badWeight = !Number.isInteger(f.weight) || f.weight < 1 || f.weight > 100;
  const disabled = pending || !f.text_zh.trim() || !f.text_en.trim() || badDates || badVersion || badWeight;
  const known = [...new Set(versions.filter((v) => v.family === f.family && v.icons).map((v) => v.app_version))];
  const spans = f.start === f.end ? "All day" : f.end < f.start ? "Ends the next day" : null;

  return (
    <FormDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={rule ? "Edit rule" : "New rule"}
      meta="Taipei time"
      width={600}
      footer={
        <>
          <Button variant="line" size="form" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="ink" size="form" disabled={disabled} onClick={() => onSave({ ...f, text_zh: f.text_zh.trim(), text_en: f.text_en.trim() })}>
            {pending ? "Saving…" : rule ? "Save" : "Create"}
          </Button>
        </>
      }
    >
      {error && <ErrorAlert>{error}</ErrorAlert>}

      <div className="grid gap-4 sm:grid-cols-2">
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          Chinese
          <input
            lang="zh-Hant"
            value={f.text_zh}
            maxLength={24}
            autoFocus
            onChange={(e) => set("text_zh", e.target.value)}
            className={cn(fieldClass, "font-normal")}
          />
        </label>
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          English
          <input value={f.text_en} maxLength={48} onChange={(e) => set("text_en", e.target.value)} className={cn(fieldClass, "font-normal")} />
        </label>
      </div>

      <fieldset className="flex flex-col gap-1.5">
        <legend className="mb-1.5 text-[13px] font-medium">Time</legend>
        <div className="flex flex-wrap items-center gap-2">
          <input type="time" aria-label="From" value={f.start} onChange={(e) => set("start", e.target.value || "00:00")} className={cn(fieldClass, "w-[130px] tabular-nums")} />
          <span aria-hidden="true" className="text-ink-3">
            –
          </span>
          <input type="time" aria-label="To" value={f.end} onChange={(e) => set("end", e.target.value || "00:00")} className={cn(fieldClass, "w-[130px] tabular-nums")} />
          {spans && <span className="text-[13px] text-ink-3">{spans}</span>}
        </div>
      </fieldset>

      <fieldset className="flex flex-col gap-1.5">
        <legend className="mb-1.5 text-[13px] font-medium">Days</legend>
        <div className="flex flex-wrap items-center gap-1.5">
          {[1, 2, 3, 4, 5, 6, 7].map((d) => {
            const on = f.weekdays.includes(d);
            return (
              <button
                key={d}
                type="button"
                aria-pressed={on}
                onClick={() => set("weekdays", on ? f.weekdays.filter((x) => x !== d) : [...f.weekdays, d].sort())}
                className={cn(chip(on), "w-[52px] px-0")}
              >
                {WEEKDAYS[d]}
              </button>
            );
          })}
          {f.weekdays.length === 0 && <span className="ml-1 text-[13px] text-ink-3">Every day</span>}
        </div>
      </fieldset>

      <fieldset className="flex flex-col gap-1.5">
        <legend className="mb-1.5 text-[13px] font-medium">Dates</legend>
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="date"
            aria-label="First day"
            value={f.date_from ?? ""}
            onChange={(e) => set("date_from", e.target.value || null)}
            aria-invalid={badDates}
            className={cn(fieldClass, "w-[160px] tabular-nums")}
          />
          <span aria-hidden="true" className="text-ink-3">
            –
          </span>
          <input
            type="date"
            aria-label="Last day"
            value={f.date_to ?? ""}
            onChange={(e) => set("date_to", e.target.value || null)}
            aria-invalid={badDates}
            aria-describedby={badDates ? `${id}-dates` : undefined}
            className={cn(fieldClass, "w-[160px] tabular-nums")}
          />
          {!f.date_from && !f.date_to && <span className="text-[13px] text-ink-3">Any date</span>}
        </div>
        {badDates && (
          <span id={`${id}-dates`} className="text-xs text-badge-danger-fg">
            The last day is before the first.
          </span>
        )}
      </fieldset>

      <div className="grid gap-4 sm:grid-cols-[1fr_160px]">
        <fieldset className="flex flex-col gap-1.5">
          <legend className="mb-1.5 text-[13px] font-medium">App</legend>
          <div className="flex flex-wrap gap-1.5">
            {([null, "apple", "android"] as (AppFamily | null)[]).map((fam) => (
              <button
                key={fam ?? "every"}
                type="button"
                aria-pressed={f.family === fam}
                onClick={() => setF((old) => ({ ...old, family: fam, min_version: fam ? old.min_version : null }))}
                className={chip(f.family === fam)}
              >
                {fam ? FAMILY[fam] : "Every app"}
              </button>
            ))}
          </div>
        </fieldset>
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          From version
          <input
            value={f.min_version ?? ""}
            disabled={!f.family}
            list={`${id}-versions`}
            placeholder="Any"
            inputMode="decimal"
            onChange={(e) => set("min_version", e.target.value.trim() || null)}
            aria-invalid={badVersion}
            className={cn(fieldClass, "font-normal tabular-nums disabled:bg-ground")}
          />
          <datalist id={`${id}-versions`}>
            {known.map((v) => (
              <option key={v} value={v} />
            ))}
          </datalist>
        </label>
      </div>

      <div className="flex flex-wrap items-end justify-between gap-4">
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          Weight
          <input
            type="number"
            min={1}
            max={100}
            value={Number.isNaN(f.weight) ? "" : f.weight}
            onChange={(e) => set("weight", e.target.valueAsNumber)}
            aria-invalid={badWeight}
            className={cn(fieldClass, "w-[96px] font-normal tabular-nums")}
          />
        </label>
        <Switch checked={f.enabled} onCheckedChange={(v) => set("enabled", v)} className="mb-2">
          On
        </Switch>
      </div>
    </FormDialog>
  );
}

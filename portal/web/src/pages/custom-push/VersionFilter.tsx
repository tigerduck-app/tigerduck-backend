import { useId } from "react";
import { useQuery } from "@tanstack/react-query";
import { ErrorAlert, fieldClass } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { compareNumbers, plainNumber, versionNumber, type AppFamily } from "@/lib/version";
import type { VersionsResponse } from "@/pages/analytics/types";
import type { CustomPushTargetClass, CustomPushVersionOp, CustomPushVersions } from "@/types/api";

const FAMILIES: { id: AppFamily; label: string }[] = [
  { id: "apple", label: "Apple" },
  { id: "android", label: "Android" },
];

const OPS: { id: CustomPushVersionOp; label: string; sign: string }[] = [
  { id: "in", label: "Only these versions", sign: "" },
  { id: "lt", label: "Older than", sign: "< " },
  { id: "lte", label: "This version or older", sign: "≤ " },
  { id: "gt", label: "Newer than", sign: "> " },
  { id: "gte", label: "This version or newer", sign: "≥ " },
];

/** The most versions a rule names (`VersionRule` in the backend). */
const MAX_PICKED = 100;

/** `picked` is for "in", `bound` for the rest; each keeps its own while the other is shown. */
type Choice = { op: CustomPushVersionOp | ""; picked: string[]; bound: string };
export type VersionChoices = Record<AppFamily, Choice>;

export const ANY_VERSION: Choice = { op: "", picked: [], bound: "" };

/** The apps the classes run, in the order shown. */
export const familiesOf = (classes: CustomPushTargetClass[]): AppFamily[] =>
  FAMILIES.map((f) => f.id).filter((id) => classes.some((c) => c.startsWith("android") === (id === "android")));

/** `choices` with the apps not in `families` back at every version. */
export const onlyFor = (choices: VersionChoices, families: AppFamily[]): VersionChoices => ({
  apple: families.includes("apple") ? choices.apple : ANY_VERSION,
  android: families.includes("android") ? choices.android : ANY_VERSION,
});

/** What a choice names, as the backend takes it: digits and dots. */
function named(c: Choice): string[] {
  if (c.op === "in") return c.picked;
  const bound = c.bound.trim();
  return bound && versionNumber(bound) === bound ? [bound] : [];
}

/** The rules of `families`; null when one of them names no version. */
export function versionsOf(choices: VersionChoices, families: AppFamily[]): CustomPushVersions | null {
  const rules: CustomPushVersions = {};
  for (const family of families) {
    const { op } = choices[family];
    if (!op) continue;
    const versions = named(choices[family]);
    if (!versions.length) return null;
    rules[family] = { op, versions };
  }
  return rules;
}

/** "Apple ≥ 4.2.0", "Android 4.1.1, 4.2.0" */
export const ruleLabels = (rules: CustomPushVersions): string[] =>
  FAMILIES.flatMap(({ id, label }) => {
    const rule = rules[id];
    return rule ? [`${label} ${OPS.find((o) => o.id === rule.op)!.sign}${rule.versions.join(", ")}`] : [];
  });

const newestFirst = (numbers: string[]) => [...new Set(numbers)].sort((a, b) => compareNumbers(b, a));

/** The version numbers signed-in devices report, newest first; an F-Droid build counts as its number. */
function reported(data: VersionsResponse | undefined, family: AppFamily): string[] {
  const all = data?.families.find((f) => f.family === family)?.versions ?? [];
  // "4.2" and "4.2.0" are one version to the backend, so one button.
  return newestFirst(all.flatMap((v) => versionNumber(v.version) ?? []).map(plainNumber));
}

/** Per app the push goes to: every version, chosen ones, or those on one side of one. */
export function VersionFilter({
  families,
  value,
  onChange,
  touched,
}: {
  families: AppFamily[];
  value: VersionChoices;
  onChange: (next: VersionChoices) => void;
  /** Whether to mark a rule that names no version. */
  touched: boolean;
}) {
  const versionsQ = useQuery({
    queryKey: ["app-versions"],
    queryFn: () => api<VersionsResponse>("/api/analytics/app-versions"),
  });
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap gap-3">
        {FAMILIES.filter((f) => families.includes(f.id)).map((f) => (
          <FamilyVersions
            key={f.id}
            label={f.label}
            known={reported(versionsQ.data, f.id)}
            loaded={versionsQ.isSuccess}
            choice={value[f.id]}
            onChange={(choice) => onChange({ ...value, [f.id]: choice })}
            touched={touched}
          />
        ))}
      </div>
      {versionsQ.isError && <ErrorAlert onRetry={() => versionsQ.refetch()}>{errorText(versionsQ.error)}</ErrorAlert>}
    </div>
  );
}

function FamilyVersions({
  label,
  known,
  loaded,
  choice,
  onChange,
  touched,
}: {
  label: string;
  known: string[];
  /** Whether `known` was read: empty until then, or after a failure. */
  loaded: boolean;
  choice: Choice;
  onChange: (next: Choice) => void;
  touched: boolean;
}) {
  const listId = useId();
  const { op, picked, bound } = choice;
  // One picked stays in sight, to be cleared, when no device reports it any more.
  const offered = newestFirst([...known, ...picked]);
  const invalid = !!op && !named(choice).length && (touched || (op !== "in" && !!bound.trim()));
  return (
    <div className="flex min-w-0 flex-[1_1_260px] flex-col gap-1.5 text-[13px] font-medium">
      <label className="flex flex-col gap-1.5">
        {label} version
        <select
          value={op}
          onChange={(e) => onChange({ ...choice, op: e.target.value as Choice["op"] })}
          className={cn(fieldClass, "font-normal")}
        >
          <option value="">Every version</option>
          {OPS.map((o) => (
            <option key={o.id} value={o.id}>
              {o.label}
            </option>
          ))}
        </select>
      </label>
      {op === "in" && loaded && !offered.length && <span className="text-xs font-normal text-ink-3">No version reported</span>}
      {op === "in" && offered.length > 0 && (
        <div role="group" aria-label={`${label} versions`} data-invalid={invalid} className="flex max-h-32 flex-wrap gap-1.5 overflow-y-auto">
          {offered.map((v) => {
            const on = picked.includes(v);
            return (
              <button
                key={v}
                type="button"
                aria-pressed={on}
                disabled={!on && picked.length >= MAX_PICKED}
                onClick={() => onChange({ ...choice, picked: on ? picked.filter((x) => x !== v) : [...picked, v] })}
                className={cn(
                  "h-8 rounded-[9px] border px-2.5 font-mono font-normal disabled:opacity-40",
                  on ? "border-ink bg-ink text-surface" : "border-field bg-surface text-ink-2",
                )}
              >
                {v}
              </button>
            );
          })}
        </div>
      )}
      {op && op !== "in" && (
        <>
          <input
            value={bound}
            onChange={(e) => onChange({ ...choice, bound: e.target.value })}
            list={listId}
            placeholder={known[0]}
            maxLength={32}
            aria-label={`${label} version number`}
            aria-invalid={invalid}
            className={cn(fieldClass, "font-mono text-[13px] font-normal", invalid && "border-dot-bad")}
          />
          <datalist id={listId}>
            {known.map((v) => (
              <option key={v} value={v} />
            ))}
          </datalist>
        </>
      )}
      {invalid && (
        <span className="text-xs text-badge-danger-fg">{op === "in" ? (offered.length ? "Pick at least one version" : "Choose another rule") : "A version number, such as 4.2.0"}</span>
      )}
    </div>
  );
}

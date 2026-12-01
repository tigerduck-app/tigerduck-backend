// A review item's change and its checks, as the review page shows them.

import { Pill } from "@/components/page";
import { DetailCell } from "../course-changes/tables";
import { dateText, KIND, type Change, type Course } from "../course-changes/model";
import { ACTION_LABEL, asChange, checksOf, type Item } from "./model";

export function KindPills({ item, term }: { item: Item; term: string }) {
  const kind = KIND[asChange(item, term).kind];
  const action = item.action && ACTION_LABEL[item.action];
  return (
    <span className="inline-flex flex-wrap gap-1">
      {kind && <Pill tone={kind.tone}>{kind.label}</Pill>}
      {action && <Pill>{action}</Pill>}
    </span>
  );
}

/** The item's day and change; a remove shows the change it removes. Under an
 * add or replace, the change it clashes with or replaces. */
export function ChangeDetail({
  item,
  term,
  course,
  existing,
}: {
  item: Item;
  term: string;
  course: Course | undefined;
  existing: Change | undefined;
}) {
  const own = asChange(item, term);
  const main = item.action === "remove" && existing ? existing : own;
  return (
    <div className="flex min-w-0 flex-col items-start gap-1">
      {KIND[main.kind] && (
        <>
          <span className="font-medium">{dateText(main)}</span>
          <DetailCell change={main} course={course} />
        </>
      )}
      {existing && main !== existing && (
        <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-ink-3">
          <span>Existing change</span>
          <span className="text-ink-2">{dateText(existing)}</span>
          <DetailCell change={existing} course={course} />
        </div>
      )}
    </div>
  );
}

/** "Passes all checks", or a pill per check the item fails. */
export function CheckPills({ item }: { item: Item }) {
  const failed = checksOf(item.checks).filter((c) => !c.ok);
  return (
    <div className="flex max-w-[220px] flex-wrap gap-1">
      {item.passes_checks ? (
        <Pill tone="success" className="px-[7px] py-px text-[11px]">
          Passes all checks
        </Pill>
      ) : (
        failed.map((c) => (
          <Pill key={c.code} tone="warning" className="px-[7px] py-px text-[11px]">
            {c.failed}
          </Pill>
        ))
      )}
    </div>
  );
}

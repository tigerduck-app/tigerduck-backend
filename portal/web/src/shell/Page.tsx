import type { ReactNode } from "react";
import { Pill } from "@/components/page";
import { cn } from "@/lib/cn";

/**
 * A page's column inside the shell. `@container/app` is what the pages'
 * `phone:` and `tablet:` variants measure; `fill` drops the padding and the
 * width cap for split views that manage their own.
 */
export function PageFrame({ children, fill = false }: { children: ReactNode; fill?: boolean }) {
  return (
    <div className="@container/app flex min-w-0 flex-1 flex-col bg-ground text-sm leading-[1.45] text-ink">
      {fill ? (
        children
      ) : (
        <div className="mx-auto flex w-full max-w-[1440px] flex-col gap-6 px-4 pt-6 pb-12 md:px-8">{children}</div>
      )}
    </div>
  );
}

/** Marks a page or a section planned for phase 2 (PORTAL-REQUIREMENTS.md Q54): a clickable mock only. */
export function PhaseBadge({ className }: { className?: string }) {
  return (
    <Pill tone="orange" title="Planned for phase 2" className={cn("px-2 py-px text-[11px]", className)}>
      Phase 2
    </Pill>
  );
}

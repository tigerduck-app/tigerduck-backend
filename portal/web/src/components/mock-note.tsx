// Mock mode only: names the data a mocked part needs that the API lacks today.
// Renders nothing in a real build; MOCK-SPEC.md lists every one.

import { Pill } from "@/components/page";

export function MockNote({ children }: { children: string }) {
  if (import.meta.env.MODE !== "mock") return null;
  return (
    <Pill tone="violet" className="px-[7px] py-px font-mono text-[11px] font-medium" title="Mock: new API data">
      {children}
    </Pill>
  );
}

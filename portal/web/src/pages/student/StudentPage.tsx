import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function StudentPage() {
  return (
    <PageFrame>
      <PageHeading group="Diagnostics" title="Student" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

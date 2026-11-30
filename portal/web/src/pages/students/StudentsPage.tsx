import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function StudentsPage() {
  return (
    <PageFrame>
      <PageHeading group="Diagnostics" title="Students" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

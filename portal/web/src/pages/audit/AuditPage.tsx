import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function AuditPage() {
  return (
    <PageFrame>
      <PageHeading group="Diagnostics" title="Audit log" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function LogsPage() {
  return (
    <PageFrame>
      <PageHeading group="Diagnostics" title="Logs" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

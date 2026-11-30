import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function SyncPage() {
  return (
    <PageFrame>
      <PageHeading group="Analytics" title="Sync" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

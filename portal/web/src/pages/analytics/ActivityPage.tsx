import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function ActivityPage() {
  return (
    <PageFrame>
      <PageHeading group="Analytics" title="Activity" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

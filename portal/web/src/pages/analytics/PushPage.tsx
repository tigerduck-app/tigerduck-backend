import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function PushPage() {
  return (
    <PageFrame>
      <PageHeading group="Analytics" title="Push" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

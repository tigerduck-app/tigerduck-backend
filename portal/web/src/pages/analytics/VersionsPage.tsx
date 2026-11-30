import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function VersionsPage() {
  return (
    <PageFrame>
      <PageHeading group="Analytics" title="App versions" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

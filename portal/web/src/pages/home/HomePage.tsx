import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function HomePage() {
  return (
    <PageFrame>
      <PageHeading group="Content" title="Home" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

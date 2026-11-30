import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function CrashesPage() {
  return (
    <PageFrame>
      <PageHeading group="Diagnostics" title="Recent crashes" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

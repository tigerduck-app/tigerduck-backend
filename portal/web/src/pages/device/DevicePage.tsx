import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function DevicePage() {
  return (
    <PageFrame>
      <PageHeading group="Diagnostics" title="Device" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

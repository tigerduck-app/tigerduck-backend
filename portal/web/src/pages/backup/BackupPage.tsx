import { PageHeading } from "@/components/page";
import { PageFrame, PhaseBadge } from "@/shell/Page";

export function BackupPage() {
  return (
    <PageFrame>
      <PageHeading group="Operations" title="Backup" badge={<PhaseBadge />} />
    </PageFrame>
  );
}

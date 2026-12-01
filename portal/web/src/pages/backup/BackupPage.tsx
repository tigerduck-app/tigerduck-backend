// Backup (Operations): the host's backups and retention (phase 2) above
// today's export and restore.

import { PageHeading } from "@/components/page";
import { live } from "@/shell/live";
import { PageFrame } from "@/shell/Page";
import { BackupStatus } from "./BackupStatus";
import { Transfer } from "./Transfer";

export function BackupPage() {
  return (
    <PageFrame>
      <PageHeading title="Backup" meta="tigerduck database · pg_dump --format=custom" />
      {live("phase2") && <BackupStatus />}
      <Transfer />
    </PageFrame>
  );
}

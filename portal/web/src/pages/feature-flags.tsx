// Rollout flags: which share of the students each one is on for.

import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil } from "lucide-react";
import { toast } from "sonner";
import { ErrorAlert, FormDialog, PageHeading, Panel, Pill, Switch } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { api, errorText } from "@/lib/api";
import { oneLineReason } from "@/lib/operatorText";
import { ReasonField } from "@/pages/moodle/controls";
import type { FeatureFlag } from "@/types/api";

const KEY = ["feature-flags"];

const stateOf = (f: { enabled: boolean; percent: number }) => (f.enabled ? `On · ${f.percent}%` : "Off");

export function FeatureFlagsPage() {
  const q = useQuery({ queryKey: KEY, queryFn: () => api<{ flags: FeatureFlag[] }>("/api/feature-flags") });
  const [editing, setEditing] = React.useState<FeatureFlag | null>(null);
  return (
    <>
      <PageHeading title="Feature flags" />
      <Panel>
        {q.isLoading && <Skeleton className="m-6 h-32" />}
        {q.isError && (
          <ErrorAlert className="m-6" onRetry={() => q.refetch()}>
            {errorText(q.error)}
          </ErrorAlert>
        )}
        <ul className="divide-y divide-divider">
          {q.data?.flags.map((f) => (
            <li key={f.key} className="flex items-center gap-3 px-6 py-3.5 phone:px-4">
              <div className="min-w-0 flex-1">
                <div className="text-sm font-medium">{f.name}</div>
                <div className="truncate font-mono text-xs text-ink-3">{f.key}</div>
              </div>
              <Pill tone={f.enabled ? "success" : "neutral"} dot={f.enabled ? "ok" : "off"} className="tabular-nums">
                {stateOf(f)}
              </Pill>
              <Button variant="quiet" size="iconSm" aria-label={`Edit ${f.name}`} title="Edit" onClick={() => setEditing(f)}>
                <Pencil />
              </Button>
            </li>
          ))}
        </ul>
      </Panel>
      {editing && <FlagDialog key={editing.key} flag={editing} onClose={() => setEditing(null)} />}
    </>
  );
}

function FlagDialog({ flag, onClose }: { flag: FeatureFlag; onClose: () => void }) {
  const [enabled, setEnabled] = React.useState(flag.enabled);
  const [percent, setPercent] = React.useState(String(flag.percent));
  const [reason, setReason] = React.useState("");
  const kept = oneLineReason(reason);
  const share = /^\d{1,3}$/.test(percent) && Number(percent) <= 100 ? Number(percent) : null;
  const changed = enabled !== flag.enabled || share !== flag.percent;
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: () =>
      api<FeatureFlag>(`/api/feature-flags/${flag.key}`, {
        method: "PUT",
        json: { enabled, percent: share, reason: kept, was: flag.updated_at },
      }),
    onSuccess: (saved) => {
      toast.success(`${saved.name}: ${stateOf(saved)}`);
      onClose();
    },
    // After a refused save too, so the reopened dialog starts from the flag as it is.
    onSettled: () => qc.invalidateQueries({ queryKey: KEY }),
  });
  return (
    <FormDialog
      open
      onOpenChange={(o) => !o && !save.isPending && onClose()}
      title={flag.name}
      meta={flag.key}
      width={480}
      footer={
        <>
          <Button variant="line" size="form" disabled={save.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="ink"
            size="form"
            disabled={!changed || share === null || kept === null || save.isPending}
            onClick={() => save.mutate()}
          >
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        </>
      }
    >
      <div className="flex items-center justify-between gap-3">
        <span className="text-sm font-medium">On</span>
        <Switch checked={enabled} onCheckedChange={setEnabled} label="On" />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="flag-percent">Students (%)</Label>
        <Input
          id="flag-percent"
          inputMode="numeric"
          maxLength={3}
          value={percent}
          aria-invalid={share === null}
          onChange={(e) => setPercent(e.target.value)}
        />
      </div>
      <ReasonField value={reason} onChange={setReason} />
      {save.isError && <ErrorAlert>{errorText(save.error)}</ErrorAlert>}
    </FormDialog>
  );
}

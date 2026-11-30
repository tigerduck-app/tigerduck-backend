// Minimum versions (Q27, Q59; Sam, 2026-11-30), phase 2: one per channel.
// Signed-in requests from a device whose stored version is older get 410
// app_version_retired; sign-in and device register are never blocked. The
// gate stays refused until the channel's active devices refresh their stored
// version, and a minimum cannot pass the newest version seen in 14 days.

import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ErrorAlert, FormDialog, Pill } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { compareVersions, versionLabel } from "@/lib/version";
import { monthDay } from "@/lib/format";
import { cn } from "@/lib/cn";
import { Card } from "@/pages/status/Card";
import { num } from "@/pages/status/format";
import { PhaseBadge } from "@/shell/Page";
import type { Channel, MinimumPreview, MinimumsResponse } from "./types";

const NAME: Record<Channel, string> = { apple: "Apple", play: "Android, Play", fdroid: "Android, F-Droid" };
const NONE = "none";
const KEY = ["app-versions", "minimums"];

type Row = MinimumsResponse["channels"][number];

export function MinimumVersions() {
  const q = useQuery({ queryKey: KEY, queryFn: () => api<MinimumsResponse>("/api/app-versions/minimums") });
  const m = q.data?.missing_version;
  return (
    <Card
      title="Minimum versions"
      aside={<PhaseBadge />}
    >
      <p className="-mt-2 text-[13px] text-ink-3">
        Older versions get the update prompt on signed-in requests. Sign-in and device register are never blocked.
      </p>
      {q.isError && <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>}
      <div className="grid gap-4 min-[1180px]:grid-cols-3">
        {q.data?.channels.map((c) => <ChannelCard key={c.channel} row={c} />)}
      </div>
      {m && (
        <p className="text-xs text-ink-3">
          Requests without a version, last 7 days: sign-in {num(m.sign_in)} · register {num(m.register)} · other {num(m.other)}
        </p>
      )}
    </Card>
  );
}

function ChannelCard({ row }: { row: Row }) {
  const [pick, setPick] = React.useState(row.minimum ?? NONE);
  const [confirm, setConfirm] = React.useState(false);
  const minimum = pick === NONE ? null : pick;
  const changed = minimum !== row.minimum;
  const preview = useQuery({
    queryKey: [...KEY, row.channel, "preview", minimum],
    queryFn: () => api<MinimumPreview>(`/api/app-versions/minimums/${row.channel}/preview`, { method: "POST", json: { minimum } }),
    enabled: changed,
  });
  const r = row.refresh;
  const pct = r.active_7d ? r.refreshed_7d / r.active_7d : 0;
  // Only versions up to the newest seen in 14 days, plain versions only; F-Droid's suffix is implied by the channel.
  const options = [...new Set(row.versions.map((v) => v.version.replace(/-fdroid$/, "")))]
    .filter((v) => compareVersions(v, row.newest_14d.replace(/-fdroid$/, "")) <= 0)
    .sort((a, b) => compareVersions(b, a));
  const refused = minimum !== null && !r.ready;

  return (
    <section aria-label={`${NAME[row.channel]} minimum`} className="flex flex-col gap-3 rounded-[12px] border border-line p-4">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-[14px] font-semibold">{NAME[row.channel]}</h3>
        <Pill tone={row.minimum ? "info" : "neutral"}>{row.minimum ? `Minimum ${row.minimum}` : "No minimum"}</Pill>
      </div>
      {row.set_at && (
        <p className="-mt-2 text-xs text-ink-3">
          Set {monthDay(row.set_at)} by {row.set_by}
        </p>
      )}
      <div>
        <div className="flex items-center justify-between text-xs">
          <span className="text-ink-2">Stored version refreshed</span>
          <span className={cn("font-semibold tabular-nums", r.ready ? "text-badge-success-fg" : "text-badge-warning-fg")}>
            {(pct * 100).toFixed(1)}%
          </span>
        </div>
        <div aria-hidden="true" className="relative mt-1 h-2 rounded-full bg-divider">
          <div className={cn("h-2 rounded-full", r.ready ? "bg-dot-ok" : "bg-dot-warn")} style={{ width: `${pct * 100}%` }} />
          <span className="absolute -top-0.5 h-3 w-0.5 bg-ink-2" style={{ left: `${r.threshold * 100}%` }} />
        </div>
        <p className="mt-1 text-xs text-ink-3">
          {num(r.refreshed_7d)} of {num(r.active_7d)} active devices · needs {Math.round(r.threshold * 100)}%
        </p>
        {r.blocker && <p className="mt-1 text-xs text-badge-warning-fg">{r.blocker}.</p>}
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`min-${row.channel}`} className="text-xs text-ink-2">
          Minimum
        </Label>
        <Select value={pick} onValueChange={setPick}>
          <SelectTrigger id={`min-${row.channel}`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={NONE}>No minimum</SelectItem>
            {options.map((v) => (
              <SelectItem key={v} value={v}>
                {v}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <p className="text-xs text-ink-3">Up to {versionLabel(row.newest_14d)}, the newest seen in 14 days</p>
      </div>
      {changed && (
        <div aria-live="polite" className="rounded-lg bg-ground px-3 py-2 text-[13px]">
          {preview.data ? (
            minimum === null ? (
              "Removes the gate for every version."
            ) : (
              <>
                <span className="font-semibold tabular-nums">{num(preview.data.cut_off)}</span> devices active in 30 days get the update prompt
                {preview.data.versions.length > 0 && (
                  <span className="mt-1 block text-xs text-ink-3">
                    {preview.data.versions.map((v) => `${versionLabel(v.version)} ${num(v.active_30d)}`).join(" · ")}
                  </span>
                )}
              </>
            )
          ) : (
            "…"
          )}
        </div>
      )}
      <Button variant="ink" size="sm" className="self-start" disabled={!changed || refused} onClick={() => setConfirm(true)}>
        Save minimum
      </Button>
      {refused && <p className="-mt-1 text-xs text-ink-3">Refused until the stored versions are refreshed.</p>}
      {confirm && <ConfirmDialog row={row} minimum={minimum} cutOff={preview.data?.cut_off ?? 0} onClose={() => setConfirm(false)} />}
    </section>
  );
}

function ConfirmDialog({ row, minimum, cutOff, onClose }: { row: Row; minimum: string | null; cutOff: number; onClose: () => void }) {
  const [reason, setReason] = React.useState("");
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: () => api(`/api/app-versions/minimums/${row.channel}`, { method: "PUT", json: { minimum, reason } }),
    onSuccess: async () => {
      toast.success(minimum ? `${NAME[row.channel]} minimum is ${minimum}` : `${NAME[row.channel]} has no minimum`);
      await qc.invalidateQueries({ queryKey: KEY });
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(o) => !o && !save.isPending && onClose()}
      title={minimum ? `Set the ${NAME[row.channel]} minimum to ${minimum}?` : `Remove the ${NAME[row.channel]} minimum?`}
      meta={`${row.minimum ?? "No minimum"} → ${minimum ?? "No minimum"}${minimum ? ` · ${num(cutOff)} active devices get the update prompt` : ""}`}
      width={520}
      footer={
        <>
          <Button variant="line" size="form" disabled={save.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="ink" size="form" disabled={!reason.trim() || save.isPending} onClick={() => save.mutate()}>
            {save.isPending ? "Saving…" : "Save minimum"}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="min-reason">Reason</Label>
        <Input id="min-reason" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={200} autoFocus />
      </div>
      {save.isError && <ErrorAlert>{errorText(save.error)}</ErrorAlert>}
    </FormDialog>
  );
}

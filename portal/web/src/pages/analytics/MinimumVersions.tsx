// Minimum versions (Q27, Q59), one row per channel the backend lists. Each
// option names the devices active in 30 days it would block.

import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { ErrorAlert, FormDialog } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { Card } from "@/pages/status/Card";
import { num, PLATFORM_ICON } from "@/pages/status/format";
import { allowed, isReady, refreshShare } from "./minimum";
import type { MinimumChannel, MinimumsResponse } from "./types";

const NONE = "none";
// On a phone a row is a card, and each value carries its column's name.
const LABELLED =
  "phone:p-0 phone:before:block phone:before:font-sans phone:before:text-xs phone:before:text-ink-3 phone:before:content-[attr(data-label)]";
const KEY = ["app-versions", "minimums"];

const pct = (n: number, of: number) => `${of ? ((n / of) * 100).toFixed(1) : "0.0"}%`;

export function MinimumVersions() {
  const q = useQuery({ queryKey: KEY, queryFn: () => api<MinimumsResponse>("/api/app-versions/minimums") });
  return (
    <Card title="Minimum versions">
      {q.isError && <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>}
      <div tabIndex={0} role="region" aria-label="Minimum versions table" className="relative -mx-6 overflow-x-auto phone:-mx-4">
        <table className="w-full min-w-[720px] border-collapse text-[13px] phone:block phone:min-w-0">
          <thead className="phone:hidden">
            <tr className="text-left text-xs text-ink-3">
              <th scope="col" className="py-2 pr-3 pl-6 font-medium phone:pl-4">Channel</th>
              <th scope="col" className="px-3 py-2 font-medium">Minimum</th>
              <th scope="col" className="px-3 py-2 font-medium">Newest</th>
              <th scope="col" className="px-3 py-2 font-medium">Refreshed</th>
              <th scope="col" className="py-2 pr-6 pl-3 font-medium phone:pr-4">
                New minimum <span className="font-normal">· blocked · share</span>
              </th>
            </tr>
          </thead>
          <tbody className="phone:block">
            {q.data?.channels.map((c) => <ChannelRow key={c.id} channel={c} />)}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function ChannelRow({ channel: c }: { channel: MinimumChannel }) {
  const [pick, setPick] = React.useState(c.minimum ?? NONE);
  const [confirm, setConfirm] = React.useState(false);
  const minimum = pick === NONE ? null : pick;
  const changed = minimum !== c.minimum;
  const ok = minimum === null || allowed(c, minimum);
  const Icon = PLATFORM_ICON[c.platforms[0]];
  const label = (v: string | null) => {
    const blocked = v ? (c.options.find((o) => o.version === v)?.blocked ?? 0) : 0;
    return { blocked, text: `${v ?? "None"} · ${num(blocked)} · ${pct(blocked, c.active_30d)}` };
  };
  return (
    <tr className="border-t border-divider phone:grid phone:grid-cols-[1fr_1fr_1.4fr] phone:gap-3 phone:px-4 phone:py-3.5">
      <th scope="row" className="py-2.5 pr-3 pl-6 text-left font-medium whitespace-nowrap phone:col-span-3 phone:p-0">
        <span className="inline-flex items-center gap-2">
          {Icon && <Icon aria-hidden="true" className="size-4 text-ink-3" />}
          {c.name}
        </span>
      </th>
      <td data-label="Minimum" className={cn("px-3 py-2.5 font-mono tabular-nums", LABELLED)} title={c.set_at ? `${c.set_by} · ${new Date(c.set_at).toLocaleDateString("en-GB")}` : undefined}>
        {c.minimum ?? <span className="font-sans text-ink-3">None</span>}
      </td>
      <td data-label="Newest" className={cn("px-3 py-2.5 font-mono tabular-nums", LABELLED)}>{c.newest_14d}</td>
      <td data-label="Refreshed" className={cn("px-3 py-2.5", LABELLED)}>
        <Readiness channel={c} />
      </td>
      <td className="py-2 pr-6 pl-3 phone:col-span-3 phone:p-0">
        <div className="flex items-center gap-2">
          <Select value={pick} onValueChange={setPick}>
            <SelectTrigger aria-label={`${c.name} minimum`} className="h-9 w-[220px] font-mono text-[13px] tabular-nums phone:w-auto phone:flex-1">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {[null, ...c.options.map((o) => o.version)].map((v) => (
                <SelectItem key={v ?? NONE} value={v ?? NONE} disabled={v !== null && !allowed(c, v)} className="font-mono tabular-nums">
                  {label(v).text}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button variant="ink" size="sm" disabled={!changed || !ok} onClick={() => setConfirm(true)}>
            Save
          </Button>
        </div>
        {confirm && <ConfirmDialog channel={c} minimum={minimum} blocked={label(minimum).text} onClose={() => setConfirm(false)} />}
      </td>
    </tr>
  );
}

/** A bar with the threshold marked; green once the stored versions are fresh enough to gate on. */
function Readiness({ channel: c }: { channel: MinimumChannel }) {
  const share = refreshShare(c);
  const ready = isReady(c);
  const r = c.refresh;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0} className="inline-flex items-center gap-2 rounded outline-link focus-visible:outline-2">
          <span aria-hidden="true" className="relative h-1.5 w-14 rounded-full bg-divider">
            <span className={cn("absolute inset-y-0 left-0 rounded-full", ready ? "bg-dot-ok" : "bg-dot-warn")} style={{ width: `${share * 100}%` }} />
            <span className="absolute -top-0.5 h-2.5 w-px bg-ink-2" style={{ left: `${r.threshold * 100}%` }} />
          </span>
          <span className={cn("tabular-nums", ready ? "text-ink-2" : "text-badge-warning-fg")}>{(share * 100).toFixed(1)}%</span>
        </span>
      </TooltipTrigger>
      <TooltipContent>
        {num(r.refreshed_7d)} / {num(r.active_7d)} ·{" "}
        {`needs ${Math.round(r.threshold * 100)}%${r.safe_from && !ready ? ` or ${r.safe_from}+` : ""}`}
      </TooltipContent>
    </Tooltip>
  );
}

function ConfirmDialog({ channel: c, minimum, blocked, onClose }: { channel: MinimumChannel; minimum: string | null; blocked: string; onClose: () => void }) {
  const [reason, setReason] = React.useState("");
  // The minimum the operator saw when opening, kept through a refetch.
  const [was] = React.useState(c.minimum);
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: () => api(`/api/app-versions/minimums/${c.id}`, { method: "PUT", json: { minimum, reason, was } }),
    onSuccess: async () => {
      toast.success(`${c.name}: ${minimum ?? "None"}`);
      await qc.invalidateQueries({ queryKey: KEY });
      onClose();
    },
  });
  return (
    <FormDialog
      open
      onOpenChange={(o) => !o && !save.isPending && onClose()}
      title={`${c.name} minimum`}
      meta={`${was ?? "None"} → ${blocked}`}
      width={480}
      footer={
        <>
          <Button variant="line" size="form" disabled={save.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="ink" size="form" disabled={!reason.trim() || save.isPending} onClick={() => save.mutate()}>
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`min-reason-${c.id}`}>Reason</Label>
        <Input id={`min-reason-${c.id}`} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={200} autoFocus />
      </div>
      {save.isError && <ErrorAlert>{errorText(save.error)}</ErrorAlert>}
    </FormDialog>
  );
}

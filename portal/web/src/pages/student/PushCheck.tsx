// "Would this push go out now?" (Q18): pick a device and a push kind; the
// server evaluates the same conditions the push pipeline uses and names the
// first one that blocks it. Nothing is sent.

import { useId, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Check, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ErrorAlert, FormDialog } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { monthDayTime } from "@/lib/format";
import { deviceName } from "./format";
import { PUSH_KIND_LABEL, type PushCheck, type PushKind, type StudentDevice } from "./types";

export function PushCheckDialog({ studentId, devices, open, onOpenChange }: { studentId: string; devices: StudentDevice[]; open: boolean; onOpenChange: (o: boolean) => void }) {
  const id = useId();
  const [device, setDevice] = useState(devices[0]?.device_id ?? "");
  const [kind, setKind] = useState<PushKind>("assignment_reminder");
  const check = useMutation({
    mutationFn: () => api<PushCheck>(`/api/students/${studentId}/push-check`, { method: "POST", json: { device_id: device, kind } }),
  });
  const r = check.data;
  return (
    <FormDialog
      open={open}
      onOpenChange={(o) => {
        if (!o) check.reset();
        onOpenChange(o);
      }}
      title="Check a push"
      width={560}
      footer={
        <Button variant="ink" size="form" disabled={!device || check.isPending} onClick={() => check.mutate()}>
          {check.isPending ? "Checking…" : "Check"}
        </Button>
      }
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <label htmlFor={`${id}-device`} className="text-[13px] font-medium">
            Device
          </label>
          <Select
            value={device}
            onValueChange={(v) => {
              check.reset();
              setDevice(v);
            }}
          >
            <SelectTrigger id={`${id}-device`}>
              <SelectValue placeholder="No device" />
            </SelectTrigger>
            <SelectContent>
              {devices.map((d) => (
                <SelectItem key={d.device_id} value={d.device_id}>
                  {deviceName(d)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-1.5">
          <label htmlFor={`${id}-kind`} className="text-[13px] font-medium">
            Push kind
          </label>
          <Select
            value={kind}
            onValueChange={(v) => {
              check.reset();
              setKind(v as PushKind);
            }}
          >
            <SelectTrigger id={`${id}-kind`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(Object.keys(PUSH_KIND_LABEL) as PushKind[]).map((k) => (
                <SelectItem key={k} value={k}>
                  {PUSH_KIND_LABEL[k]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      {check.isError && <ErrorAlert>{errorText(check.error)}</ErrorAlert>}
      <div aria-live="polite" className="flex flex-col gap-3">
        {r && (
          <>
            <p
              className={cn(
                "rounded-[10px] px-3.5 py-3 text-[13px] font-medium",
                r.verdict === "would_send" ? "bg-badge-success text-badge-success-fg" : "bg-badge-danger text-badge-danger-fg",
              )}
            >
              {r.verdict === "would_send" ? `Would go out${r.next_at ? ` at ${monthDayTime(r.next_at)}` : ""}` : `Blocked by ${r.blocked_by}`}
            </p>
            <ul className="flex flex-col divide-y divide-divider text-[13px]">
              {r.checks.map((c) => (
                <li key={c.id} className="flex items-start gap-2.5 py-2">
                  {c.ok ? (
                    <Check aria-label="Passes" className="mt-0.5 size-4 shrink-0 text-dot-ok" />
                  ) : (
                    <X aria-label="Fails" className="mt-0.5 size-4 shrink-0 text-dot-bad" />
                  )}
                  <span className="w-44 shrink-0 font-medium max-sm:w-32">{c.label}</span>
                  <span className="min-w-0 text-ink-2">{c.detail}</span>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
    </FormDialog>
  );
}

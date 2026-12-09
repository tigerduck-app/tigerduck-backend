// One dialog for every intervention (Q8, Q9): it fetches the server's preview
// of what changes, shows before and after, and runs only with a reason code
// and a one-line reason. Undo of a sync override goes through the same form.

import { useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ArrowRight, BellOff, BellRing } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Private } from "@/components/list-table";
import { ErrorAlert, FormDialog } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { useReveal } from "@/lib/reveal";
import { OVERRIDABLE_SWITCHES, REASON_CODES, SWITCH_LABEL, type InterventionBody, type InterventionPreview, type OverridableSwitch, type StudentDevice, type TimelineEntry } from "./types";

export type Request =
  | { mode: "run"; body: Omit<InterventionBody, "reason" | "reason_code">; device?: StudentDevice; penPal?: string }
  | { mode: "undo"; entry: TimelineEntry };

const DANGER = new Set(["deregister_device", "delete_sync_data", "end_session", "end_pen_pal"]);

export function InterventionDialog({ studentId, request, onClose }: { studentId: string; request: Request | null; onClose: () => void }) {
  return request ? <Form key={JSON.stringify(request)} studentId={studentId} request={request} onClose={onClose} /> : null;
}

function Form({ studentId, request, onClose }: { studentId: string; request: Request; onClose: () => void }) {
  const id = useId();
  const qc = useQueryClient();
  const [body, setBody] = useState(request.mode === "run" ? request.body : null);
  const [code, setCode] = useState("");
  const [reason, setReason] = useState("");
  const [tried, setTried] = useState(false);
  const revealed = useReveal();

  const preview = useQuery({
    queryKey: ["student", studentId, "preview", body],
    queryFn: () => api<InterventionPreview>(`/api/students/${studentId}/interventions/preview`, { method: "POST", json: body }),
    enabled: body !== null,
  });
  const iv = request.mode === "undo" ? request.entry.intervention! : null;
  const shown: InterventionPreview | undefined = iv
    ? { title: "Undo override", target: request.mode === "undo" ? (request.entry.detail ?? "") : "", rows: [{ label: "Switch", before: iv.after, after: iv.before }], removes: null, notifies: false }
    : preview.data;

  const run = useMutation({
    mutationFn: () =>
      iv
        ? api(`/api/students/${studentId}/interventions/${iv.id}/undo`, { method: "POST", json: { reason_code: code, reason: reason.trim() } })
        : api(`/api/students/${studentId}/interventions`, { method: "POST", json: { request_id: shown?.request_id, reason_code: code, reason: reason.trim() } }),
    onSuccess: async () => {
      toast.success(shown ? `${shown.title}: done` : "Done");
      onClose();
      await qc.invalidateQueries({ queryKey: ["student", studentId] });
      await qc.invalidateQueries({ queryKey: ["timeline"] });
      await qc.invalidateQueries({ queryKey: ["audit"] });
    },
  });
  const missingCode = tried && !code;
  const missingReason = tried && !reason.trim();
  const submit = () => {
    if (run.isPending || !shown) return;
    setTried(true);
    if (code && reason.trim()) run.mutate();
  };
  const danger = request.mode === "run" && DANGER.has(request.body.action);

  return (
    <FormDialog
      open
      onOpenChange={(o) => !o && !run.isPending && onClose()}
      title={shown?.title ?? "Intervention"}
      meta={
        request.mode === "run" && request.penPal ? (
          <>
            {shown?.target} · <Private value={request.penPal} shown={revealed} />
          </>
        ) : (
          shown?.target
        )
      }
      width={560}
      footer={
        <>
          <Button variant="line" size="form" disabled={run.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button variant={danger ? "danger" : "ink"} size="form" disabled={run.isPending || !shown} onClick={submit}>
            {run.isPending ? "Running…" : (shown?.title ?? "Run")}
          </Button>
        </>
      }
    >
      {body?.action === "sync_switch" && request.mode === "run" && request.device && (
        <SwitchFields device={request.device} value={body} onChange={(sw, value) => setBody({ ...body, switch: sw, value })} />
      )}
      {preview.isError && <ErrorAlert>{errorText(preview.error)}</ErrorAlert>}
      {!shown && !preview.isError ? (
        <Skeleton className="h-24 w-full rounded-[10px]" />
      ) : (
        shown && (
          <>
            <table className="w-full border-collapse text-[13px]">
              <caption className="sr-only">Before and after</caption>
              <thead>
                <tr className="text-left text-xs text-ink-3">
                  <th scope="col" className="pb-1.5 font-medium">
                    Value
                  </th>
                  <th scope="col" className="pb-1.5 font-medium">
                    Before
                  </th>
                  <th scope="col" className="w-6 pb-1.5">
                    <span className="sr-only">to</span>
                  </th>
                  <th scope="col" className="pb-1.5 font-medium">
                    After
                  </th>
                </tr>
              </thead>
              <tbody>
                {shown.rows.map((r) => (
                  <tr key={r.label} className="border-t border-divider align-top">
                    <td className="py-2 pr-3 text-ink-2">{r.label}</td>
                    <td className="py-2 pr-2">{r.before}</td>
                    <td className="py-2 text-ink-3">
                      <ArrowRight aria-hidden="true" className="size-3.5" />
                    </td>
                    <td className="py-2 font-medium">{r.after}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {shown.removes && (
              <div className="rounded-[10px] bg-badge-danger px-3.5 py-3 text-[13px] text-badge-danger-fg">
                <p className="font-semibold">Deletes</p>
                <ul className="mt-1 grid grid-cols-2 gap-x-6 gap-y-0.5">
                  {shown.removes.map((r) => (
                    <li key={r.label} className="flex justify-between gap-2">
                      <span>{r.label}</span>
                      <span className="tabular-nums">{r.count}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <p className="flex items-center gap-2 text-[13px] text-ink-2">
              {shown.notifies ? <BellRing aria-hidden="true" className="size-4" /> : <BellOff aria-hidden="true" className="size-4" />}
              {shown.notifies ? "The push reaches the student." : "The student is not notified."}
            </p>
          </>
        )
      )}
      <div className="grid gap-3 sm:grid-cols-[180px_1fr]">
        <div className="flex flex-col gap-1.5">
          <label htmlFor={`${id}-code`} className="text-[13px] font-medium">
            Reason code
          </label>
          <Select value={code} onValueChange={setCode}>
            <SelectTrigger id={`${id}-code`} aria-invalid={missingCode} aria-describedby={missingCode ? `${id}-code-error` : undefined}>
              <SelectValue placeholder="Pick one" />
            </SelectTrigger>
            <SelectContent>
              {REASON_CODES.map(([value, label]) => (
                <SelectItem key={value} value={value}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {missingCode && (
            <span id={`${id}-code-error`} role="alert" className="text-xs text-badge-danger-fg">
              Pick a reason code.
            </span>
          )}
        </div>
        <div className="flex flex-col gap-1.5">
          <label htmlFor={`${id}-reason`} className="text-[13px] font-medium">
            Reason
          </label>
          <Input
            id={`${id}-reason`}
            maxLength={200}
            value={reason}
            aria-invalid={missingReason}
            aria-describedby={missingReason ? `${id}-reason-error` : undefined}
            onChange={(e) => setReason(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && submit()}
          />
          {missingReason && (
            <span id={`${id}-reason-error`} role="alert" className="text-xs text-badge-danger-fg">
              Enter a one-line reason.
            </span>
          )}
        </div>
      </div>
      {run.isError && <ErrorAlert>{errorText(run.error)}</ErrorAlert>}
    </FormDialog>
  );
}

function SwitchFields({
  device,
  value,
  onChange,
}: {
  device: StudentDevice;
  value: Omit<InterventionBody, "reason" | "reason_code">;
  onChange: (sw: OverridableSwitch, value: boolean) => void;
}) {
  const id = useId();
  const sw = value.switch ?? "cloud_sync";
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <div className="flex flex-col gap-1.5">
        <label htmlFor={`${id}-switch`} className="text-[13px] font-medium">
          Switch
        </label>
        <Select value={sw} onValueChange={(v) => onChange(v as OverridableSwitch, !device.switches[v as OverridableSwitch])}>
          <SelectTrigger id={`${id}-switch`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {OVERRIDABLE_SWITCHES.map((k) => (
              <SelectItem key={k} value={k}>
                {SWITCH_LABEL[k]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="flex flex-col gap-1.5">
        <label htmlFor={`${id}-value`} className="text-[13px] font-medium">
          New value
        </label>
        <Select value={value.value ? "on" : "off"} onValueChange={(v) => onChange(sw, v === "on")}>
          <SelectTrigger id={`${id}-value`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="on">On</SelectItem>
            <SelectItem value="off">Off</SelectItem>
          </SelectContent>
        </Select>
      </div>
    </div>
  );
}

// A device with no account (Q63): bulletins only. Its details, bulletin
// push state, push and crash timeline, and deregister. A device that has an
// account belongs to its student's page.

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";
import { Smartphone, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { MockNote } from "@/components/mock-note";
import { EmptyState, ErrorAlert, FormDialog, PageHeading, Panel } from "@/components/page";
import { api, ApiError, errorText } from "@/lib/api";
import { monthDayTime } from "@/lib/format";
import { platformLabel } from "@/lib/platform";
import { PageFrame, PhaseBadge } from "@/shell/Page";
import { deviceName, when } from "@/pages/student/format";
import { Timeline } from "@/pages/student/Timeline";
import type { StudentDevice } from "@/pages/student/types";

type DevicePayload = {
  device: StudentDevice;
  /** The account's internal id, when the device has one. */
  user_id: string | null;
  bulletin: { enabled: boolean; subscriptions: number; last_push_at: string | null };
};

export function DevicePage() {
  const { id = "" } = useParams();
  const q = useQuery({
    queryKey: ["device", id],
    queryFn: () => api<DevicePayload>(`/api/devices/${encodeURIComponent(id)}`),
    retry: (n, e) => !(e instanceof ApiError && e.status === 404) && n < 2,
  });
  const missing = q.error instanceof ApiError && q.error.status === 404;
  const d = q.data?.device;
  return (
    <PageFrame>
      <PageHeading
        group="Diagnostics"
        title={d ? `${platformLabel(d.platform)} ${d.client_device_id}` : "Device"}
        badge={<PhaseBadge />}
        meta={d ? d.device_id : undefined}
        actions={d && <DeregisterButton device={d} />}
      />
      {q.isPending && <Skeleton className="h-80 w-full rounded-[14px]" />}
      {missing && (
        <Panel>
          <EmptyState icon={Smartphone} title="No such device" />
        </Panel>
      )}
      {q.isError && !missing && <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>}
      {q.data && d && (
        <>
          {q.data.user_id && (
            <p className="rounded-[10px] bg-badge-info px-3.5 py-3 text-[13px] text-badge-info-fg">
              This device is signed in. <Link to={`/students/${q.data.user_id}`} className="font-medium underline">Open the student</Link>
            </p>
          )}
          <div className="flex flex-wrap gap-6">
            <Panel title="Device" className="flex-[2_1_420px]">
              <dl className="grid grid-cols-[140px_1fr] gap-x-4 gap-y-2 px-6 py-5 text-[13px] phone:grid-cols-[110px_1fr] phone:px-4">
                <dt className="text-ink-3">Model</dt>
                <dd>{d.model}</dd>
                <dt className="text-ink-3">App</dt>
                <dd className="tabular-nums">
                  {d.app_version ?? "Not reported"} <span className="text-ink-3">({d.app_build ?? "unknown"})</span>
                </dd>
                <dt className="text-ink-3">OS</dt>
                <dd className="tabular-nums">{d.os_version ?? "—"}</dd>
                <dt className="text-ink-3">Push token</dt>
                <dd>{d.push_token ? `${d.push_token.provider.toUpperCase()}${d.push_token.environment ? ` · ${d.push_token.environment}` : ""}` : "None"}</dd>
                <dt className="text-ink-3">Notifications</dt>
                <dd className="flex items-center gap-2">
                  {d.notifications ? d.notifications[0].toUpperCase() + d.notifications.slice(1) : "Not reported"}
                  <MockNote>R18</MockNote>
                </dd>
                <dt className="text-ink-3">Registered</dt>
                <dd>{monthDayTime(d.created_at)}</dd>
                <dt className="text-ink-3">Last seen</dt>
                <dd title={monthDayTime(d.last_seen_at)}>{when(d.last_seen_at)}</dd>
              </dl>
            </Panel>
            <Panel title="Bulletin push" className="flex-[1_1_260px]">
              <dl className="grid grid-cols-[1fr_auto] gap-y-2 px-6 py-5 text-[13px] phone:px-4">
                <dt className="text-ink-3">Switch</dt>
                <dd className="font-medium">{q.data.bulletin.enabled ? "On" : "Off"}</dd>
                <dt className="text-ink-3">Subscriptions</dt>
                <dd className="font-medium tabular-nums">{q.data.bulletin.subscriptions}</dd>
                <dt className="text-ink-3">Last push</dt>
                <dd>{q.data.bulletin.last_push_at ? when(q.data.bulletin.last_push_at) : "—"}</dd>
              </dl>
            </Panel>
          </div>
          <section aria-labelledby="device-timeline" className="flex flex-col gap-3">
            <h2 id="device-timeline" className="text-[15px] font-semibold">
              Timeline
            </h2>
            <Timeline base={`/api/devices/${d.device_id}`} deviceName={() => null} shownKinds={["push", "crash"]} />
          </section>
        </>
      )}
    </PageFrame>
  );
}

function DeregisterButton({ device }: { device: StudentDevice }) {
  const [open, setOpen] = useState(false);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const m = useMutation({
    mutationFn: () => api<{ deleted: number }>("/api/devices/deregister", { method: "POST", json: { device_ids: [device.device_id] } }),
    onSuccess: async () => {
      toast.success(`Deregistered ${deviceName(device)}`);
      setOpen(false);
      await qc.invalidateQueries({ queryKey: ["devices"] });
      navigate("/devices");
    },
  });
  return (
    <>
      <Button variant="line" size="form" className="border-danger/40 text-badge-danger-fg hover:bg-badge-danger" onClick={() => setOpen(true)}>
        <Trash2 />
        Deregister
      </Button>
      <FormDialog
        open={open}
        onOpenChange={(o) => !m.isPending && setOpen(o)}
        title="Deregister this device?"
        meta="Soft delete. Push tokens are invalidated."
        width={480}
        footer={
          <>
            <Button variant="line" size="form" disabled={m.isPending} onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button variant="danger" size="form" disabled={m.isPending} onClick={() => m.mutate()}>
              {m.isPending ? "Deregistering…" : "Deregister"}
            </Button>
          </>
        }
      >
        {m.isError && <ErrorAlert>{errorText(m.error)}</ErrorAlert>}
      </FormDialog>
    </>
  );
}

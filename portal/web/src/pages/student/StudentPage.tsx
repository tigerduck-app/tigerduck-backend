// One page per student (Q19), keyed by the internal id (Q63): a summary and
// the devices on top, then the timeline and the old /inspect tools in tabs
// (the tab is in the URL). Interventions and the push check open dialogs.

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useParams, useSearchParams } from "react-router-dom";
import { BellRing, ChevronDown, MoreHorizontal, UserX } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { PiiToggle } from "@/components/data-table";
import { useReveal } from "@/lib/reveal";
import { Private } from "@/components/list-table";
import { Dot, EmptyState, ErrorAlert, PageHeading, Panel, Pill } from "@/components/page";
import { api, ApiError, errorText } from "@/lib/api";
import { fullDate, monthDayTime } from "@/lib/format";
import { modelLabel } from "@/lib/platform";
import { ACCOUNT, PLATFORM_ICON } from "@/pages/status/format";
import { PageFrame } from "@/shell/Page";
import { deviceName, when } from "./format";
import { InterventionDialog, type Request } from "./Intervene";
import { PushCheckDialog } from "./PushCheck";
import { Timeline } from "./Timeline";
import { PenPalsView, PushQueueView, SessionsView, SyncTabView, TimetableTab } from "./Tools";
import { SWITCH_LABEL, type DeletedStudent, type StudentDetail, type StudentDevice, type SwitchKey } from "./types";

const TABS = [
  ["timeline", "Timeline"],
  ["timetable", "Timetable"],
  ["sync", "Sync"],
  ["push", "Push queue"],
  ["sessions", "Sessions"],
  ["pen-pals", "Pen pals"],
] as const;

export function StudentPage() {
  const { id = "" } = useParams();
  const q = useQuery({
    queryKey: ["student", id],
    queryFn: () => api<StudentDetail | DeletedStudent>(`/api/students/${encodeURIComponent(id)}`),
    retry: (n, e) => !(e instanceof ApiError && e.status === 404) && n < 2,
  });
  const missing = q.error instanceof ApiError && q.error.status === 404;
  return (
    <PageFrame>
      {q.isPending && (
        <>
          <PageHeading title="Student" />
          <Skeleton className="h-[420px] w-full rounded-[14px]" />
        </>
      )}
      {(missing || (q.isError && !missing)) && <PageHeading title="Student" />}
      {missing && (
        <Panel>
          <EmptyState icon={UserX} title="No such student" />
        </Panel>
      )}
      {q.isError && !missing && <ErrorAlert onRetry={() => q.refetch()}>{errorText(q.error)}</ErrorAlert>}
      {q.data && (q.data.deleted ? <Deleted student={q.data as DeletedStudent} /> : <Student key={id} student={q.data as StudentDetail} />)}
    </PageFrame>
  );
}

function Deleted({ student }: { student: DeletedStudent }) {
  const d = student.deleted;
  return (
    <>
      <PageHeading title="Deleted account" meta={student.id} />
      <Panel title="Deletion receipt">
        <dl className="grid grid-cols-[160px_1fr] gap-x-4 gap-y-2 px-6 py-5 text-[13px] phone:grid-cols-[120px_1fr] phone:px-4">
          <dt className="text-ink-3">Receipt</dt>
          <dd className="font-mono">{d.receipt}</dd>
          <dt className="text-ink-3">Deleted</dt>
          <dd>{monthDayTime(d.at)}</dd>
          <dt className="text-ink-3">By</dt>
          <dd>{d.by === "student" ? "The student, in the app" : "An admin"}</dd>
          <dt className="text-ink-3">Devices removed</dt>
          <dd className="tabular-nums">{d.devices}</dd>
          <dt className="text-ink-3">Rows deleted</dt>
          <dd className="tabular-nums">{d.rows.toLocaleString("en-US")}</dd>
        </dl>
      </Panel>
    </>
  );
}

const DEPARTMENT_KIND = { major: "", double_major: "Double major ", minor: "Minor " };

function departmentLabel(d: StudentDetail["departments"][number]) {
  return `${DEPARTMENT_KIND[d.kind]}${d.name}${d.guessed ? "*" : ""}`;
}

function Student({ student: s }: { student: StudentDetail }) {
  const [params, setParams] = useSearchParams();
  const tab = TABS.some(([t]) => t === params.get("tab")) ? params.get("tab")! : "timeline";
  const shown = useReveal();
  const [checking, setChecking] = useState(false);
  const [request, setRequest] = useState<Request | null>(null);
  const byId = new Map(s.devices.map((d) => [d.device_id, d]));
  const nameOf = (id: string) => (byId.get(id) ? deviceName(byId.get(id)!) : null);
  const run = (body: Extract<Request, { mode: "run" }>["body"], device?: StudentDevice) => setRequest({ mode: "run", body, device });
  const setTab = (t: string) =>
    setParams(
      (old) => {
        const p = new URLSearchParams(old);
        if (t === "timeline") p.delete("tab");
        else p.set("tab", t);
        return p;
      },
      { replace: true },
    );
  const account = s.account.state;

  return (
    <>
      <PageHeading
        title={shown ? s.display_name : "Student"}
        meta={<Private value={[s.student_id, ...s.departments.map(departmentLabel)].filter(Boolean).join(" · ")} shown={shown} />}
        actions={
          <>
            <PiiToggle />
            <Button variant="line" size="form" disabled={s.devices.length === 0} onClick={() => setChecking(true)}>
              <BellRing />
              Check a push
            </Button>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="line" size="form">
                  Actions
                  <ChevronDown />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-60">
                <DropdownMenuItem onSelect={() => run({ action: "rerun_sync" })}>Re-run sync</DropdownMenuItem>
                <DropdownMenuItem onSelect={() => run({ action: "clear_stuck_jobs" })}>Clear stuck sync jobs</DropdownMenuItem>
                <DropdownMenuItem onSelect={() => run({ action: "reset_moodle_sign_in" })}>Reset Moodle sign-in</DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem className="text-badge-danger-fg" onSelect={() => run({ action: "delete_sync_data" })}>
                  Delete shared sync data…
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </>
        }
      />

      <div className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-3 phone:grid-cols-2">
        <Tile label="School account">
          {account ? (
            <span className="flex items-center gap-2">
              <Dot tone={ACCOUNT[account].tone} />
              {ACCOUNT[account].label}
            </span>
          ) : (
            "No account"
          )}
          {s.account.failure && (
            <span className="block truncate text-xs font-normal text-ink-2" title={`${s.account.failure.stage} · ${s.account.failure.code}`}>
              {s.account.failure.count} failures since {when(s.account.failure.at)} · <span className="font-mono">{s.account.failure.code}</span>
            </span>
          )}
        </Tile>
        <Tile label="Devices">{s.devices.length}</Tile>
        <Tile label="Joined">
          {fullDate(s.created_at)}
          {s.locale && <span className="block text-xs font-normal text-ink-2">{s.locale}</span>}
        </Tile>
      </div>

      <Devices devices={s.devices} onAction={run} />

      <Tabs value={tab} onValueChange={setTab} className="flex flex-col gap-3">
        <TabsList aria-label="Student tools" className="self-start bg-soft text-ink-2">
          {TABS.map(([t, label]) => (
            <TabsTrigger key={t} value={t}>
              {label}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value="timeline" className="mt-0">
          <Timeline
            base={`/api/students/${s.id}`}
            deviceName={nameOf}
            onResend={(e) => run({ action: "resend_push", push_job_id: e.push_job_id, device_id: e.device_id ?? undefined })}
            onUndo={(e) => setRequest({ mode: "undo", entry: e })}
          />
        </TabsContent>
        <TabsContent value="timetable" className="mt-0">
          <TimetableTab studentId={s.id} />
        </TabsContent>
        <TabsContent value="sync" className="mt-0">
          <SyncTabView studentId={s.id} deviceName={nameOf} />
        </TabsContent>
        <TabsContent value="push" className="mt-0">
          <PushQueueView studentId={s.id} deviceName={nameOf} />
        </TabsContent>
        <TabsContent value="sessions" className="mt-0">
          <SessionsView studentId={s.id} deviceName={nameOf} onEnd={(x) => run({ action: "end_session", session_id: x.id })} />
        </TabsContent>
        <TabsContent value="pen-pals" className="mt-0">
          <PenPalsView studentId={s.id} onEnd={(x) => setRequest({ mode: "run", body: { action: "end_pen_pal", pairing_id: x.id }, penPal: x.student_id })} />
        </TabsContent>
      </Tabs>

      {s.devices.length > 0 && <PushCheckDialog studentId={s.id} devices={s.devices} open={checking} onOpenChange={setChecking} />}
      <InterventionDialog studentId={s.id} request={request} onClose={() => setRequest(null)} />
    </>
  );
}

function Tile({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5 rounded-[14px] border border-line bg-surface px-[18px] py-3.5">
      <span className="text-xs font-medium text-ink-3">{label}</span>
      <span className="text-base font-semibold">{children}</span>
    </div>
  );
}

const PERMISSION: Record<NonNullable<StudentDevice["notifications"]>, [string, "success" | "danger" | "warning"]> = {
  allowed: ["Allowed", "success"],
  denied: ["Denied", "danger"],
  provisional: ["Provisional", "warning"],
};

function Devices({ devices, onAction }: { devices: StudentDevice[]; onAction: (body: Extract<Request, { mode: "run" }>["body"], device?: StudentDevice) => void }) {
  if (devices.length === 0)
    return (
      <Panel title="Devices">
        <p className="px-6 py-6 text-[13px] text-ink-3 phone:px-4">No signed-in device.</p>
      </Panel>
    );
  return (
    <Panel title="Devices">
      <div className="relative overflow-x-auto">
        <table aria-label="Devices" className="w-full min-w-max border-collapse text-[13px]">
          <thead>
            <tr className="border-b border-line text-left text-ink-3">
              {["Device", "App", "OS", "Push token", "Notifications", "Switches", "Last seen", ""].map((h, i) => (
                <th key={i} scope="col" className="h-9 px-3 font-medium whitespace-nowrap first:pl-6 last:pr-6 phone:first:pl-4">
                  {h || <span className="sr-only">Actions</span>}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {devices.map((d) => {
              const Icon = PLATFORM_ICON[d.platform] ?? PLATFORM_ICON.ios;
              const on = (Object.keys(SWITCH_LABEL) as SwitchKey[]).filter((k) => d.switches[k]);
              return (
                <tr key={d.device_id} className="border-b border-divider align-top last:border-b-0">
                  <td className="py-2.5 pr-3 pl-6 phone:pl-4">
                    <span className="flex items-center gap-2">
                      <Icon aria-hidden="true" className="size-4 text-ink-3" />
                      <span className="flex flex-col">
                        <span className="font-medium">{deviceName(d).split(" · ")[0]}</span>
                        <span className="text-xs text-ink-3">{modelLabel(d.model)}</span>
                      </span>
                    </span>
                  </td>
                  <td className="px-3 py-2.5 whitespace-nowrap tabular-nums">
                    {d.app_version ?? "—"} <span className="text-ink-3">({d.app_build ?? "unknown"})</span>
                  </td>
                  <td className="px-3 py-2.5 tabular-nums">{d.os_version ?? "—"}</td>
                  <td className="px-3 py-2.5 whitespace-nowrap">
                    {d.push_token ? `${d.push_token.provider.toUpperCase()}${d.push_token.environment ? ` · ${d.push_token.environment}` : ""}` : <span className="text-ink-3">None</span>}
                  </td>
                  <td className="px-3 py-2.5">
                    {d.notifications ? (
                      <Pill tone={PERMISSION[d.notifications][1]} className="px-[7px] py-px text-[11px]">
                        {PERMISSION[d.notifications][0]}
                      </Pill>
                    ) : (
                      <span className="text-ink-3">Not reported</span>
                    )}
                  </td>
                  <td className="max-w-[320px] px-3 py-2.5">
                    <span className="flex flex-wrap gap-1">
                      {on.length === 0 && <span className="text-ink-3">All off</span>}
                      {on.map((k) => (
                        <Pill key={k} tone={d.overrides[k] ? "violet" : "neutral"} className="px-[7px] py-px text-[11px]" title={d.overrides[k] ? `Admin override by ${d.overrides[k]!.by}` : undefined}>
                          {SWITCH_LABEL[k]}
                          {d.overrides[k] ? " · admin" : ""}
                        </Pill>
                      ))}
                      {(Object.keys(d.overrides) as SwitchKey[])
                        .filter((k) => !d.switches[k])
                        .map((k) => (
                          <Pill key={k} tone="violet" className="px-[7px] py-px text-[11px]">
                            {SWITCH_LABEL[k]} off · admin
                          </Pill>
                        ))}
                    </span>
                  </td>
                  <td className="px-3 py-2.5 whitespace-nowrap">
                    <span title={monthDayTime(d.last_seen_at)}>{when(d.last_seen_at)}</span>
                  </td>
                  <td className="py-1.5 pr-6 pl-3 text-right phone:sticky phone:right-0 phone:bg-surface phone:pr-2">
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Button variant="quiet" size="icon" aria-label={`Actions for ${deviceName(d)}`}>
                          <MoreHorizontal />
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end" className="w-52">
                        <DropdownMenuItem onSelect={() => onAction({ action: "sync_switch", device_id: d.device_id, switch: "cloud_sync", value: !d.switches.cloud_sync }, d)}>
                          Change a sync switch…
                        </DropdownMenuItem>
                        <DropdownMenuItem disabled={!d.push_token} onSelect={() => onAction({ action: "test_push", device_id: d.device_id })}>
                          Send a test push
                        </DropdownMenuItem>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem className="text-badge-danger-fg" onSelect={() => onAction({ action: "deregister_device", device_id: d.device_id })}>
                          Deregister…
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

// Crash fixtures (Q45, Q60) over the shared population: phones, tablets and
// Macs only, since the Watch, widgets and Wear OS are out of scope.

import type { CrashDetail, CrashRow, CrashSummary } from "@/pages/crashes/types";
import { allDevices, allStudents, DEMO_STUDENT_INDEX, devicesOf, type Device } from "./people";
import { fail, hash, listBodyOf, listPage, minutesAgo, seeded, type Route } from "./util";

type Signature = [type: string, frame: string, frames: [image: string, symbol: string, location: string | null][]];

const APPLE: Signature[] = [
  ["EXC_BAD_ACCESS (SIGSEGV)", "TimetableView.body.getter", [
    ["TigerDuck", "TimetableView.body.getter", "TimetableView.swift:142"],
    ["SwiftUICore", "ViewGraph.updateOutputs()", null],
    ["TigerDuck", "HomeView.timetableSection.getter", "HomeView.swift:88"],
  ]],
  ["EXC_BREAKPOINT (SIGTRAP)", "SyncEngine.apply(_:)", [
    ["TigerDuckCore", "SyncEngine.apply(_:)", "SyncEngine.swift:311"],
    ["TigerDuckCore", "SyncEngine.pull()", "SyncEngine.swift:204"],
    ["libswift_Concurrency.dylib", "completeTaskWithClosure(swift::AsyncContext*, swift::SwiftError*)", null],
  ]],
  ["EXC_CRASH (SIGABRT)", "AssignmentStore.merge(_:)", [
    ["TigerDuckCore", "AssignmentStore.merge(_:)", "AssignmentStore.swift:97"],
    ["TigerDuckCore", "MoodleClient.fetchAssignments()", "MoodleClient.swift:156"],
    ["libdispatch.dylib", "_dispatch_call_block_and_release", null],
  ]],
  ["Watchdog (0x8badf00d)", "MailboxDatabase.open()", [
    ["TigerDuck", "MailboxDatabase.open()", "MailboxDatabase.swift:51"],
    ["TigerDuck", "MailViewModel.init()", "MailViewModel.swift:23"],
    ["UIKitCore", "-[UIApplication _run]", null],
  ]],
];
const ANDROID: Signature[] = [
  ["java.lang.IllegalStateException", "app.tigerduck.sync.SyncWorker.doWork", [
    ["app.tigerduck", "app.tigerduck.sync.SyncWorker.doWork", "SyncWorker.kt:88"],
    ["androidx.work", "androidx.work.CoroutineWorker$startWork$1.invokeSuspend", null],
    ["kotlinx.coroutines", "kotlinx.coroutines.DispatchedTask.run", null],
  ]],
  ["java.lang.NullPointerException", "app.tigerduck.timetable.TimetableAdapter.onBindViewHolder", [
    ["app.tigerduck", "app.tigerduck.timetable.TimetableAdapter.onBindViewHolder", "TimetableAdapter.kt:61"],
    ["androidx.recyclerview", "androidx.recyclerview.widget.RecyclerView$Adapter.bindViewHolder", null],
  ]],
  ["android.app.ForegroundServiceStartNotAllowedException", "app.tigerduck.push.ClassReminderService.start", [
    ["app.tigerduck", "app.tigerduck.push.ClassReminderService.start", "ClassReminderService.kt:34"],
    ["app.tigerduck", "app.tigerduck.push.PushReceiver.onMessageReceived", "PushReceiver.kt:47"],
  ]],
  ["ANR", "app.tigerduck.mail.MailRepository.refresh", [
    ["app.tigerduck", "app.tigerduck.mail.MailRepository.refresh", "MailRepository.kt:112"],
    ["android.os", "android.os.Looper.loop", null],
  ]],
];

const IN_SCOPE = new Set(["ios", "ipados", "macos", "android"]);
let crashes: CrashDetail[] | null = null;

function crash(rand: () => number, d: Device, minutes: number, sig: Signature, students: Map<string, ReturnType<typeof allStudents>[number]>): CrashDetail {
  const android = d.platform === "android";
  const s = d.user_uuid ? students.get(d.user_uuid) : undefined;
  // A crash right after sign-out belongs only to the device (Q60).
  const known = !!s && rand() > 0.06;
  const at = minutesAgo(minutes);
  return {
    id: `cr_${(hash(`${d.device_id}${minutes}`) >>> 0).toString(36)}`,
    at,
    received_at: minutesAgo(Math.max(0, minutes - (android ? 1 : Math.round(rand() * 60 * 20)))),
    platform: d.platform,
    app_version: d.app_version ?? "4.1.0",
    app_build: d.app_build,
    os_version: d.os_version ?? "",
    model: d.model,
    exception_type: sig[0],
    top_frame: sig[1],
    source: android ? (sig[0] === "ANR" || rand() < 0.3 ? "exit_info" : "uncaught_handler") : "metrickit",
    device_id: d.device_id,
    client_device_id: d.client_device_id,
    user_id: known ? s!.id : null,
    student_id: known ? s!.student_id : null,
    display_name: known ? s!.display_name : null,
    frames: sig[2].map(([image, symbol, location], index) => ({ index, image, symbol, location })),
    symbolicated: !(android && rand() < 0.05),
    same_signature: 0,
  };
}

function build(): CrashDetail[] {
  const rand = seeded(4545);
  const students = new Map(allStudents().map((s) => [s.id, s]));
  const pool = allDevices().filter((d) => IN_SCOPE.has(d.platform) && d.app_version);
  const out: CrashDetail[] = [];
  for (let i = 0; i < 190; i++) {
    const d = pool[Math.floor(rand() * pool.length)];
    const sigs = d.platform === "android" ? ANDROID : APPLE;
    // Older builds crash more; the newest Apple release mostly in the timetable.
    const sig = sigs[Math.min(sigs.length - 1, Math.floor(rand() ** 1.8 * sigs.length))];
    out.push(crash(rand, d, 20 + Math.round(rand() ** 1.3 * 60 * 24 * 30), sig, students));
  }
  const demo = devicesOf(allStudents()[DEMO_STUDENT_INDEX].id).find((d) => d.platform === "ios") ?? devicesOf(allStudents()[DEMO_STUDENT_INDEX].id)[0];
  if (demo) out.push({ ...crash(seeded(7), demo, 60 * 31, APPLE[0], students), user_id: allStudents()[DEMO_STUDENT_INDEX].id, student_id: allStudents()[DEMO_STUDENT_INDEX].student_id, display_name: allStudents()[DEMO_STUDENT_INDEX].display_name });
  const bySig = new Map<string, number>();
  for (const c of out) bySig.set(c.exception_type + c.top_frame, (bySig.get(c.exception_type + c.top_frame) ?? 0) + 1);
  return out.map((c) => ({ ...c, same_signature: bySig.get(c.exception_type + c.top_frame)! })).sort((a, b) => b.at.localeCompare(a.at));
}

export const allCrashes = () => (crashes ??= build());
const row = ({ frames: _f, symbolicated: _s, same_signature: _n, ...r }: CrashDetail): CrashRow => r;

function summary(): CrashSummary {
  const week = Date.now() - 7 * 86_400_000;
  const recent = allCrashes().filter((c) => Date.parse(c.at) >= week);
  const top = new Map<string, CrashSummary["top"][number]>();
  for (const c of recent) {
    const k = c.exception_type + c.top_frame;
    top.set(k, { exception_type: c.exception_type, top_frame: c.top_frame, count: (top.get(k)?.count ?? 0) + 1 });
  }
  return {
    last_7d: recent.length,
    devices_7d: new Set(recent.map((c) => c.device_id)).size,
    previous_7d: allCrashes().filter((c) => Date.parse(c.at) < week && Date.parse(c.at) >= week - 7 * 86_400_000).length,
    top: [...top.values()].sort((a, b) => b.count - a.count).slice(0, 3),
    starts_at: minutesAgo(60 * 24 * 30),
  };
}

const FACETS = ["platform", "app_version", "exception_type", "source"] as const;
const OPTS = {
  sorts: { at: (c: CrashRow) => c.at, student_id: (c: CrashRow) => c.student_id ?? "", app_version: (c: CrashRow) => c.app_version, platform: (c: CrashRow) => c.platform },
  facets: {
    platform: (c: CrashRow) => c.platform,
    app_version: (c: CrashRow) => c.app_version,
    exception_type: (c: CrashRow) => c.exception_type,
    source: (c: CrashRow) => c.source,
  },
};

export const crashRoutes: Route[] = [
  ["GET", /^\/api\/crashes$/, (_, __, url) => listPage(allCrashes().map(row), listBodyOf(url, FACETS), OPTS)],
  ["GET", /^\/api\/crashes\/summary$/, () => summary()],
  ["GET", /^\/api\/crashes\/(cr_[a-z0-9]+)$/, ([id]) => allCrashes().find((c) => c.id === id) ?? fail(404, "crash not found")],
];

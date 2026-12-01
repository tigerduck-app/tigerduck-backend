// Course changes and course announcements fixtures for term 1151, kept in
// memory so approving, adding, editing and deleting show up until a reload.
// Courses, teachers and announcements are invented.

import { holidayNames, type Calendar, type Term } from "@/lib/academic";
import { classDays, type Change, type Course, type Kind } from "@/pages/course-changes/model";
import type { ChangeBody } from "@/pages/course-changes/ChangeDialog";
import type {
  AnnouncementPage,
  Checks,
  DetailItem,
  Filter,
  Listed,
} from "@/pages/course-announcements/model";
import type { BatchApprove, Decision, InboxDetail, InboxEntry, InboxItem, RejectBody, ResolveBody } from "@/pages/review/types";
import { HARD_CHECKS } from "@/pages/review/types";
import type { Route } from "./util";
import { fail, OPERATOR } from "./util";

// The two maintainers as the review shows them (Q64); invented.
const ME = "Alex";
const OTHER = "Kai";

const TERM = "1151";
const MOODLE = "https://moodle.example.edu/mod/forum/discuss.php?d=";

export const calendar: Calendar = {
  terms: [
    { code: "1151", start_date: "2026-09-07", end_date: "2027-01-08", name_zh: "115學年度第1學期", name_en: "Fall 2026" },
    { code: "1142", start_date: "2026-02-16", end_date: "2026-06-19", name_zh: "114學年度第2學期", name_en: "Spring 2026" },
    { code: "1141", start_date: "2025-09-08", end_date: "2026-01-09", name_zh: "114學年度第1學期", name_en: "Fall 2025" },
  ],
  holidays: [
    { id: 1, name_zh: "中秋節", name_en: "Mid-Autumn Festival", start_date: "2026-09-25", end_date: "2026-09-25", overrides: 2 },
    { id: 2, name_zh: "國慶日", name_en: "National Day", start_date: "2026-10-09", end_date: "2026-10-10", overrides: 5 },
    { id: 3, name_zh: "開國紀念日", name_en: "New Year's Day", start_date: "2027-01-01", end_date: "2027-01-01", overrides: 0 },
  ],
  undated_terms: [],
};
const term = calendar.terms[0] as Term;
const holidays = holidayNames(calendar.holidays);

type CourseSeed = [code: string, zh: string, en: string, teacher: string, room: string, meetings: [number, string[]][], students: number, devices: number];
const COURSE_SEEDS: CourseSeed[] = [
  ["CS1001301", "計算機概論", "Introduction to Computer Science", "林老師", "TR-312", [[2, ["3", "4"]], [4, ["2"]]], 86, 112],
  ["CS2006301", "資料結構", "Data Structures", "陳老師", "RB-105", [[1, ["6", "7"]], [3, ["3"]]], 74, 95],
  ["EE2005301", "電路學", "Electric Circuits", "黃老師", "EE-203", [[2, ["6", "7", "8"]]], 58, 71],
  ["MA1001302", "微積分(上)", "Calculus (I)", "張老師", "IB-201", [[1, ["2", "3"]], [4, ["6"]]], 121, 150],
  ["CS3002301", "作業系統", "Operating Systems", "吳老師", "TR-411", [[3, ["6", "7", "8"]]], 63, 80],
  ["GE1501301", "大學英文", "College English", "Ms. Carter", "RB-302", [[5, ["3", "4"]]], 39, 44],
  ["CS4011701", "機器學習", "Machine Learning", "劉老師", "TR-313", [[5, ["6", "7", "8"]]], 92, 120],
  ["CS5011701", "機器學習", "Machine Learning", "劉老師", "TR-313", [[5, ["6", "7", "8"]]], 27, 33],
  ["ME2007301", "工程圖學", "Engineering Graphics", "蔡老師", "T4-302", [[3, ["1", "2"]]], 48, 57],
  ["PE1001301", "體育", "Physical Education", "楊老師", "GYM-1", [[4, ["8", "9"]]], 35, 41],
];

const courses: Course[] = COURSE_SEEDS.map(([course_no, name, name_en, teacher, room, meetings, students, devices]) => ({
  course_no,
  name,
  name_en,
  instructors: [teacher],
  credits: course_no.startsWith("PE") ? 0 : 3,
  classroom: room,
  classroom_map: Object.fromEntries(meetings.flatMap(([day, periods]) => periods.map((p) => [`${day}-${p}`, room]))),
  meetings: meetings.map(([day, periods]) => ({ day, periods })),
  students,
  devices,
  changes: 0,
}));
const courseOf = (no: string) => courses.find((c) => c.course_no === no);

let nextChangeId = 40;
let changes: Change[] = [];

function makeChange(id: number, course_no: string, body: Partial<ChangeBody>, source: string | null, at: string): Change {
  const course = courseOf(course_no);
  if (!course) fail(404, "course not found");
  const range = body.mode === "range";
  const from = range ? body.from! : body.day!;
  const to = range ? body.to! : body.day!;
  return {
    id,
    term: TERM,
    course_no,
    kind: body.kind!,
    mode: range ? "range" : "day",
    day: range ? null : body.day!,
    from: range ? from : null,
    to: range ? to : null,
    excluded_weekdays: range ? (body.excluded_weekdays ?? []) : [],
    periods: body.periods ?? null,
    class_days: classDays(course, term, holidays, from, to, range ? (body.excluded_weekdays ?? []) : []),
    stale: false,
    room: body.room || null,
    start: body.kind === "start" ? body.start || null : null,
    end: body.kind === "end" ? body.end || null : null,
    note_zh: body.note_zh || null,
    note_en: body.note_en || null,
    source_announcement_id: source,
    created_at: at,
    created_by: OPERATOR,
    updated_at: at,
    updated_by: OPERATOR,
  };
}

const seedChange = (id: number, course: string, body: Partial<ChangeBody>, source: string | null, at: string) =>
  changes.push(makeChange(id, course, body, source, at));
seedChange(31, "CS2006301", { kind: "cancelled", mode: "day", day: "2026-12-07" }, "48302-131840", "2026-11-24T09:12:00+08:00");
seedChange(32, "MA1001302", { kind: "room", mode: "day", day: "2026-12-03", periods: ["6"], room: "IB-101", note_zh: "僅第 6 節", note_en: "Period 6 only" }, "48288-131790", "2026-11-23T10:40:00+08:00");
seedChange(33, "GE1501301", { kind: "note", mode: "day", day: "2026-12-11", note_zh: "繳交期末報告", note_en: "Final report due" }, null, "2026-11-20T16:05:00+08:00");
seedChange(34, "EE2005301", { kind: "online", mode: "range", from: "2026-12-15", to: "2026-12-29", note_zh: "Teams 線上授課", note_en: "Online via Teams" }, null, "2026-11-19T11:30:00+08:00");
seedChange(35, "CS3002301", { kind: "assessment", mode: "day", day: "2026-11-04", periods: ["6", "7", "8"], note_zh: "期中考", note_en: "Midterm exam" }, null, "2026-10-20T14:00:00+08:00");
seedChange(36, "CS4011701", { kind: "start", mode: "day", day: "2026-12-04", start: "12:30" }, "48410-132115", "2026-11-29T22:10:00+08:00");
seedChange(37, "CS1001301", { kind: "cancelled", mode: "day", day: "2026-11-26" }, "48201-131402", "2026-11-18T08:50:00+08:00");
seedChange(38, "EE2005301", { kind: "cancelled", mode: "day", day: "2026-12-08" }, "48377-132011", "2026-11-28T11:02:00+08:00");
seedChange(39, "PE1001301", { kind: "note", mode: "day", day: "2026-12-17", note_zh: "雨天改至室內", note_en: "Indoors if it rains" }, null, "2026-11-25T13:20:00+08:00");

const PASS: Checks = Object.fromEntries(
  ["evidence", "term", "class_day", "weekday", "rules", "labels", "certain", "visibility", "contradiction"].map((c) => [c, { ok: true }]),
);
const failing = (...codes: string[]): Checks => ({ ...PASS, ...Object.fromEntries(codes.map((c) => [c, { ok: false }])) });

type ItemSeed = Omit<DetailItem, "decided_by" | "decided_at" | "reason" | "passes_checks"> & { reason?: string };
type Seed = {
  id: string;
  codes: string[];
  subject: string;
  body: string;
  posted: string;
  modified?: string;
  attachment?: boolean;
  scores?: Record<string, number>;
  route: Listed["route"];
  extraction?: "queued" | "running" | "done" | "failed";
  items?: ItemSeed[];
  skipped?: string[];
  differs?: boolean;
};

let nextItemId = 600;
const change = (
  course_no: string,
  payload: Record<string, unknown>,
  evidence: string,
  state: DetailItem["state"],
  existing: number | null = null,
  checks: Checks = PASS,
  action: DetailItem["action"] = "add",
): ItemSeed => ({
  id: nextItemId++,
  kind: "course_change",
  course_no,
  action,
  payload: { mode: "day", ...payload },
  evidence,
  checks,
  // As the portal's _approvable: the term and class day checks hold.
  approvable: checks?.term?.ok !== false && checks?.class_day?.ok !== false,
  existing_change_id: existing,
  state,
});
const info = (kind: "exam" | "makeup", payload: Record<string, unknown>, evidence: string): ItemSeed => ({
  id: nextItemId++,
  kind,
  course_no: null,
  action: null,
  payload,
  evidence,
  checks: null,
  approvable: true,
  existing_change_id: null,
  state: "info",
});

const SEEDS: Seed[] = [
  {
    id: "48441-132210",
    codes: ["EE2005301"],
    subject: "更正：12/8 照常上課",
    body: "各位同學：\n\n更正先前公告，12/8（二）電路學照常上課，第 8 節也正常進行。\n另外 12/11（五）的實習課暫停一次。\n\n黃老師",
    posted: "2026-11-30T10:20:00+08:00",
    scores: { class_change: 0.91, class_cancel: 0.66 },
    route: "sent",
    extraction: "done",
    items: [
      change("EE2005301", { kind: "cancelled", start_date: "2026-12-08", end_date: "2026-12-08" }, "12/8（二）電路學照常上課", "pending", 38, PASS, "remove"),
      change("EE2005301", { kind: "cancelled", start_date: "2026-12-11", end_date: "2026-12-11" }, "12/11（五）的實習課暫停一次", "pending", null, failing("class_day")),
    ],
  },
  {
    id: "48433-132190",
    codes: ["MA1001302"],
    subject: "第二次小考範圍與時間",
    body: "各位同學好：\n\n第二次小考將於 12/10（四）第 6 節舉行，範圍為課本 13.1–13.4 節，請攜帶學生證。\n\n助教 敬上",
    posted: "2026-11-30T08:40:00+08:00",
    scores: { exam_info: 0.91, exam_prep: 0.42, class_change: 0.06 },
    route: "sent",
    extraction: "done",
    items: [
      change("MA1001302", { kind: "assessment", start_date: "2026-12-10", end_date: "2026-12-10", periods: ["6"], note_zh: "小考", note_en: "Quiz" }, "第二次小考將於 12/10（四）第 6 節舉行", "pending"),
    ],
  },
  {
    id: "48391-132070",
    codes: ["CS1001301"],
    subject: "【課程異動】12/3 改線上、12/8 教室調整",
    body: "各位同學好：\n\n1. 12/3（四）第 2 節因老師出席研討會，改為線上授課，連結將於當天公告於 Moodle。\n2. 12/8（二）第 3–4 節教室改至 TR-212，請準時到場。\n\n如有問題請來信詢問助教。",
    posted: "2026-11-29T21:14:00+08:00",
    scores: { class_change: 0.94, class_cancel: 0.21 },
    route: "sent",
    extraction: "done",
    items: [
      change("CS1001301", { kind: "online", start_date: "2026-12-03", end_date: "2026-12-03", periods: ["2"], note_zh: null, note_en: null }, "12/3（四）第 2 節因老師出席研討會，改為線上授課", "pending"),
    ],
  },
  {
    id: "48410-132115",
    codes: ["CS4011701", "CS5011701"],
    subject: "12/4 提早上課與期末專題報告時程",
    body: "同學好：\n\n12/4（五）因場地借用，當天提早於 12:30 開始上課。\n期末專題報告訂於 1/8（五）課堂進行，每組 15 分鐘。\n\n劉老師",
    posted: "2026-11-29T18:02:00+08:00",
    attachment: true,
    scores: { class_change: 0.88, exam_info: 0.47, exam_prep: 0.12 },
    route: "sent",
    extraction: "done",
    items: [
      change("CS4011701", { kind: "start", start_date: "2026-12-04", end_date: "2026-12-04", start_time: "12:30" }, "12/4（五）因場地借用，當天提早於 12:30 開始上課", "approved", 36),
      change("CS5011701", { kind: "start", start_date: "2026-12-04", end_date: "2026-12-04", start_time: "12:30" }, "12/4（五）因場地借用，當天提早於 12:30 開始上課", "pending"),
      change("CS4011701", { kind: "assessment", start_date: "2027-01-08", end_date: "2027-01-08", note_zh: "期末報告", note_en: "Final presentation" }, "期末專題報告訂於 1/8（五）課堂進行", "pending"),
    ],
  },
  {
    id: "48377-132011",
    codes: ["EE2005301"],
    subject: "本週二提早下課通知",
    body: "各位同學：\n\n本週二（12/8）因系上活動，電路學提早於 15:10 下課，第 8 節不上課。\n作業五繳交期限不變。",
    posted: "2026-11-28T10:02:00+08:00",
    scores: { class_cancel: 0.71, class_change: 0.64 },
    route: "sent",
    extraction: "done",
    items: [
      change("EE2005301", { kind: "cancelled", start_date: "2026-12-08", end_date: "2026-12-08" }, "本週二（12/8）因系上活動，電路學提早於 15:10 下課", "approved", 38),
    ],
  },
  {
    id: "48420-132150",
    codes: ["CS3002301"],
    subject: "期末考時間與地點",
    body: "期末考將於 1/6（三）第 6–8 節於 TR-411 舉行，可攜帶一張 A4 大小手寫小抄。",
    posted: "2026-11-27T15:30:00+08:00",
    scores: { exam_info: 0.96, exam_seating: 0.38 },
    route: "sent",
    extraction: "done",
    items: [
      change("CS3002301", { kind: "assessment", start_date: "2027-01-06", end_date: "2027-01-06", periods: ["6", "7", "8"], note_zh: "期末考", note_en: "Final exam" }, "期末考將於 1/6（三）第 6–8 節於 TR-411 舉行", "pending"),
      info("exam", { kind: "final", date: "2027-01-06", periods: ["6", "7", "8"], room: "TR-411", scope: "可攜帶一張 A4 手寫小抄" }, "期末考將於 1/6（三）第 6–8 節於 TR-411 舉行"),
    ],
  },
  {
    id: "48288-131790",
    codes: ["MA1001302"],
    subject: "教室異動（更正）",
    body: "更正：12/3（四）第 6 節教室改至 IB-103（先前公告的 IB-101 有誤），造成不便敬請見諒。",
    posted: "2026-11-23T10:31:00+08:00",
    modified: "2026-11-30T07:55:00+08:00",
    scores: { class_change: 0.97 },
    route: "sent",
    extraction: "done",
    differs: true,
    items: [
      change("MA1001302", { kind: "room", start_date: "2026-12-03", end_date: "2026-12-03", room: "IB-103" }, "12/3（四）第 6 節教室改至 IB-103", "pending", 32, PASS, "replace"),
    ],
  },
  {
    id: "48352-131955",
    codes: ["ME2007301", "ME2007302"],
    subject: "12/9 課程暫停一次",
    body: "12/9（三）老師帶隊參訪，課程暫停一次。（11/29 更新：已確定停課）",
    posted: "2026-11-26T19:44:00+08:00",
    modified: "2026-11-29T09:05:00+08:00",
    scores: { class_cancel: 0.58 },
    route: "sent",
    extraction: "done",
    skipped: ["ME2007302"],
    items: [
      change("ME2007301", { kind: "cancelled", start_date: "2026-12-09", end_date: "2026-12-09" }, "12/9（三）老師帶隊參訪，課程暫停一次", "pending"),
    ],
  },
  {
    id: "48340-131921",
    codes: ["CS3002301"],
    subject: "補課通知",
    body: "因 11/18 停課，將於 12/12（六）上午 9:10–12:10 於 TR-411 補課。",
    posted: "2026-11-25T12:00:00+08:00",
    scores: { class_change: 0.52, class_cancel: 0.33 },
    route: "sent",
    extraction: "done",
    items: [info("makeup", { date: "2026-12-12", start_time: "09:10", end_time: "12:10", room: "TR-411" }, "將於 12/12（六）上午 9:10–12:10 於 TR-411 補課")],
  },
  {
    id: "48302-131840",
    codes: ["CS2006301"],
    subject: "12/7 停課公告",
    body: "12/7（一）老師出差，停課一次，請同學自行閱讀第 9 章。",
    posted: "2026-11-24T08:55:00+08:00",
    scores: { class_cancel: 0.98 },
    route: "sent",
    extraction: "done",
    items: [change("CS2006301", { kind: "cancelled", start_date: "2026-12-07", end_date: "2026-12-07" }, "12/7（一）老師出差，停課一次", "approved", 31)],
  },
  {
    id: "48296-131815",
    codes: ["CS2006301"],
    subject: "作業三繳交期限延長",
    body: "作業三繳交期限延長至 12/2（三）23:59，請把握時間。",
    posted: "2026-11-23T20:10:00+08:00",
    scores: { class_change: 0.41 },
    route: "sent",
    extraction: "done",
    items: [
      {
        ...change("CS2006301", { kind: "note", start_date: "2026-12-02", end_date: "2026-12-02", note_zh: "作業三截止", note_en: null }, "作業三繳交期限延長至 12/2（三）23:59", "rejected"),
        reason: "作業期限不是課程異動",
      },
    ],
  },
  {
    id: "48264-131700",
    codes: ["GE1501301"],
    subject: "Final presentation schedule",
    body: "Dear all,\n\nThe final presentations will take place in weeks 16 and 17. The schedule is attached; please check your group's slot.\n\nBest,\nMs. Carter",
    posted: "2026-11-21T09:00:00+08:00",
    attachment: true,
    scores: { exam_info: 0.44, exam_prep: 0.39 },
    route: "sent",
    extraction: "failed",
  },
  {
    id: "48230-131566",
    codes: ["CS1001301"],
    subject: "期中考成績已公布",
    body: "期中考成績已上傳至 Moodle 成績簿，如有疑問請於 11/27 前來信。",
    posted: "2026-11-20T17:20:00+08:00",
    scores: { grade_release: 0.97 },
    route: "not_sent",
  },
  {
    id: "48226-131541",
    codes: ["PE1001301"],
    subject: "雨天備案",
    body: "如遇下雨，當週課程改至體育館二樓進行。",
    posted: "2026-11-20T11:42:00+08:00",
    scores: { class_change: 0.36 },
    route: "sent",
    extraction: "queued",
  },
  {
    id: "48201-131402",
    codes: ["CS1001301"],
    subject: "11/26 停課",
    body: "11/26（四）停課一次，下週照常上課。",
    posted: "2026-11-18T08:30:00+08:00",
    scores: { class_cancel: 0.99 },
    route: "sent",
    extraction: "done",
    items: [change("CS1001301", { kind: "cancelled", start_date: "2026-11-26", end_date: "2026-11-26" }, "11/26（四）停課一次", "past", 37)],
  },
  {
    id: "48188-131377",
    codes: ["CS1001301"],
    subject: "12/25 期末交換禮物活動",
    body: "12/24（四）下課後在系館一樓舉辦交換禮物，自由參加，禮物 200 元以內。",
    posted: "2026-11-17T21:00:00+08:00",
    scores: { class_change: 0.12 },
    route: "sent",
    extraction: "done",
    items: [],
  },
];

const FILLER: [string, string, string][] = [
  ["CS2006301", "作業四公告", "作業四已公告於 Moodle，繳交期限為 12/16（三）。"],
  ["MA1001302", "第十二週講義更新", "第十二週講義已更新，修正例題 3 的計算錯誤。"],
  ["CS3002301", "Lab 5 說明", "Lab 5 需要使用 Linux 環境，請先安裝虛擬機。"],
  ["EE2005301", "期中考解答", "期中考參考解答已上傳。"],
  ["CS4011701", "Kaggle 競賽組隊", "期末專題可選擇參加 Kaggle 競賽，請於 12/1 前登記組員。"],
  ["GE1501301", "Vocabulary quiz 3 results", "Quiz 3 results are posted in the gradebook."],
  ["CS1001301", "助教時間調整", "本週助教時間改為週三 15:30–17:20，地點不變。"],
  ["ME2007301", "期末作品繳交格式", "期末作品請以 PDF 繳交，檔名為學號_姓名。"],
  ["MA1001302", "微積分小老師招募", "徵求課後小老師，有興趣者請來信。"],
  ["CS2006301", "期中考考卷發還", "期中考考卷於下週一課堂發還。"],
  ["PE1001301", "期末測驗項目", "期末測驗為 800 公尺跑走。"],
  ["CS5011701", "論文閱讀清單", "期末報告可參考的論文清單已上傳。"],
];
FILLER.forEach(([code, subject, body], i) => {
  const day = String(16 - Math.floor(i / 2)).padStart(2, "0");
  SEEDS.push({
    id: `${48170 - i * 11}-${131350 - i * 37}`,
    codes: [code],
    subject,
    body,
    posted: `2026-11-${day}T${String(9 + (i % 9)).padStart(2, "0")}:${i % 2 ? "15" : "40"}:00+08:00`,
    scores: { class_change: 0.03 + (i % 4) * 0.02, exam_info: i % 3 ? 0.04 : 0.18 },
    route: "not_sent",
  });
});

type Stored = Omit<Seed, "items"> & { items: InboxItem[] };

const decision = (action: Decision["action"], by: string, at: string, more: Partial<Decision> = {}): Decision => ({
  at,
  by,
  action,
  values: null,
  reason_code: null,
  note: null,
  handled_manually: null,
  ...more,
});

const hardOk = (checks: Checks | null) => HARD_CHECKS.every((c) => checks?.[c]?.ok !== false);

const announcements: Stored[] = SEEDS.map((s) => ({
  ...s,
  items: (s.items ?? []).map((i) => {
    const decided = ["approved", "rejected", "past"].includes(i.state);
    return ({
      ...i,
      passes_checks: i.checks === null || Object.values(i.checks).every((c) => c.ok),
      decided_by: decided ? OPERATOR : null,
      decided_at: decided ? s.posted : null,
      reason: null,
      version: 1,
      hard_ok: hardOk(i.checks),
      edited_by: null,
      edited_at: null,
      reextracted: null,
      deleted_before: null,
      rejection: i.reason ? { reason_code: "wrong_kind", note: i.reason, handled_manually: false } : null,
      history: decided
        ? [decision(i.state === "rejected" ? "rejected" : "approved", ME, s.posted, i.reason ? { reason_code: "wrong_kind", note: i.reason, handled_manually: false } : { values: i.payload })]
        : [],
    }) as InboxItem;
  }),
}));

// The two items that wait on a choice (Q24, Q64).
{
  const roomFix = announcements.find((a) => a.id === "48288-131790")!.items[0];
  Object.assign(roomFix, {
    edited_by: OTHER,
    edited_at: "2026-11-24T09:30:00+08:00",
    reextracted: roomFix.payload,
    history: [
      decision("approved", ME, "2026-11-23T10:40:00+08:00", { values: { kind: "room", start_date: "2026-12-03", room: "IB-101" } }),
      decision("edited", OTHER, "2026-11-24T09:30:00+08:00", { values: { periods: ["6"], note_zh: "僅第 6 節", note_en: "Period 6 only" } }),
      decision("reextracted", "Extractor", "2026-11-30T07:58:00+08:00", { values: roomFix.payload }),
    ],
  });
  const comeback = announcements.find((a) => a.id === "48352-131955")!.items[0];
  Object.assign(comeback, {
    deleted_before: { by: OTHER, at: "2026-11-27T13:05:00+08:00" },
    history: [
      decision("approved", ME, "2026-11-26T20:10:00+08:00", { values: comeback.payload }),
      decision("deleted", OTHER, "2026-11-27T13:05:00+08:00", { note: "老師說還沒確定" }),
      decision("reextracted", "Extractor", "2026-11-29T09:08:00+08:00", { values: comeback.payload }),
    ],
  });
}
const announcementOf = (id: string) => announcements.find((a) => a.id === id) ?? fail(404, "announcement not found");
const itemOf = (id: number) => {
  for (const a of announcements) {
    const item = a.items.find((i) => i.id === id);
    if (item) return { a, item };
  }
  return fail(404, "item not found");
};

const CLASS_LABELS = ["exam_info", "exam_change", "exam_seating", "exam_review", "exam_prep", "grade_release", "class_cancel", "class_change"];
const THRESHOLD = 0.35;

function detail(a: Stored): InboxDetail & { visible_from: null; certain: boolean | null } {
  const extracted = a.extraction === "done";
  const scores = Object.fromEntries(CLASS_LABELS.map((l) => [l, a.scores?.[l] ?? 0.01]));
  return {
    id: a.id,
    term: TERM,
    course_codes: a.codes,
    subject: a.subject,
    text: `${a.subject}\n\n${a.body}`,
    posted_at: a.posted,
    modified_at: a.modified ?? a.posted,
    group_id: 0,
    visible_from: null,
    has_attachment: a.attachment ?? false,
    classifier_release: "2026-11-15",
    scores,
    labels: CLASS_LABELS.filter((l) => scores[l] >= THRESHOLD),
    route: a.route,
    extraction: a.extraction
      ? {
          status: a.extraction,
          model: "local-extractor-v3",
          attempts: a.extraction === "failed" ? 3 : 1,
          error_code: a.extraction === "failed" ? "invalid_json" : null,
          updated_at: a.posted,
        }
      : null,
    model: extracted ? "local-extractor-v3" : null,
    certain: extracted ? !a.items.some((i) => i.checks?.certain?.ok === false) : null,
    items: a.items,
    added: changes.filter((c) => c.source_announcement_id === a.id && !a.items.some((i) => i.existing_change_id === c.id)),
    skipped_codes: a.skipped ?? [],
    moodle_url: `${MOODLE}${a.id.split("-")[0]}`,
  };
}

function listed(a: Stored): Listed {
  const count = (states: DetailItem["state"][]) =>
    a.items.filter((i) => i.kind === "course_change" && states.includes(i.state)).length;
  return {
    id: a.id,
    course_codes: a.codes,
    subject: a.subject,
    excerpt: a.body.slice(0, 200),
    posted_at: a.posted,
    labels: Object.entries(a.scores ?? {})
      .filter(([, s]) => s >= THRESHOLD)
      .map(([label, score]) => ({ label, score }))
      .sort((x, y) => (y.score ?? 0) - (x.score ?? 0)),
    route: a.route,
    extraction: a.extraction ?? null,
    extracted: a.extraction === "done",
    certain: a.extraction === "done" ? !a.items.some((i) => i.checks?.certain?.ok === false) : null,
    differs: a.differs ?? false,
    items: {
      pending: count(["pending"]),
      applied: count(["applied", "approved", "edited"]),
      rejected: count(["rejected"]),
      removed: count(["removed"]),
      past: count(["past"]),
      exams: a.items.filter((i) => i.kind !== "course_change").length,
    },
  };
}

const PER_PAGE = 10;
function page(url: URL): AnnouncementPage {
  const q = (url.searchParams.get("q") ?? "").trim().toLowerCase();
  const filter = (url.searchParams.get("extraction") ?? "all") as Filter;
  const n = Math.max(1, Number(url.searchParams.get("page") ?? 1));
  const found = announcements
    .filter(
      (a) =>
        !q ||
        a.subject.toLowerCase().includes(q) ||
        a.codes.some((c) => c.toLowerCase().includes(q) || courseOf(c)?.name.includes(q)),
    )
    .sort((x, y) => y.posted.localeCompare(x.posted))
    .map(listed);
  const by: Record<Filter, (a: Listed) => boolean> = {
    all: () => true,
    extracted: (a) => a.extracted,
    failed: (a) => a.extraction === "failed",
    differs: (a) => a.differs,
  };
  return {
    page: n,
    per_page: PER_PAGE,
    counts: Object.fromEntries(Object.entries(by).map(([k, f]) => [k, found.filter(f).length])) as Record<Filter, number>,
    announcements: found.filter(by[filter]).slice((n - 1) * PER_PAGE, n * PER_PAGE),
  };
}

// A cancelled class clashes with any other change that day, and two changes of one kind clash.
function checkClash(next: Change) {
  for (const c of changes) {
    if (c.id === next.id || c.course_no !== next.course_no || c.kind === "note" || next.kind === "note") continue;
    const day = next.class_days.find((d) => c.class_days.includes(d));
    if (day && (c.kind === next.kind || c.kind === "cancelled" || next.kind === "cancelled")) {
      fail(409, "the change clashes with another change", { day, kind: c.kind });
    }
  }
}

function validate(body: Partial<ChangeBody>) {
  if (!body.kind) fail(400, "kind required");
  if (body.mode === "range" ? !body.from || !body.to : !body.day) fail(400, "dates required");
}

const now = () => new Date().toISOString();

function addChange(course_no: string, body: Partial<ChangeBody>, source: string | null): Change {
  validate(body);
  const next = makeChange(nextChangeId++, course_no, body, source, now());
  if (!next.class_days.length) fail(400, "no class day in the dates");
  checkClash(next);
  changes = [...changes, next];
  return next;
}

function replaceChange(id: number, body: Partial<ChangeBody>): Change {
  const old = changes.find((c) => c.id === id) ?? fail(404, "change not found");
  validate(body);
  const next = { ...makeChange(id, old.course_no, body, old.source_announcement_id, old.created_at), created_by: old.created_by, updated_at: now() };
  checkClash(next);
  changes = changes.map((c) => (c.id === id ? next : c));
  return next;
}

// What an item's change became once an operator edits or deletes it.
function recordOnItems(changeId: number, state: DetailItem["state"], values: Record<string, unknown> | null = null) {
  for (const a of announcements) {
    for (const i of a.items) {
      if (i.existing_change_id !== changeId || i.state === "pending") continue;
      i.state = state;
      i.version += 1;
      i.history = [...i.history, decision(state === "edited" ? "edited" : "deleted", ME, now(), { values })];
      if (state === "edited") Object.assign(i, { edited_by: ME, edited_at: now() });
    }
  }
}

function decide(item: InboxItem, state: DetailItem["state"], changeId: number | null, record: Decision) {
  item.state = state;
  item.decided_by = OPERATOR;
  item.decided_at = now();
  item.version += 1;
  item.history = [...item.history, record];
  if (changeId !== null) item.existing_change_id = changeId;
}

const bodyOfItem = (payload: Record<string, unknown>): Partial<ChangeBody> => ({
  kind: payload.kind as Kind,
  mode: payload.mode as "day" | "range",
  day: payload.start_date as string,
  from: payload.start_date as string,
  to: payload.end_date as string,
  excluded_weekdays: (payload.excluded_weekdays as number[]) ?? [],
  periods: (payload.periods as string[] | null) ?? undefined,
  room: (payload.room as string) ?? "",
  start: (payload.start_time as string) ?? "",
  end: (payload.end_time as string) ?? "",
  note_zh: (payload.note_zh as string) ?? "",
  note_en: (payload.note_en as string) ?? "",
});

const waitsOnChoice = (i: InboxItem) => i.reextracted !== null || i.deleted_before !== null;

/** Applies one pending item's change; `batch` marks how it was approved (Q23). */
function applyItem(a: Stored, item: InboxItem, batch: boolean) {
  if (item.state !== "pending" || item.kind !== "course_change") fail(409, "the item is not pending", { item_id: item.id });
  if (waitsOnChoice(item)) fail(409, "the item waits on a choice", { item_id: item.id });
  const record = decision(batch ? "approved_batch" : "approved", ME, now(), { values: item.payload });
  if (item.action === "remove") {
    changes = changes.filter((c) => c.id !== item.existing_change_id);
    decide(item, "approved", null, record);
  } else if (item.action === "replace") {
    decide(item, "approved", replaceChange(item.existing_change_id!, bodyOfItem(item.payload)).id, record);
  } else {
    decide(item, "approved", addChange(item.course_no, bodyOfItem(item.payload), a.id).id, record);
  }
}

function approve(id: number) {
  const { a, item } = itemOf(id);
  applyItem(a, item, false);
  return { ok: true };
}

/** All or nothing (Q58): any refusal restores every change and item, and names the item. */
function approveBatch(id: string, body: BatchApprove) {
  const a = announcementOf(id);
  const before = { changes: structuredClone(changes), items: structuredClone(a.items) };
  try {
    for (const itemId of body.item_ids) {
      const item = a.items.find((i) => i.id === itemId) ?? fail(404, "item not found", { item_id: itemId });
      if (body.versions[itemId] !== item.version) fail(409, "the item changed since it was shown", { item_id: itemId });
      if (!item.hard_ok) fail(409, "the item fails a hard check", { item_id: itemId });
      try {
        applyItem(a, item, true);
      } catch (e) {
        const day = (e as { body?: { day?: string } }).body?.day;
        fail(409, `${item.course_no} clashes with another change${day ? ` on ${day}` : ""}`, { item_id: itemId });
      }
    }
  } catch (e) {
    changes = before.changes;
    a.items.splice(0, a.items.length, ...before.items);
    throw e;
  }
  return { approved: body.item_ids.length };
}

function reject(id: number, body: Partial<RejectBody> & { reason?: string }) {
  const { item } = itemOf(id);
  if (item.state !== "pending") fail(409, "the item is not pending");
  const code = body.reason_code ?? "other";
  const note = body.note?.trim() || body.reason?.trim() || null;
  if (code === "other" && !note) fail(422, "A note is required for Other.");
  item.rejection = { reason_code: code, note, handled_manually: body.handled_manually ?? false };
  decide(item, "rejected", null, decision("rejected", ME, now(), { reason_code: code, note, handled_manually: body.handled_manually ?? false }));
  return { ok: true };
}

function resolve(id: number, body: ResolveBody) {
  const { a, item } = itemOf(id);
  if (item.state !== "pending" || !waitsOnChoice(item)) fail(409, "the item waits on no choice");
  const choice = body.choice;
  if (choice === "keep_edited" || choice === "keep_deleted") {
    decide(item, "rejected", null, decision(choice === "keep_edited" ? "kept_edited" : "kept_deleted", ME, now()));
    item.rejection = { reason_code: "superseded", note: choice === "keep_edited" ? `Kept ${item.edited_by}'s edit` : "Kept deleted", handled_manually: false };
  } else {
    item.reextracted = null;
    item.deleted_before = null;
    applyItem(a, item, false);
    item.history = [...item.history.slice(0, -1), { ...item.history.at(-1)!, action: choice === "recreate" ? "recreated" : "took_reextracted" }];
  }
  return { ok: true };
}

function inbox(code: string): InboxEntry[] {
  if (code !== TERM) return [];
  return announcements
    .map((a) => {
      const pending = a.items.filter((i) => i.kind === "course_change" && i.state === "pending");
      return {
        id: a.id,
        subject: a.subject,
        posted_at: a.posted,
        course_codes: a.codes,
        pending: pending.length,
        removals: pending.filter((i) => i.action === "remove").length,
        held: pending.filter((i) => !i.hard_ok).length,
        choices: pending.filter(waitsOnChoice).length,
      };
    })
    .filter((e) => e.pending > 0)
    .sort((x, y) => y.posted_at.localeCompare(x.posted_at));
}

type ChangeRequest = Partial<ChangeBody> & { item_id?: number; announcement_id?: string };

function createChange(code: string, body: ChangeRequest): Change {
  if (code !== TERM) fail(404, "term not found");
  const item = body.item_id ? itemOf(body.item_id) : null;
  const created = addChange(body.course_no!, body, item?.a.id ?? body.announcement_id ?? null);
  if (item) decide(item.item, "approved", created.id, decision("approved", ME, now(), { values: { ...body } }));
  return created;
}

function updateChange(id: number, body: ChangeRequest): Change {
  const updated = replaceChange(id, body);
  if (body.item_id) decide(itemOf(body.item_id).item, "approved", id, decision("approved", ME, now(), { values: { ...body } }));
  else recordOnItems(id, "edited", { ...body });
  return updated;
}

function deleteChange(id: number) {
  if (!changes.some((c) => c.id === id)) fail(404, "change not found");
  changes = changes.filter((c) => c.id !== id);
  recordOnItems(id, "removed");
  return { deleted: id };
}

const withCounts = (code: string) =>
  code === TERM
    ? courses.map((c) => ({ ...c, changes: changes.filter((x) => x.course_no === c.course_no).length }))
    : [];

export const pendingCount = () =>
  announcements.flatMap((a) => a.items).filter((i) => i.kind === "course_change" && i.state === "pending").length;

export const academicRoutes: Route[] = [
  ["GET", /^\/api\/academic-calendar$/, () => calendar],
  ["GET", /^\/api\/course-changes\/terms\/([^/]+)\/courses$/, ([code]) => ({ term: code, courses: withCounts(code) })],
  [
    "GET",
    /^\/api\/course-changes\/terms\/([^/]+)\/changes$/,
    ([code], _, url) => ({
      term: code,
      changes: changes
        .filter((c) => c.term === code && (!url.searchParams.get("course_no") || c.course_no === url.searchParams.get("course_no")))
        .sort((x, y) => (x.day ?? x.from!).localeCompare(y.day ?? y.from!) || x.course_no.localeCompare(y.course_no)),
    }),
  ],
  ["POST", /^\/api\/course-changes\/terms\/([^/]+)\/changes$/, ([code], body) => createChange(code, body as ChangeRequest)],
  ["PUT", /^\/api\/course-changes\/changes\/(\d+)$/, ([id], body) => updateChange(Number(id), body as ChangeRequest)],
  ["DELETE", /^\/api\/course-changes\/changes\/(\d+)$/, ([id]) => deleteChange(Number(id))],
  ["GET", /^\/api\/course-announcements\/pending$/, () => ({ pending: pendingCount() })],
  [
    "GET",
    /^\/api\/course-announcements\/terms\/([^/]+)\/announcements$/,
    ([code], _, url) => (code === TERM ? page(url) : { page: 1, per_page: PER_PAGE, counts: { all: 0, extracted: 0, failed: 0, differs: 0 }, announcements: [] }),
  ],
  ["GET", /^\/api\/course-announcements\/announcements\/([^/]+)$/, ([id]) => detail(announcementOf(id))],
  ["POST", /^\/api\/course-announcements\/items\/(\d+)\/approve$/, ([id]) => approve(Number(id))],
  ["POST", /^\/api\/course-announcements\/items\/(\d+)\/reject$/, ([id], body) => reject(Number(id), body as RejectBody)],
  ["POST", /^\/api\/course-announcements\/items\/(\d+)\/resolve$/, ([id], body) => resolve(Number(id), body as ResolveBody)],
  ["POST", /^\/api\/course-announcements\/announcements\/([^/]+)\/approve$/, ([id], body) => approveBatch(id, body as BatchApprove)],
  ["GET", /^\/api\/course-announcements\/terms\/([^/]+)\/inbox$/, ([code]) => ({ term: code, auto_apply: false, polled_at: new Date(Date.now() - 4 * 60_000).toISOString(), announcements: inbox(code) })],
  ["POST", /^\/api\/course-announcements\/announcements\/([^/]+)\/reextract$/, () => ({ queued: true })],
];

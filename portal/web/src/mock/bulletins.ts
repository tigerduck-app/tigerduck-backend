// Bulletins fixtures (/api/announcement/*): the school bulletins the apps list,
// scraped and hand-written. Titles and bodies are written for the mock; the
// taxonomy copies portal/app/routes/announcement.py.

import type { BulletinDetail, Importance, Taxonomy } from "@/types/api";
import { fail, minutesAgo, seeded, type Route } from "./util";

const ORGS: [string, string][] = [
  ["department", "系院所"],
  ["academic_affairs", "教務處"],
  ["student_affairs", "學務處"],
  ["computer_center", "電算中心"],
  ["language_center", "語言中心"],
  ["bilingual_office", "雙語辦公室"],
  ["general_education", "通識中心"],
  ["general_affairs", "總務處"],
  ["hr", "人事室"],
  ["library", "圖書館"],
  ["pe", "體育室"],
  ["research", "研發處"],
  ["industry_academia", "產學處"],
  ["international", "國際處"],
  ["safety", "安全"],
  ["other", "其他"],
  ["server", "伺服器"],
];
const TAGS: [string, string][] = [
  ["free_meal", "便當"],
  ["event", "講座"],
  ["scholarship", "獎助學金"],
  ["competition", "競賽"],
  ["course", "選課"],
  ["registration", "註冊"],
  ["housing", "宿舍"],
  ["exam", "考試"],
  ["facility", "維修"],
  ["payment", "繳費"],
  ["internship", "實習"],
  ["international_exchange", "國際"],
  ["forwarded", "轉發"],
  ["server_notification", "伺服器通知"],
];

const taxonomy: Taxonomy = {
  orgs: ORGS.map(([id, label]) => ({ id, label })),
  tags: TAGS.map(([id, label]) => ({ id, label })),
  default_tags: ["exam", "facility", "free_meal", "payment", "scholarship"],
};

// title, org, tags, importance
const SCRAPED: [string, string, string[], Importance][] = [
  ["115學年度第1學期期末考試時間表公告", "academic_affairs", ["exam"], "high"],
  ["研究生獎助學金申請開放（至12/12止）", "student_affairs", ["scholarship"], "normal"],
  ["第二學生宿舍12/6熱水系統停機維修", "general_affairs", ["facility", "housing"], "normal"],
  ["電算中心：校園無線網路12/7凌晨例行維護", "computer_center", ["facility"], "normal"],
  ["講座｜生成式模型在工程設計的應用", "department", ["event", "free_meal"], "low"],
  ["115學年度第2學期選課時程", "academic_affairs", ["course"], "high"],
  ["圖書館期末考週延長開館時間", "library", ["exam"], "normal"],
  ["校際程式競賽報名開始", "department", ["competition"], "low"],
  ["學雜費減免申請截止提醒", "student_affairs", ["payment"], "high"],
  ["英語能力檢定校內場次報名", "language_center", ["exam"], "normal"],
  ["暑期海外實習說明會", "international", ["internship", "international_exchange"], "low"],
  ["體育館羽球場地12月開放時段調整", "pe", ["facility"], "low"],
  ["產學合作計畫徵件說明", "industry_academia", ["event"], "low"],
  ["實驗室安全衛生教育訓練補課", "safety", ["event"], "normal"],
  ["通識課程期末成果展", "general_education", ["event", "free_meal"], "low"],
  ["雙語課程助教招募", "bilingual_office", ["internship"], "low"],
  ["學生證補發作業時間調整", "academic_affairs", ["registration"], "low"],
  ["宿舍寒假住宿申請", "student_affairs", ["housing"], "normal"],
  ["校園停車證申請（下學期）", "general_affairs", ["payment"], "low"],
  ["研發處：研究計畫經費核銷提醒", "research", ["payment"], "low"],
  ["國際交換生甄選說明會", "international", ["international_exchange", "event"], "normal"],
  ["電子郵件系統帳號整併通知", "computer_center", ["server_notification"], "high"],
  ["校慶園遊會攤位招募", "student_affairs", ["event"], "low"],
  ["期末教學評量填答提醒", "academic_affairs", ["course"], "normal"],
];

const SUMMARIES = [
  "時程與注意事項請見內文。",
  "請於期限內完成線上申請。",
  "受影響範圍與時段詳見公告。",
  "名額有限，額滿為止。",
  "相關表單可於附件下載。",
];

let bulletins: BulletinDetail[] = (() => {
  const rand = seeded(4876);
  const scraped = SCRAPED.map(([title, org, tags, importance], i): BulletinDetail => {
    const id = 4876 - i * 3;
    const summary = SUMMARIES[i % SUMMARIES.length];
    return {
      id,
      external_id: `ntust-${190_000 + id}`,
      source: "ntust",
      source_url: `https://bulletin.example.edu/post/${190_000 + id}`,
      title: `【${ORGS.find(([o]) => o === org)![1]}】${title}`,
      title_clean: title,
      summary,
      canonical_org: org,
      content_tags: tags,
      importance,
      posted_at: minutesAgo(Math.round(i * 60 * 9 + rand() * 300)),
      is_deleted: i === 16,
      body_clean: `${title}\n\n${summary}\n\n聯絡窗口：分機 1234`,
      body_md: null,
      raw_publisher: ORGS.find(([o]) => o === org)![1],
    };
  });
  const manual: BulletinDetail[] = [
    {
      id: 4880,
      external_id: "manual-1764410400000",
      source: "manual",
      source_url: "https://announce.ntust.edu.tw/manual",
      title: "TigerDuck 伺服器 12/2 凌晨維護",
      title_clean: "TigerDuck 伺服器 12/2 凌晨維護",
      summary: "02:00 至 03:00 同步與推播可能延遲。",
      canonical_org: "server",
      content_tags: ["server_notification"],
      importance: "normal",
      posted_at: minutesAgo(60 * 5),
      is_deleted: false,
      body_clean: "02:00 至 03:00 進行資料庫維護，期間同步與推播可能延遲，完成後自動恢復。",
      body_md: null,
      raw_publisher: null,
    },
  ];
  return [...manual, ...scraped];
})();

const summary = ({ body_clean: _, body_md: __, raw_publisher: ___, ...b }: BulletinDetail) => b;

function list(url: URL) {
  const limit = Math.min(100, Number(url.searchParams.get("limit") ?? 30));
  const deleted = url.searchParams.get("include_deleted") === "true";
  const items = bulletins
    .filter((b) => deleted || !b.is_deleted)
    .sort((a, b) => (b.posted_at ?? "").localeCompare(a.posted_at ?? "") || b.id - a.id);
  return { items: items.slice(0, limit).map(summary), next_cursor: items.length > limit ? items[limit - 1].id : null };
}

const find = (id: string) => bulletins.find((b) => b.id === Number(id)) ?? fail(404, "bulletin not found");
const ORG_IDS = new Set(ORGS.map(([o]) => o));
const TAG_IDS = new Set(TAGS.map(([t]) => t));

export const bulletinRoutes: Route[] = [
  ["GET", /^\/api\/announcement\/taxonomy$/, () => taxonomy],
  ["GET", /^\/api\/announcement\/list$/, (_, __, url) => list(url)],
  ["GET", /^\/api\/announcement\/(\d+)$/, ([id]) => find(id)],
  [
    "POST",
    /^\/api\/announcement$/,
    (_, body) => {
      const b = body as Partial<BulletinDetail>;
      if (!b.title?.trim()) fail(422, "title is required");
      if (!ORG_IDS.has(b.canonical_org ?? "")) fail(422, "unknown canonical_org");
      const created: BulletinDetail = {
        id: Math.max(...bulletins.map((x) => x.id)) + 1,
        external_id: `manual-${Date.now()}`,
        source: "manual",
        source_url: b.source_url ?? "https://announce.ntust.edu.tw/manual",
        title: b.title!,
        title_clean: b.title_clean ?? b.title!,
        summary: b.summary ?? null,
        canonical_org: b.canonical_org!,
        content_tags: (b.content_tags ?? []).filter((t) => TAG_IDS.has(t)),
        importance: b.importance ?? "normal",
        posted_at: new Date().toISOString(),
        is_deleted: false,
        body_clean: b.body_clean ?? null,
        body_md: b.body_md ?? null,
        raw_publisher: null,
      };
      bulletins = [created, ...bulletins];
      return created;
    },
  ],
  [
    "PATCH",
    /^\/api\/announcement\/(\d+)$/,
    ([id], body) => {
      const old = find(id);
      const patch = Object.fromEntries(Object.entries(body as object).filter(([, v]) => v !== undefined));
      if (patch.canonical_org != null && !ORG_IDS.has(patch.canonical_org)) fail(422, "unknown canonical_org");
      const next = { ...old, ...patch } as BulletinDetail;
      bulletins = bulletins.map((b) => (b.id === old.id ? next : b));
      return next;
    },
  ],
];

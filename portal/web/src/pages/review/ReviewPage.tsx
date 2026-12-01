// Course announcement review as an inbox (Q7, Q22, Q23): announcements with
// pending items on the left, the open one on the right. The open id and the
// list view live in the URL, so a reload or a refetch keeps both.

import { useEffect, useRef, useState } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Kbd } from "@/components/ui/kbd";
import { Skeleton } from "@/components/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { ErrorAlert } from "@/components/page";
import { CALENDAR_KEY, fetchCalendar, todayIso } from "@/lib/academic";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { CHANGES_KEY, defaultTerm } from "@/pages/course-changes";
import type { Change, Course } from "@/pages/course-changes/model";
import { KEY, statusOf, type AnnouncementPage } from "@/pages/course-announcements/model";
import { AnnouncementDetail, detailQuery } from "./AnnouncementDetail";
import { AnnouncementList, type ListEntry } from "./AnnouncementList";
import type { Inbox, InboxEntry } from "./types";

const BASE = "/course-announcements";
const NO_CHANGES: Change[] = [];

/** Typing in a field or a menu keeps its keys; the inbox shortcuts apply everywhere else. */
const typing = (t: EventTarget | null) =>
  t instanceof HTMLElement && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || !!t.closest("[role=menu],[role=dialog],[role=alertdialog]"));

export function ReviewPage() {
  const { id = null } = useParams();
  const [params, setParams] = useSearchParams();
  const view = params.get("view") === "all" ? "all" : "inbox";
  const page = Math.max(1, Number(params.get("page") ?? 1));
  const q = params.get("q") ?? "";
  const navigate = useNavigate();
  const qc = useQueryClient();

  const calendar = useQuery({ queryKey: CALENDAR_KEY, queryFn: fetchCalendar });
  const term = defaultTerm(calendar.data?.terms ?? [], todayIso())?.code ?? "";
  // An announcement opened from a link may belong to another term than the list.
  const opened = useQuery({ ...detailQuery(id ?? ""), enabled: id !== null });
  const openTerm = opened.data?.term ?? term;
  const review = useQuery({
    queryKey: [KEY, term, "inbox"],
    queryFn: () => api<Inbox>(`/api/course-announcements/terms/${term}/inbox`),
    enabled: term !== "",
    placeholderData: keepPreviousData,
  });
  const all = useQuery({
    queryKey: [KEY, term, "announcements", q, "all", page],
    queryFn: () =>
      api<AnnouncementPage>(`/api/course-announcements/terms/${term}/announcements?q=${encodeURIComponent(q)}&extraction=all&page=${page}`),
    enabled: term !== "" && view === "all",
    placeholderData: keepPreviousData,
  });
  const courses = useQuery({
    queryKey: [CHANGES_KEY, openTerm, "courses"],
    queryFn: () => api<{ courses: Course[] }>(`/api/course-changes/terms/${openTerm}/courses`),
    enabled: openTerm !== "",
  });
  const changes = useQuery({
    queryKey: [CHANGES_KEY, openTerm, "changes"],
    queryFn: () => api<{ changes: Change[] }>(`/api/course-changes/terms/${openTerm}/changes`),
    enabled: openTerm !== "",
  });
  const courseMap = new Map((courses.data?.courses ?? []).map((c) => [c.course_no, c]));

  // The open announcement stays in the inbox, marked reviewed, until another one opens.
  const lastOpen = useRef<ListEntry | null>(null);
  const inbox: ListEntry[] = (review.data?.announcements ?? []).map((e) => ({
    id: e.id,
    subject: e.subject,
    posted_at: e.posted_at,
    codes: e.course_codes,
    badge: [`${e.pending} pending`, "warning"],
    flags: flagsOf(e),
  }));
  const openInInbox = inbox.find((e) => e.id === id);
  if (openInInbox) lastOpen.current = openInInbox;
  else if (id && lastOpen.current?.id === id) {
    inbox.push({ ...lastOpen.current, badge: ["Reviewed", "success"] });
    inbox.sort((a, b) => b.posted_at.localeCompare(a.posted_at));
  }
  const listed: ListEntry[] =
    view === "inbox"
      ? inbox
      : (all.data?.announcements ?? []).map((a) => ({ id: a.id, subject: a.subject, posted_at: a.posted_at, codes: a.course_codes, badge: statusOf(a) }));

  const search = params.toString() ? `?${params.toString()}` : "";
  const index = listed.findIndex((e) => e.id === id);
  // Set when a key or Done opens the next one, so its heading takes the focus the old detail held.
  const focusDetail = useRef(false);
  const open = (next: string | null, focus = false) => {
    focusDetail.current = focus;
    navigate(`${next ? `${BASE}/${encodeURIComponent(next)}` : BASE}${search}`);
  };
  const step = (by: number) => {
    const next = listed[index < 0 ? 0 : index + by];
    if (!next) return;
    open(next.id, document.activeElement === document.body || !!document.activeElement?.closest("article"));
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (typing(e.target) || e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.key === "j") step(1);
      else if (e.key === "k") step(-1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const refresh = () =>
    Promise.all([qc.invalidateQueries({ queryKey: [KEY] }), qc.invalidateQueries({ queryKey: [CHANGES_KEY, openTerm] })]);
  // Done moves to the entry after the open one, read before the refetch drops it.
  const afterDone = () => {
    const next = listed[index + 1] ?? listed[index - 1];
    open(next && next.id !== id ? next.id : null, true);
  };

  const setView = (v: string) => v && setParams(v === "all" ? { view: "all" } : {});
  const error = calendar.error ?? review.error ?? courses.error ?? changes.error ?? all.error;
  const pages = all.data ? Math.max(1, Math.ceil(all.data.counts.all / all.data.per_page)) : 1;

  return (
    <div className="grid min-h-0 flex-1 md:h-[calc(100dvh-3.5rem)] md:grid-cols-[minmax(280px,360px)_1fr]">
      <h1 className="sr-only">Course announcements</h1>
      <p aria-live="polite" className="sr-only">
        {index >= 0 && `${listed[index].subject}, ${index + 1} of ${listed.length}`}
      </p>
      <section
        aria-label="Announcements"
        className={cn("flex min-h-0 flex-col border-r md:overflow-y-auto", id && "max-md:hidden")}
      >
        <div className="sticky top-0 z-[1] flex flex-col gap-2 border-b bg-background p-3">
          <div className="flex items-center gap-2">
            <ToggleGroup type="single" variant="outline" size="sm" value={view} onValueChange={setView} aria-label="List">
              <ToggleGroupItem value="inbox">Inbox{review.data && ` (${review.data.announcements.length})`}</ToggleGroupItem>
              <ToggleGroupItem value="all">All</ToggleGroupItem>
            </ToggleGroup>
            <span className="ml-auto hidden items-center gap-1 text-xs text-muted-foreground md:flex" aria-hidden="true">
              <Kbd>j</Kbd>
              <Kbd>k</Kbd>
            </span>
          </div>
          {view === "all" && <SearchBox value={q} onChange={(v) => setParams(v ? { view: "all", q: v } : { view: "all" })} />}
        </div>
        {error && <ErrorAlert className="m-3">{errorText(error)}</ErrorAlert>}
        {(view === "inbox" ? review.isPending : all.isPending) ? (
          <Skeleton className="m-3 h-48" />
        ) : (
          <AnnouncementList label={view === "inbox" ? "Announcements to review" : "All announcements"} entries={listed} selected={id} onSelect={open} />
        )}
        {view === "all" && pages > 1 && (
          <nav aria-label="Pages" className="flex items-center justify-between gap-2 p-3 text-sm">
            <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setParams({ view: "all", ...(q && { q }), page: String(page - 1) })}>
              Previous
            </Button>
            <span className="text-muted-foreground">
              Page {page} of {pages}
            </span>
            <Button variant="outline" size="sm" disabled={page >= pages} onClick={() => setParams({ view: "all", ...(q && { q }), page: String(page + 1) })}>
              Next
            </Button>
          </nav>
        )}
      </section>

      <section aria-label="Announcement" className={cn("min-h-0 min-w-0 md:overflow-y-auto", !id && "max-md:hidden")}>
        {id && (
          <Link to={`${BASE}${search}`} className="flex items-center gap-1 px-4 pt-4 text-sm text-link md:hidden">
            <ArrowLeft className="size-4" />
            Announcements
          </Link>
        )}
        {id && openTerm ? (
          <AnnouncementDetail
            key={id}
            id={id}
            term={openTerm}
            courses={courseMap}
            changes={changes.data?.changes ?? NO_CHANGES}
            focusOnMount={focusDetail.current}
            onChanged={refresh}
            onDone={afterDone}
          />
        ) : (
          !listed.length && <p className="p-6 text-sm text-muted-foreground">Nothing to review</p>
        )}
      </section>
    </div>
  );
}

/** Why an entry needs more than one press: removals, items held by a check, and items waiting on a choice. */
function flagsOf(e: InboxEntry): string[] {
  return [
    e.removals > 0 && `${e.removals} removal${e.removals === 1 ? "" : "s"}`,
    e.held > 0 && `${e.held} held`,
    e.choices > 0 && `${e.choices} to choose`,
  ].filter((f): f is string => !!f);
}

function SearchBox({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const [text, setText] = useState(value);
  useEffect(() => {
    if (text === value) return;
    const t = setTimeout(() => onChange(text), 250);
    return () => clearTimeout(t);
  });
  return <Input type="search" aria-label="Search announcements" placeholder="Subject or course" value={text} onChange={(e) => setText(e.target.value)} />;
}

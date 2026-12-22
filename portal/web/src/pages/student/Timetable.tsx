// This week's classes for one user: the term's course meetings on a
// weekday-by-period grid, with the dates the user skipped or the school
// cancelled struck through and the school's coming room changes, online
// classes and assessments tagged.

import { todayIso } from "@/lib/academic";
import { cn } from "@/lib/cn";
import { monthDay } from "@/lib/format";
import type { Kind } from "@/pages/course-changes/model";

type CourseChange = {
  course_no: string;
  kind: Kind;
  mode: "day" | "range";
  periods: string[] | null;
  room: string | null;
  start_time: string | null;
  end_time: string | null;
  note_zh: string | null;
  note_en: string | null;
  /** The days from `week_start` on it reaches: in the term, not a holiday, on the course's meetings. */
  class_days: string[];
};

/** A week of classes: the term's courses and the changes that reach them. */
export type Week = {
  term: string | null;
  week_start: string;
  courses: {
    id: number;
    course_no: string | null;
    name: string;
    classroom: string | null;
    schedule: { day?: number; periods?: string[] }[];
    skipped: string[];
  }[];
  changes: CourseChange[];
};

// NTUST periods and their start times, as in server/config.py
// `course_period_start_times`.
const PERIODS: [string, string][] = [
  ["1", "08:10"],
  ["2", "09:10"],
  ["3", "10:20"],
  ["4", "11:20"],
  ["5", "12:20"],
  ["6", "13:20"],
  ["7", "14:20"],
  ["8", "15:30"],
  ["9", "16:30"],
  ["10", "17:30"],
  ["A", "18:25"],
  ["B", "19:20"],
  ["C", "20:15"],
  ["D", "21:10"],
];
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

type Block = {
  name: string;
  code: string;
  room: string;
  day: number;
  from: number;
  to: number;
  cancelled: boolean;
  tags: string[];
};

export function isoDate(start: string, offset: number): string {
  const d = new Date(`${start}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + offset);
  return d.toISOString().slice(0, 10);
}

function isoDay(date: string): number {
  return new Date(`${date}T00:00:00Z`).getUTCDay() || 7;
}

/** The first coming change that reaches this meeting: a class day of the change on its weekday, in one of its periods.
 * On a day with several, a cancellation wins, since the class does not meet. */
function changeFor(
  block: Pick<Block, "code" | "day" | "from" | "to">,
  changes: CourseChange[],
): { label: string; date: string } | null {
  const periods = PERIODS.slice(block.from, block.to + 1).map(([id]) => id);
  let best: { date: string; c: CourseChange } | null = null;
  for (const c of changes) {
    if (c.course_no !== block.code) continue;
    if (c.periods && !c.periods.some((p) => periods.includes(String(p)))) continue;
    const date = c.class_days.find((d) => isoDay(d) === block.day);
    if (!date || (best && (date > best.date || (date === best.date && best.c.kind === "cancelled")))) continue;
    if (!best || date < best.date || c.kind === "cancelled") best = { date, c };
  }
  if (!best) return null;
  const { c, date } = best;
  const what =
    c.kind === "cancelled" ? "Cancelled"
    : c.kind === "room" ? c.room ?? ""
    : c.kind === "start" ? `starts ${c.start_time ?? ""}`
    : c.kind === "end" ? `ends ${c.end_time ?? ""}`
    : c.kind === "online" ? "Online"
    : c.note_zh ?? c.note_en ?? "";
  const day = monthDay(`${date}T00:00:00Z`, true);
  return { label: `${c.mode === "range" ? `From ${day}` : day}: ${what}`, date };
}

/** Each meeting split into runs of consecutive periods. */
function blocks({ courses, changes, week_start: weekStart }: Week): Block[] {
  const places = changes.filter((c) => c.kind === "room" || c.kind === "online");
  const assessments = changes.filter((c) => c.kind === "assessment");
  const cancels = changes.filter((c) => c.kind === "cancelled");
  const out: Block[] = [];
  for (const c of courses) {
    const code = c.course_no ?? "";
    for (const entry of c.schedule) {
      const day = entry.day;
      if (typeof day !== "number" || day < 1 || day > 7 || !Array.isArray(entry.periods)) continue;
      const rows = [...new Set(entry.periods.map((p) => PERIODS.findIndex(([id]) => id === String(p))))]
        .filter((i) => i >= 0)
        .sort((a, b) => a - b);
      const date = isoDate(weekStart, day - 1);
      const skipped = c.skipped.includes(date);
      rows.forEach((row, i) => {
        // Period by period, since a change may cover only some of a meeting's periods.
        const one = { code, day, from: row, to: row };
        const cancelled = skipped || changeFor(one, cancels)?.date === date;
        const labels = [changeFor(one, assessments)?.label, changeFor(one, places)?.label];
        const tags = cancelled ? [] : labels.filter((label): label is string => Boolean(label));
        const last = out[out.length - 1];
        if (i > 0 && last.to === row - 1 && last.cancelled === cancelled && last.tags.join("\n") === tags.join("\n"))
          last.to = row;
        else out.push({ name: c.name, code, room: c.classroom ?? "", day, from: row, to: row, cancelled, tags });
      });
    }
  }
  return out;
}

export function Timetable({ user }: { user: Week }) {
  const weekStart = user.week_start;
  const all = blocks(user);
  // Weekdays and periods 1 to 10 always; a weekend day or evening period only when a class meets then.
  const dayCount = Math.max(5, ...all.map((b) => b.day));
  const periodCount = Math.max(10, ...all.map((b) => b.to + 1));
  const todayIndex = Math.round(
    (Date.parse(todayIso()) - Date.parse(weekStart)) /
      86_400_000,
  );
  const meetings = all.length;
  const cancelled = all.filter((b) => b.cancelled).map((b) => b.name);
  const moved = all.filter((b) => b.tags.length).map((b) => `${b.name} ${b.tags.join("; ")}`);
  // A meeting with tags gets rows tall enough to show them all, since a touch screen cannot hover.
  const tall = new Set(
    all
      .filter((b) => b.tags.length || b.cancelled)
      .flatMap((b) => Array.from({ length: b.to - b.from + 1 }, (_, i) => b.from + i)),
  );

  return (
    <div tabIndex={0} role="region" aria-label="Timetable" className="relative overflow-x-auto">
      <div
        role="img"
        aria-label={`Timetable for this week with ${meetings} class meetings${cancelled.length ? `; cancelled: ${[...new Set(cancelled)].join(", ")}` : ""}${moved.length ? `; changes: ${moved.join(", ")}` : ""}`}
        className="grid min-w-[820px] gap-[3px] phone:min-w-[560px] phone:[--tt-col:100px] phone:[--tt-head:32px]"
        style={{
          gridTemplateColumns: `var(--tt-head, 44px) repeat(${dayCount}, minmax(var(--tt-col, 150px), 1fr))`,
          gridTemplateRows: `22px ${PERIODS.slice(0, periodCount)
            .map((_, p) => (tall.has(p) ? "minmax(30px, auto)" : "30px"))
            .join(" ")}`,
        }}
      >
        {DAYS.slice(0, dayCount).map((d, i) => (
          <span
            key={d}
            className={cn("pl-1 text-xs", i === todayIndex ? "font-semibold text-ink" : "font-medium text-ink-3")}
            style={{ gridColumn: i + 2, gridRow: 1 }}
          >
            {d}
            {i === todayIndex && " · today"}
          </span>
        ))}
        {PERIODS.slice(0, periodCount).map(([id, time], p) => (
          <span
            key={id}
            className="flex items-center text-[10px] leading-tight tabular-nums text-ink-3"
            style={{ gridColumn: 1, gridRow: p + 2 }}
          >
            {id} · {time}
          </span>
        ))}
        {PERIODS.slice(0, periodCount).flatMap((_, p) =>
          DAYS.slice(0, dayCount).map((_, d) => (
            <span
              key={`${p}-${d}`}
              className={cn("rounded", d === todayIndex ? "bg-selected" : "bg-row-hover")}
              style={{ gridColumn: d + 2, gridRow: p + 2 }}
            />
          )),
        )}
        {all.map((b, i) => (
          <div
            key={i}
            className={cn(
              "z-[1] flex flex-col gap-px overflow-hidden rounded-md px-2 py-[5px]",
              b.cancelled
                ? "bg-surface text-dot-off shadow-[inset_0_0_0_1.5px_var(--color-line)]"
                : "bg-badge-info text-ink",
            )}
            style={{ gridColumn: b.day + 1, gridRow: `${b.from + 2} / span ${b.to - b.from + 1}` }}
            title={[b.name, b.room, b.cancelled ? "Cancelled" : b.tags.join("; ")].filter(Boolean).join(" · ")}
          >
            <span className={cn("shrink-0 truncate text-xs font-semibold", b.cancelled && "line-through")}>
              {b.name}
            </span>
            <span className={cn("font-mono text-[11px]", b.cancelled && "line-through")}>{b.room}</span>
            {b.cancelled && (
              <span className="mt-auto self-start rounded-full bg-badge-danger px-1.5 py-px text-[10px] font-semibold text-badge-danger-fg">
                Cancelled
              </span>
            )}
            {b.tags.length > 0 && (
              <div className="mt-auto flex max-w-full flex-col items-start gap-px">
                {b.tags.map((tag) => (
                  <span
                    key={tag}
                    className="max-w-full truncate rounded-full bg-surface px-1.5 py-px text-[10px] font-semibold text-badge-info-fg"
                  >
                    {tag}
                  </span>
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

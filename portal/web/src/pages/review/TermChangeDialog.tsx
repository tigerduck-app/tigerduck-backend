// The Course changes dialog with the review's term and holidays filled in. An announcement may be
// reviewed after the day it is about, so past days can be picked.

import type { ComponentProps } from "react";
import { useQuery } from "@tanstack/react-query";
import { CALENDAR_KEY, fetchCalendar, holidayNames, todayIso } from "@/lib/academic";
import { ChangeDialog } from "@/pages/course-changes/ChangeDialog";

export function TermChangeDialog({
  term,
  ...dialog
}: { term: string } & Omit<ComponentProps<typeof ChangeDialog>, "term" | "holidays" | "today" | "initDay" | "pastDays" | "onDelete">) {
  const calendar = useQuery({ queryKey: CALENDAR_KEY, queryFn: fetchCalendar });
  const row = calendar.data?.terms.find((t) => t.code === term);
  if (!row) return null;
  return <ChangeDialog {...dialog} term={row} holidays={holidayNames(calendar.data!.holidays)} today={todayIso()} initDay={null} pastDays />;
}

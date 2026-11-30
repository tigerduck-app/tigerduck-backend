// Overview: "is everything OK" (Q2), a status light per area that opens its
// detail, and daily active users from /api/users/stats.

import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ChevronRight } from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Dot, ErrorAlert, type DotTone } from "@/components/page";
import { api, errorText } from "@/lib/api";
import type { StatusPayload, UserStats } from "@/types/api";
import { usePendingCount } from "../shell/AppSidebar";
import { ActiveUsersChart } from "./ActiveUsersChart";

type Light = { title: string; tone: DotTone; value: string; line: string; to: string };

const pct = (n: number, of: number) => (of ? `${((n / of) * 100).toFixed(1)}%` : "0%");

function lights(status: Partial<StatusPayload> | undefined, stats: UserStats | undefined, pending: number | undefined): Light[] {
  const containers = status?.containers ?? [];
  const down = containers.filter((c) => c.state !== "running" || (c.health && c.health !== "healthy"));
  const accounts = stats?.accounts;
  const today = stats?.pushes.daily.at(-1);
  const failRate = today ? today.failed / Math.max(1, today.sent) : 0;
  return [
    {
      title: "Servers",
      tone: !status ? "off" : down.length ? "bad" : "ok",
      value: status ? `${containers.length - down.length} / ${containers.length}` : "—",
      line: down.length ? `Down: ${down.map((c) => c.name).join(", ")}` : "Containers running",
      to: "/stack",
    },
    {
      title: "Sync",
      tone: !accounts ? "off" : accounts.failing ? "warn" : "ok",
      value: accounts ? String(accounts.failing) : "—",
      line: accounts ? `failing · ${accounts.needs_sign_in} need sign-in` : "Accounts",
      to: "/analytics",
    },
    {
      title: "Push",
      tone: !today ? "off" : failRate > 0.01 ? "warn" : "ok",
      value: today ? pct(today.failed, today.sent) : "—",
      line: today ? `failed today · ${today.sent.toLocaleString("en-US")} sent` : "Deliveries",
      to: "/analytics",
    },
    {
      title: "Reviews",
      tone: pending === undefined ? "off" : pending ? "warn" : "ok",
      value: pending === undefined ? "—" : String(pending),
      line: "course changes waiting",
      to: "/course-announcements",
    },
  ];
}

export function OverviewPage() {
  const status = useQuery({ queryKey: ["status"], queryFn: () => api<Partial<StatusPayload>>("/api/status") });
  const stats = useQuery({ queryKey: ["user-stats"], queryFn: () => api<UserStats>("/api/users/stats") });
  const pending = usePendingCount();
  const error = status.error ?? stats.error;
  return (
    <div className="@container/main flex flex-1 flex-col gap-4 p-4 md:gap-6 md:p-6">
      {error && <ErrorAlert>{errorText(error)}</ErrorAlert>}
      <ul aria-label="Status" className="grid grid-cols-1 gap-4 @xl/main:grid-cols-2 @5xl/main:grid-cols-4">
        {lights(status.data, stats.data, pending).map((l) => (
          <li key={l.title}>
            <Link to={l.to} className="group block rounded-xl focus-visible:outline-2">
              <Card className="h-full transition-colors group-hover:bg-accent/40">
                <CardHeader className="flex-row items-center gap-2 pb-0">
                  <Dot tone={l.tone} />
                  <CardDescription className="flex-1">{l.title}</CardDescription>
                  <ChevronRight aria-hidden="true" className="size-4 text-muted-foreground" />
                </CardHeader>
                <CardContent className="pt-2">
                  <p className="text-3xl font-semibold tabular-nums">{l.value}</p>
                  <p className="mt-1 text-sm text-muted-foreground">{l.line}</p>
                  <span className="sr-only">{`, ${l.tone === "ok" ? "OK" : l.tone === "off" ? "loading" : "needs attention"}`}</span>
                </CardContent>
              </Card>
            </Link>
          </li>
        ))}
      </ul>
      {stats.data ? (
        <ActiveUsersChart daily={stats.data.active.daily} />
      ) : (
        <Skeleton className="h-[340px] w-full rounded-xl" />
      )}
    </div>
  );
}

// Variant A of the portal UI spike: the shadcn sidebar shell around three new
// screens; every other entry renders the existing page inside the shell.

import type { ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { TooltipProvider } from "@/components/ui/tooltip";
import { BackupPage } from "@/pages/backup";
import { CourseChangesPage } from "@/pages/course-changes";
import { CustomPushPage } from "@/pages/custom-push";
import { DeregisterPage } from "@/pages/deregister";
import { LinksPage } from "@/pages/links";
import { ListDetailPage, ListsPage } from "@/pages/lists";
import { LogsPage } from "@/pages/logs";
import { SemesterDatesPage } from "@/pages/semester-dates";
import { StackPage } from "@/pages/stack";
import { StatusPage } from "@/pages/status";
import { TlsPinsPage } from "@/pages/tls-pins";
import { UserDetailPage } from "@/pages/user-detail";
import { DevicesPage } from "./devices/DevicesPage";
import { OverviewPage } from "./overview/OverviewPage";
import { ReviewPage } from "./review/ReviewPage";
import { AppSidebar } from "./shell/AppSidebar";
import { SiteHeader } from "./shell/SiteHeader";

/** An existing page, inside the container its `phone:` and `tablet:` variants measure. */
function Legacy({ children }: { children: ReactNode }) {
  return (
    <div className="@container/app flex-1 bg-ground text-sm leading-[1.45] text-ink">
      <div className="mx-auto flex w-full max-w-[1440px] flex-col gap-6 px-4 pt-6 pb-12 md:px-8">{children}</div>
    </div>
  );
}

function Placeholder({ title, line }: { title: string; line: string }) {
  return (
    <div className="flex flex-1 flex-col items-start gap-1 p-6">
      <h2 className="text-lg font-semibold">{title}</h2>
      <p className="text-sm text-muted-foreground">{line}</p>
    </div>
  );
}

const legacy = (page: ReactNode) => <Legacy>{page}</Legacy>;

export function SpikeApp() {
  return (
    <TooltipProvider delayDuration={300}>
      <SidebarProvider>
        <AppSidebar />
        <SidebarInset className="min-w-0">
          <SiteHeader />
          <Routes>
            <Route index element={<OverviewPage />} />
            <Route path="devices" element={<DevicesPage />} />
            <Route path="course-announcements/:id?" element={<ReviewPage />} />
            <Route path="analytics" element={legacy(<StatusPage />)} />
            <Route path="users/:id" element={legacy(<UserDetailPage />)} />
            <Route path="student" element={<Placeholder title="Student search" line="One page per student id replaces /users/:id and /inspect (Q19)." />} />
            <Route path="course-changes" element={legacy(<CourseChangesPage />)} />
            <Route path="semester-dates" element={legacy(<SemesterDatesPage />)} />
            <Route path="custom-push" element={legacy(<CustomPushPage />)} />
            <Route path="lists" element={legacy(<ListsPage />)} />
            <Route path="lists/:id" element={legacy(<ListDetailPage />)} />
            <Route path="home-greeting" element={<Placeholder title="Home greeting" line="Not part of the spike." />} />
            <Route path="app-icon" element={<Placeholder title="App icon" line="Not part of the spike." />} />
            <Route path="backup" element={legacy(<BackupPage />)} />
            <Route path="logs" element={legacy(<LogsPage />)} />
            <Route path="tls-pins" element={legacy(<TlsPinsPage />)} />
            <Route path="deregister" element={legacy(<DeregisterPage />)} />
            <Route path="stack" element={legacy(<StackPage />)} />
            <Route path="links" element={legacy(<LinksPage />)} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </SidebarInset>
      </SidebarProvider>
    </TooltipProvider>
  );
}

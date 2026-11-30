// The portal: the shadcn sidebar shell (PORTAL-REQUIREMENTS.md Q12, Q55)
// around every page. Pages that move into a group unchanged render inside
// PageFrame; the split views fill the column themselves.

import type { ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ActivityPage } from "@/pages/analytics/ActivityPage";
import { PushPage } from "@/pages/analytics/PushPage";
import { SyncPage } from "@/pages/analytics/SyncPage";
import { VersionsPage } from "@/pages/analytics/VersionsPage";
import { AnnouncementPage } from "@/pages/announcement";
import { AuditPage } from "@/pages/audit/AuditPage";
import { BackupPage } from "@/pages/backup/BackupPage";
import { CourseChangesPage } from "@/pages/course-changes";
import { CrashesPage } from "@/pages/crashes/CrashesPage";
import { CustomPushPage } from "@/pages/custom-push";
import { DeregisterPage } from "@/pages/deregister";
import { DevicePage } from "@/pages/device/DevicePage";
import { DevicesPage } from "@/pages/devices/DevicesPage";
import { HomePage } from "@/pages/home/HomePage";
import { LinksPage } from "@/pages/links";
import { ListDetailPage, ListsPage } from "@/pages/lists";
import { LogsPage } from "@/pages/logs/LogsPage";
import { MoodlePage } from "@/pages/moodle";
import { OverviewPage } from "@/pages/overview/OverviewPage";
import { ReviewPage } from "@/pages/review/ReviewPage";
import { SemesterDatesPage } from "@/pages/semester-dates";
import { StackPage } from "@/pages/stack";
import { StudentPage } from "@/pages/student/StudentPage";
import { StudentsPage } from "@/pages/students/StudentsPage";
import { TlsPinsPage } from "@/pages/tls-pins";
import { AppSidebar } from "@/shell/AppSidebar";
import { PageFrame } from "@/shell/Page";
import { SiteHeader } from "@/shell/SiteHeader";

const framed = (page: ReactNode) => <PageFrame>{page}</PageFrame>;

export function App() {
  return (
    <TooltipProvider delayDuration={300}>
      <SidebarProvider>
        <AppSidebar />
        <SidebarInset className="min-w-0">
          <a
            href="#main"
            className="sr-only z-50 rounded-md bg-surface px-3 py-2 focus:not-sr-only focus:absolute focus:top-2 focus:left-2"
            onClick={(e) => {
              e.preventDefault();
              document.getElementById("main")?.focus();
            }}
          >
            Skip to content
          </a>
          <SiteHeader />
          <main id="main" tabIndex={-1} className="flex min-w-0 flex-1 flex-col outline-none">
            <Routes>
              <Route index element={<OverviewPage />} />

              <Route path="analytics" element={<Navigate to="/analytics/versions" replace />} />
              <Route path="analytics/versions" element={<VersionsPage />} />
              <Route path="analytics/activity" element={<ActivityPage />} />
              <Route path="analytics/push" element={<PushPage />} />
              <Route path="analytics/sync" element={<SyncPage />} />

              <Route path="students" element={<StudentsPage />} />
              <Route path="students/:id/*" element={<StudentPage />} />
              <Route path="devices" element={<DevicesPage />} />
              <Route path="devices/:id" element={<DevicePage />} />
              <Route path="crashes" element={<CrashesPage />} />
              <Route path="logs" element={<LogsPage />} />
              <Route path="audit" element={<AuditPage />} />

              <Route path="course-announcements/:id?" element={<ReviewPage />} />
              <Route path="course-changes" element={framed(<CourseChangesPage />)} />
              <Route path="semester-dates" element={framed(<SemesterDatesPage />)} />
              <Route path="bulletins" element={framed(<AnnouncementPage />)} />
              <Route path="custom-push" element={framed(<CustomPushPage />)} />
              <Route path="lists" element={framed(<ListsPage />)} />
              <Route path="lists/:id" element={framed(<ListDetailPage />)} />
              <Route path="home" element={<HomePage />} />

              <Route path="moodle" element={framed(<MoodlePage />)} />
              <Route path="stack" element={framed(<StackPage />)} />
              <Route path="backup" element={<BackupPage />} />
              <Route path="tls-pins" element={framed(<TlsPinsPage />)} />
              <Route path="links" element={framed(<LinksPage />)} />
              <Route path="deregister" element={framed(<DeregisterPage />)} />

              {/* Old addresses: one student page replaces both (Q19). */}
              <Route path="users/*" element={<Navigate to="/students" replace />} />
              <Route path="inspect" element={<Navigate to="/students" replace />} />
              <Route path="announcement" element={<Navigate to="/bulletins" replace />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </main>
        </SidebarInset>
      </SidebarProvider>
    </TooltipProvider>
  );
}

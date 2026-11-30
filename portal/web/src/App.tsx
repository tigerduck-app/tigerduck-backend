// The portal: the shadcn sidebar shell (docs/portal/PORTAL-REQUIREMENTS.md Q12, Q55)
// around every page. Pages that move into a group unchanged render inside
// PageFrame; the split views fill the column themselves.

import type { ReactNode } from "react";
import { Navigate, Route, Routes, useParams } from "react-router-dom";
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
import { CourseAnnouncementsPage as LegacyCourseAnnouncementsPage } from "@/pages/course-announcements";
import { DevicesPage as LegacyDevicesPage } from "@/pages/devices";
import { LogsPage as LegacyLogsPage } from "@/pages/logs";
import { DataInspectionPage } from "@/pages/moodle/Inspection";
import { StatusPage } from "@/pages/status";
import { UserDetailPage } from "@/pages/user-detail";
import { live } from "@/shell/live";
import { AppSidebar } from "@/shell/AppSidebar";
import { PageFrame } from "@/shell/Page";
import { SiteHeader } from "@/shell/SiteHeader";

const framed = (page: ReactNode) => <PageFrame>{page}</PageFrame>;

/** Until the student page ships, a Students row opens the user page it replaces. */
function LegacyStudent() {
  const { id = "" } = useParams();
  return <Navigate to={`/users/${encodeURIComponent(id)}`} replace />;
}

export function App() {
  return (
    <TooltipProvider delayDuration={300}>
      <SidebarProvider>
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
        <AppSidebar />
        <SidebarInset className="min-w-0">
          <SiteHeader />
          <main id="main" tabIndex={-1} className="flex min-w-0 flex-1 flex-col outline-none">
            <Routes>
              <Route index element={live("overview") ? <OverviewPage /> : framed(<StatusPage />)} />

              <Route path="analytics" element={<Navigate to="/analytics/versions" replace />} />
              <Route path="analytics/versions" element={live("versions") ? <VersionsPage /> : <Navigate to="/" replace />} />
              <Route path="analytics/activity" element={<ActivityPage />} />
              <Route path="analytics/push" element={<PushPage />} />
              <Route path="analytics/sync" element={<SyncPage />} />

              <Route path="students" element={live("students") ? <StudentsPage /> : <Navigate to="/" replace />} />
              <Route path="students/:id/*" element={live("phase2") ? <StudentPage /> : <LegacyStudent />} />
              <Route path="devices" element={live("devices") ? <DevicesPage /> : framed(<LegacyDevicesPage />)} />
              <Route path="devices/:id" element={live("phase2") ? <DevicePage /> : <Navigate to="/devices" replace />} />
              <Route path="crashes" element={live("phase2") ? <CrashesPage /> : <Navigate to="/" replace />} />
              <Route path="logs" element={live("phase2") ? <LogsPage /> : framed(<LegacyLogsPage />)} />
              <Route path="audit" element={live("phase2") ? <AuditPage /> : <Navigate to="/" replace />} />

              <Route
                path="course-announcements/:id?"
                element={live("review") ? <ReviewPage /> : framed(<LegacyCourseAnnouncementsPage />)}
              />
              <Route path="course-changes" element={framed(<CourseChangesPage />)} />
              <Route path="semester-dates" element={framed(<SemesterDatesPage />)} />
              <Route path="bulletins" element={framed(<AnnouncementPage />)} />
              <Route path="custom-push" element={framed(<CustomPushPage />)} />
              <Route path="lists" element={framed(<ListsPage />)} />
              <Route path="lists/:id" element={framed(<ListDetailPage />)} />
              <Route path="home" element={live("phase2") ? <HomePage /> : <Navigate to="/" replace />} />

              <Route path="moodle" element={framed(<MoodlePage />)} />
              <Route path="stack" element={framed(<StackPage />)} />
              <Route path="backup" element={<BackupPage />} />
              <Route path="tls-pins" element={framed(<TlsPinsPage />)} />
              <Route path="links" element={framed(<LinksPage />)} />
              <Route path="deregister" element={framed(<DeregisterPage />)} />

              {/* Old addresses: one student page replaces both (Q19), in phase 2. */}
              <Route path="users/:id" element={live("phase2") ? <Navigate to="/students" replace /> : framed(<UserDetailPage />)} />
              <Route path="inspect" element={live("phase2") ? <Navigate to="/students" replace /> : framed(<DataInspectionPage />)} />
              <Route path="announcement" element={<Navigate to="/bulletins" replace />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </main>
        </SidebarInset>
      </SidebarProvider>
    </TooltipProvider>
  );
}

// The portal: the shadcn sidebar shell (docs/portal/PORTAL-REQUIREMENTS.md Q12, Q55)
// around every page. Pages that move into a group unchanged render inside
// PageFrame; the split views fill the column themselves.

import { lazy, Suspense, type ComponentType, type ReactNode } from "react";
import { Navigate, Route, Routes, useLocation, useParams } from "react-router-dom";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { TooltipProvider } from "@/components/ui/tooltip";
import { live } from "@/shell/live";
import { AppSidebar } from "@/shell/AppSidebar";
import { PageBoundary } from "@/shell/PageBoundary";
import { PageFrame } from "@/shell/Page";
import { SiteHeader } from "@/shell/SiteHeader";

// Each page loads with its route, so the libraries it alone uses load with it.
const page = <K extends string>(load: () => Promise<Record<K, ComponentType>>, name: K) =>
  lazy(() => load().then((module) => ({ default: module[name] })));

const ActivityPage = page(() => import("@/pages/analytics/ActivityPage"), "ActivityPage");
const PushPage = page(() => import("@/pages/analytics/PushPage"), "PushPage");
const SyncPage = page(() => import("@/pages/analytics/SyncPage"), "SyncPage");
const VersionsPage = page(() => import("@/pages/analytics/VersionsPage"), "VersionsPage");
const AnnouncementPage = page(() => import("@/pages/announcement"), "AnnouncementPage");
const AuditPage = page(() => import("@/pages/audit/AuditPage"), "AuditPage");
const BackupPage = page(() => import("@/pages/backup/BackupPage"), "BackupPage");
const CourseChangesPage = page(() => import("@/pages/course-changes"), "CourseChangesPage");
const CrashesPage = page(() => import("@/pages/crashes/CrashesPage"), "CrashesPage");
const CustomPushPage = page(() => import("@/pages/custom-push"), "CustomPushPage");
const DeregisterPage = page(() => import("@/pages/deregister"), "DeregisterPage");
const DevicePage = page(() => import("@/pages/device/DevicePage"), "DevicePage");
const DevicesPage = page(() => import("@/pages/devices/DevicesPage"), "DevicesPage");
const HomePage = page(() => import("@/pages/home/HomePage"), "HomePage");
const LinksPage = page(() => import("@/pages/links"), "LinksPage");
const LogsPage = page(() => import("@/pages/logs/LogsPage"), "LogsPage");
const MoodlePage = page(() => import("@/pages/moodle"), "MoodlePage");
const OverviewPage = page(() => import("@/pages/overview/OverviewPage"), "OverviewPage");
const ReviewPage = page(() => import("@/pages/review/ReviewPage"), "ReviewPage");
const SemesterDatesPage = page(() => import("@/pages/semester-dates"), "SemesterDatesPage");
const StackPage = page(() => import("@/pages/stack"), "StackPage");
const StudentPage = page(() => import("@/pages/student/StudentPage"), "StudentPage");
const StudentsPage = page(() => import("@/pages/students/StudentsPage"), "StudentsPage");
const TlsPinsPage = page(() => import("@/pages/tls-pins"), "TlsPinsPage");
const LegacyCourseAnnouncementsPage = page(() => import("@/pages/course-announcements"), "CourseAnnouncementsPage");
const LegacyDevicesPage = page(() => import("@/pages/devices"), "DevicesPage");
const LegacyLogsPage = page(() => import("@/pages/logs"), "LogsPage");
const DataInspectionPage = page(() => import("@/pages/moodle/Inspection"), "DataInspectionPage");
const StatusPage = page(() => import("@/pages/status"), "StatusPage");
const UserDetailPage = page(() => import("@/pages/user-detail"), "UserDetailPage");
const ListDetailPage = page(() => import("@/pages/lists"), "ListDetailPage");
const ListsPage = page(() => import("@/pages/lists"), "ListsPage");

const framed = (content: ReactNode) => <PageFrame>{content}</PageFrame>;

/** Until the student page ships, a Students row opens the user page it replaces. */
function LegacyStudent() {
  const { id = "" } = useParams();
  return <Navigate to={`/users/${encodeURIComponent(id)}`} replace />;
}

export function App() {
  const { pathname } = useLocation();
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
            <PageBoundary pathname={pathname}>
              <Suspense fallback={null}>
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
              </Suspense>
            </PageBoundary>
          </main>
        </SidebarInset>
      </SidebarProvider>
    </TooltipProvider>
  );
}

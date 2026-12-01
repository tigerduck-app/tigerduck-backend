// The portal's navigation: the groups of docs/portal/PORTAL-REQUIREMENTS.md Q55, with the daily pages above them.

import {
  Activity,
  Bell,
  Bug,
  Calendar,
  CalendarClock,
  ChartColumn,
  ChartLine,
  FileText,
  HardDrive,
  Home,
  Layers,
  Link,
  List,
  Lock,
  Megaphone,
  Newspaper,
  RefreshCw,
  ScrollText,
  Search,
  Send,
  Server,
  Smartphone,
  UserMinus,
  Users,
  type LucideIcon,
} from "lucide-react";

import { useEnv } from "@/hooks/use-env";
import { live, type Feature } from "@/shell/live";

export type Phase = 1 | 2;
/** `feature`: shown once that page is live, or before then when `legacy` serves its route.
 *  `until`: shown only until that page is live. */
export type NavItem = {
  title: string;
  to: string;
  icon: LucideIcon;
  pendingBadge?: boolean;
  phase?: Phase;
  feature?: Feature;
  legacy?: boolean;
  until?: Feature;
};
export type NavGroup = { label: string | null; items: NavItem[] };

// Daily work first; each group runs from frequent to rare.
export const NAV: NavGroup[] = [
  {
    label: null,
    items: [
      { title: "Overview", to: "/", icon: Activity, phase: 1, feature: "overview", legacy: true },
      { title: "Course announcements", to: "/course-announcements", icon: Newspaper, pendingBadge: true, phase: 1, feature: "review", legacy: true },
      { title: "Students", to: "/students", icon: Users, phase: 1, feature: "students" },
      { title: "Devices", to: "/devices", icon: Smartphone, phase: 1, feature: "devices", legacy: true },
      { title: "App versions", to: "/analytics/versions", icon: ChartColumn, phase: 1, feature: "versions" },
    ],
  },
  {
    label: "Content",
    items: [
      { title: "Course changes", to: "/course-changes", icon: CalendarClock },
      { title: "Custom push", to: "/custom-push", icon: Send },
      { title: "Bulletins", to: "/bulletins", icon: Megaphone },
      { title: "Semester dates", to: "/semester-dates", icon: Calendar },
      { title: "Home", to: "/home", icon: Home, phase: 2, feature: "phase2" },
      { title: "Device lists", to: "/lists", icon: List },
    ],
  },
  {
    label: "Diagnostics",
    items: [
      { title: "Recent crashes", to: "/crashes", icon: Bug, phase: 2, feature: "phase2" },
      { title: "Logs", to: "/logs", icon: FileText, phase: 2, feature: "phase2", legacy: true },
      { title: "Audit log", to: "/audit", icon: ScrollText, phase: 2, feature: "phase2" },
      { title: "Data inspection", to: "/inspect", icon: Search, until: "phase2" },
    ],
  },
  {
    label: "Analytics",
    items: [
      { title: "Activity", to: "/analytics/activity", icon: ChartLine },
      { title: "Push", to: "/analytics/push", icon: Bell },
      { title: "Sync", to: "/analytics/sync", icon: RefreshCw },
    ],
  },
  {
    label: "Operations",
    items: [
      { title: "Moodle sync", to: "/moodle", icon: Layers },
      { title: "Stack", to: "/stack", icon: Server },
      { title: "Backup", to: "/backup", icon: HardDrive },
      { title: "TLS pins", to: "/tls-pins", icon: Lock },
      { title: "Links", to: "/links", icon: Link },
      { title: "Deregister", to: "/deregister", icon: UserMinus },
    ],
  },
];

/** Grafana's root URL from /api/env; undefined until it loads. */
export const useGrafanaUrl = () => useEnv().data?.grafana_url;

/** Whether production shows the item now (mock mode shows every redesigned page). */
export const navShown = (item: NavItem): boolean =>
  (!item.feature || item.legacy || live(item.feature)) && !(item.until && live(item.until));

const ITEMS = NAV.flatMap((g) => g.items.map((item) => ({ ...item, group: g.label })));

/** The nav entry a path belongs to, longest prefix first, so /lists/3 is Device lists. */
export function navItemOf(pathname: string): (NavItem & { group: string | null }) | undefined {
  return ITEMS.filter((i) => (i.to === "/" ? pathname === "/" : pathname === i.to || pathname.startsWith(`${i.to}/`))).sort(
    (a, b) => b.to.length - a.to.length,
  )[0];
}

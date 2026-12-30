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
  Flag,
  HardDrive,
  Home,
  Layers,
  Link,
  List,
  Lock,
  Megaphone,
  MessageSquareWarning,
  Newspaper,
  RefreshCw,
  ScrollText,
  Send,
  Server,
  Smartphone,
  UserMinus,
  Users,
  type LucideIcon,
} from "lucide-react";

import { useEnv } from "@/hooks/use-env";

export type NavItem = {
  title: string;
  to: string;
  icon: LucideIcon;
  pendingBadge?: boolean;
};
export type NavGroup = { label: string | null; items: NavItem[] };

// Daily work first; each group runs from frequent to rare.
export const NAV: NavGroup[] = [
  {
    label: null,
    items: [
      { title: "Overview", to: "/", icon: Activity },
      { title: "Course announcements", to: "/course-announcements", icon: Newspaper, pendingBadge: true },
      { title: "Students", to: "/students", icon: Users },
      { title: "Devices", to: "/devices", icon: Smartphone },
      { title: "App versions", to: "/analytics/versions", icon: ChartColumn },
    ],
  },
  {
    label: "Content",
    items: [
      { title: "Course changes", to: "/course-changes", icon: CalendarClock },
      { title: "Custom push", to: "/custom-push", icon: Send },
      { title: "Bulletins", to: "/bulletins", icon: Megaphone },
      { title: "Semester dates", to: "/semester-dates", icon: Calendar },
      { title: "Home", to: "/home", icon: Home },
      { title: "Device lists", to: "/lists", icon: List },
      { title: "Pen pal reports", to: "/pen-pal-reports", icon: MessageSquareWarning },
    ],
  },
  {
    label: "Diagnostics",
    items: [
      { title: "Recent crashes", to: "/crashes", icon: Bug },
      { title: "Logs", to: "/logs", icon: FileText },
      { title: "Audit log", to: "/audit", icon: ScrollText },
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
      { title: "Feature flags", to: "/feature-flags", icon: Flag },
      { title: "Links", to: "/links", icon: Link },
      { title: "Deregister", to: "/deregister", icon: UserMinus },
    ],
  },
];

/** Grafana's root URL from /api/env; undefined until it loads. */
export const useGrafanaUrl = () => useEnv().data?.grafana_url;

const ITEMS = NAV.flatMap((g) => g.items.map((item) => ({ ...item, group: g.label })));

/** The nav entry a path belongs to, longest prefix first, so /lists/3 is Device lists. */
export function navItemOf(pathname: string): (NavItem & { group: string | null }) | undefined {
  return ITEMS.filter((i) => (i.to === "/" ? pathname === "/" : pathname === i.to || pathname.startsWith(`${i.to}/`))).sort(
    (a, b) => b.to.length - a.to.length,
  )[0];
}

// The portal's navigation in the groups of PORTAL-REQUIREMENTS.md Q3 and Q6.

import {
  Activity,
  Calendar,
  CalendarClock,
  ChartLine,
  FileText,
  HardDrive,
  Home,
  Image,
  Link,
  List,
  Lock,
  Newspaper,
  Search,
  Send,
  Server,
  Smartphone,
  UserMinus,
  type LucideIcon,
} from "lucide-react";

export type NavItem = { title: string; to: string; icon: LucideIcon; pendingBadge?: boolean };
export type NavGroup = { label: string | null; items: NavItem[] };

export const NAV: NavGroup[] = [
  {
    label: null,
    items: [
      { title: "Overview", to: "/", icon: Activity },
      { title: "Analytics", to: "/analytics", icon: ChartLine },
    ],
  },
  {
    label: "Diagnostics",
    items: [
      { title: "Student search", to: "/student", icon: Search },
      { title: "Devices", to: "/devices", icon: Smartphone },
    ],
  },
  {
    label: "Content",
    items: [
      { title: "Course announcements", to: "/course-announcements", icon: Newspaper, pendingBadge: true },
      { title: "Course changes", to: "/course-changes", icon: CalendarClock },
      { title: "Semester dates", to: "/semester-dates", icon: Calendar },
      { title: "Custom push", to: "/custom-push", icon: Send },
      { title: "Device lists", to: "/lists", icon: List },
      { title: "Home greeting", to: "/home-greeting", icon: Home },
      { title: "App icon", to: "/app-icon", icon: Image },
    ],
  },
  {
    label: "Operations",
    items: [
      { title: "Backup", to: "/backup", icon: HardDrive },
      { title: "Logs", to: "/logs", icon: FileText },
      { title: "TLS pins", to: "/tls-pins", icon: Lock },
      { title: "Deregister", to: "/deregister", icon: UserMinus },
      { title: "Stack", to: "/stack", icon: Server },
      { title: "Links", to: "/links", icon: Link },
    ],
  },
];

// shortcut: a placeholder host, since the portal has no Grafana URL setting yet; read it from /api/env once one exists.
export const GRAFANA_URL = "https://grafana.example.invalid/";

const ITEMS = NAV.flatMap((g) => g.items);

/** The nav entry a path belongs to, longest prefix first, so /lists/3 is Device lists. */
export function navItemOf(pathname: string): NavItem | undefined {
  return ITEMS.filter((i) => (i.to === "/" ? pathname === "/" : pathname === i.to || pathname.startsWith(`${i.to}/`)))
    .sort((a, b) => b.to.length - a.to.length)[0];
}

import { NavLink, useLocation } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ChartNoAxesCombined, ExternalLink, LogOut } from "lucide-react";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuBadge,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  useSidebar,
} from "@/components/ui/sidebar";
import { AppIcon } from "@/components/app-icon";
import { useEnv } from "@/hooks/use-env";
import { api } from "@/lib/api";
import { HOME_KEY } from "@/pages/home/format";
import type { AppHome } from "@/pages/home/types";
import type { BackendVersion } from "@/types/api";
import { live, MOCK } from "./live";
import { NAV, navItemOf, navShown, type NavItem } from "./nav";

/** The Course announcements badge; the review screen invalidates this key after each decision. */
export const PENDING_KEY = ["course-announcements", "pending"];

export function usePendingCount() {
  return useQuery({
    queryKey: PENDING_KEY,
    queryFn: () => api<{ pending: number }>("/api/course-announcements/pending"),
    refetchInterval: 60_000,
  }).data?.pending;
}

/** The icon the apps show on their Default option: the first of the backend's order. */
function useDefaultIcon() {
  // The Home page and its endpoint come with phase 2.
  const home = useQuery({
    queryKey: HOME_KEY,
    queryFn: () => api<AppHome>("/api/app-home"),
    staleTime: 60_000,
    enabled: live("phase2"),
  });
  return home.data?.icon_order[0] ?? "TigerDuck";
}

export function AppSidebar() {
  const env = useEnv().data;
  const version = useQuery({
    queryKey: ["version"],
    queryFn: () => api<BackendVersion>("/api/version"),
    staleTime: 60_000,
  }).data?.version;
  return (
    <Sidebar collapsible="icon">
      {/* The shadcn sidebar renders plain divs, so the landmark is added here. */}
      <nav aria-label="Portal" className="flex min-h-0 flex-1 flex-col">
        <SidebarHeader>
          <SidebarMenu>
            <SidebarMenuItem>
              <SidebarMenuButton size="lg" asChild>
                <NavLink to="/">
                  <AppIcon name={useDefaultIcon()} size={32} />
                  <span className="font-semibold">TigerDuck</span>
                  {version && <span className="font-mono text-[11px] text-ink-3">v{version}</span>}
                </NavLink>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        </SidebarHeader>
        <SidebarContent>
          {NAV.map((group) => (
            <SidebarGroup key={group.label ?? "top"}>
              {group.label && <SidebarGroupLabel className="text-sidebar-foreground">{group.label}</SidebarGroupLabel>}
              <SidebarGroupContent>
                <SidebarMenu>
                  {group.items.filter(navShown).map((item) => (
                    <NavEntry key={item.to} item={item} />
                  ))}
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
          ))}
        </SidebarContent>
        <SidebarFooter>
          <SidebarMenu>
            {env && (
              <SidebarMenuItem>
                <SidebarMenuButton asChild tooltip="Grafana">
                  <a href={env.grafana_url} target="_blank" rel="noreferrer">
                    <ChartNoAxesCombined />
                    <span>Grafana</span>
                    <ExternalLink className="ml-auto opacity-60" aria-label="opens in a new tab" />
                  </a>
                </SidebarMenuButton>
              </SidebarMenuItem>
            )}
            {env?.access && (
              <SidebarMenuItem>
                {/* Cloudflare answers the logout path at its edge: a full page load, not a router link. */}
                <SidebarMenuButton asChild tooltip={`Sign out ${env.access.email}`}>
                  <a href={env.access.logout_url} aria-label={`Sign out ${env.access.email}`}>
                    <LogOut />
                    <span className="truncate">{env.access.email}</span>
                  </a>
                </SidebarMenuButton>
              </SidebarMenuItem>
            )}
          </SidebarMenu>
        </SidebarFooter>
        <SidebarRail />
      </nav>
    </Sidebar>
  );
}

function NavEntry({ item }: { item: NavItem }) {
  const { pathname } = useLocation();
  const { isMobile, setOpenMobile } = useSidebar();
  const pending = usePendingCount();
  const active = navItemOf(pathname)?.to === item.to;
  const count = item.pendingBadge ? pending : undefined;
  // Mock mode marks the pages that come with phase 2; production shows only live ones.
  const marked = MOCK && item.phase === 2;
  return (
    <SidebarMenuItem>
      <SidebarMenuButton asChild isActive={active} tooltip={item.title}>
        {/* The drawer stays open on navigation unless closed here. */}
        <NavLink to={item.to} end={item.to === "/"} onClick={() => isMobile && setOpenMobile(false)}>
          <item.icon />
          <span>{item.title}</span>
          {count ? <span className="sr-only">, {count} pending</span> : null}
          {marked ? <span className="sr-only">, phase 2</span> : null}
        </NavLink>
      </SidebarMenuButton>
      {count ? (
        <SidebarMenuBadge aria-hidden="true">{count}</SidebarMenuBadge>
      ) : marked ? (
        <SidebarMenuBadge aria-hidden="true" className="font-mono text-[10px] font-semibold text-muted-foreground">
          P2
        </SidebarMenuBadge>
      ) : null}
    </SidebarMenuItem>
  );
}

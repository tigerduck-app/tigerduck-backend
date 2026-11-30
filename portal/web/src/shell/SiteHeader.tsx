import { useLocation } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ChevronRight, Moon, Sun } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { SidebarTrigger } from "@/components/ui/sidebar";
import { useEnv } from "@/hooks/use-env";
import { useTheme } from "@/hooks/use-theme";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import type { BackendVersion } from "@/types/api";
import { navItemOf } from "./nav";

const ENV_TONE: Record<string, string> = {
  production: "bg-badge-danger text-badge-danger-fg",
  development: "bg-badge-success text-badge-success-fg",
};

/** The top bar: the drawer or rail toggle, where the page sits, the environment and the theme. Each page has its own h1. */
export function SiteHeader() {
  const { pathname } = useLocation();
  const env = useEnv().data?.env;
  const version = useQuery({
    queryKey: ["version"],
    queryFn: () => api<BackendVersion>("/api/version"),
    staleTime: 60_000,
  }).data?.version;
  const { resolved, setTheme } = useTheme();
  const next = resolved === "dark" ? "light" : "dark";
  const item = navItemOf(pathname);
  return (
    <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center gap-2 border-b bg-background/95 px-3 backdrop-blur md:px-4">
      <SidebarTrigger aria-label="Toggle navigation" />
      <Separator orientation="vertical" className="mx-1 data-[orientation=vertical]:h-4" />
      <nav aria-label="Breadcrumb" className="min-w-0">
        <ol className="flex min-w-0 items-center gap-1.5 text-sm">
          {item?.group && (
            <li className="flex shrink-0 items-center gap-1.5 text-muted-foreground max-sm:hidden">
              {item.group}
              <ChevronRight aria-hidden="true" className="size-3.5" />
            </li>
          )}
          <li aria-current="page" className="min-w-0 truncate font-medium">
            {item?.title ?? "Portal"}
          </li>
        </ol>
      </nav>
      <div className="ml-auto flex shrink-0 items-center gap-2">
        {env && (
          <span
            title="Environment"
            className={cn("rounded-full px-2 py-0.5 text-xs font-semibold", ENV_TONE[env] ?? "bg-badge-neutral text-badge-neutral-fg")}
          >
            {env}
          </span>
        )}
        {version && (
          <span title="Backend version" className="rounded-md border px-1.5 font-mono text-xs leading-5 max-sm:hidden">
            v{version}
          </span>
        )}
        <Button variant="ghost" size="icon" aria-label={`Switch to ${next} theme`} onClick={() => setTheme(next)}>
          {resolved === "dark" ? <Moon /> : <Sun />}
        </Button>
      </div>
    </header>
  );
}

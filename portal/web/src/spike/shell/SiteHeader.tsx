import { useLocation } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Moon, Sun } from "lucide-react";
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
  return (
    <header className="sticky top-0 z-10 flex h-14 shrink-0 items-center gap-2 border-b bg-background/95 px-3 backdrop-blur md:px-4">
      <SidebarTrigger aria-label="Toggle navigation" />
      <Separator orientation="vertical" className="mx-1 data-[orientation=vertical]:h-4" />
      <h1 className="min-w-0 truncate text-base font-medium">{navItemOf(pathname)?.title ?? "Portal"}</h1>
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
          <span title="Backend version" className="rounded-md border px-1.5 font-mono text-xs leading-5">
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

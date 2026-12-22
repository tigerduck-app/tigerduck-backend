// Home (Content, phase 2): what the apps' Home tab shows, set from the
// backend: greeting rules (Q38, Q62), the default icon order (Q37, Q61) and
// snow. The open tab lives in the URL.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { useSearchParams } from "react-router-dom";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ErrorAlert, PageHeading, Switch } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { PageFrame } from "@/shell/Page";
import { GreetingTab } from "./GreetingTab";
import { IconTab } from "./IconTab";
import { HOME_KEY } from "./format";
import type { AppHome } from "./types";

export function HomePage() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "icon" ? "icon" : "greeting";
  const home = useQuery({ queryKey: HOME_KEY, queryFn: () => api<AppHome>("/api/app-home") });
  const qc = useQueryClient();
  const snow = useMutation({
    mutationFn: (on: boolean) => api<AppHome>("/api/app-home/snow", { method: "PUT", json: { snow: on } }),
    onSuccess: (saved) => qc.setQueryData(HOME_KEY, saved),
    onError: (e) => toast.error(errorText(e)),
  });

  return (
    <PageFrame>
      <PageHeading
        title="Home"
        actions={
          home.data && (
            <Switch checked={home.data.snow} disabled={snow.isPending} onCheckedChange={(on) => snow.mutate(on)}>
              Snow
            </Switch>
          )
        }
      />
      <Tabs value={tab} onValueChange={(v) => setParams(v === "icon" ? { tab: "icon" } : {}, { replace: true })}>
        <TabsList aria-label="Home settings" className="self-start">
          <TabsTrigger value="greeting">Greeting</TabsTrigger>
          <TabsTrigger value="icon">Default icon</TabsTrigger>
        </TabsList>
        {home.isPending && <Skeleton className="mt-4 h-[420px] w-full rounded-[14px]" />}
        {home.isError && (
          <ErrorAlert className="mt-4" onRetry={() => home.refetch()}>
            {errorText(home.error)}
          </ErrorAlert>
        )}
        {home.data && (
          <>
            <TabsContent value="greeting" className="mt-4">
              <GreetingTab home={home.data} />
            </TabsContent>
            <TabsContent value="icon" className="mt-4">
              <IconTab home={home.data} />
            </TabsContent>
          </>
        )}
      </Tabs>
    </PageFrame>
  );
}

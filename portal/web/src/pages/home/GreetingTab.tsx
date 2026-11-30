import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { MessageSquareText, Pencil, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { EmptyState, FormDialog, Panel, Switch } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { appText, datesText, daysText, HOME_KEY, timeText } from "./format";
import { Preview } from "./Preview";
import { RuleDialog } from "./RuleDialog";
import type { AppHome, Greeting, GreetingBody } from "./types";

const bodyOf = ({ id: _id, updated_at: _at, updated_by: _by, ...body }: Greeting): GreetingBody => body;

export function GreetingTab({ home }: { home: AppHome }) {
  const qc = useQueryClient();
  // `key` remounts the dialog per opening, so a reopened form starts from the rule, not the last draft.
  const [editor, setEditor] = useState<{ key: number; rule: Greeting | null } | null>(null);
  const [deleting, setDeleting] = useState<Greeting | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: HOME_KEY });

  const save = useMutation({
    mutationFn: ({ rule, body }: { rule: Greeting | null; body: GreetingBody }) =>
      api<Greeting>(rule ? `/api/app-home/greetings/${rule.id}` : "/api/app-home/greetings", { method: rule ? "PUT" : "POST", json: body }),
    onSuccess: async (_, { rule }) => {
      await refresh();
      setEditor(null);
      toast.success(rule ? "Rule saved" : "Rule created");
    },
  });
  const toggle = useMutation({
    mutationFn: (rule: Greeting) => api(`/api/app-home/greetings/${rule.id}`, { method: "PUT", json: { ...bodyOf(rule), enabled: !rule.enabled } }),
    onSuccess: refresh,
    onError: (e) => toast.error(errorText(e)),
  });
  const remove = useMutation({
    mutationFn: (rule: Greeting) => api(`/api/app-home/greetings/${rule.id}`, { method: "DELETE" }),
    onSuccess: async () => {
      await refresh();
      setDeleting(null);
      toast.success("Rule deleted");
    },
  });
  const open = (rule: Greeting | null) => {
    save.reset();
    setEditor({ key: Date.now(), rule });
  };
  const on = home.greetings.filter((g) => g.enabled).length;

  return (
    <div className="grid items-start gap-6 @5xl/app:grid-cols-[minmax(0,1fr)_380px]">
      <Panel
        title="Rules"
        aside={
          <div className="flex items-center gap-3">
            <span className="text-[13px] text-ink-3 tabular-nums">
              {on} of {home.greetings.length} on
            </span>
            <Button variant="ink" size="bar" onClick={() => open(null)}>
              <Plus />
              New rule
            </Button>
          </div>
        }
      >
        {home.greetings.length === 0 ? (
          <EmptyState icon={MessageSquareText} title="No rules" line="Every phone shows the built-in greeting." />
        ) : (
          <ul>
            {home.greetings.map((g) => (
              <RuleRow key={g.id} rule={g} busy={toggle.isPending && toggle.variables?.id === g.id} onToggle={() => toggle.mutate(g)} onEdit={() => open(g)} onDelete={() => {
                  remove.reset();
                  setDeleting(g);
                }} />
            ))}
          </ul>
        )}
      </Panel>

      <Preview home={home} />

      {editor && (
        <RuleDialog
          key={editor.key}
          rule={editor.rule}
          versions={home.versions}
          pending={save.isPending}
          error={save.isError ? errorText(save.error) : null}
          onClose={() => setEditor(null)}
          onSave={(body) => save.mutate({ rule: editor.rule, body })}
        />
      )}
      {deleting && (
        <FormDialog
          open
          onOpenChange={(o) => !o && !remove.isPending && setDeleting(null)}
          title="Delete rule?"
          meta={<span lang="zh-Hant">{deleting.text_zh} · {deleting.text_en}</span>}
          width={480}
          footer={
            <>
              <Button variant="line" size="form" disabled={remove.isPending} onClick={() => setDeleting(null)}>
                Cancel
              </Button>
              <Button variant="danger" size="form" disabled={remove.isPending} onClick={() => remove.mutate(deleting)}>
                {remove.isPending ? "Deleting…" : "Delete"}
              </Button>
            </>
          }
        >
          {remove.isError && <p role="alert" className="text-[13px] text-badge-danger-fg">{errorText(remove.error)}</p>}
        </FormDialog>
      )}
    </div>
  );
}

function RuleRow({ rule, busy, onToggle, onEdit, onDelete }: { rule: Greeting; busy: boolean; onToggle: () => void; onEdit: () => void; onDelete: () => void }) {
  const chips = [timeText(rule), rule.weekdays.length ? daysText(rule.weekdays) : null, datesText(rule), appText(rule)].filter((c): c is string => !!c);
  return (
    <li className="flex items-start gap-3 border-b border-divider px-6 py-3.5 last:border-b-0 phone:px-4">
      <Switch checked={rule.enabled} disabled={busy} label={`${rule.text_en}, ${rule.enabled ? "on" : "off"}`} onCheckedChange={onToggle} className="mt-0.5" />
      <div className={cn("flex min-w-0 flex-1 flex-col gap-1.5", !rule.enabled && "text-ink-3")}>
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span lang="zh-Hant" className="font-medium">
            {rule.text_zh}
          </span>
          <span className={cn("text-[13px]", rule.enabled ? "text-ink-2" : "text-ink-3")}>{rule.text_en}</span>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {chips.map((c) => (
            <span key={c} className="inline-flex min-h-6 items-center rounded-md bg-ground px-2 text-xs text-ink-2 tabular-nums">
              {c}
            </span>
          ))}
          <span className="inline-flex min-h-6 items-center rounded-md bg-ground px-2 text-xs text-ink-2 tabular-nums">Weight {rule.weight}</span>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-0.5">
        <Button variant="quiet" size="iconSm" aria-label={`Edit ${rule.text_en}`} title="Edit" onClick={onEdit}>
          <Pencil />
        </Button>
        <Button variant="quiet" size="iconSm" aria-label={`Delete ${rule.text_en}`} title="Delete" onClick={onDelete}>
          <Trash2 />
        </Button>
      </div>
    </li>
  );
}

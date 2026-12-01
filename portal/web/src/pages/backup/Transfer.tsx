import { useId, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  ArrowRight,
  CircleCheck,
  Copy,
  Database,
  Download,
  FileArchive,
  FileText,
  History,
  Lock,
  RotateCcw,
  ShieldCheck,
  Upload,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { ErrorAlert, FormDialog, Pill, fieldClass, type Tone } from "@/components/page";
import { useEnv } from "@/hooks/use-env";
import { ApiError, api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { copyText } from "@/lib/copy";
import { fileSize, monthDayTime } from "@/lib/format";

const RESTART = "./stop.sh && ./start.sh";
// Mock mode has no server to stream a file from; its fixture names the file instead.
const MOCK = import.meta.env.MODE === "mock";
const STOP = "docker stop tigerduck-internal";
const STEPS = ["Stop the backend", "Dump the live database", "Restore the file", "Restart the stack"];
const ACCEPTED = /\.(tar\.gz|tgz)$/i;
const REASON_MAX = 200;
type StepState = "todo" | "doing" | "done";

/** What a restore would change, from the staged file's manifest and the live database. */
type Preview = {
  id: string;
  source: string;
  before: { env: string; revision: string | null };
  after: { env: string; revision: string; exported_at: string };
  /** Live tables and views the file lacks; the restore drops them and the backend makes them again. */
  dropped: string[];
  /** Writers still running; the restore refuses while any is. */
  blockers: string[];
};

/** One restore from the journal the portal keeps beside the pre-restore dumps. */
type JournalEntry = {
  id: string;
  event: "started" | "restored" | "failed";
  at: string;
  actor: string;
  reason: string;
  source: string;
  pre_restore_dump: string;
  /** The kept pre-restore dump passes the same checks as an export. */
  rollback: boolean;
  error?: string;
};

const OUTCOME: Record<JournalEntry["event"], [string, Tone]> = {
  restored: ["Restored", "success"],
  failed: ["Failed", "danger"],
  started: ["Unfinished", "warning"],
};

// The browser-side click trick is the standard way to push a Blob out as a
// download: the streaming stays on fetch(), with no anchor rewriting on the way.
function download(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function fileMeta(f: File): string {
  return `Portal export · ${fileSize(f.size)} · ${monthDayTime(new Date(f.lastModified).toISOString())}`;
}

/** Export and restore; the Backup page holds them under its status. */
export function Transfer() {
  const env = useEnv();
  const qc = useQueryClient();
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [reason, setReason] = useState("");
  const [restored, setRestored] = useState<{ at: string; dump: string; journalError: string | null } | null>(null);
  const [wrongFile, setWrongFile] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const journal = useQuery({
    queryKey: ["backup-restores"],
    queryFn: () => api<{ restores: JournalEntry[] }>("/api/backup/restores"),
  });

  const exportMut = useMutation({
    mutationFn: async () => {
      if (MOCK) {
        const { filename } = await api<{ filename: string }>("/api/backup/export", { method: "POST" });
        download(new Blob(["TigerDuck mock export\n"]), filename);
        return filename;
      }
      const res = await fetch("/api/backup/export", { method: "POST" });
      if (!res.ok) {
        const body = await res.text();
        throw new Error(body || `HTTP ${res.status}`);
      }
      const disposition = res.headers.get("content-disposition") ?? "";
      const match = disposition.match(/filename="?([^";]+)"?/);
      const filename = match?.[1] ?? "tigerduck-export.tar.gz";
      download(await res.blob(), filename);
      return filename;
    },
    onSuccess: (name) => toast.success(`Downloaded ${name}`),
    onError: (e) => toast.error((e as Error).message),
  });

  const openPreview = (p: Preview) => {
    restoreMut.reset();
    setReason("");
    setPreview(p);
  };

  const stageMut = useMutation({
    mutationFn: async (f: File) => {
      const fd = new FormData();
      fd.append("file", f);
      const res = await fetch("/api/backup/stage", { method: "POST", body: fd });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new ApiError(
          res.status,
          (body as { detail?: string }).detail || `HTTP ${res.status}`,
          body,
        );
      }
      return body as Preview;
    },
    onSuccess: openPreview,
  });

  const rollbackMut = useMutation({
    mutationFn: (dump: string) =>
      api<Preview>("/api/backup/stage-rollback", { method: "POST", json: { dump } }),
    onSuccess: openPreview,
    onError: (e) => toast.error(errorText(e)),
  });

  const restoreMut = useMutation({
    mutationFn: (body: { id: string; reason: string }) =>
      api<{ imported_at: string; pre_restore_dump: string; journal_error: string | null }>("/api/backup/restore", {
        method: "POST",
        json: body,
      }),
    onSuccess: (body) => {
      setRestored({ at: body.imported_at, dump: body.pre_restore_dump, journalError: body.journal_error });
      setPreview(null);
      setFile(null);
      if (fileRef.current) fileRef.current.value = "";
      toast.success("Import complete");
    },
    onSettled: () => qc.invalidateQueries({ queryKey: ["backup-restores"] }),
  });

  const clearFile = () => {
    stageMut.reset();
    setWrongFile(false);
    setFile(null);
    if (fileRef.current) fileRef.current.value = "";
  };
  // A drop, or the picker's "All files", gets past the input's accept list.
  const pick = (f: File | undefined) => {
    if (!f) return;
    clearFile();
    setRestored(null);
    if (ACCEPTED.test(f.name)) setFile(f);
    else setWrongFile(true);
  };

  const restoring = restoreMut.isPending;
  const busy = restoring || stageMut.isPending || rollbackMut.isPending;
  const steps: StepState[] = restored
    ? ["done", "done", "done", "doing"]
    : restoring
      ? ["done", "doing", "doing", "todo"]
      : ["todo", "todo", "todo", "todo"];
  const envName = env.data?.env ?? "";
  const restores = journal.data?.restores ?? [];

  return (
    <>
      {restored && (
        <div
          role="status"
          className="flex flex-wrap items-center gap-4 rounded-[14px] border border-dot-ok/30 bg-badge-success px-5 py-4"
        >
          <CircleCheck className="h-5 w-5 shrink-0 text-badge-success-fg" />
          <div className="flex min-w-0 flex-[1_1_240px] flex-col gap-0.5 text-badge-success-fg">
            <span className="font-semibold">Restored · {monthDayTime(restored.at)}</span>
            <span className="text-[13px]">Restart the stack so the code matches the restored schema</span>
            <span className="break-all text-[13px]">
              Before the restore: <code className="font-mono">{restored.dump}</code>
            </span>
            {restored.journalError && (
              <span className="break-words text-[13px] text-badge-danger-fg">{restored.journalError}</span>
            )}
          </div>
          <CommandChip command={RESTART} className="border-dot-ok/30" />
          <Button
            variant="line"
            size="form"
            disabled={busy}
            onClick={() => rollbackMut.mutate(restored.dump)}
          >
            <RotateCcw />
            Roll back
          </Button>
        </div>
      )}

      <div className="flex flex-wrap items-stretch gap-6">
        <Card icon={Download} title="Export">
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="flex flex-col gap-1.5">
              <Chip icon={Database}>pg_dump</Chip>
              <Chip icon={FileText}>manifest.json</Chip>
            </div>
            <ArrowRight aria-hidden="true" className="h-4 w-4 text-ink-3" />
            <span className="inline-flex items-center gap-2 break-all rounded-[10px] bg-badge-info px-3.5 py-2.5 font-mono text-xs font-medium text-badge-info-fg">
              <FileArchive className="h-4 w-4 shrink-0" />
              tigerduck-export-&lt;timestamp&gt;.tar.gz
            </span>
          </div>
          <div className="flex flex-col gap-2">
            <span className="text-xs font-medium text-ink-3">Stays on the server</span>
            <div className="flex flex-wrap gap-1.5">
              {["APNs .p8", "FCM JSON", ".env"].map((s) => (
                <span
                  key={s}
                  className="inline-flex min-h-7 items-center gap-1.5 rounded-full bg-ground px-2.5 text-xs text-ink-2"
                >
                  <Lock className="h-3 w-3" />
                  {s}
                </span>
              ))}
            </div>
          </div>
          <div className="mt-auto">
            <Button
              variant="ink"
              size="form"
              disabled={exportMut.isPending}
              onClick={() => exportMut.mutate()}
              className="disabled:bg-ink-3"
            >
              <Download />
              {exportMut.isPending ? "Building bundle…" : "Download backup"}
            </Button>
          </div>
        </Card>

        <Card icon={Upload} title="Restore">
          {wrongFile && <ErrorAlert>Choose a .tar.gz or .tgz file</ErrorAlert>}
          {stageMut.isError && (
            <ErrorAlert>
              <div className="flex flex-col gap-0.5">
                <span className="font-semibold">Restore failed</span>
                <span className="break-words font-mono text-xs">{stageMut.error.message}</span>
              </div>
            </ErrorAlert>
          )}

          <input
            ref={fileRef}
            type="file"
            accept=".tar.gz,.tgz"
            className="hidden"
            onChange={(e) => pick(e.target.files?.[0])}
          />
          {file ? (
            <div className="flex items-center gap-3 rounded-xl border border-line px-4 py-3.5">
              <FileIcon />
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                <span title={file.name} className="truncate font-mono text-[13px]">
                  {file.name}
                </span>
                <span className="text-xs text-ink-3">{fileMeta(file)}</span>
              </div>
              <Button
                variant="quiet"
                size="icon"
                aria-label="Remove file"
                disabled={busy}
                onClick={clearFile}
                className="rounded-lg"
              >
                <X />
              </Button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault();
                pick(e.dataTransfer.files[0]);
              }}
              className="flex min-h-[140px] flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed border-field bg-row-hover text-ink-2 hover:border-ink-3"
            >
              <Upload className="h-6 w-6 text-ink-3" />
              <span className="font-medium">Choose or drop a file</span>
              <span className="flex gap-1.5">
                {[".tar.gz", ".tgz"].map((ext) => (
                  <span key={ext} className="rounded-md bg-soft px-2 py-px font-mono text-xs">
                    {ext}
                  </span>
                ))}
              </span>
            </button>
          )}

          <ol className="flex flex-col gap-2">
            {STEPS.map((text, i) => (
              <li key={text} className="flex flex-wrap items-center gap-2.5 text-[13px] text-ink-2">
                <span
                  aria-hidden="true"
                  className={cn(
                    "flex size-[22px] shrink-0 items-center justify-center rounded-full text-xs font-semibold",
                    steps[i] === "done" && "bg-dot-ok text-white",
                    steps[i] === "doing" && "bg-link text-white",
                    steps[i] === "todo" && "bg-soft text-ink-2",
                  )}
                >
                  {i + 1}
                </span>
                {text}
              </li>
            ))}
          </ol>

          <div className="mt-auto">
            <Button
              variant="danger"
              size="form"
              disabled={!file || busy}
              onClick={() => file && stageMut.mutate(file)}
            >
              {stageMut.isPending ? "Checking…" : restoring ? "Restoring…" : "Restore"}
            </Button>
          </div>
        </Card>
      </div>

      {journal.isError && <ErrorAlert>{errorText(journal.error)}</ErrorAlert>}
      {restores.length > 0 && <Journal entries={restores} busy={busy} onRollback={(d) => rollbackMut.mutate(d)} />}

      {preview && (
        <FormDialog
          open
          onOpenChange={(open) => !open && !restoring && setPreview(null)}
          title="Restore over the live database?"
          meta={`${envName.charAt(0).toUpperCase()}${envName.slice(1)} · tigerduck`}
          width={560}
          footer={
            <>
              <Button variant="line" size="form" disabled={restoring} onClick={() => setPreview(null)}>
                Cancel
              </Button>
              <Button
                variant="danger"
                size="form"
                disabled={!reason.trim() || restoring}
                onClick={() => restoreMut.mutate({ id: preview.id, reason: reason.trim() })}
              >
                {restoring ? "Restoring…" : "Restore"}
              </Button>
            </>
          }
        >
          <div className="flex items-center gap-3 rounded-xl border border-line px-4 py-3.5">
            <FileIcon />
            <div className="flex min-w-0 flex-col gap-0.5">
              <span className="break-all font-mono text-[13px]">{preview.source}</span>
              <span className="text-xs text-ink-3">Exported {monthDayTime(preview.after.exported_at)}</span>
            </div>
          </div>
          <BeforeAfter preview={preview} />
          {preview.blockers.length > 0 && (
            <ErrorAlert>
              <div className="flex flex-col gap-2">
                <span className="font-semibold">Stop the writers first</span>
                <ul className="flex flex-col gap-0.5">
                  {preview.blockers.map((b) => (
                    <li key={b}>{b}</li>
                  ))}
                </ul>
                <CommandChip command={STOP} className="self-start border-badge-danger-fg/30" />
              </div>
            </ErrorAlert>
          )}
          {restoreMut.isError && <ErrorAlert>{errorText(restoreMut.error)}</ErrorAlert>}
          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
            <span className="flex justify-between">
              Reason
              <span className="font-normal tabular-nums text-ink-3">
                {reason.length} / {REASON_MAX}
              </span>
            </span>
            <input
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={REASON_MAX}
              disabled={restoring}
              className={cn(fieldClass, "font-normal")}
            />
          </label>
          <div className="flex items-center gap-2 text-[13px] text-ink-2">
            <ShieldCheck className="h-4 w-4 shrink-0 text-ink-3" />
            The live database is dumped first
          </div>
        </FormDialog>
      )}
    </>
  );
}

function BeforeAfter({ preview }: { preview: Preview }) {
  const rows: [string, string, string][] = [
    ["Environment", preview.before.env, preview.after.env],
    ["Schema revision", preview.before.revision ?? "none", preview.after.revision],
    ...(preview.dropped.length > 0
      ? [["Dropped tables", preview.dropped.join(", "), "none"] as [string, string, string]]
      : []),
  ];
  return (
    <table className="w-full table-fixed text-[13px]">
      <thead>
        <tr className="text-left text-xs text-ink-3">
          <th className="w-[34%] pb-1.5 font-medium">
            <span className="sr-only">Field</span>
          </th>
          <th className="pb-1.5 font-medium">Before</th>
          <th className="pb-1.5 font-medium">After</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(([label, before, after]) => (
          <tr key={label} className="border-t border-line">
            <th scope="row" className="py-2 pr-2 text-left font-normal text-ink-2">
              {label}
            </th>
            <td className="break-all py-2 pr-2 font-mono">{before}</td>
            <td className={cn("break-all py-2 font-mono", before !== after && "font-semibold")}>{after}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Journal({
  entries,
  busy,
  onRollback,
}: {
  entries: JournalEntry[];
  busy: boolean;
  onRollback: (dump: string) => void;
}) {
  return (
    <Card icon={History} title="Restores">
      <ul className="flex flex-col">
        {entries.map((e) => {
          const [label, tone] = OUTCOME[e.event];
          return (
            <li
              key={e.id}
              className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-line py-3 first:border-t-0 first:pt-0 last:pb-0"
            >
              <div className="flex min-w-0 flex-[1_1_320px] flex-col gap-1">
                <span className="flex flex-wrap items-center gap-2">
                  <Pill tone={tone}>{label}</Pill>
                  <span className="text-[13px] text-ink-3">{monthDayTime(e.at)}</span>
                  <span className="break-all font-mono text-[13px]">{e.source}</span>
                </span>
                <span className="break-words text-[13px] text-ink-2">
                  {e.reason} · {e.actor}
                </span>
                <span className="break-all text-xs text-ink-3">
                  Before the restore: <code className="font-mono">{e.pre_restore_dump}</code>
                </span>
                {e.error && <span className="break-words font-mono text-xs text-badge-danger-fg">{e.error}</span>}
              </div>
              {e.rollback && (
                <Button
                  variant="line"
                  size="form"
                  disabled={busy}
                  aria-label={`Roll back to ${e.pre_restore_dump}`}
                  onClick={() => onRollback(e.pre_restore_dump)}
                >
                  <RotateCcw />
                  Roll back
                </Button>
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

function CommandChip({ command, className }: { command: string; className?: string }) {
  return (
    <div
      className={cn(
        "flex min-w-0 max-w-full items-center gap-1 rounded-[10px] border bg-surface py-1.5 pl-3 pr-1.5 text-ink",
        className,
      )}
    >
      <code className="min-w-0 break-all font-mono text-[13px]">{command}</code>
      <Button
        variant="quiet"
        aria-label="Copy command"
        className="size-8 shrink-0 rounded-lg p-0"
        onClick={() => copyText(command, "Copied")}
      >
        <Copy />
      </Button>
    </div>
  );
}

function Card({
  icon: Icon,
  title,
  children,
}: {
  icon: typeof Download;
  title: string;
  children: React.ReactNode;
}) {
  const id = useId();
  return (
    <section
      aria-labelledby={id}
      className="flex min-w-0 flex-[1_1_420px] flex-col rounded-[14px] border border-line bg-surface"
    >
      <div className="flex items-center gap-2.5 border-b border-line px-6 py-[18px] phone:px-4">
        <Icon className="h-[18px] w-[18px] text-ink-3" />
        <h2 id={id} className="text-[15px] font-semibold">
          {title}
        </h2>
      </div>
      <div className="flex flex-1 flex-col gap-4 px-6 py-5 phone:px-4">{children}</div>
    </section>
  );
}

function Chip({ icon: Icon, children }: { icon: typeof Download; children: React.ReactNode }) {
  return (
    <span className="inline-flex items-center gap-2 rounded-[10px] bg-ground px-3 py-2 font-mono text-xs">
      <Icon className="h-3.5 w-3.5 text-ink-3" />
      {children}
    </span>
  );
}

function FileIcon() {
  return (
    <div
      aria-hidden="true"
      className="flex size-10 shrink-0 items-center justify-center rounded-[10px] bg-badge-info text-badge-info-fg"
    >
      <FileArchive className="h-5 w-5" />
    </div>
  );
}

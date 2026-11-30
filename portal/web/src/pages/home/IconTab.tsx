// The default icon order (Q37, Q61): A > B > C, and per app version which
// icon a device on the Default option shows, before and after an edit.

import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, useSensor, useSensors, type DragEndEvent } from "@dnd-kit/core";
import { restrictToVerticalAxis } from "@dnd-kit/modifiers";
import { SortableContext, arrayMove, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { ArrowDown, ArrowUp, GripVertical, ImageOff, Plus, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { ErrorAlert, FormDialog, Panel } from "@/components/page";
import { api, errorText } from "@/lib/api";
import { cn } from "@/lib/cn";
import { compareVersions } from "@/lib/version";
import { FAMILY, HOME_KEY, deviceCount, num, versionsOf } from "./format";
import type { AppFamily, AppHome, AppVersion } from "./types";

const PREVIEWS = import.meta.glob<string>("./previews/*.png", { eager: true, import: "default" });
const previewOf = (name: string) => PREVIEWS[`./previews/${name}.png`];
/** The platforms whose Default icon follows the order; Macs and watches keep theirs (Q61). */
const SWITCHING: Record<AppFamily, string[]> = { apple: ["ios", "ipados"], android: ["android"] };
const FACTS = [
  "Only devices on the Default option change.",
  "Applies once, at the app's next launch.",
  "iOS shows a system alert.",
  "Android may close the open window.",
  "Mac and watch apps keep their icon.",
];

/** What a device on the Default option shows: the first listed icon its build ships, or the app's own. */
const shownBy = (v: AppVersion, order: readonly string[]) => order.find((n) => v.icons?.includes(n)) ?? null;

export function IconTab({ home }: { home: AppHome }) {
  const qc = useQueryClient();
  const [order, setOrder] = useState(home.icon_order);
  const [confirming, setConfirming] = useState(false);
  const dirty = order.join() !== home.icon_order.join();
  const reading = home.versions.filter((v) => v.icons);
  const shipped = [...new Set(reading.flatMap((v) => v.icons!))];
  const save = useMutation({
    mutationFn: () => api<AppHome>("/api/app-home/icon-order", { method: "PUT", json: { order, expected_updated_at: home.updated_at } }),
    onSuccess: async (next) => {
      qc.setQueryData(HOME_KEY, next);
      setConfirming(false);
      toast.success("Icon order saved");
    },
  });
  const sensors = useSensors(useSensor(PointerSensor), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }));
  const move = (from: number, to: number) => setOrder((o) => arrayMove(o, from, to));
  const onDragEnd = ({ active, over }: DragEndEvent) => {
    if (over && active.id !== over.id) move(order.indexOf(String(active.id)), order.indexOf(String(over.id)));
  };
  const changes = reading
    .map((v) => ({ v, before: shownBy(v, home.icon_order), after: shownBy(v, order), devices: deviceCount(v, SWITCHING[v.family]) }))
    .filter((c) => c.before !== c.after);

  return (
    <div className="grid items-start gap-6 @5xl/app:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <Panel
        title="Priority"
        aside={
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="line" size="bar" disabled={shipped.every((n) => order.includes(n))}>
                <Plus />
                Add icon
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-72">
              {shipped
                .filter((n) => !order.includes(n))
                .map((n) => (
                  <DropdownMenuItem key={n} onSelect={() => setOrder((o) => [...o, n])} className="gap-3">
                    <IconImage name={n} size={28} />
                    <span className="flex min-w-0 flex-col">
                      <span className="font-mono text-[13px]">{n}</span>
                      <span className="text-xs text-ink-3">{availability(reading, n)}</span>
                    </span>
                  </DropdownMenuItem>
                ))}
            </DropdownMenuContent>
          </DropdownMenu>
        }
      >
        {order.length === 0 ? (
          <p className="px-6 py-8 text-center text-[13px] text-ink-3 phone:px-4">No icons. Devices on Default keep the app's own icon.</p>
        ) : (
          <DndContext sensors={sensors} collisionDetection={closestCenter} modifiers={[restrictToVerticalAxis]} onDragEnd={onDragEnd}>
            <SortableContext items={order} strategy={verticalListSortingStrategy}>
              <ol aria-label="Icon priority">
                {order.map((name, i) => (
                  <IconRow
                    key={name}
                    name={name}
                    rank={i + 1}
                    count={order.length}
                    where={availability(reading, name)}
                    onUp={() => move(i, i - 1)}
                    onDown={() => move(i, i + 1)}
                    onRemove={() => setOrder((o) => o.filter((n) => n !== name))}
                  />
                ))}
              </ol>
            </SortableContext>
          </DndContext>
        )}
        <div className="flex flex-wrap items-center justify-end gap-2 border-t border-line px-6 py-3.5 phone:px-4">
          {dirty && <span className="mr-auto text-[13px] text-ink-3">Unsaved order</span>}
          <Button variant="line" size="form" disabled={!dirty} onClick={() => setOrder(home.icon_order)}>
            Discard
          </Button>
          <Button
            variant="ink"
            size="form"
            disabled={!dirty}
            onClick={() => {
              save.reset();
              setConfirming(true);
            }}
          >
            Save
          </Button>
        </div>
      </Panel>

      <Panel title="Result">
        <div className="flex flex-col gap-5 px-6 py-5 phone:px-4">
          {(["apple", "android"] as const).map((family) => (
            <FamilyResult key={family} home={home} family={family} order={order} />
          ))}
          <ul className="flex flex-col gap-1 border-t border-divider pt-4 text-xs text-ink-3">
            {FACTS.map((f) => (
              <li key={f}>{f}</li>
            ))}
          </ul>
        </div>
      </Panel>

      {confirming && (
        <FormDialog
          open
          onOpenChange={(o) => !o && !save.isPending && setConfirming(false)}
          title="Save icon order?"
          meta={order.length ? order.join(" > ") : "Empty: devices keep the app's own icon"}
          width={520}
          footer={
            <>
              <Button variant="line" size="form" disabled={save.isPending} onClick={() => setConfirming(false)}>
                Cancel
              </Button>
              <Button variant="ink" size="form" disabled={save.isPending} onClick={() => save.mutate()}>
                {save.isPending ? "Saving…" : "Save"}
              </Button>
            </>
          }
        >
          {save.isError && <ErrorAlert>{errorText(save.error)}</ErrorAlert>}
          {changes.length === 0 ? (
            <p className="text-[13px] text-ink-2">No device's icon changes.</p>
          ) : (
            <ul className="flex flex-col gap-2">
              {changes.map(({ v, before, after, devices }) => (
                <li key={`${v.family}${v.app_version}`} className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-line px-4 py-3 text-[13px]">
                  <span className="font-medium tabular-nums">
                    {FAMILY[v.family]} {v.app_version}
                  </span>
                  <span className="text-ink-3 tabular-nums">{num(devices)} devices</span>
                  <span className="ml-auto flex items-center gap-2">
                    <IconLabel name={before} />
                    <span aria-label="to" className="text-ink-3">
                      →
                    </span>
                    <IconLabel name={after} />
                  </span>
                </li>
              ))}
            </ul>
          )}
        </FormDialog>
      )}
    </div>
  );
}

function availability(versions: readonly AppVersion[], name: string): string {
  const parts = (["apple", "android"] as const).flatMap((family) => {
    const has = versions.filter((v) => v.family === family && v.icons?.includes(name)).sort((a, b) => compareVersions(a.app_version, b.app_version));
    return has.length ? [`${FAMILY[family]} ${has[0].app_version}+`] : [];
  });
  return parts.join(" · ") || "No version ships it";
}

function IconRow({
  name,
  rank,
  count,
  where,
  onUp,
  onDown,
  onRemove,
}: {
  name: string;
  rank: number;
  count: number;
  where: string;
  onUp: () => void;
  onDown: () => void;
  onRemove: () => void;
}) {
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({ id: name });
  return (
    <li
      ref={setNodeRef}
      style={{ transform: CSS.Transform.toString(transform), transition }}
      className={cn(
        "relative flex items-center gap-3 border-b border-divider bg-surface px-4 py-3 last:border-b-0",
        isDragging && "z-10 shadow-[0_8px_24px_rgba(20,22,26,0.16)]",
      )}
    >
      <button
        ref={setActivatorNodeRef}
        type="button"
        aria-label={`Drag ${name}`}
        className="flex size-8 shrink-0 cursor-grab touch-none items-center justify-center rounded-lg text-ink-3 hover:bg-soft active:cursor-grabbing"
        {...attributes}
        {...listeners}
      >
        <GripVertical className="size-4" />
      </button>
      <span className="w-4 shrink-0 text-center text-[13px] font-semibold tabular-nums text-ink-3">{rank}</span>
      <IconImage name={name} size={40} />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate font-mono text-[13px] font-medium">{name}</span>
        <span className="truncate text-xs text-ink-3">{where}</span>
      </span>
      <span className="flex shrink-0 items-center">
        <Button variant="quiet" size="iconSm" aria-label={`Move ${name} up`} disabled={rank === 1} onClick={onUp}>
          <ArrowUp />
        </Button>
        <Button variant="quiet" size="iconSm" aria-label={`Move ${name} down`} disabled={rank === count} onClick={onDown}>
          <ArrowDown />
        </Button>
        <Button variant="quiet" size="iconSm" aria-label={`Remove ${name}`} onClick={onRemove}>
          <X />
        </Button>
      </span>
    </li>
  );
}

function FamilyResult({ home, family, order }: { home: AppHome; family: AppFamily; order: readonly string[] }) {
  const all = versionsOf(home.versions, family);
  const reading = all.filter((v) => v.icons);
  const older = all.filter((v) => !v.icons).reduce((s, v) => s + deviceCount(v, SWITCHING[family]), 0);
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-[13px] font-semibold">{FAMILY[family]}</h3>
      <table className="w-full table-fixed text-[13px]">
        <colgroup>
          <col className="w-[28%]" />
          <col className="w-[28%]" />
          <col />
        </colgroup>
        <thead className="sr-only">
          <tr>
            <th scope="col">Version</th>
            <th scope="col">Devices</th>
            <th scope="col">Default shows</th>
          </tr>
        </thead>
        <tbody>
          {reading.map((v) => {
            const before = shownBy(v, home.icon_order);
            const after = shownBy(v, order);
            return (
              <tr key={v.app_version} className="border-b border-divider">
                <th scope="row" className="py-2 pr-3 text-left font-medium tabular-nums">
                  {v.app_version}
                </th>
                <td className="py-2 pr-3 text-ink-3 tabular-nums">{num(deviceCount(v, SWITCHING[family]))} devices</td>
                <td className="py-2 text-right">
                  <span className="inline-flex items-center gap-2">
                    {before !== after && (
                      <span className="text-xs text-ink-3 line-through">
                        <span className="sr-only">was </span>
                        {before ?? "App's own"}
                      </span>
                    )}
                    <IconLabel name={after} />
                  </span>
                </td>
              </tr>
            );
          })}
          <tr>
            <th scope="row" className="py-2 pr-3 text-left font-normal text-ink-3 tabular-nums">
              Before {home.floors[family]}
            </th>
            <td className="py-2 pr-3 text-ink-3 tabular-nums">{num(older)} devices</td>
            <td className="py-2 text-right text-ink-3">App's own</td>
          </tr>
        </tbody>
      </table>
    </section>
  );
}

function IconLabel({ name }: { name: string | null }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <IconImage name={name ?? "TigerDuck"} size={20} />
      <span className={cn("font-mono text-xs", !name && "font-sans text-ink-3")}>{name ?? "App's own"}</span>
    </span>
  );
}

function IconImage({ name, size }: { name: string; size: number }) {
  const src = previewOf(name);
  const radius = Math.round(size * 0.225);
  return src ? (
    <img src={src} alt="" width={size} height={size} style={{ borderRadius: radius }} className="shrink-0 border border-line" />
  ) : (
    <span aria-hidden="true" style={{ width: size, height: size, borderRadius: radius }} className="flex shrink-0 items-center justify-center bg-soft text-ink-3">
      <ImageOff className="size-1/2" />
    </span>
  );
}

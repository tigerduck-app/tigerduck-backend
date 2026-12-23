import { monthDayTime } from "@/lib/format";
import { modelLabel, platformLabel } from "@/lib/platform";
import type { StudentDevice } from "./types";

/** "iOS A1B2C3 · iPhone 17 Pro Max" */
export const deviceName = (d: Pick<StudentDevice, "platform" | "client_device_id" | "model">) =>
  `${platformLabel(d.platform)} ${d.client_device_id.slice(0, 6)} · ${modelLabel(d.model)}`;

const day = (ms: number) => new Date(ms).toLocaleDateString("en-CA");

/** "Today 08:31", "Yesterday 22:10", "Oct 26 14:00" */
export function when(iso: string): string {
  const ms = Date.parse(iso);
  const time = new Date(ms).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  if (day(ms) === day(Date.now())) return `Today ${time}`;
  if (day(ms) === day(Date.now() - 86_400_000)) return `Yesterday ${time}`;
  return monthDayTime(iso);
}

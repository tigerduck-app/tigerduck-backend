import type { ListQuery } from "@/components/list-table";

/** POST /api/devices/query: one row of the server-paged device list. New. */
export type DeviceListRow = {
  device_id: string;
  client_device_id: string;
  /** The student's internal id; null for a device that never signed in. */
  user_id: string | null;
  student_id: string | null;
  display_name: string | null;
  platform: string;
  model: string;
  app_version: string | null;
  /** Null until the app reports it (Q15): shown as "unknown". */
  app_build: string | null;
  os_version: string | null;
  push: "on" | "off" | "no_token";
  cloud_sync: boolean | null;
  last_seen_at: string;
  created_at: string;
};

/** The search text rides in the body, never the URL (Q63). */
export type DeviceQuery = ListQuery & { q: string };

/** Deregister picked ids, or every device the filters match, refused if the count changed (Q68). */
/** `device_ids` are signed-in devices; `registration_ids` are apps that never signed in. */
export type DeregisterBody = { device_ids?: string[]; registration_ids?: string[] } | { match: DeviceQuery; expect: number };

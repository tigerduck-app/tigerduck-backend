import type { AccountState } from "@/types/api";

/** POST /api/students/query: one row of the server-paged student list. New; replaces GET /api/users. */
export type StudentRow = {
  /** Internal id, the only id a URL carries (Q63). */
  id: string;
  student_id: string;
  display_name: string;
  created_at: string;
  /** Each signed-in device's platform, once per device. */
  platforms: string[];
  last_active_at: string | null;
  /** Null without a device. */
  account: AccountState | null;
  cloud_sync: boolean | null;
};

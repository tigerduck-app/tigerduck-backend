// Crash reports (Q45, Q60): from MetricKit on Apple, ApplicationExitInfo and
// the app's own uncaught-exception handler on Android. Only the exception
// type and symbolicated top frames are kept, never the exception message.

export type CrashSource = "metrickit" | "exit_info" | "uncaught_handler";

export type CrashRow = {
  id: string;
  /** When the crash happened; MetricKit hands it over at the next launch, up to 24 hours later. */
  at: string;
  received_at: string;
  platform: string;
  app_version: string;
  app_build: string | null;
  os_version: string;
  model: string;
  exception_type: string;
  /** The first frame in the app's own code, symbolicated. */
  top_frame: string;
  source: CrashSource;
  device_id: string;
  client_device_id: string;
  /** The account signed in when it crashed; null when only the device is known (Q60). */
  user_id: string | null;
  student_id: string | null;
  display_name: string | null;
};

export type CrashDetail = CrashRow & {
  frames: { index: number; image: string; symbol: string; location: string | null }[];
  /** False until the release's dSYM or R8 mapping is uploaded. */
  symbolicated: boolean;
  /** Crashes with the same type and top frame in the last 30 days. */
  same_signature: number;
};

export type CrashSummary = {
  last_7d: number;
  devices_7d: number;
  previous_7d: number;
  top: { exception_type: string; top_frame: string; count: number }[];
  starts_at: string;
};

export const SOURCE_LABEL: Record<CrashSource, string> = {
  metrickit: "MetricKit",
  exit_info: "ApplicationExitInfo",
  uncaught_handler: "Uncaught handler",
};

// Devices fixtures over the shared population (./people): the proposed
// server-paged POST /api/devices/query and deregister by ids or by filter,
// plus today's GET /api/devices, which Device lists still calls.

import type { DeviceRow, DevicesPayload } from "@/types/api";
import type { DeviceListRow, DeregisterBody } from "@/pages/devices/types";
import { allDevices, allStudents, clearPushTokens, removeDevices, type Device } from "./people";
import { compareVersions } from "@/lib/version";
import { fail, listMatching, listPage, type Route } from "./util";

const studentOf = () => new Map(allStudents().map((s) => [s.id, s]));

const inOrder = (order: string[]) => (a: string, b: string) => {
  const at = (v: string) => (order.includes(v) ? order.indexOf(v) : order.length);
  return at(a) - at(b) || a.localeCompare(b);
};

export const pushState = (d: Device): DeviceListRow["push"] => (!d.push_token ? "no_token" : d.server_push_enabled ? "on" : "off");

function rows(): DeviceListRow[] {
  const students = studentOf();
  return allDevices().map((d) => {
    const s = d.user_uuid ? students.get(d.user_uuid) : undefined;
    return {
      device_id: d.device_id,
      client_device_id: d.client_device_id,
      user_id: s?.id ?? null,
      student_id: s?.student_id ?? null,
      display_name: s?.display_name ?? null,
      platform: d.platform,
      model: d.model,
      app_version: d.app_version,
      app_build: d.app_build,
      os_version: d.os_version,
      push: pushState(d),
      cloud_sync: d.cloud_sync_enabled,
      last_seen_at: d.last_seen_at,
      created_at: d.created_at,
    };
  });
}

const OPTS = {
  sorts: {
    student_id: (r: DeviceListRow) => r.student_id ?? "",
    display_name: (r: DeviceListRow) => r.display_name ?? "",
    last_seen_at: (r: DeviceListRow) => r.last_seen_at,
    created_at: (r: DeviceListRow) => r.created_at,
    platform: (r: DeviceListRow) => r.platform,
    app_version: (r: DeviceListRow) => r.app_version ?? "",
    os_version: (r: DeviceListRow) => r.os_version ?? "",
    model: (r: DeviceListRow) => r.model,
  },
  facets: {
    platform: (r: DeviceListRow) => r.platform,
    app_version: (r: DeviceListRow) => r.app_version ?? "none",
    push: (r: DeviceListRow) => r.push,
    cloud_sync: (r: DeviceListRow) => (r.cloud_sync === null ? "none" : r.cloud_sync ? "on" : "off"),
    account: (r: DeviceListRow) => (r.user_id ? "signed_in" : "none"),
  },
  facetOrder: {
    account: inOrder(["signed_in", "none"]),
    platform: (a: string, b: string) => a.localeCompare(b),
    app_version: (a: string, b: string) => Number(a === "none") - Number(b === "none") || compareVersions(b, a),
    push: inOrder(["on", "off", "no_token"]),
    cloud_sync: inOrder(["on", "off", "none"]),
  },
  // Either device id, the student id or the name (Q63: the text arrives in the body, never the URL).
  match: (r: DeviceListRow, q: string) =>
    r.device_id.includes(q) ||
    r.client_device_id.toLowerCase().includes(q) ||
    (r.student_id ?? "").toLowerCase().includes(q) ||
    (r.display_name ?? "").includes(q),
};

function deregister(body: DeregisterBody) {
  let signedIn = "match" in body ? [] : (body.device_ids ?? []);
  let anonymous = "match" in body ? [] : (body.registration_ids ?? []);
  if ("match" in body) {
    const hits = listMatching(rows(), body.match, OPTS);
    // The count the operator confirmed must still hold, or nothing is deleted.
    if (hits.length !== body.expect) fail(409, `The filters now match ${hits.length} devices, not ${body.expect}. Nothing was deregistered.`);
    signedIn = hits.filter((r) => r.user_id).map((r) => r.device_id);
    anonymous = hits.filter((r) => !r.user_id).map((r) => r.device_id);
  }
  return { deleted: removeDevices(new Set(signedIn)) + clearPushTokens(new Set(anonymous)) };
}

/** Today's route: newest first, `limit` and `offset`, a search across ids and names. */
function legacy(url: URL): DevicesPayload {
  const limit = Math.min(10_000, Math.max(1, Number(url.searchParams.get("limit") ?? 200)));
  const offset = Math.max(0, Number(url.searchParams.get("offset") ?? 0));
  const s = (url.searchParams.get("search") ?? "").trim().toLowerCase();
  const found = rows().filter((r) => r.user_id && (!s || OPTS.match(r, s)));
  const classOf = new Map(allDevices().map((d) => [d.device_id, d.device_class]));
  const items = found.slice(offset, offset + limit).map(
    (r): DeviceRow => ({
      device_id: r.device_id,
      user_id: r.student_id ?? "",
      user_uuid: r.user_id ?? "",
      client_device_id: r.client_device_id,
      student_id: r.student_id,
      display_name: r.display_name,
      platform: r.platform,
      device_class: classOf.get(r.device_id) ?? "",
      bundle_id: r.platform === "android" || r.platform === "wearos" ? "" : "app.tigerduck.ios",
      apns_env: r.platform === "android" || r.platform === "wearos" ? "" : "production",
      server_push_enabled: r.push === "on",
      has_pts_token: false,
      has_device_token: r.push !== "no_token" && r.platform !== "android",
      has_fcm_token: r.push !== "no_token" && r.platform === "android",
      app_version: r.app_version,
      os_version: r.os_version,
      cloud_sync_enabled: r.cloud_sync,
      last_seen_at: r.last_seen_at,
      created_at: r.created_at,
      updated_at: r.last_seen_at,
    }),
  );
  return { items, total: found.length };
}

export const deviceRoutes: Route[] = [
  ["POST", /^\/api\/devices\/query$/, (_, body) => listPage(rows(), body as Parameters<typeof listPage>[1], OPTS)],
  ["POST", /^\/api\/devices\/deregister$/, (_, body) => deregister(body as DeregisterBody)],
  ["GET", /^\/api\/devices$/, (_, __, url) => legacy(url)],
];

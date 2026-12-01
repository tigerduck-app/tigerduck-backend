// TLS pins fixtures (/api/tls-pins): two pin sets, the watcher's last look at
// each monitored host and the published documents. Pins are random SPKI
// hashes; hosts are example names. Actions publish a new serial until a reload.

import { fail, minutesAgo, OPERATOR, seeded, type Route } from "./util";

const rand = seeded(443);
const spki = () => btoa(String.fromCharCode(...Array.from({ length: 32 }, () => Math.floor(rand() * 256))));
const DAY = 60 * 24;

type Pin = { spki: string; label: string; first_seen_at: string | null; last_seen_at: string | null; source: string; pending?: boolean };
type PinSet = {
  id: string;
  domains: { name: string; include_subdomains: boolean }[];
  pins: Pin[];
  expires_at: string;
  monitored_hosts: string[];
  auto_publish: boolean;
  watch_results: Record<string, unknown>;
  updated_at: string;
  updated_by: string | null;
};
type Doc = { serial: number; key_id: string; issued_at: string; expires_at: string; published_at: string; reason: string };

const root = spki();
const intermediate = spki();
const renewal = spki();
const found = spki();

const chain = (host: string, inter: string) => [
  { subject: `CN=${host}`, issuer: "CN=Example TLS RSA CA G2,O=Example Trust", not_before: "2026-03-02T00:00:00Z", not_after: "2027-03-31T23:59:59Z", spki: spki() },
  { subject: "CN=Example TLS RSA CA G2,O=Example Trust", issuer: "CN=Example Root CA,O=Example Trust", not_before: "2024-01-10T00:00:00Z", not_after: "2034-01-09T23:59:59Z", spki: inter },
];
const watch = (host: string, status: "trusted" | "untrusted" | "error", added: string[] = []) => ({
  checked_at: minutesAgo(41),
  status,
  detail: status === "error" ? "connect timed out after 10 s" : null,
  via_aia: false,
  chain: status === "error" ? [] : chain(host, intermediate),
  added,
});

let sets: PinSet[] = [
  {
    id: "school",
    domains: [{ name: "example.edu", include_subdomains: true }],
    pins: [
      { spki: intermediate, label: "Example TLS RSA CA G2", first_seen_at: minutesAgo(400 * DAY), last_seen_at: minutesAgo(41), source: "watcher" },
      { spki: root, label: "Example Root CA", first_seen_at: minutesAgo(400 * DAY), last_seen_at: minutesAgo(41), source: "watcher" },
      { spki: renewal, label: "Example Root CA R2 (renewal)", first_seen_at: null, last_seen_at: null, source: "operator" },
      { spki: found, label: "Example TLS ECC CA G3", first_seen_at: minutesAgo(2 * DAY), last_seen_at: minutesAgo(41), source: "watcher", pending: true },
    ],
    expires_at: "2027-06-30T00:00:00+00:00",
    monitored_hosts: ["sso.example.edu", "moodle.example.edu", "courses.example.edu"],
    auto_publish: false,
    watch_results: {
      "sso.example.edu": watch("sso.example.edu", "trusted"),
      "moodle.example.edu": watch("moodle.example.edu", "untrusted", [found]),
      "courses.example.edu": watch("courses.example.edu", "error"),
    },
    updated_at: minutesAgo(2 * DAY),
    updated_by: "watcher",
  },
  {
    id: "tigerduck",
    domains: [{ name: "api.example.app", include_subdomains: false }],
    pins: [
      { spki: spki(), label: "Example Edge ECC CA", first_seen_at: minutesAgo(200 * DAY), last_seen_at: minutesAgo(41), source: "watcher" },
      { spki: spki(), label: "Example Edge RSA CA (old)", first_seen_at: minutesAgo(380 * DAY), last_seen_at: minutesAgo(120 * DAY), source: "watcher" },
    ],
    expires_at: "2027-03-31T00:00:00+00:00",
    monitored_hosts: ["api.example.app"],
    auto_publish: true,
    watch_results: { "api.example.app": watch("api.example.app", "trusted") },
    updated_at: minutesAgo(30 * DAY),
    updated_by: OPERATOR,
  },
];

let docs: Doc[] = [12, 11, 10, 9].map((serial, i) => ({
  serial,
  key_id: "pin-key-2026",
  issued_at: minutesAgo((30 + i * 45) * DAY),
  expires_at: "2027-03-31T00:00:00+00:00",
  published_at: minutesAgo((30 + i * 45) * DAY),
  reason: ["pins added", "expiry extended", "pins removed", "resigned"][i],
}));

const STALE_MS = 90 * DAY * 60_000;
const withStale = (s: PinSet) => ({
  ...s,
  pins: s.pins.map((p) => ({ ...p, stale: p.last_seen_at !== null && Date.now() - Date.parse(p.last_seen_at) > STALE_MS })),
});

function publish(reason: string) {
  const serial = docs[0].serial + 1;
  const now = new Date().toISOString();
  docs = [{ serial, key_id: "pin-key-2026", issued_at: now, expires_at: sets[0].expires_at, published_at: now, reason }, ...docs];
  return { ok: true, serial };
}

function change(id: string, edit: (s: PinSet) => PinSet) {
  if (!sets.some((s) => s.id === id)) fail(404, "pin set not found");
  sets = sets.map((s) => (s.id === id ? { ...edit(s), updated_at: new Date().toISOString(), updated_by: OPERATOR } : s));
}

export const tlsPinRoutes: Route[] = [
  ["GET", /^\/api\/tls-pins$/, () => ({ sets: sets.map(withStale), documents: docs })],
  [
    "POST",
    /^\/api\/tls-pins\/sets\/([^/]+)\/pins$/,
    ([id], body) => {
      const { spki: key, label } = body as { spki: string; label: string };
      if (!/^[A-Za-z0-9+/]{43}=$/.test(key ?? "")) fail(422, "spki must be a base64 SHA-256 hash");
      change(id, (s) => ({ ...s, pins: [...s.pins, { spki: key, label, first_seen_at: null, last_seen_at: null, source: "operator" }] }));
      return publish("pins added");
    },
  ],
  [
    "POST",
    /^\/api\/tls-pins\/sets\/([^/]+)\/pins\/remove$/,
    ([id], body) => {
      const key = (body as { spki: string }).spki;
      change(id, (s) => ({ ...s, pins: s.pins.filter((p) => p.spki !== key) }));
      return publish("pins removed");
    },
  ],
  [
    "PUT",
    /^\/api\/tls-pins\/sets\/([^/]+)\/monitored-hosts$/,
    ([id], body) => {
      change(id, (s) => ({ ...s, monitored_hosts: (body as { hosts: string[] }).hosts }));
      return { ok: true, serial: null };
    },
  ],
  [
    "PUT",
    /^\/api\/tls-pins\/sets\/([^/]+)\/expires-at$/,
    ([id], body) => {
      change(id, (s) => ({ ...s, expires_at: (body as { expires_at: string }).expires_at }));
      return publish("expiry extended");
    },
  ],
  [
    "PUT",
    /^\/api\/tls-pins\/sets\/([^/]+)\/auto-publish$/,
    ([id], body) => {
      change(id, (s) => ({ ...s, auto_publish: (body as { enabled: boolean }).enabled }));
      return { ok: true, serial: null };
    },
  ],
  [
    "POST",
    /^\/api\/tls-pins\/publish$/,
    (_, body) => {
      const approve = (body as { approve: Record<string, string[]> }).approve ?? {};
      sets = sets.map((s) => ({ ...s, pins: s.pins.map((p) => ((approve[s.id] ?? []).includes(p.spki) ? { ...p, pending: false } : p)) }));
      return publish("pins added");
    },
  ],
  ["POST", /^\/api\/tls-pins\/resign$/, () => publish("resigned")],
];

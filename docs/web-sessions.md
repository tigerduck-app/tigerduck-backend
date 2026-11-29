# TigerDuck Web sessions: the `/v4` contract

Status: built on the local branch `feat/web-sessions`, 2026-11-29; Sam and xinshou decide whether and how it lands. It is the wire contract for B1–B8 of the web overhaul design (tigerduck-web, `docs/superpowers/specs/2026-11-29-web-overhaul-design.md`, which calls this file `docs/web-session-api.md`).

TigerDuck Web (`https://web.tigerduck.app`) signs in by pairing with a signed-in app. The browser shows a QR code, the app approves it, and the browser gets a read-only web session:
- **The refresh credential** is an `HttpOnly` cookie that page scripts cannot read.
- **The access token** lives in the page's memory only.
- **What it can read:** `GET /v4/sync/full`, and no other route that needs a session. Reading it changes nothing on the server.

## 1. Routes

These routes are on `/v4` only, and `/v3` gains none. Errors use the `/v4` envelope (`docs/api-v4.md`) with the codes in section 9. Bodies are JSON, and times are ISO 8601 with an offset, as elsewhere.

**Browser routes** (TigerDuck Web, no Bearer token):

| # | Method, path | Auth | Request | 2xx | Other statuses |
|---|---|---|---|---|---|
| W1 | POST `/v4/web-auth/pairings` | none | `{}` | `pairing_id, code, poll_secret, confirmation_number, expires_at, expires_in, poll_interval` | 429 |
| W2 | POST `/v4/web-auth/pairings/{pairing_id}/poll` | poll secret | `poll_secret` | waiting: `status:"pending", expires_in`; approved: `status:"approved", access_token, token_type, expires_in, user{student_id, display_name}`, plus the cookie | 404 `pairing_not_found`; 409 `pairing_expired`, `pairing_denied`, `pairing_cancelled`, `pairing_used`; 422 `invalid_request` (a `pairing_id` that isn't a UUID); 429; 503 `auth_not_configured` |
| W3 | POST `/v4/web-auth/pairings/{pairing_id}/cancel` | poll secret | `poll_secret` | 204 | 404 `pairing_not_found`, 409 `pairing_used`, 422 `invalid_request` (as W2), 429 |
| W4 | POST `/v4/web-auth/session/refresh` | cookie | none | `access_token, token_type, expires_in, user{student_id, display_name}` | 401 `web_session_missing`, `web_session_ended`; 429; 503 `auth_not_configured` |
| W5 | POST `/v4/web-auth/session/sign-out` | cookie, if any | none | 204 | |

Every browser route also answers 403 `origin_not_allowed` (section 3, "Cross-site protection").

**No caching:** every answer of W1 to W5 and of `GET /v4/sync/full`, errors included and an app session's snapshot too, carries `Cache-Control: no-store`. They hold secrets, tokens and a student's data, which must stay out of a shared computer's browser cache and any proxy's. The public reads the web makes (`/v4/calendar/*`, `/v4/bulletins*`) keep their own caching.

**App routes** (Bearer, an app session):

| # | Method, path | Request | 2xx | Other statuses |
|---|---|---|---|---|
| A1 | POST `/v4/web-pairings/inspect` | `code` | `confirmation_number, client{…}, created_at, expires_at, expires_in` | 400 `device_id_required`; 404 `pairing_not_found`; 409 `pairing_expired`, `pairing_used`, `pairing_cancelled`, `pairing_denied`; 429 |
| A2 | POST `/v4/web-pairings/approve` | `code` | as A1 | as A1 |
| A3 | POST `/v4/web-pairings/deny` | `code` | 204 | as A1 |
| A4 | GET `/v4/web-sessions` | | `items[{id, client{…}, created_at, last_used_at, expires_at, idle_expires_at, approved_by_this_device}]` | |
| A5 | DELETE `/v4/web-sessions/{web_session_id}` | | 204 | 404 `web_session_not_found` |
| A6 | DELETE `/v4/web-sessions` | | `ended` | |

- **Every app route** also answers 401 `missing_bearer_token`, `invalid_access_token`, `session_revoked` or `session_user_mismatch`, and 403 `read_only_session` to a web session.
- **Every route** answers 422 `invalid_request` and 500 `internal_error`.
- **Read-only sessions:** every Bearer route answers a web session with 403 `read_only_session`, except `GET /v4/sync/full` (section 4).

## 2. Pairing (B1)

### Its life

1. **W1 creates a pairing.** Its response carries:
   - `code`: 43 base64url characters (256 random bits). It goes only into the QR code, as the link `<site>/WEBLOGIN#<code>`, where the site is the web page's own origin (`https://web.tigerduck.app` in production). The fragment never reaches a server. The app never loads the link: it reads the code and sends it only to its own backend.
   - `poll_secret`: the same size. It stays in the page's memory and never goes into a URL or the QR code.
   - `confirmation_number`: 4 random digits, `"0000"` to `"9999"`, which the page shows beside the QR code.
   - `expires_in` is 120 and `poll_interval` is 2.

   The server keeps only SHA-256 hashes of `code` and `poll_secret`.
2. **The web polls W2** every `poll_interval` seconds until `expires_at`, then starts a new pairing. A page that leaves the sign-in screen cancels its pairing (W3).
3. **The app reads the code** from the QR code, or from the link opened by the system camera, and calls A1. It shows what is asking (browser, OS and place) and the confirmation number. It asks the student to approve only if the number matches the one in the browser.
4. **A2 approves and A3 denies.** Either succeeds only on a pending pairing before `expires_at`.
5. **The first W2 after the approval picks the session up.** It creates the web session, sets the cookie and returns the access token. The pairing is then used, and every later call on it gets 409 `pairing_used`.
   - **Late:** a W2 more than 30 s after the approval gets 409 `pairing_expired`, and creates nothing.
   - **A lost W2 reply** can't be fetched again, so the web starts a new pairing. The session that reply created is held by nobody. The app lists it until its idle limit ends it, and the student can end it there.
   - **The approver gone:** when the approving device has signed out, or the account is no longer active, by the pickup, W2 gets 409 `pairing_cancelled`, and creates nothing.

### States

| State | W2 | W3 | A1 | A2 | A3 |
|---|---|---|---|---|---|
| pending, before `expires_at` | 200 `pending` | 204, becomes cancelled | 200 | 200, becomes approved | 204, becomes denied |
| approved, within 30 s | 200 `approved`: picks up, becomes used | 204: the approval is dropped | 409 `pairing_used` | 409 `pairing_used`¹ | 409 `pairing_used` |
| used | 409 `pairing_used` | 409 `pairing_used` | 409 `pairing_used` | 409 `pairing_used`¹ | 409 `pairing_used` |
| denied | 409 `pairing_denied` | 204 | 409 `pairing_denied` | 409 `pairing_denied` | 409 `pairing_denied`² |
| cancelled | 409 `pairing_cancelled` | 204 | 409 `pairing_cancelled` | 409 `pairing_cancelled` | 409 `pairing_cancelled` |
| expired (pending past `expires_at`, or approved and not picked up within 30 s) | 409 `pairing_expired` | 204 | 409 `pairing_expired` | 409 `pairing_expired` | 409 `pairing_expired` |

¹ 200 again from the device that approved it. ² 204 again from the device that denied it. So an app that lost a reply can retry. Any other device or account gets the 409.

### Races and lookups

- **Races:** every change locks the pairing row, and the first change wins.
  - **Two approvals:** the second gets 409 `pairing_used`.
  - **An approval and a cancel:** whichever locks first wins.
  - **An approval at or after `expires_at`:** 409 `pairing_expired`.
  - **Two W2 racing for the pickup:** one gets the session, the other gets 409 `pairing_used`.
- **Unknown pairings:** any of these answers 404 `pairing_not_found`, so a guess learns nothing:
  - an unknown `pairing_id`;
  - a wrong `poll_secret`;
  - an unknown `code`.
- **A `pairing_id` that isn't a UUID** (W2, W3) is refused with 422 `invalid_request` before anything else runs: no limit counts it and nothing of it is kept. Another spelling of the same UUID (upper case, without hyphens) names the same pairing.

### Who may approve

An app session (not a web session) of an active account, whose device is registered, on any app platform. A session with no device id gets 400 `device_id_required`. No route here creates a user, so "existing TigerSync accounts only" holds by construction.

### What the app shows: `client`

W1 records it. A1, A2 and A4 return it:

```json
{"browser": "Chrome", "os": "macOS", "city": "Taipei", "region": "Taipei City", "country": "TW", "latitude": 25.0, "longitude": 121.6, "network": "203.0.113.0/24"}
```

- **`browser` and `os`:** from W1's `User-Agent`, one of a short list, or null.
  - Browsers: Chrome, Safari, Firefox, Edge, Opera, Samsung Internet.
  - Systems: iOS, iPadOS, Android, macOS, Windows, Linux, ChromeOS.
  - The raw `User-Agent` is not stored.
- **`city`, `region` and `country`:** from Cloudflare's visitor location headers (`CF-IPCity`, `CF-Region`, `CF-IPCountry`). `country` is ISO 3166-1 alpha-2, which the apps turn into a localized name.
  - These headers are read only when the new setting `TIGERDUCK_WEB_PAIRING_LOCATION_HEADERS` is on.
  - Turn it on only where every request reaches the API through Cloudflare; anything else could forge them.
  - Off, all three are null.
- **`latitude` and `longitude`:** a map point for the approve screen, from `CF-IPLatitude` and `CF-IPLongitude`, read under the same setting as the place, and null when it is off.
  - **Coarse only:** both are numbers rounded to one decimal place, about 11 km, so the backend never keeps a finer location.
  - **Checked:** a value that isn't a finite number within −90..90 (latitude) or −180..180 (longitude) is null.
  - **Storage:** they sit in the `client` JSON beside the other fields, in the pairing and then the web session, so they need no migration.
- **`network`:** the client's address cut to its /24 (IPv4) or /48 (IPv6). It comes from the same client address the sign-in limiter uses (`forwarded_allow_ips`).

The apps show "<browser> on <os>, <city, or else country, or else network>".

### Rate limits

These limiters are in-process, like the existing ones:
- **W1:** 30 per minute per client address. A campus behind one address renews about one pairing per open sign-in screen every 2 minutes.
- **W2 and W3 together, per client address:** 1,800 per minute, counted first, whatever the pairing id. That is what 60 sign-in screens polling every 2 seconds send, and 60 is as many as W1's limit keeps open from one address (30 a minute, each living 2 minutes).
- **W2 and W3 together, per pairing:** 60 per minute, counted only for a request with the pairing's poll secret. A wrong or unknown one spends only its address's budget, so knowing a pairing id, which is in the URL and so in access logs, can't use up the page's budget.
- **A1 to A3 together:** 20 per minute per account.

Over a limit: 429 `rate_limited`, with a `Retry-After` header and a `retry_after` field, both in seconds.

**A client address,** in these limits and W4's, is an IPv4 address, or an IPv6 address's /64. A host or a LAN is usually given a whole /64, so it counts as one address, as everyone behind a NAT does on IPv4.

**Memory:** each of the web's limiters (these and W4's) keeps at most 10,000 counters, about 10 MB, so a flood of new addresses or pairing ids can't grow memory without bound. A counter still in its window is never dropped, since that would hand a blocked client a fresh budget:
- **A counter whose window has passed** goes first, to make room.
- **While a limiter is still full of live counters,** a new client of a per-address limit counts under its network, the /24 or /48 that `network` shows the app, at the same limit. A flood rotating through one network's addresses then shares a single budget, and clients of other networks go on as before.
- **A limit on one object,** a pairing's polls, a web session's refreshes or an account's A1 to A3, counts a new object in one of 1,000 buckets instead (`OVERFLOW_BUCKETS`), picked by a hash of its id under a key the server draws when it starts, never by the caller's network. So polling a pairing from another network spends the same budget, one session or account can use up only its own bucket's, and nobody can tell which ids share one.
- **With 1,000 networks counted that way too,** any further new client of a per-address limit counts in one shared counter, at the same limit, until a counter's window passes and makes room. The buckets fit in those 1,000, so an object's limit never reaches it.
- **Once a window passes and makes room,** a new counter, a client's or object's own or a network's, starts with the attempts still in the window of the counter its client would have counted in instead: its network's or bucket's, or the shared one. They are all taken as made at the last of them, so they leave the window together, a window after it. That errs toward limiting, and keeps two numbers rather than a copy of up to 1,800 times. So a client blocked under its network or bucket, or in the shared counter, stays blocked until those attempts leave the window, however room frees.

### Storage

Pairings are deleted a day after they expire, by the nightly session retention job, oldest first, 5,000 per transaction (`PRUNE_BATCH_ROWS`) and each without the statement timeout, so however many a day brought, the purge finishes. They keep no client address beyond `network`. Nothing logs a code, a poll secret, a cookie or a token.

## 3. The web session (B2, B4)

A web session is one `auth_sessions` row with `kind = 'web'`, created at the pickup:
- **No device:** `device_id` is NULL.
- **What it records:** the device that approved it (`approved_by_device_id`) and the `client` object.
- **No rotation:** its cookie token never rotates, so one row serves the session's whole life.

### Lifetimes

- **Absolute:** 30 days from the pickup (`expires_at`).
- **Idle:** 14 days from the pickup or the last refresh (`last_used_at`). A refresh after that is refused, and ends the session.
- **Access token:** 900 s (`auth_access_token_ttl_seconds`), never past `expires_at`. `expires_in` says how long it lasts.

### The access token

- **The JWT:** the apps' HS256 JWT (`sub, sid, token_use:"access", iss, aud, iat, exp`), with no `did` and with `scope: "read"`.
- **What counts as read-only:** a token with any `scope` claim, and any token of a `kind = 'web'` session, whatever its claims.

### The cookie

| Attribute | Production | Development (`TIGERDUCK_ENV=development`) |
|---|---|---|
| Name | `__Secure-tigerduck_web` | `tigerduck_web` |
| Value | 64 base64url characters (384 random bits); the server stores only its HMAC-SHA-256 in `refresh_token_hash`, keyed by `auth_refresh_hmac_key`, as for app refresh tokens | same |
| `Path` | `/v4/web-auth/session` (follows `api_v4_base_path`) | same |
| `Domain` | none: host-only, so `api.tigerduck.app` and none of its subdomains | none: `localhost` |
| `HttpOnly` | yes | yes |
| `Secure` | yes | no (plain `http://localhost`) |
| `SameSite` | `Strict` | `Strict` |
| `Max-Age` | until `expires_at` (30 days) | same |

- **Set** only by W2's pickup, and never re-set by W4.
- **Cleared** (`Max-Age=0`, same name and `Path`) by W5, and by any W4 that answers `web_session_ended`.
- **Same site:** `SameSite=Strict` works because `web.tigerduck.app` and `api.tigerduck.app` are one site (`tigerduck.app`), as are `localhost:5173` and `localhost:40000`. A web served from another site would need a new contract.

### W4: refresh

- **What it reads:** only the cookie. It takes no body.
- **No cookie:** 401 `web_session_missing`.
- **Refused** with 401 `web_session_ended`, and the cookie cleared, when any of these holds:
  - the cookie matches no `kind = 'web'` row;
  - the row is revoked;
  - the row is past `expires_at` or its idle limit (then it is revoked as `expired`);
  - its account is not active;
  - its approving device has signed out.
- **Otherwise** it sets `last_used_at` to now and returns a new access token.
- **No rotation,** so several tabs and reloads refresh side by side without signing each other out.
- **Limits:**
  - 30 per 10 minutes per web session;
  - 30 per minute per client address (an IPv6 /64, as in section 2), counting only cookies that match no live web session.

  It does not share `/auth/refresh`'s per-address limiter, so a campus behind one address gets no 429s.
- **Kept apart from app refresh:** `/v3` and `/v4` `/auth/refresh` refuse a web session's token with 401 `invalid_refresh_token`. W4 refuses an app's refresh token with 401 `web_session_ended`. Neither route turns one kind into the other.

### W5: sign-out

- **Revokes** the row as `logout`, when the cookie matches a live web session.
- **Always clears the cookie** and answers 204, even with no cookie or an unknown one.
- **Immediate:** the session's access tokens stop working at once, because `require_user` reads the row on every request.

### Cross-site protection

On every browser route, W1 to W5:
- **`Origin`** must be sent, and must be one of the web's origins (section 7). Otherwise: 403 `origin_not_allowed`.
- **`Sec-Fetch-Site`,** when sent, must be `same-origin` or `same-site`. Otherwise: 403 `origin_not_allowed`.

This is the portal's `_is_cross_site` check, made stricter: a missing `Origin` is refused, because only a browser calls these routes.

### What the web does

- **The access token:** in memory only.
- **On load:** W4. A 401 means the sign-in screen.
- **Before the access token expires,** or on 401 `invalid_access_token` from `/v4/sync/full`: W4 once, then replay once.
- **On 401 `session_revoked`** from `/v4/sync/full`, or on `web_session_ended`: the sign-in screen.
- **Credentials:** `credentials: "include"` on W2, W4 and W5 only, and `"omit"` everywhere else.

### Room for more methods

The session (the cookie, W4, W5, read only, A4 to A6) doesn't know how it started. Pairing is one method under `/v4/web-auth/pairings`. A later web password or OAuth method adds its own route under `/v4/web-auth/`, ending in the same cookie and the same response as W2's pickup.

## 4. Read only (B2)

`require_user` (`server/auth/dependencies.py`) refuses a read-only session on every route it guards with 403 `read_only_session`, except:

| Method | Path |
|---|---|
| GET | `/v4/sync/full` |

That is the whole allowlist:
- **No patterns:** it names the route, so a new route is refused until someone adds it there.
- **Nothing else needs an entry:** W1 to W5 take no Bearer token, and the public routes the web reads (`/v4/calendar/*`, `/v4/bulletins*`) take none.

So a read-only session gets 403 on:
- **All of `/v3`,** `GET /v3/sync/full` included. The body there is `{"detail":"read_only_session"}`.
- **Every other `/v4` route:** uploads, deletes, overrides, settings, devices, schedule, Live Activities, subscriptions, credentials, the course catalog, `GET /v4/sync`, `GET /v4/sync/revision`, and A1 to A6.

The check runs after the session check, so an ended web session gets 401 `session_revoked` first. A test walks every mounted route that depends on `require_user`. It fails if a read-only token gets anything but 403 from a route outside the allowlist.

## 5. No sync side effects (B3, B7)

**B7: a web session is no device.**
- **No device row:** pairing and pickup create no `user_devices` row, and nothing uses `platform="web"`.
- **No device id:** the session's `device_id` is NULL, a check constraint holds `kind = 'web'` rows to that, and its tokens carry no `did`.

**B3: with a read-only session, `GET /v4/sync/full`:**
- writes no `sync_log_entries` row (today's "Full sync fetched");
- skips no pending push delivery (today `_cancel_pending_deliveries_for_device` marks a device's account-wide deliveries `skipped`);
- sets no `last_seen_at` on any device, the approving phone included;
- commits nothing, and returns the same protocol-2 snapshot an app gets, scrubbed as section 8 says.

`require_user` writes nothing for a web session either:
- **`first_used_at`** is set at the pickup.
- **Bringing back a device:** with no device, it has none to bring back.

**What follows:**
- **The Moodle sync:** `has_syncing_device` never counts a web session. An open tab never keeps a student's server sync jobs or course announcement polls going, and never extends the 90 days (`sync_job_device_active_days`) the server uses a stored Moodle token for.
- **Retirement and reauth:** device retirement's live-session test is per device, so a web session keeps no phone registered. Session reauth pushes look only at devices.
- **The stored Moodle token:** `forget_credentials_once_signed_out` counts devices, so a web session never keeps one once the last device signs out.
- **Phones:**
  - Pushes, the change log and sync triggers don't change, so phones get the same pushes and sync state whether a web tab is open or not.
  - A web session never removes a phone or its sessions.

**What a web session writes:**
- its pairing (W1 to W3);
- its own `auth_sessions` row: created at the pickup, `last_used_at` on W4, and `revoked_at` on W5 or at a limit.

A1 to A3 write only the pairing.

## 6. Web sessions in the app (B6)

**A4** lists the account's live web sessions (not revoked, and within `expires_at` and the idle limit), newest first:

```json
{"items": [{"id": 4211, "client": {"browser": "Chrome", "os": "macOS", "city": null, "region": null, "country": "TW", "latitude": null, "longitude": null, "network": "203.0.113.0/24"},
            "created_at": "2026-11-29T08:00:00+00:00", "last_used_at": "2026-11-29T09:14:00+00:00",
            "expires_at": "2026-12-29T08:00:00+00:00", "idle_expires_at": "2026-12-13T09:14:00+00:00",
            "approved_by_this_device": true}]}
```

- **`last_used_at`:** the pickup or the last refresh, which happens on each page load and about every 15 minutes in an open tab.
- **`idle_expires_at`:** `last_used_at` plus 14 days. The session ends at `idle_expires_at` or `expires_at`, whichever comes first.

**A5** ends one session, revoked as `ended_by_app`:
- 204, also when it had already ended;
- 404 `web_session_not_found` for an id that isn't one of the account's web sessions.

**A6** ends them all and answers `{"ended": <n>}`.

Any of the account's app sessions may list and end any of its web sessions. A web session may not: it gets 403.

### Signing out on the phone

Ending a phone's TigerSync session ends the web sessions that phone approved (`approved_by_device_id`), in the same transaction. These paths do it:
- **`DELETE /v3/devices/{client_device_id}` and its `/v4` twin:** the apps' sign-out.
- **`POST /v3/auth/logout`** from that device.
- **The portal's device deregister.**
- **Device retirement** (`server/auth/retirement.py`).
- **Another student's sign-in on that phone:** the device row is deleted, and its web sessions with it.
- **The portal's account deregister:** the account's rows are deleted.

They are revoked as `approver_signed_out`, under the account lock that every sign-in and sign-out takes (`lock_accounts`):
- **The pickup takes the same lock** and checks that the approving device is still registered, so a sign-out racing a pickup can't leave a web session behind.
- **Signing in again** on the same phone doesn't bring one back.
- **A second guard:** `require_user` and W4 also refuse a web session whose approving device has been deleted.
- **Other devices:** web sessions approved by the student's other devices go on.

A suspended account's web sessions stop, as its app sessions do (`user_is_active`).

## 7. CORS (B5)

**The web's origins:**
- **The new setting `TIGERDUCK_WEB_ORIGINS`** (comma-separated). Its default is `https://web.tigerduck.app`.
- **`http://localhost:5173`** is added only when `TIGERDUCK_ENV=development`.

Only these routes answer CORS, and only to those origins. The six GETs need no credentials: the web reads `/v4/sync/full` with its Bearer token in an `Authorization` header (`credentials: "omit"`), and the calendar and bulletin routes with no token and no cookie at all.

| Method | Path | Credentials |
|---|---|---|
| GET | `/v4/sync/full` | no |
| GET | `/v4/calendar/semesters` | no |
| GET | `/v4/calendar/course-changes` | no |
| GET | `/v4/bulletins/taxonomy` | no |
| GET | `/v4/bulletins` | no |
| GET | `/v4/bulletins/{bulletin_id}` | no |
| POST | `/v4/web-auth/pairings` | no |
| POST | `/v4/web-auth/pairings/{pairing_id}/poll` | yes |
| POST | `/v4/web-auth/pairings/{pairing_id}/cancel` | no |
| POST | `/v4/web-auth/session/refresh` | yes |
| POST | `/v4/web-auth/session/sign-out` | yes |

- **A preflight** (`OPTIONS` with `Access-Control-Request-Method`) from an allowed origin, for a row above, gets 204 with:
  - `Access-Control-Allow-Origin: <origin>`;
  - `Access-Control-Allow-Methods: <that method>`;
  - `Access-Control-Allow-Headers: Authorization, Content-Type`;
  - `Access-Control-Max-Age: 600`;
  - `Vary: Origin`;
  - `Access-Control-Allow-Credentials: true`, on the three credentialed rows only.
- **A response** on those routes to an allowed origin, errors and 304s included, gets:
  - `Access-Control-Allow-Origin: <origin>`;
  - `Access-Control-Expose-Headers: Retry-After`;
  - `Vary: Origin`;
  - `Access-Control-Allow-Credentials: true`, on the credentialed rows.
- **Anything else** gets no CORS headers, so a browser refuses it: another origin, another route or method, all of `/v3`, and the app routes A1 to A6. A preflight there gets what it gets today, 405 on `/v4`.
- **Caching:** every answer of those routes carries `Vary: Origin`. If Cloudflare ever caches them, it must vary on `Origin` too. W1 to W5 and `/v4/sync/full` also say `no-store` (section 1), so nothing caches those.

## 8. No Moodle token in served HTML (B8)

**Where:** the `intro_html` and `moodle_url` of each assignment in `GET /v4/sync/full`, the one route a web session reads them from.
- **Web sessions only:** an app session's `/v3` and `/v4` answers stay byte for byte as they are, so the web changes nothing phone users get.
- **On the way out:** stored rows don't change.

**What counts as a token:**
- **Token parameters:** any `name=value` whose name ends in `token`, in any case (`token`, `wstoken`, `WSTOKEN`, `privatetoken` and so on), whether or not a separator stands before it.
- **Path keys:** a `tokenpluginfile.php/<key>/…` path, with backslashes for slashes too, as a browser reads them in an https path.

**Any encoding:** names, `=` and the separators are matched after decoding, repeatedly, up to 32 rounds; a text still changing after that counts as carrying a token:
- HTML character references: `&amp;`, `&#38;`, `&#x26;`, `&#116;` and the rest;
- percent-encoding: `%26`, `%3D`, `%74oken`, and double-encoded forms such as `%2526`.

**What hides nothing:** while matching, and only then, the scrub ignores:
- tabs and line breaks, which a URL parser drops (`ws&#9;token`);
- every character that shows as nothing: Unicode's format characters (category Cf: the soft hyphen, zero-width space, joiners, BOM) and its other default-ignorable code points (variation selectors, the combining grapheme joiner, Hangul fillers and the like), raw or as references.

What is served keeps every one of these characters, so emoji sequences and flags stay whole.

**First, a bound:** a field longer than 262,144 characters (`MAX_SCRUB_CHARS`, 256 Ki) is served as null, as an unsafe field, without being decoded or read, whether or not it carries a token: telling would take the decoding, which may pass over the field 32 times. A teacher's intro rarely nears that length (an image pasted inline as a `data:` URL could); a hostile upload can. An app session gets such a field as stored.

**Then a cheap look:** the whole field, decoded and without what hides nothing, is searched for `token`, or for a head of `token` right before a tag and its tail right after one. A field with neither can't carry a token however its markup falls, and is served exactly as stored without being read. That keeps a tokenless intro, the common case, at about 30 ms per megabyte, a flood of `&` or `<` included. Below the bound the worst case, look and read together, is about 0.2 s and a few megabytes.

**A budget per response:** the scrub of a response's assignments runs in a worker thread, not on the event loop, after the snapshot's database connection is back in the pool. It checks for about 2 s at most (`SCRUB_BUDGET_SECONDS`). Past that nothing more is decoded: every `intro_html` and `moodle_url` not checked by then is served as null, as an unsafe field (an empty one stays empty). The clock is read before each field, so an assignment whose intro ends past the budget is served that intro, checked, and a null `moodle_url`. A student's realistic intros take about a tenth of a second (measured: 500 intros with a token, or 2,000 without), so only a hostile upload reaches the budget. 100 of the slowest intros under the bound stop there, at about 2 s, with 90 of them null, and so do 20,000, or 200,000, assignments with 512-character nested percent-encoded URLs.

**How:** the HTML is read as a browser's tokenizer reads it, with Python's `html.parser`, which follows the HTML standard for tags, comments and character references. It mirrors the web's sanitizer (`src/lib/sanitize.ts` in tigerduck-app-web):
1. **Text:** the text a student sees is joined across inline markup, so markup can't cut a token from its name or its value (`?<b>token=</b><secret>`, `tok<!---->en=`, a `>` inside a quoted attribute).
   - **Runs:** the joined text is cut into runs at whitespace, as JavaScript's `\s` reads it except for U+FEFF (U+3000 and line breaks included). A block boundary (`p`, `li`, `br`, `div`, table cells and the like) also ends a run, so a value never reaches into the next block.
   - **What goes:** every character of a run that carries a token is removed from the text nodes that hold it. All markup, and all the text around the run, stays as it was.
2. **Attributes:** an attribute whose value or name carries a token goes, with every other copy of that name in the tag (a browser keeps the first, so the next must not take its place), and its tag is written again without it (names in lower case, values double-quoted). A tag whose name carries one goes whole.
3. **Other markup:** an end tag, a comment, a declaration, a processing instruction, or source that no construct took (an unclosed tag at the end), goes whole if it carries a token.
   - **Raw text:** a token inside a raw-text element (`style`, `script`, `title`, `textarea` and the like) takes the whole element, since a cut inside it could make its end tag early.
   - **Nothing turns live:** where a cut leaves a literal `<` right before a letter, `/`, `!` or `?`, a space keeps them apart, so removed markup never joins a `<` to the text after it.
   - **Foreign content:** inside `<svg>` or `<math>` a browser reads `style`, `script` and the other raw-text elements as markup, where `html.parser` reads text, so the two may differ from there on. A field that needs a cut there is served as null.
4. **`moodle_url`:** a URL that carries a token is served as null, as the web drops such a link, and so is one the budget above left unchecked.
5. **No token:** everything else stays byte for byte, and a field without a token is served exactly as stored.
6. **Linear time:** the read takes about 0.2–0.9 µs per character, in the worker thread, and keeps a few bytes per construct.

The web also drops such URLs itself, as the design's second guard.

**Not done here,** for the backend owners to decide: scrubbing for every reader, and at upload so the token isn't stored either (section 11).

## 9. New error codes on `/v4`

Each gets its English message in `api_v4.CODES`.

| Status | Code | When |
|---|---|---|
| 401 | `web_session_missing` | W4 without the cookie |
| 401 | `web_session_ended` | W4 with a cookie of no live web session; the cookie is cleared |
| 403 | `read_only_session` | a read-only session outside the allowlist |
| 403 | `origin_not_allowed` | W1 to W5 without an allowed `Origin`, or a cross-site `Sec-Fetch-Site` |
| 404 | `pairing_not_found` | an unknown pairing id, poll secret or code |
| 404 | `web_session_not_found` | A5 with an id that isn't one of the account's web sessions |
| 409 | `pairing_expired` | past `expires_at`, or picked up more than 30 s after the approval |
| 409 | `pairing_used` | approved by another device, or already picked up |
| 409 | `pairing_cancelled` | the web gave it up (W3), or the approving device signed out before the pickup |
| 409 | `pairing_denied` | the app denied it |
| 429 | `rate_limited` (with `retry_after`) | the limits in sections 2 and 3 |

A1 to A3 also use the existing 400 `device_id_required`.

None of these is a 410: on `/v4`, a 410 means only "update the app" (`docs/api-v4.md`, decision 3).

## 10. Storage

**One Alembic migration:**
- **`auth_sessions` columns:**
  - `kind varchar(8) NOT NULL DEFAULT 'app'`, `app` or `web`;
  - `approved_by_device_id uuid NULL`, referencing `user_devices` `ON DELETE CASCADE`, with an index where it is not null;
  - `client jsonb NULL`.
- **`auth_sessions` checks:**
  - `kind IN ('app', 'web')`;
  - `kind = 'app' OR device_id IS NULL`;
  - `chk_revoked_reason` adds `ended_by_app` and `approver_signed_out`.
- **`web_pairings`:**
  - `id uuid`, `code_hash` (unique), `poll_secret_hash`, `confirmation_number`, `client jsonb`;
  - `status`: `pending`, `approved`, `denied`, `cancelled` or `used`;
  - `created_at`, `expires_at`, with an index on `expires_at`;
  - `user_id`, referencing `users`, set null when the account goes;
  - `decided_by_device_id`, referencing `user_devices`, set null when the device goes, so the page's next W2 still gets its 409 (`pairing_cancelled` for an approval, `pairing_denied` for a denial);
  - `decided_at`, `picked_up_at`;
  - `web_session_id`, referencing `auth_sessions`, set null.
- **The downgrade:** it deletes the `kind = 'web'` sessions and `web_pairings`, then the columns, and puts the old checks back.
- **MIGRATE.md** gets a section.

**The portal:**
- **Device deregister:** `_sign_out` in `portal/app/routes/devices.py` also revokes the web sessions the deregistered devices approved.
- **The Userbase counts** read `auth_sessions.issued_at` and go on counting app sessions only.

## 11. Choices beyond the design, for sign-off

- **Paths:**
  - The browser's routes are under `/v4/web-auth/`.
  - The app's are `/v4/web-pairings/*`, plus `/v4/web-sessions` as the design names it.
  - The cookie's `Path` is only `/v4/web-auth/session`, so the cookie reaches W4 and W5 and nothing else.
- **A1 (inspect)** gives the app what to show before it approves.
- **A2 and A3 are idempotent** for the device that made the decision.
- **The session is created at the pickup** (the first W2 after the approval), not at A2, so the cookie's secret exists only in that reply:
  - the pickup must come within 30 s of the approval;
  - a lost W2 reply means a new pairing.
- **The pairing's end states are 409s,** and an unknown pairing, code or poll secret is 404. None is a 410.
- **The cookie:**
  - host-only (no `Domain` attribute), which is narrower than `Domain=api.tigerduck.app`;
  - named with `__Secure-` in production.
- **The `Origin` check** covers every browser route (W1 to W5), not only the cookie routes, and a missing `Origin` is refused.
- **CORS** is a list of routes, not all of `/v4`, with credentials on W2, W4 and W5 only.
- **The access token** never outlives the session's absolute limit.
- **A web session is tied to the device that approved it.** Its sign-out ends the session by every path in section 6, which needs a change to the portal's device deregister.
- **The place** comes from Cloudflare's headers only behind a new opt-in setting. Otherwise the app sees only a /24 or /48 network.
- **A map point** (`latitude`, `longitude`, Sam's request for the Android approve screen) comes from the same headers under the same setting, rounded to a tenth of a degree.
- **The B8 scrub:**
  - covers every parameter ending in `token`, and `tokenpluginfile.php` keys, on `moodle_url` too;
  - runs for web sessions only, on the way out (ruled 2026-11-29);
  - mirrors the web's sanitizer: it reads the visible text across markup, removes only a token's run, ends runs at block boundaries, and drops an attribute that carries a token (ruled 2026-11-29);
  - never decodes a field over 256 Ki characters, tokenless or not, runs in a worker thread and checks for about 2 s per response, reading the clock before each field and serving as null every intro and URL it didn't check (security review M2, Codex review).
- **The two kinds of refresh** each refuse the other's token, so neither can turn a web session into an app session.
- **The rate limits** in sections 2 and 3, and the two new revocation reasons. Since the security review (M1, I5, L3): W2 and W3 count per client address first, a pairing's own budget only with its poll secret, an IPv6 client by its /64, and no limiter keeps more than 10,000 counters, drops a live one, or hands a client a fresh budget while its attempts are in their window (while one is full, a new client counts under its network, and a new pairing, web session or account in a bucket of its id, and each carries those attempts over once there is room; Codex review).
- **`Cache-Control: no-store`** on W1 to W5 and `/v4/sync/full`, an app's snapshot included (security review L4).

### Follow-ups for the backend owners

- **Scrub for every reader, or at upload.** An app that uploads `intro_html` with its own Moodle token in it stores that token in plain text, and the other apps of the account get it back. Scrubbing every answer, or the upload itself, would end that, but changes what released apps get, so it is left to the backend owners.
- **A bound on `intro_html` at upload, and a limit on `/sync/full`** (security review M2, proposed, not built). The apps may store an intro of any length, as many as they like, and `/sync/full` has no rate limit, so one student can make every snapshot of theirs, an app's too, large and slow to serve. The scrub's share of that is bounded above; the rest needs a write limit that the apps share, so it is for Sam and xinshou to decide.

### Known limits of the B8 scrub, for Sam and xinshou

- **Where `html.parser` reads differently from a browser** (review r7, P2-c):
  - A decimal character reference followed by a hex letter with no `;` (`&#1a`, `I&#39d`) makes it read the rest of the field as one reference.
  - An unclosed `<![CDATA[` makes it read the rest as one declaration.
  - In both cases a token in that rest is either removed with it or, when markup splits it, not seen. The web's own sanitizer still catches it as the second guard.
- **The Python patch release:** the scrub's reading, and its linear time, come from the running 3.13 release's `html.parser`. Older releases have the quadratic malformed-input case (CVE-2025-6069) and older comment, end-tag, CDATA and RCDATA handling. The image is the floating `python:3.13-slim-bookworm`; pinning its digest, or a startup check of the minimum patch release, would hold this.
- **Chinese text with no whitespace:** a token's run is the whole sentence around it, so `<p>中文句子：URL?token=…，請於週五前繳交。</p>` loses the whole sentence. This matches the web, and is the cost of removing runs.
- **Entity names with `-` or `.`:** `html.parser` accepts them as references and the scrub's reference pattern does not, so `&a.token=` and `&tokenpluginfile.php/…` in text are missed. The web catches both.

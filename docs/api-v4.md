# TigerDuck backend `/v4` contract

`/v4` is TigerSync protocol 2, which `/v3` already serves to requests sending `X-TigerSync-Protocol: 2` (`server/sync/merge.py`, `server/sync/membership.py`), plus the owner's four changes.

## 1. `/v3` endpoints the Apple app calls

iOS means iPhone and iPad; Mac is the native macOS build. The Watch and the extensions never call the backend.

On every Bearer endpoint: 401 `missing_bearer_token`, `invalid_access_token` or `session_revoked`. Everywhere: 422 `{"detail":[{type,loc,msg}]}` and a plain-text 500. Other errors are `{"detail":"<code or prose>"}` unless shown. Every response carries `X-TigerSync-Clock`.

| # | Method, path | Auth | Request | 2xx | Other statuses | Client |
|---|---|---|---|---|---|---|
| 1 | POST `/auth/login` | none | `student_id, moodle_token, moodle_private_token?, device_info{client_device_id, platform, device_class?, app_version?, app_build?, os_version?, device_model?}` | `access_token, refresh_token, token_type, expires_in, user{id, student_id, display_name}, device_id` | 400 `moodle_token_required`, 401 `moodle_verification_failed`, 403 `account_suspended`, 409 `login_conflict_retry`, 429, 503 `moodle_unreachable` | iOS, Mac |
| 2 | POST `/auth/refresh` | token in body | `refresh_token` | new pair, `expires_in` | 401 `invalid_refresh_token`, `refresh_token_expired`, `session_revoked`; 429 (10/min/IP, prose) | iOS, Mac |
| 3 | PATCH `/auth/credentials` | Bearer | `moodle_token, moodle_private_token?` | `updated` | 429 | iOS, Mac |
| 4 | POST `/devices/register` | Bearer | `device_info` fields, `push_token{provider, token_kind, token_value, bundle_id, environment, scope_key}?`, `cloud_sync_enabled?, bulletin_push_enabled?, server_push_enabled?, locale?, device_secret?`; links the anonymous row of `client_device_id` only by its secret, or by a token it stores when it has none, and with that proof signs out the student it was linked to, who signed in earlier | `device_id, push_token_id` | | iOS, Mac |
| 5 | POST `/devices/anonymous` | none | `device_id, platform:"apple", device_class, push_token?, bundle_id, server_push_enabled?, device_secret?` (43 base64url characters, minted by the app) | `device_id, registered` (unread) | 403 `device_secret_invalid`, 429 | iOS, Mac |
| 6 | DELETE `/devices/{client_device_id}` | Bearer (also a departing session) | | 204 | 404 `"device not found"` | iOS, Mac |
| 7 | PATCH `/devices/{client_device_id}/preferences` | Bearer | any of nine `sync_*`/`*_enabled` flags, `locale?` | `device_id` + all flags | 404 `device_not_found` | iOS, Mac |
| 8 | GET `/sync/revision` | Bearer | | `revision` | | iOS, Mac |
| 9 | GET `/sync?since_revision&limit` | Bearer | | `current_revision, returned_until_revision, has_more, changes[{revision, entity_type, entity_id, operation, payload}]` | 410 `{error:"sync_revision_expired", min_available_revision, current_revision, full_sync_required}` | iOS, Mac |
| 10 | GET `/sync/full` | Bearer | | revision, `server_hlc`, resets, tombstones, courses, overrides, skipped dates (always empty), assignments, settings documents, holidays, `roster_requests`; without the protocol header (iOS today) 30 days of tombstones with `deleted_by_reset, deleted_by_this_device` | | iOS, Mac |
| 11 | POST `/sync/courses/upload` | Bearer; protocol 2 with `adds` | `courses[{semester, course_no, course_name, moodle_id?, credits?, classroom?, instructors, schedule_json, classroom_map, …}], course_overrides[{course_key, color_hex}], force_keys, adds?[{course_key, age_ms or hlc}], roster_terms?, withdrawn_courses?` | `upserted, skipped_tombstoned, overrides_applied, accepted_keys, adds?` | 409 `clock_ahead`, 422 `add_not_in_courses` | iOS; Mac with course sync |
| 12 | DELETE `/sync/courses?semester&age_ms&hlc` | Bearer | | `deleted, reset_hlc, applied?` | 400 `device_id_required`, 409 | iOS, Mac |
| 13 | DELETE `/sync/courses/{course_key}?age_ms&hlc&kind` | Bearer | | `deleted, applied, hlc` | 409 | iOS, Mac |
| 14 | POST `/sync/assignments/upload` | Bearer | `assignments[{moodle_assignment_id, course_no, course_name, title, due_at?, moodle_url?, is_submitted, grade?}]` | `upserted` | | iOS, Mac |
| 15 | PATCH `/sync/assignments/{moodle_assignment_id}/override` | Bearer | `local_status, age_ms?, hlc?` | set: `id, updated_at, local_status, local_status_hlc, applied`; clear: `deleted:true` + last three | 404 `assignment_not_found`, 409 | iOS, Mac |
| 16 | PATCH `/sync/courses/{moodle_id}/override` | Bearer | `color_hex?, custom_name?, locale?, ignore_assignments?, moodle_course_id?, age_ms?, hlc?` | values, `*_hlc`, `applied[]` | 404 `course_not_found`, 409 | iOS, Mac |
| 17 | PUT `/sync/holiday-overrides/{holiday_id}` | Bearer | `notify, age_ms?, hlc?` | `holiday_id, notify, hlc, applied` | 404 `holiday_not_found` | iOS, Mac |
| 18 | GET `/settings/{namespace}` | Bearer | | `namespace, schema_version, document, revision, updated_at` | 404 (never written), 422 | iOS |
| 19 | PUT `/settings/{namespace}` | Bearer | `schema_version, document, base_revision\|null` | as 18 | 409 `{error:"settings_conflict", namespace, server}` | iOS |
| 20 | POST `/schedule/sync` | Bearer | `events[{source_id, scenario, fire_at, snapshot}]` (≤200), replaces the device's list | `pending, replaced` | 400 `device_id_required` | iOS |
| 21 | POST `/live-activities/register` | Bearer | `activity_id, source_id, update_token_hex, countdown_target, snapshot, bundle_id, environment?` | `token_id, end_job_id` | 400, 422 `activity_id_mismatch` | iOS |
| 22 | GET `/bulletins/taxonomy` | feed session | | `orgs, tags, default_tags` | | iOS, Mac |
| 23 | GET `/bulletins?limit&cursor&include_deleted` | feed session | | `items, next_cursor` | | iOS, Mac |
| 24 | GET `/bulletins/{id}` | feed session | | detail | 404 (prose) | iOS, Mac |
| 25 | GET `/bulletin-subscriptions` | Bearer | | `items[{id, name, orgs, tags, mode, enabled, revision}]` | 400 `device_id_required` | iOS |
| 26 | PUT `/bulletin-subscriptions` | Bearer | `rules[{name, orgs, tags, mode, enabled}]` | `items`; every rule re-created with a new id | 400 | iOS |
| 27 | GET `/calendar/semesters` | none, ETag | | terms, holidays | 304 | iOS, Mac |
| 27a | GET `/calendar/school-events` | feed session, ETag | | `academic_year, events[{id, title, start, end}]`, whole days, `end` inclusive | 304, 404 `school_events_not_found` | iOS, Mac |
| 28 | GET `/calendar/course-changes?term&kinds` | feed session, ETag | | `term, changes` | 304, 404 `term_not_found` | released apps |
| 28a | POST `/calendar/course-changes` | Bearer | `term?, kinds, courses, version?` | `term, version, unchanged, changes` | 400 `too_many_courses`, 404 `term_not_found` | iOS, Mac |
| 29 | GET `/course-catalog/{semester}?language` | Bearer, ETag, gzip | | snapshot | 304, 404 `course_catalog_not_found` | iOS, Mac |

Unversioned and untouched: `/ping`, `/links/{name}`, `/.well-known/tigerduck/tls-pins.json`.

**Feed session (22 to 24, 27a, 28).** These need a session once the `feeds_require_session` system setting is on (tigerduck-app `docs/decisions/0033`). While it is off, a request without `Authorization` is answered as before, for the apps released before they sent one; a request with one is checked as on any Bearer endpoint, so a bad token is 401 in both states. Both kinds of answer carry `Vary: Authorization`. While it is on, a request without `Authorization` gets 401 `missing_bearer_token`, and 28 lists no change to a session, which asks with 28a.

**Course changes by course (28a).** A session names the term and lists course numbers in the body, where the request log does not see them, and gets those courses' changes in the shape of 28, `kinds` as a list. `term` left out means the current term, and the answer says which. At most 2000 course numbers, else 400 `too_many_courses`; a number the term has no change for adds nothing. `version` covers the term, the kinds, the listed courses and their changes: a request that names the version it holds is answered `unchanged: true` with no changes while it still stands. The answer is `Cache-Control: private, no-store`.

**Course change kinds (28, 28a).** A change's `kind` is `cancelled`, `room`, `start`, `end` or `note`, and `assessment` or `online` for a client that lists the kind in `kinds`: on 28 comma-separated or repeated (`kinds=assessment,online`), on 28a one kind per list item; a value the backend does not know is ignored. `note_zh` and `note_en` hold a note's text (no English falls back to the Chinese), an assessment's names, both always set (期中考 / Midterm exam), or an online or cancelled class's optional description (a recorded lecture is `cancelled` with 錄影授課 / Recorded lecture; released apps ignore a cancelled class's). A request that does not list a kind gets each change of it as a `note` with the same id and class days: an assessment's names as its texts, an online class's description or, without one, 線上 / Online (`course_change_online`). The other five kinds go out as they are. The ETag covers the listed kinds, so a client that starts listing one gets the whole term with a 200 even when it sends the ETag it stored before. Released apps list none ([ADR 0031](https://github.com/tigerduck-app/tigerduck-app/blob/dev/docs/decisions/0031-course-change-kinds-by-client.md)).

## 2. The `/v4` contract

### Mapping

Protocol 2 is implied on `/v4`: the header is ignored, every write that takes a stamp must send `age_ms` or `hlc` (422 `hlc_required`), and protocol 2's last-writer-wins rules apply (`server/AGENTS.md`).

| v3 | v4 | Change |
|---|---|---|
| 1, 2, 4–8, 14, 18, 19, 21–24, 27–29, 27a, 28a | same path under `/v4` | envelope only |
| 3 auth/credentials | same | changed |
| 20 schedule/sync | same | envelope only; the client skips unchanged lists |
| 11 courses/upload | same | changed |
| 16 `courses/{moodle_id}/override` | `courses/{course_key}/override` | renamed, changed |
| 15 assignment override | same | changed |
| 12, 13, 17 deletes, holiday PUT | same | changed: `age_ms` or `hlc` required |
| 9 `/sync`, 10 `/sync/full` | same | changed |
| 25, 26 subscriptions | same | changed |

Changed: 11 endpoints (3, 9–13, 15–17, 25, 26). Dropped: the per-rule subscription routes, which Android leaves for the `client_id` PUT (Q1).

### Changed endpoints

**Credentials, `PATCH /auth/credentials`.** Response `updated, verified`. The token Moodle last accepted for the account, sent again within 24 hours of that check while the credential is active and no sync run has refused it since, is taken without asking Moodle: `updated` true, `verified` false. Any other token is checked with Moodle as on v3, `verified` true. `updated` is false, and nothing is written, when another check of the account's token was accepted or refused while Moodle answered, or the calling device signed out. `/v3` answers the same without `verified`.

**Course upload.** Request `courses`, `adds[{course_key, age_ms or hlc}]` (≤50, every hand-added course listed), `roster_terms`, `withdrawn_courses?`. `withdrawn_courses` holds, as the items of `courses`, the courses the school's list marks as withdrawn from in the second round (二次退選), and none of them goes in `courses`: a backend from before the field ignores it and drops the course, as a roster without it does. An app that can tell sends it with every roster, `[]` included; a roster without the field leaves a withdrawn course as it is, since an app from before it lists one as any other. `/sync/full` answers such a course with `enrollment_status: "dropped"`, which released apps take off the class table, and `withdrawn: true`. A course added by hand is never withdrawn from. Sending `course_overrides` or `force_keys` is 422 `invalid_request`. Response `upserted, skipped_tombstoned, accepted_keys, adds[{course_key, applied, hlc}]`. Why: colours take two routes that disagree on both apps. iOS uploads every colour while TigerSync is on, ignoring the colour switch, while its PATCH queue follows it. Android uploads `course_overrides.color_hex` for every custom colour, gated only on the master and course switches, while its PATCH queue follows the colour switch.

**Course override, `PATCH /sync/courses/{course_key}/override`.** The key is `client:{semester}:{course_no}`, which both apps build; a `/` in it may go raw or as `%2F`. Body `color_hex?, custom_name?, locale?, ignore_assignments?, moodle_course_id?` and `age_ms` or `hlc` (needed with any value). Response as v3. Why: iOS can PATCH only courses with a Moodle id, so other colours reach the backend only through the upload. A `moodle_id` also names no term, and the lookup picks one row by preference (`server/routes/overrides.py`, `_get_course_by_moodle_id`). The override row points at the course row, so the client sends the PATCH after the upload that adds the course, and retries a 404 `course_not_found` after the next upload. On both apps the colour switch needs the course switch, so the row exists.

**Assignment override.** Body `local_status` and `age_ms` or `hlc`. Every reply, a clear included, is `{local_status, local_status_hlc, applied}`. Why: v3 answers a clear in another shape, so iOS does not read the reply.

**Deletes and holiday PUT.** These are v3's protocol-2 forms with `age_ms` or `hlc` required. A client sending `hlc` answers a 409 `clock_ahead` by stamping the edit again one tick (1 µs) after the clock the reply carries and resending it, which replaces iOS's retry without a stamp and its protocol header, sent today only with adds.

**Edit stamps.** A write sends `age_ms` where it sends `hlc` (body field or query parameter): the milliseconds from the edit to this send, measured on the device and recomputed on every send and retry. The backend takes the arrival time once per request and stamps each edit `arrival − clamp(age_ms, 0, 365 days)`, so a retry with its grown age lands on about the same stamp. With `age_ms` any `hlc` sent beside it is ignored and no 409 `clock_ahead` is sent. `hlc` alone keeps the rules above until both apps send `age_ms`; `/v3` without `age_ms` is unchanged. Responses still carry `X-TigerSync-Clock`, `server_hlc`, `reset_hlc` and `*_hlc`.

**`GET /sync/full`.** Always the protocol-2 shape: all tombstones with `hlc, kind`, `term_resets`, `courses_reset_hlc`, `server_hlc`, and no 30-day window, `deleted_by_reset` or `deleted_by_this_device`. `course_overrides[]` gains `course_key`.

**`GET /sync`.** An expired revision is 409 `sync_revision_expired` with the same fields. Why: iOS latches its update screen on any 410, so this answer cannot be one.

**Subscriptions.** Each rule carries `client_id`, a UUID the client makes. GET returns `items[{id, client_id, name, orgs, tags, mode, enabled, revision}]`. `PUT {rules[{client_id, …}]}` updates this device's live row with that `client_id` in place (its `id` kept), inserts new ones and soft-deletes the rest. A duplicate `client_id` is 422. Why: v3 re-creates every rule, and iOS copies ids back by array index.

**Schedule sync.** No wire change. The client skips a post whose canonical body hash equals its last 2xx in this session. The backend's half already holds: an identical list is a no-op (`server/routes/schedule_v3.py` keeps a job whose key and fire time match). A device's pending starts change only by its own post, by firing, by device deletion or by server cancels, and a resend restores none of these.

### Added on `/v4`

**Notification permission.** Register and preferences take `notification_permission`: `allowed`, `denied` or `provisional`, as `UNUserNotificationCenter` or `NotificationManagerCompat` reports it. Send it at register and when it changes; null keeps the stored value. The portal's Student page and push check read it (`docs/portal/MOCK-SPEC.md` 3.3).

**Windows and Linux.** The desktop app signs in and registers with `platform` `windows` or `linux`, on `/v3` too. It registers as the Mac does, without a `push_token`; a `device_class` is refused with 422 for these platforms. No push goes to such a device, whatever tokens it holds (`NO_PUSH_PLATFORMS` in `server/auth/models/enums.py`), and no minimum app version applies to it.

**`POST /sync/applied`.** Body `{result: "applied" | "failed", code?}`, sent after the client applies a `GET /sync` or `/sync/full` answer, or fails to. `code` is the client's reason for a failure, at most 64 of `a-z 0-9 _ . -`. 204; 400 `device_id_required` for a session without a device; 429 `too_many_sync_reports` past 30 a device in an hour. Not on `/v3`.

**`POST /crashes`** with a session, and **`POST /crashes/anonymous`** with `{device_id, device_secret}` from a signed-out device whose anonymous registration bound that secret (403 `device_secret_invalid` otherwise, a registration with no secret included). Body `{reports: [...]}`, 1 to 20 reports, each `{client_report_id, user_id?, source, platform, app_version, app_build?, os_version, model, exception_type, occurred_at, frames}`:

- `client_report_id`: 8 to 64 of `A-Z a-z 0-9 _ -`; a device's report is stored once, so resending one is safe.
- `app_version`: up to 32 of `A-Z a-z 0-9 . + _ -`. `exception_type`: up to 96 characters without a colon, a type and never a message.
- `user_id`: the internal user id the app stored at the launch that crashed, or null. The server keeps it only when it is the uploading session's account, since another account's device row can share the device id. An anonymous upload names no account, since anyone holding a registration's secret could claim one.
- `source`: `metrickit`, `exit_info` or `uncaught_handler`. `platform`: `ios`, `ipados`, `macos` or `android`.
- `frames`: 1 to 64 of `{image, symbol?, offset?, build_id?, location?, in_app?}`, top first. Apple sends `offset` (into the image's text segment) and `build_id` (the image's UUID); a frame of the app's own code sets `in_app`.
- Never the exception's message or the termination reason: a field not listed here is 422.

204, also for reports older than a year, which are dropped. A device stores up to 50 reports a day, a report it already sent taking no room: the rest of a body past that is dropped, signed-out devices together store up to 1,000 a day, and once none fit the answer is 429 `too_many_crash_reports`, as past 10 calls a device in an hour, or 300 an address for signed-out ones. 400 `device_id_required` for a session without a device; 404 `device_not_found` when the session's device row is gone (the phone signed into another account). A retired app version can still upload, since its crashes are why it was retired. Not on `/v3`.

**`GET /app-home?platform=&app_version=`**, without a sign-in, since a signed-out device greets too. `platform` is `ios`, `ipados`, `macos` or `android`; `app_version` the app's version. Answers `{greetings: [{id, start, end, weekdays, date_from, date_to, weight, text_zh, text_en}], icon_order, snow, minimum_versions, fetched_at}`: the enabled greeting rules for the caller's app and version, the default icon order, first choice first, whether Home snows, and the oldest version each channel serves, `{apple, play, fdroid}`, each such as `4.2.10` or null for no minimum. A version below its channel's minimum gets 410 `app_version_retired` once signed in. `start` and `end` are Taipei `HH:MM` (an end before the start runs past midnight, equal is all day), `weekdays` ISO 1 to 7 (empty for every day), dates inclusive Taipei days or null. With an `ETag` of its own for each `app_version`, so an updated app reads the whole answer again; `If-None-Match` answers 304, which counts as a fetch for the 7 days the app keeps the last answer. Not on `/v3`. The app's matching and draw are `docs/portal/MOCK-SPEC.md` 3.4.

**App icons**, for websites and anything else without the app: no sign-in, any origin, not on `/v3`.
- `GET /app-icons`: `{default, icons}`, the name of the default icon and of every icon drawn. The default is the first name of the portal's icon order that is drawn here.
- `GET /app-icons/{name}/{version}.png`: 1024 x 1024. `name` is one of `icons`, or `default` for whatever the default is now. `version` is `rounded`, the icon in the shape iOS cuts it to, or `full`, the artwork it is cut from: a whole figure on a clear background for `TigerDuck` and `TigerDuckChristmas`, the uncut square for every other icon. Anything else is 404 `app_icon_not_found`.

Both may be cached for 5 minutes; a picture has an `ETag`. A new app icon is drawn with `scripts/render_app_icons.py`.

**`GET /app-builds/testflight?platform=`**, without a sign-in and not on `/v3`. `platform` is `ios`, `ipados` or `macos`. Answers `{internal, external}`, each `{version, build}` such as `{"version": "4.3.1", "build": "157"}`, the highest build number in testing for that audience, or null for none; a build given to one group of testers counts. An app cannot tell which audience it belongs to: a build above `external`'s is an internal tester's. 404 `testflight_builds_not_found` until the backend has read App Store Connect, which it does every 10 minutes and only with a key. Only an app installed from TestFlight asks.

**`GET /me/flags`**, with a session and not on `/v3`: `{flags: {moodle_reports, background_cache}}`, each true or false for the calling student: `background_cache` lets the app load Moodle pages' data before they are first opened. An operator turns a flag on for a share of the students, and one student's answer stays the same while the share does. `private, no-cache`, with an ETag and 304 to it. An app that has no answer treats every flag as off.

**`POST /moodle/reports`**, with a session and not on `/v3`: `{discussions: [{forum_id, discussion_id}]}`, the forum discussions in the student's own Moodle notification list, in any order, at most 50, ids alone. 204. A course announcement the backend has not read makes that course next to be read, for one course at most once an hour; a list whose newest discussion of a course is the backend's newest puts the course's next read off, to at most 3 hours after the last one. Discussions of other forums and of courses the student is not in count for nothing. 403 `not_enabled` while the `moodle_reports` flag is off for the student: send nothing until it is on.

**Register's `app_icons`.** `POST /devices/register` takes `app_icons: [String]`, the alternate icons the build ships by asset or alias name: at most 128 names, each of 1 to 64 of `A-Z a-z 0-9 _ . -`. The server keeps them from `ios`, `ipados` and `android` for a release number such as `4.2.0` or `4.2.0-fdroid`, up to 100 versions an app family. The portal's default icon list chooses among them.

**Pen pals**, all with a session and not on `/v3`. Two students pair by a request: one asks with the other's persistent link or student ID and the other accepts, or asks back. The apps before iOS 4.3.0 pair through a one-time code instead: one shows it, the other asks with it, the first accepts. A pen pal is `{id, student_id, name, moodle_user_id, paired_at, paired_by_me, allows_me, i_allow}`. `moodle_user_id` is null until the student's Moodle sign-in gave it; the picture is public at `https://moodle2.ntust.edu.tw/user/pix.php/<moodle_user_id>/f1.jpg`. `paired_by_me` tells whether the caller's own step made the pairing, true for both students of one made with a one-time code. `allows_me` and `i_allow` are each `{live_class_table, latest_class_table, past_class_tables, clubs, assignments}`, all booleans; `id` is the pairing's, the same for both students. `latest_class_table` covers the current term and later ones, `past_class_tables` the earlier ones; `live_class_table`, the one switch of the apps before iOS 4.3.0, is on while either of them is. A new pairing has `latest_class_table` on, and `live_class_table` with it, and the others off on both sides.

- `GET /pen-pals/link`: `{code, link, student}`, the caller's persistent link, made on the first read. `code` and `link` look as a one-time code's do, and `student` is the caller, `{student_id, name, moodle_user_id}`. `POST /pen-pals/link/reset` answers a new one, after which the old code takes no request; requests already sent stay. Both 409 `sync_off` or `suspended`; `Cache-Control: no-store`.
- `POST /pen-pals/requests` with `{student_id}`, upper or lower case: `{status, pen_pal}`. `asked` whatever became of it, an ID without an account included, or `paired` with the pen pal when that student had a request to the caller standing. A request by student ID stands 7 days, is never shown or pushed to the other student, and pairs only once they ask back; one by link stands 30 days. A link's request is not replaced by one by ID to the same student; the other way round it is. 409, in this order: `sync_off`, `suspended` (an operator stopped the caller's new pen pals), `own_code`, `already_pen_pals`, `blocked_by_me`, `pen_pal_limit` (the caller has 100), `request_limit` (5 by student ID stand; a link has no such limit). 429 `too_many_pen_pal_requests` past 30 an hour, both ways together.
- `GET /pen-pals/requests`: `{received, sent, version}`, each newest first, with an ETag and 304 to it. A received one is `{id, student_id, name, moodle_user_id, received_at, withdrawn}`; a withdrawn one stays until it is refused or expires. A sent one is `{student_id, name, moodle_user_id, via, sent_at}` with `via` `link` or `student_id`; `name` and `moodle_user_id` are null for one by ID. A refusal or a block never shows here.
- `POST /pen-pals/requests/{id}/accept`: the pen pal. 404 `request_not_found`, the refusals of a send, then 409 `request_gone` (withdrawn or expired) or `request_unavailable` (the other student cannot be paired with now; the request stays).
- `POST /pen-pals/requests/refuse` with `{student_id, block?}` and `POST /pen-pals/requests/withdraw` with `{student_id}`: 204, whether or not there was one. A withdrawal never ends a pairing.
- `GET /pen-pals/blocks`: `{blocks: [{student_id, name, blocked_at}]}`, newest first; `POST /pen-pals/blocks/remove` with `{student_id}`: 204. A block ends the pairing, takes back the caller's own request and hides every later one; the blocked student is told nothing and goes on reading `asked`.
- `POST /pen-pals/reports` with `{student_id, reason, details?, block?}`: 204. `reason` is `harassment`, `impersonation` or `other`, `details` at most 500 characters, `block` true by default. It names the caller to the operators, refuses the request and, with the block, ends the pairing. 404 `student_not_found` for a student who neither asked the caller nor is a pen pal, 429 `too_many_pen_pal_reports` past 20 a day.
- A student ID travels only in a body, as request paths are logged.
- The routes of the one-time codes take a persistent code too, and answer it with `persistent: true`. `look`: `paired` with `pen_pal`, `asked` while the caller's request by link stands, else `waiting`, with `student` the owner each time. `ask`: `asked`, also when it paired the two, which the next `look` tells; its refusals are those of `POST /pen-pals/requests`. `withdraw` takes the request back. `inviter`: `{student: null}`, as anyone may hold the link. 404 `code_not_found` for a code that was reset, unless the caller asked with it, and for one whose owner is suspended or gone.
- Pushes: `pen_pal_request` (`kind`, no name when it stands for several) for a request by link, and `pen_pal_paired` (`kind`, `pairing_id`) to the student whose step did not make the pairing. Only a device that reported `pen_pal_push_enabled` true gets them. One sender pushes a student at most 3 times a day, and a student gets at most 5 named requests an hour, then one without a name.
- `POST /pen-pals/codes`: 201 `{id, code, link, expires_at}`. The code is 26 characters of `0-9 A-Z` without `I L O U`, the link `HTTPS://SHARE.TIGERDUCK.APP/PENPAL/<code>`. It lives 10 minutes, takes one request, and ends when its student asks for another; an earlier code nobody asked with is deleted then. 409 `sync_off` when no device of the caller has TigerSync and course sync both on, 409 `suspended`, 409 `pen_pal_limit` at 100 pen pals.
- `GET /pen-pals/codes/{id}`, for the code's owner: `{status, expires_at, student, pen_pal}`. `status` is `waiting`, `asked` (`student` is who asks, `{student_id, name, moodle_user_id}`), `paired` (`pen_pal` is the new pen pal, or null once that pairing has ended) or `gone`, after which the app offers a new code. A request is shown only from its requester's first read of its outcome.
- `POST /pen-pals/codes/{id}/accept`: the pen pal. It checks, in this order: 404 `code_not_found` (not the caller's, or over 10 minutes old), 409 `request_gone` (nobody asked, or the request was withdrawn, lapsed, never read or is of a student the caller blocked), 409 `already_pen_pals`, 409 `sync_off` (the caller's course sync), 409 `suspended`, 409 `pen_pal_unavailable` (the other student's course sync or account), 409 `pen_pal_limit`. The last five end the code. A retry after it paired returns the same pen pal.
- `DELETE /pen-pals/codes/{id}`: 204. Takes the code back, or refuses its request. Changes nothing once the code has paired.
- `POST /pen-pals/codes/look` with `{code}`: the same shape as the owner's read. To a student holding a live code, `waiting` with `student` its owner. To the student who asked with it, `asked`, `paired` with `pen_pal` (null once that pairing has ended), or `refused` for every ending that is not a pairing; each such read keeps the request standing for 10 more seconds. 404 `code_not_found` for a code that is unknown, expired or already took someone else's request, alike. 409 `own_code`.
- `POST /pen-pals/codes/inviter` with `{code}`, without a session: `{student: {student_id, name}}`, the owner of a live code, for the page the link opens in a browser. It changes nothing. 404 `code_not_found` as `look` answers it; 429 `too_many_pen_pal_codes` past 60 a minute from one address. Those three answers, and its `OPTIONS`, allow the origin `https://share.tigerduck.app` and no other; a 422 or a 500 names no origin, so a browser reads it as a failed request.
- `POST /pen-pals/codes/ask` with `{code}`: `asked`. The same 404 and 409 `own_code`; then 409 `already_pen_pals`, `sync_off`, `suspended`, `blocked_by_me`, `pen_pal_unavailable` or `pen_pal_limit`, which leave the code live. The request of a student the owner blocked is never shown to the owner, who goes on reading `waiting`. A retry answers `asked` while the request stands or once it paired, and `refused` after it ended.
- `POST /pen-pals/codes/withdraw` with `{code}`: 204, whatever the code. The requester's request ends, and with it the code. One that lands after the accept ends the pairing: an app sends it only while it shows the wait, so its student never saw the pairing.
- Looks and asks with codes that are not the caller's own code or request count together: 429 `too_many_pen_pal_codes` past 10 a student in a minute. The reads the two pairing screens repeat every 2 seconds are outside it. A code answers its two students for an hour after it was issued, so a read just after its 10 minutes still learns how it ended; then 404. A code whose owner or requester deleted their account is gone at once: 404 for the other.
- A pairing also ends when either student's account is deleted, and the other's `pen_pals` document loses it the same way.
- The code travels only in a body. Its `id` works for its owner alone.
- `GET /pen-pals`: `{pen_pals: [...], last_sharing_device, received_requests, version}`, oldest pairing first, with an ETag (`private, no-cache`) and 304 to it. `last_sharing_device` is true when the calling device is the only one of the caller's devices with TigerSync and course sync both on, as the backend holds them, so that turning either off there pauses every pairing; null for a session that names no device. `received_requests` holds the ids of the received requests that wait for an answer. Each pen pal has `paused`, `paused_by` and `versions` besides. A pairing is `paused` while either student's account is not active or none of their devices has TigerSync and course sync both on; `paused_by` is then `me`, `them` or `both`, else null. `versions` is `{class_table, clubs, assignments}`: the `version` the read of that name would answer this caller with now, or `"0"` for one it would refuse. An app reads the list and then each read whose version differs from the one it last applied.
- `GET /pen-pals/{id}/class-table`, `/clubs` and `/assignments`: what the other student of the pairing shares, each with `version`, an ETag of that version and 304 to it. Checked in this order, before the ETag: 404 `pen_pal_not_found` (not one of the caller's pairings), 409 `paused`, 403 `class_table_frozen` (both of the other's class table switches are off; the class table and the assignments, which name its courses), 403 `not_allowed` (the other's `clubs` or `assignments` is off). The list and each read see one state of the database.
  - Class table: `{terms: [{semester, courses: [{course_no, color}]}]}`, of the terms the student's two class table switches share, the courses they are enrolled in or added by hand and have not hidden. The current term is the one that began last. A course the student withdrew from in the second round is left out. A course whose hiding the backend holds is left out under whatever key it is stored again, and so is a removed hand-add stored again as one. Only a term the academic calendar lists, a course number of at most 12 of `A-Z 0-9` and a colour `#RRGGBB` (else null) are served; no name, time or room.
  - Clubs: `{clubs: [{id, color}]}`, the clubs marked `subscribed` in the student's `club_subscriptions` document, under whole-number ids. As the apps read that document, a subscription or a colour without its time (`subscribed_at`, `color_at`) is not one.
  - Assignments: `{assignments: [{id, semester, course_no, title, due_at, cutoff_at, description, done}]}`, of the courses on that class table. `id` is Moodle's. The title, the description and the two times are the ones the backend's own Moodle read stored, the times without the student's extension, and an assignment only an app has uploaded is not listed until that read has seen it. `description` is the text of Moodle's description, without images or link addresses. `done` is a submission on Moodle. Not listed: an assignment the student ignored or archived, one they marked complete without handing it in, or of a course whose assignments they ignore. The list is empty while none of the student's devices syncs assignments. No grade, grading status, note or Moodle link is served.
- `PATCH /pen-pals/{id}` with `{allow: {latest_class_table?, past_class_tables?, live_class_table?, clubs?, assignments?}}`: the pen pal. Sets the caller's own switches the body names and leaves the others; `live_class_table` false turns both class table switches off, true only the latest on, and either of the two named beside it wins; anything else in the body is 422. 404 `pen_pal_not_found` for an id that is not one of the caller's pairings.
- `DELETE /pen-pals/{id}`, with `?block=true` to block the student too: 204, also when it had ended or is not the caller's, which it then leaves alone. Ends the pairing for both students, deletes its row and takes its entry and its place in `order` out of both students' `pen_pals` and `pen_pals_page` settings documents, with a new revision for a document that held one.
- `POST /course-evaluations/captcha` with the captcha image of NTUST's course evaluation as the body (`Content-Type: image/png`, at most 64 KB): `{code}`, its four digits, or `code: null` when the reader is not sure of every digit; the app then asks the student. Each answer counts against the account, 20 in 30 days, after which 429 `too_many_captcha_reads`. 422 `invalid_captcha` for a body that is not a PNG of a captcha's size or that the reader cannot decode, 503 `captcha_unavailable` while the reader is down; neither counts, except a 503 for a read that timed out. `Cache-Control: no-store`. The app fetches the captcha and posts the evaluation itself.
- `GET /course-evaluations/rules`, unauthenticated: the tables the apps read NTUST's course evaluation pages by (`server/course_evaluations/rules.json`), with an `ETag` and `Cache-Control: no-cache`; 304 for a matching `If-None-Match`. `schema` is 1; a change in what a field means takes a new one, and an app ignores a document whose schema it does not know, keeping the copy it has. `list` holds the section headings and table headers per language and the notes of a withdrawn course; `form` the scripts and fields a form may hold, each term's layouts (question type and `TitleNo.QuestionNo`; one tap fills no form of a term without any), the notices and questions with their options, in each language, whose best answers were checked, each single choice's best option and each multiple choice's options to check (by the text each option shows), the labels of an "other" choice and the text limit. One tap fills a form whose every question and scale is listed, so a question goes into `questions` only when its scale's best option is the best answer to it; a layout or notice that is not is reported without stopping it. The apps keep a built-in copy for when the backend is out of reach, and use it instead of a document whose `check_attributes` leaves out any attribute that copy checks or that gives an option set the copy knows another best answer. What counts as a post refused for its captcha stays in the apps.
- `POST /course-evaluations/reports` with `{kind, term, problems, page, rules_etag?, platform, app_version}`: 204. A course evaluation page the app could not read (`kind` `list` or `form`, `problems` as the app's reader named them) or a form the rules do not fully list (`unknown_form`), with the school session's values blanked (`__RequestVerificationToken`, the `rn` query value, the captcha box, any hidden field the form does not post answers with, text boxes, inline scripts the rules do not list), the student id replaced by `STUDENT_ID` and the student's name by `STUDENT_NAME`; the app sends no page whose name it cannot find. An account's page sent again is not stored twice; past 20 in a day, 429 `too_many_evaluation_reports`. Kept 90 days in the database (backups keep their own retention), and deleted with the account. `page` is at most 200,000 characters.
- The `pen_pals` settings document (rows 18 and 19) holds a student's nicknames, order and sections: `{pen_pals: {<pairing id>: {...}}, order: {ids: [...], at}, own: {...}}`. A `PUT` and a first upload store nothing of a pairing that is not the writer's, and the `PUT` answers with what was stored. A pairing id is matched whatever its case. `pen_pals_page`, `{order: {ids: [...], at}}`, is the order of the pen pals page, kept the same way; released apps write `pen_pals` back without a field they do not know, so it has a document of its own.

**`PATCH /departments`** with `{major?, double_majors?, minors?}`: 204. The departments the student is in, double majors in and minors in, which an app reads from the school's double major and minor system (`https://cour01.ntust.edu.tw/StudentDoubleMajor/`, `api-poc/api/ntust/student_departments.py` in the app repository). `major` is a name, the other two lists of up to 8 names; a name is the school's Chinese one, up to 64 characters, the same the course catalog lists the department under, and is stored without the spaces around it. A kind the body names is replaced, and `[]` says the student has none of it; a kind left out or null is kept, so an app sends only what the school answered. An app sends them only while the device syncs the class table: they are deleted with the courses once no device of the student does, after which a request is 409 `sync_off`, and with the account. No route serves them back; the portal's Student page shows them.

**`TigerDuck-App-State` request header**, on any route with a session, `/v3` included. An app sends `background` with a request it makes while the student is not using it: a background refresh, a widget, a Watch complication, a notification extension. The backend leaves that request out of the accounts it counts as active (`user_activity_5m`) and changes nothing else about it. Any other value, or no header, counts as active, as every release before the header does. A new header of ours takes the `TigerDuck-` prefix, not `X-` (RFC 6648).

### Error envelope

Every non-2xx JSON body on `/v4`, including unknown routes and 500s:

```json
{"error": "clock_ahead", "message": "English, for logs", "…": "code-specific fields"}
```

Clients branch on `error` only. Extra fields sit at the top level, as in v3's `settings_conflict` and `sync_revision_expired`, which already fit. `detail` is gone, and v3 prose becomes codes.

| Status | Codes |
|---|---|
| 400 | `device_id_required`, `moodle_token_required`, `too_many_courses` |
| 401 | `missing_bearer_token`, `invalid_access_token`, `session_revoked`, `session_user_mismatch`, `invalid_refresh_token`, `refresh_token_expired`, `moodle_verification_failed` |
| 403 | `account_suspended`, `device_secret_invalid`, `class_table_frozen`, `not_allowed`, `not_enabled` |
| 404 | `not_found`, `testflight_builds_not_found`, `device_not_found`, `course_not_found`, `assignment_not_found`, `holiday_not_found`, `settings_document_not_found`, `subscription_not_found`, `bulletin_not_found`, `term_not_found`, `course_catalog_not_found`, `school_events_not_found`, `code_not_found`, `pen_pal_not_found`, `request_not_found`, `student_not_found` |
| 405 | `method_not_allowed` (a route this method does not take) |
| 409 | `clock_ahead`, `login_conflict_retry`, `settings_conflict` (+`namespace, server`), `subscription_conflict` (+`server`), `sync_revision_expired` (+revisions), `sync_off`, `pen_pal_limit`, `pen_pal_unavailable`, `already_pen_pals`, `own_code`, `request_gone`, `paused`, `suspended`, `blocked_by_me`, `request_limit`, `request_unavailable` |
| 410 | `api_retired` (+`current_api`), `app_version_retired` |
| 422 | `invalid_request` (+`fields[{type, loc, msg}]`), `hlc_required`, `add_not_in_courses`, `activity_id_mismatch`, `unknown_namespace`, `too_many_stored_courses`, `too_many_assignments` |
| 429 | `too_many_login_attempts`, `too_many_refresh_attempts`, `too_many_credential_updates`, `too_many_registration_attempts`, `too_many_sync_reports`, `too_many_crash_reports`, `too_many_pen_pal_codes`, `too_many_pen_pal_requests`, `too_many_pen_pal_reports`, `too_many_captcha_reads`, `too_many_evaluation_reports` |
| 500 | `internal_error` |
| 503 | `auth_not_configured`, `moodle_unreachable` |

### Auth and refresh

- Same Bearer JWT and `auth_sessions`. A pair from `/v3` works on `/v4` and back, so updating signs nobody out.
- On 401 `invalid_access_token`, refresh once and replay once. On `session_revoked` or `session_user_mismatch`, sign in again; a refresh would only spend a use.
- Refresh is unchanged. A token sent again while its successor is unused is rotated again, keeping at most 16 unused sessions (`_UNUSED_SESSIONS_KEPT`). Once a successor is used, it gets 401 `session_revoked`, or `invalid_refresh_token` from two weeks after it was replaced, when its session is deleted. The limit is 10 per minute per IP, shared with `/v3`.
- The client sends one refresh token at most twice, counting sends that may have reached the server, and stores the count with the tokens. After that it signs in again.

### Versioning and retirement

- `X-TigerSync-Clock` is on every response, errors too.
- Fields may be added within `/v4`, and clients ignore unknown ones. A removal or rename needs `/v5`.
- A retired API gives 410 `{"error":"api_retired","message":…,"current_api":…}` on every path.
- A device below the minimum supported app version gets 410 `{"error":"app_version_retired","message":…}`.
  The gate reads the version the device's last sign-in or register stored, on every Bearer route
  but register, credentials and sign-out, and each channel (Apple, Play, F-Droid) has its own
  minimum, which the portal sets.
- The v4 client latches the update screen only on those two codes.
- When `/v3` retires, its 410 keeps today's `detail` and `current_api` and adds `"error":"api_retired"`.

### Push payloads per API version

They are identical, and the backend does not track a device's API version. No v4 change touches a payload: `sync_trigger` carries `source_device_id`, a Live Activity's content-state is the device's own snapshot (dates converted in `server/push/payload.py`), and bulletin and reminder payloads carry ids shared by both versions. Two rules follow:

- 4.0.0 must decode every v3 payload, including jobs its 3.x self queued before the update (starts filed up to 48 hours ahead, Live Activity ends).
- `/v4` keeps the snapshot keys and the ISO `countdownTarget`/`progressStart` that `_normalize_snapshot_for_apns` converts.

## 3. Keeping `/v3` unchanged

`/v4` mounts the same handlers with `ClockProtocolDep` forced true, which alone makes 12, 13 and 17 require `age_ms` or `hlc`; 9, 10, 11, 15, 16, 25 and 26 get `/v4` variants. Both versions share one database: users and auth (`users`, `auth_sessions`, `user_devices`, `device_push_tokens`, `device_registrations`), courses (`user_courses`, `user_course_tombstones`, `user_semester_resets`, `user_course_rosters`, `user_course_overrides`), assignments (`user_assignments`, `user_assignment_overrides`), `user_holiday_overrides`, `user_settings_documents`, sync state (`user_sync_state`, `user_change_log`), `user_bulletin_subscriptions` and push (`push_jobs`, `push_deliveries`). These must not drift:

- **Change log.** A v4 write appends the same entries and queues the same `sync_trigger` as its v3 twin. One account can have Android or a 3.x Mac on `/v3` beside a 4.0 iPhone.
- **Merge.** `apply_field`, `membership` and the clock code are shared. v3 requests without the header keep arrival stamps and `force_keys`, and `_released_tombstones` still leaves out removals beside a roster row from v3 snapshots.
- **Colours.** The v3 upload keeps its fill-only colours. The v4 upload writes none.
- **Subscriptions.** Add `client_id uuid NOT NULL DEFAULT gen_random_uuid()`, backfilled, unique on `(device_id, client_id) WHERE deleted_at IS NULL`. The v3 PUT and Android's per-rule POST get ids from the default. The v3 serializer stays as it is.
- **Errors.** Routes keep today's `HTTPException` details. One handler builds the envelope for `/v4` paths, mapping prose to codes, so `/v3` bodies stay byte for byte the same.
- **Auth.** Same JWT secret, HMAC key and limiter instances, so `/v4` adds no second budget.
- **Middleware.** The clock and 410 middleware cover both prefixes, and `/version` gains `api_v4_base_path`.
- **Tests.** The v3 suite runs unchanged. Add v4 contract tests and cross-version ones: write on one version, then read the feed and snapshot on the other.

## 4. Decisions

1. **Subscriptions.** Settled: one `client_id` PUT. Android moves to it on `/v4` and stores a `client_id` per rule.
2. **Which routes `/v4` mounts.** Settled: those above, which cover every route Android calls. Left out: the per-rule subscription routes, `GET /devices`, `/auth/logout`, `DELETE /schedule/{id}` and `GET /sync/holiday-overrides`.
3. **`sync_revision_expired` is 409**, so every 410 means "update the app" even when the body is unreadable.
4. **No server-side schedule digest.** The client skip is enough, and a resend is already a no-op.
5. **`course_key` in the override path.** Settled: Android builds the key already.
6. **The refresh limit stays at 2.** A comment in the Apple app's token manager says a third use revokes the device's sessions, which has not been true since tigerduck-backend#123; the refactor fixes that comment.
7. **`/v3` retires with a path-wide 410 `api_retired`**, at least a month after 4.0.0, once Android is on `/v4` and `user_devices.app_version` shows no active 3.x device.

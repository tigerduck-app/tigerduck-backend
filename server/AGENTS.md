# PUSH NOTIFICATION SERVER KNOWLEDGE BASE

## OVERVIEW
`server/` is the TigerDuck push + bulletin backend. Runs on the Mac mini
behind nginx-proxy-manager + Cloudflare, serves the apps at
`https://api.tigerduck.app/v3/` and `/v4/` (`docs/api-v4.md`).
**`/v1/*` and `/v2/*` are retired** — a
middleware in `main.py` answers both with 410 Gone, so an out-of-date
client gets an unambiguous "update the app" signal rather than a 404.

What ships today:
- User identity + auth (`routes/auth.py`, JWT). Device identity rides in
  the token rather than in the request body.
- Device registration under `/v3/devices` (`routes/user_devices.py`)
- Sync (courses, assignments, overrides, changelog) plus the server-side
  sync job executor
- Push delivery through `push_jobs` → `push_deliveries` (`push/pipeline.py`)
- Live Activity update / end pushes, built in `push/job_payloads.py`
- FCM fan-out (Android push)
- Bulletin pipeline (scrape → dedup → LLM classify → match → dispatch)
- APScheduler-in-lifespan (single worker)

## STRUCTURE
```text
server/
├── __init__.py
├── _ssl_compat.py             # OpenSSL 3 leniency for NTUST's broken TLS chain
├── main.py                    # FastAPI app + lifespan; the /v1+/v2 410 middleware;
│                              #   mounts /v3 and /v4
├── api_v4.py                  # /v4 on the wire: protocol 2 implied, the error envelope
├── config.py                  # pydantic-settings, TIGERDUCK_ prefix
├── db.py                      # Base, async engine/session, SessionDep;
│                              #   in_array and INSERT_CHUNK_ROWS (bind limit);
│                              #   delete_in_batches for the retention purges
├── models.py                  # DeviceRegistration, DeviceList, CustomPushSend
├── security.py                # shared-secret dependency (X-Push-Token) for the admin endpoints
├── system_settings.py         # operator-tunable settings read at runtime
├── state_cache.py             # a value each worker reads again every 30 seconds
├── feed_access.py             # feeds_require_session: which feeds need a session
├── feature_flags.py           # the rollout flags, their defaults and who is in one
├── admin_audit.py             # admin_audit_log (the portal writes it), the
│                              #   previews a deregister or custom push runs on,
│                              #   and their retention
├── retention_runs.py          # what each nightly purge deleted, for the portal's Backup page
├── tls_pins/                  # the apps' signed TLS pin document: models, document
│                              #   (the only code that signs), watcher, routes
├── tls_chain.py               # completes a chain sent without its intermediates
│                              #   through AIA; the pin watcher and link checker use it
├── trends.py                  # the portal's daily trends and the school request counts
├── logging_setup.py           # structlog console/JSON
├── i18n.py                    # localized push copy from the app-translation bundles;
│                              #   units such as hours in the bundle's language (Babel)
├── metrics.py                 # Prometheus metrics, served on their own :9000 (not :40000)
├── auth/                      # v3 identity: models, JWT, Moodle creds, cipher;
│                              #   retirement.py deregisters gone devices daily;
│                              #   activity.py keeps the days a device is seen,
│                              #   how often the apps send their version and the
│                              #   accounts active per 5 minutes; retention.py
│                              #   prunes expired sessions and the device history
│                              #   and keeps each day's active account count
├── sync/                      # v3 sync models + changelog retention
├── syncjobs/                  # server-side academic sync executor; retention.py
│                              #   prunes the sync log and finished runs
├── pen_pals/                  # pairings, links and requests: models, links.py,
│                              #   requests.py (send, accept, blocks, reports), codes.py
│                              #   (the one-time codes of released apps), pairings.py,
│                              #   pushes.py, retention.py, shared.py (what a pen pal reads)
│                              #   (list, switches, ending, the settings document),
│                              #   endings.py (the endings a restore repeats)
├── course_evaluations/        # the course evaluation captcha: model (reads per
│                              #   account), captcha.py (the ocr/ client, which
│                              #   reads it trusts, the 30-day quota); rules.json
│                              #   (the tables the apps read its pages by, served
│                              #   by rules.py) and reports.py (pages they could
│                              #   not read, 20 per account a day, 90 days)
├── links/                     # /links/{name} redirects: model, target checks,
│                              #   rules and the scheduled link checker
├── course_announcements/      # first posts of Moodle course news forums: models,
│                              #   the classifier service client, ingest (store,
│                              #   classify, route to the LLM), the poll job,
│                              #   what the apps' reports do to it (reports.py),
│                              #   the history import, the LLM's question
│                              #   (extraction.py) and its job (extractor.py),
│                              #   checks, review items and automatic apply;
│                              #   retention.py clears old terms' announcement text
├── course_catalog/            # NTUST's course list per term and language: models
│                              #   and the 2-hourly refresh from its course query
├── academic_calendar/         # semester terms, school holidays and course changes
│                              #   (models, schemas, terms.py: the current term and
│                              #   the days a term runs on, as the apps take them;
│                              #   changes.py: the course changes with their class
│                              #   days, for the feed and the class pushes;
│                              #   school_events.py: the school's published calendar);
│                              #   the portal writes course changes
├── routes/
│   ├── auth.py                # /v3/auth/*
│   ├── user_devices.py        # /v3/devices/*
│   ├── sync/                  # /v3/sync/*
│   ├── sync_jobs.py           # /v3/admin/sync-policies
│   ├── overrides.py           # /v3/sync/{courses,assignments}/{id}/override
│   ├── holiday_overrides.py   # /v3/sync/holiday-overrides
│   ├── academic_calendar.py   # /v3/calendar/*: semesters, school-events, course-changes (GET whole term, POST by course)
│   ├── course_catalog.py      # /v3/course-catalog/{semester}
│   ├── links.py               # /links/{name} (public, unversioned) + admin router
│   ├── custom_push.py         # /admin/custom-push: the portal's custom push
│   ├── bulletins_feed.py      # /v3/bulletins/*
│   ├── bulletins_v3.py        # subscriptions
│   ├── schedule_v3.py         # /v3/schedule/*
│   ├── live_activities_v3.py  # /v3/live-activities/register
│   ├── course_evaluations.py  # /v4/course-evaluations/captcha
│   ├── departments.py         # /v4/departments: the student's department, double majors, minors
│   ├── app_builds.py          # /v4/app-builds/testflight: the newest TestFlight builds
│   ├── app_icons.py           # /v4/app-icons: the app's icons for websites, public
│   ├── feature_flags.py       # /v4/me/flags: the student's rollout flags
│   ├── moodle_reports.py      # /v4/moodle/reports: the posts in the student's Moodle notifications
│   ├── pen_pals.py            # /v4/pen-pals: the link, requests, blocks, reports, pairing
│   │                          #   codes, the list, switches, ending, the three reads
│   └── settings_docs.py       # /v3/settings/*: the user's settings docs (revision CAS)
├── push/
│   ├── pipeline.py            # push_jobs -> push_deliveries worker (THE send path)
│   ├── job_payloads.py        # build_apns_for_job / build_fcm_for_job, incl. the
│   │                          #   portal's pushes (push_jobs on channel `custom`)
│   ├── payload.py             # alert + custom-push builders, thread-ids, ApnsRequest/FcmRequest
│   ├── dedupe.py              # Live Activity job keys + LIVE_ACTIVITY_JOB_PRIORITY
│   ├── apns_client.py         # AioApnsSender + RecordingSender (factory)
│   ├── fcm_client.py          # firebase-admin sender + RecordingFcmSender
│   ├── router.py              # platform routing for outbound pushes
│   ├── reminders.py           # assignment reminder scan; the sync trigger once a
│   │                          #   sent reminder's due time passes
│   ├── presend.py             # just before an assignment reminder or countdown start:
│   │                          #   is the assignment still open? (rows, then Moodle)
│   ├── client_versions.py     # app versions that still schedule assignment reminders
│   │                          #   locally, and those that take a Time Sensitive one
│   ├── submission_cancel.py   # on submission: cancel reminders, end Live Activity countdowns
│   ├── sync_trigger.py        # the silent push asking devices to sync after a server write
│   ├── notification_copy.py   # per-recipient copy: reauth and assignment reminders,
│   │                          #   an online class start's location
│   ├── session_reauth.py      # asks a device left without a session to sign in again
│   ├── class_starts.py        # course changes applied to a class Live Activity start
│   ├── custom_push_targeting.py   # who a custom push reaches: signed-in devices by the
│   │                              #   pipeline's `deliverable`, anonymous ones for the
│   │                              #   bulletin dispatcher
│   └── retention.py           # prune terminal push_jobs
├── bulletins/
│   ├── scraper.py             # NTUST HTML → metadata
│   ├── ntust_intermediates.pem  # TWCA intermediates the scrape's TLS check adds
│   ├── dedup.py               # content_hash gating
│   ├── detail.py / models.py / schemas.py / taxonomy.py
│   ├── matcher.py             # subscription-rule evaluation
│   ├── dispatcher.py          # outbound push fan-out (anonymous devices)
│   ├── user_dispatch.py       # fan-out for logged-in users
│   ├── jobs.py                # APScheduler tick handlers
│   └── llm/                   # OpenAI-compatible client + prompts
├── scheduler/
│   └── runtime.py             # APScheduler bootstrap (in FastAPI lifespan)
├── migrations/                # Alembic, async template
├── secrets/                   # .p8 / fcm_service_account.json (gitignored)
├── signing/                   # the TLS pin document's and App Store Connect's keys (gitignored);
│                              #   mounted into the backend only, never the portal
└── tests/                     # pytest-asyncio integration + unit tests
```

## RUNNING

### Local dev (Docker compose, dev override)

```bash
cd tigerduck-backend
cp .env.example .env          # defaults to TIGERDUCK_ENV=development
./start.sh                    # auto-loads docker-compose.dev.yml, prints status block
```

`./start.sh` reads `TIGERDUCK_ENV` from `.env`. When it's `development`
the script appends `-f docker-compose.dev.yml`, which publishes
backend `:40000` + portal `:40010` + Grafana `:40020` (no sign-in) +
Prometheus `:40021` to the host (via a non-internal bridge — see the dev
override file for why) and drops the prod-only `proxy-net`. See the
README's Deployment section for the full first-time setup.

Health checks from outside the container (only work in dev where the
ports are published):
```bash
curl -sS http://localhost:40000/health   # backend
curl -sS http://localhost:40010/health   # portal
```

The portal's Stack page at `http://localhost:40010/stack` is the
canonical place to see "is everything actually up?" — it queries the
docker engine over the mounted UDS for each container's state, plus
postgres ping, LLM ping, and APNs/FCM secret presence in one render.

### Production (Docker compose, NPM-fronted)

```bash
cd tigerduck-backend
cp .env.example .env          # set TIGERDUCK_ENV=production + real secrets
./start.sh                    # uses only docker-compose.yml; proxy-net required
```

nginx-proxy-manager (on `proxy-net`) routes `api.tigerduck.app` to
`http://tigerduck-internal:40000`. No ports are published to the host.
Postgres sits on the internal-only `tigerduck-db` network, shared with
the backend, the portal, the one-shot `monitor-role`, `postgres-exporter`,
`sql-exporter` and Grafana; nothing outside those services reaches it.
Grafana is the only monitoring service on `proxy-net`, served at
`<portal host>/grafana` behind Cloudflare Access (it checks the Access
JWT itself). `captcha-ocr` sits alone with the backend on the
internal-only `tigerduck-ocr` network.

The LLM is an OpenAI-compatible server outside this repository. In
production it is a service on the host shared with other apps, running
natively (Docker on Mac can't get Metal GPU); the backend reaches it via
`host.docker.internal:40001` with `TIGERDUCK_LLM_API_KEY` as its Bearer
key. `deploy/launchd/README.md` shows how to check it.

### One-shot backfill
```bash
# The production image only bundles .venv (no uv). Call python directly —
# /app/.venv/bin is on PATH so it resolves to the pinned 3.13.
docker compose exec backend \
  python scripts/backfill_bulletins.py --pages 20 --concurrency 3
```

### Tests (host-side, not inside the container)
```bash
uv sync
uv run pytest server/tests/ -v
# DB-backed tests need a Postgres the host can reach: localhost:5432
# (tigerduck / tigerduck) by default, or TIGERDUCK_TEST_DATABASE_URL (see
# tests/conftest.py). The stack's postgres is not it: it publishes no port.
# They create and drop their own tigerduck_test database, e.g. on
#   docker run -d --rm -p 127.0.0.1:5432:5432 -e POSTGRES_USER=tigerduck \
#     -e POSTGRES_PASSWORD=tigerduck -e POSTGRES_DB=tigerduck postgres:17-alpine
```

## CONFIG
All env vars use the `TIGERDUCK_` prefix. See `.env.example` for the
full, commented list. Drop APNs credentials under
`server/secrets/AuthKey_<KEY_ID>.p8` — the path is mounted read-only
into the backend container via `docker-compose.yml`.

## CONVENTIONS
- All DB timestamps stored as `timestamp with time zone` (UTC in, UTC out)
- Session management: `SessionDep` in routes auto-commits/rolls-back,
  and commits before the response is sent
- Scheduled work and the workers (`SyncWorker`, `PushPipelineWorker`) use
  a second engine with its own pool; API requests use `app.state.engine`.
  A transaction that sends pushes before it commits, or a retention purge,
  calls `lift_timeouts` (`db.py`) first: the server-side statement and
  idle-in-transaction timeouts would otherwise cut it off. No request
  handler may hold a transaction open across a call to Moodle, APNs or
  FCM; commit first.
- A retention purge goes in `RETENTION_PURGES` (`scheduler/runtime.py`):
  the backend runs each nightly and once in the background as it starts,
  so rows a restore brings back are purged.
- An account is deleted only through the portal's Deregister, whose
  `user.deregister` audit row `reconcile_deletions` (`portal/app/restore.py`)
  copies to the deletion log once it commits; the backend deletes the
  logged accounts again as it starts (`auth/deletions.py`), before its
  scheduler, and does not start while one fails to delete. A new way to delete an account writes that audit row too.
  The log is a volume on the host: it replays after any restore there, and
  on a rebuilt host only once it is restored from the host backup
  (`deploy/backup/README.md`), so do not describe it as surviving a
  restore from a database backup alone.
- asyncpg refuses a statement with more than 32,767 bind parameters. A
  filter on ids gathered across users goes through `in_array` (`db.py`),
  one array parameter, rather than `in_()`, which binds one per value, and
  rows inserted for every user or device go `INSERT_CHUNK_ROWS` (`db.py`)
  at a time.
- Postgres indexes no foreign key by itself, and each deleted row looks up
  the rows that refer to it. A new foreign key to `user_devices` or
  `device_push_tokens`, which the history purge deletes by the thousand,
  or to `users` from a table that grows, needs an index led by its column
  (`foreign_key_index` in `db.py`);
  `test_deleting_a_user_device_or_token_finds_what_refers_to_it_by_index`
  fails without one.
- Deleting an account (the portal's deregister) locks its
  `external_accounts` rows in id order, as `lock_accounts` does for sign-in
  and sign-out, then its `users` row `FOR UPDATE`, and only then deletes; a
  sign-in writes the `users` row only after `lock_accounts`. A retention
  batch (`delete_in_batches`) of a table with a `user_id` locks those
  `users` rows `FOR KEY SHARE` in id order before deleting its rows. A
  transaction that needs an account's lock and its sync jobs takes the
  account first, the sync executor's too when it marks a token refused. Its
  others take no account lock: they lock a job, then need the `users` row
  for its run, so a deregister can still deadlock with them. The deregister tries its
  transaction again on a deadlock (40P01), up to 3 times, and a purge
  batch likewise, ending the night's run after the third. Its cascade
  through `pen_pal_pairings` also takes each pen pal's sync lock and
  `pen_pals` document (the pairing's delete trigger), so it can deadlock
  with that pen pal ending the pairing or accepting one with the account.
- `dedupe_key` on a `push_job` is what makes client retries idempotent —
  the partial unique index only covers active statuses, so an ON CONFLICT
  must repeat that predicate or Postgres cannot match the index. Pass it as
  SQL text (`PUSH_JOB_DEDUPE_ACTIVE_WHERE`, and `PUSH_TOKEN_ACTIVE_WHERE` for
  `ux_push_token_active`), not as `status.in_(...)`: a bound value there
  fails with 42P10 once Postgres plans the statement generically, which the
  tests do from the start. A sent job holds its key 7 days after it settled
  (`push/retention.py` `DEDUPE_KEY_HOLD`), then moves to
  `<key>:finished:<id>`, so a key that can repeat goes out again a week on.
  A partial index on push_jobs is read only by a query that has its
  predicate as SQL text too (`PUSH_JOB_PENDING_WHERE` and the rest in
  `auth/models/push.py`).
- Two kinds of Live Activity job share the `schedule` channel, told apart
  by `payload["kind"]`. A start (`schedule`, from `/schedule/sync`) goes to
  the device's `push_to_start` token as an `event: start` push carrying
  `attributes-type` + `attributes` + `alert`; an end (`live_activity_end`,
  from `/live-activities/register`) goes to that activity's own
  `live_activity_update` token (scoped by `scope_key` = activity id).
  Neither token can do the other's job. `activity_id` is
  `"{scenario}::{source_id}"` — the client's `composedActivityId` — and a
  start is cancelled (`activity_already_running`) while the device's
  `la_end:{device_id}:{activity_id}` job is still waiting to fire, but only
  before the job's first delivery row exists (a retry round must not
  cancel a push that already went out). A push-to-start token's
  `scope_key` is the `ActivityAttributes` type name the client registered
  it under, and the start push names it as `attributes-type`.
- Both Live Activity job keys live in `push/dedupe.py` and are filed per
  device: `schedule:{device_id}:{source_id}:{scenario}` for a start,
  `la_end:{device_id}:{activity_id}` for an end. `/schedule/sync`,
  `/live-activities/register` and a semester-scoped `DELETE
  /sync/courses` all refuse a session without a device id. Neither key
  carries an occurrence because the client's `source_id` already does
  (`{course_no}_{yyyyMMdd}_{period}`); a re-sync of the same occurrence
  finds its own sent job and leaves it alone. A still-pending start takes
  the re-synced event's fire time and snapshot, and is cancelled when the
  new fire time has passed.
- Every Live Activity start and end is filed at `push_jobs.priority` 10
  (`LIVE_ACTIVITY_JOB_PRIORITY` in `push/dedupe.py`); other jobs keep the
  default 100, and the pipeline claims the lowest first.
- The push tick runs every 5s (`push_pipeline_tick_seconds`) and drains
  every due job, a batch at a time. Between jobs it checks for a due job
  that outranks the next one, and if one is waiting hands the rest of the
  batch back and claims again. `POST /push-tick` (X-Push-Token)
  forces one: it waits up to 20s, then answers `done: false` and lets the
  tick finish on its own; a call while that tick runs joins it. With the
  operator in `X-Admin-Actor` (the portal's Run push tick) it commits a
  `push.tick` audit row before the tick starts and a `push.tick_result` row
  under the same `operation_id` when the tick ends, marked `interrupted`
  if shutdown stops waiting for it first.
- The operator endpoints, `POST /push-tick`, `/v3/admin/sync-policies`,
  `/admin/links` and `/admin/custom-push`, live on a separate FastAPI app
  that the admin listener (`TIGERDUCK_ADMIN_PORT`, 9001) serves inside the
  API process, bound to the backend's alias on the internal
  `tigerduck-admin` network. The API port never serves them. Add an
  operator endpoint there, not to the API.
- The portal's deregister and custom push run only on a preview stored in
  `admin_previews` (`admin_audit.py`), within 10 minutes and once; a
  custom push resent unchanged, or a deregister repeated for the same
  student id, answers with the first result. A custom push counts and
  holds only the signed-in devices `deliverable` (`push/pipeline.py`)
  lets the pipeline send to, and sends to those of them that still match
  (`TargetFilter.among`). A `VersionRule` per app narrows it to the
  devices whose reported version it takes, and never one with none. The bulletin dispatcher sends a recorded push to
  the anonymous devices its audience holds, read from the preview its
  bulletin names (`dispatch_filter_json["audience"]`), so the bulletin row
  the bulletin feed reads holds no device id; the nightly prune keeps an
  audience until that bulletin has gone out. Once the feeds need a session
  (`feed_access.py`) a recorded push counts and reaches only devices with
  a live session, and no anonymous one.
  A deregister's preview counts every table `ON DELETE CASCADE` reaches
  from `users` and fails when a count does, or when a cascade runs in a
  cycle; its audit row keeps an HMAC of the student id under
  `TIGERDUCK_PORTAL_DEREGISTER_KEY`, never the id. Neither action takes a
  reason that names the student id it targets.
- No push goes to a signed-in computer (`NO_PUSH_PLATFORMS`: macOS, Windows, Linux),
  whatever tokens its row holds: `recipient_rules` (`push/pipeline.py`)
  refuses it for every channel, and the portal keeps a copy of the list
  (`portal/app/routes/moodle/_push_queue.py`).
- The `assignment` channel delivers to iPhone and iPad only
  (`APPLE_HANDHELD_PLATFORMS`). The reminder scan files nothing for a user
  with no such device and cancels what it filed. The `course` channel's
  class reminders are retired; its old rows stay until retention prunes
  them. A device whose token is gone for now (APNs
  dropped it, the app has not registered a new one) keeps its filed
  reminders; only new ones wait for a token.
- The assignment reminder scan files only for what the iPhone app lists in
  the current term (`current_term_code`). A fetch with the student's Moodle
  courses classifies each row as the app files it
  (`syncjobs/assignments.listed_courses`): `moodle_semester` is its course's
  term, "" for none, and `user_course_id` links the term's class-table
  course. A classified row counts when either names the current term. A
  row no fetch classified (`moodle_semester` NULL), such as an app's upload,
  counts as listed until one does.
- Before its first delivery, an assignment reminder or `assignmentUrgent`
  start is checked against the user's rows of the assignment (any course
  id, deleted or not) and then Moodle (`push/presend.py`). It fails
  closed: one nobody can confirm still open is not sent, but retried until
  `push_presend_grace_minutes` past its fire time and then cancelled
  (`unverified_before_send`), and a Moodle outage opens a per-tick breaker
  rather than costing a timeout per job. A claimed batch's checks start
  ahead of its sends, one at a time until Moodle answers in the tick, then
  four at a time.
- An assignment reminder leaves out a device that the assignment's
  `assignmentUrgent` start went to (a sent delivery) from
  `push_countdown_dedupe_window_seconds` (0, off, by default; 300 on) before the
  reminder's fire time on, once the app there registered the activity it
  started (its pending `la_end` job, as `_activity_already_registered`
  reads): the start's alert already rang there. A start iOS cannot show, or
  one the app ends on arrival, never registers. A reminder due within 30 s
  of such a start's send waits once, 60 s, for the registration (as for a
  start another tick is still delivering), when the
  pre-send grace leaves room for the next round; a device still
  unregistered then gets it, as does one whose start did not go out. A
  reminder left out on every device ends `cancelled` (`countdown_start_sent`).
- An assignment reminder's title states the time left
  (`push/notification_copy.py`): its offset when it goes out late by less
  than `REMINDER_ON_TIME` (30 s) or a sixtieth of the offset, whichever is
  longer, otherwise the time to its `due_epoch`, rounded down to the minute
  and never under one. Minutes under an hour, hours through 48 hours, days
  beyond, at most the two largest units that are not zero, in the short unit
  names of the bundle's language (`i18n.format_units`, which takes CLDR's
  `other` pattern where Babel would write a long name). A payload with
  neither an offset nor an integer `due_epoch` keeps the course title. No
  round sends a reminder once its due time has passed: the pre-send check
  cancels the first (`due_passed`), and `_send_one` skips the delivery of a
  retry round (`due_passed`). It goes out `time-sensitive` to an app from
  `TIME_SENSITIVE_MIN_VERSION` on (`push/client_versions.py`) and as a plain
  alert to an older one, which lacks the entitlement.
- Once a sent reminder's due time passes, `wake_at_due_times`
  (`push/reminders.py`, every `assignment_due_wake_interval_seconds`, 30;
  0 turns it off) files or rides one sync trigger per user and due time
  through `enqueue_sync_trigger`, so the app runs and removes the reminder.
  Only a reminder settled `sent` or `partial_failed` counts, and only for a
  user `_users_with_a_recipient` still finds; the counted ones are marked
  `due_wake` in the trigger's transaction and passes take an advisory lock,
  so a rerun never files a second. A due time more than an hour past gets
  none.
- Class Live Activity starts (`classPreparing`, `inClass`) take the
  school's course changes (`academic_calendar/changes.py`) per day and
  period: a change applies to the meeting that starts in one of its
  periods. The pipeline applies them right before the first delivery: a
  cancelled class is cancelled (`class_changed`), a start takes the new room
  and times and waits for a later start, and a check that cannot answer
  cancels the push (`unverified_before_send`). An online class reads
  `course_change_online` for its location in the device's language, written
  per delivery in `_send_one` (`notification_copy`). A start sets
  `assessment` and, for a new room or an online class, `roomChanged`.
  Android paths read none of it; the app applies the feed itself.
- Pen pals (`server/pen_pals/`, tigerduck-app `openspec/changes/pen-pals`):
  a pairing is one row for both students, the lower id as `low`, and ending
  it deletes the row. The row's delete trigger (`PAIRING_ENDED_SQL` in
  `pen_pals/models.py`, kept word for word in its migration) takes the
  pairing out of both students' `pen_pals` and `pen_pals_page` settings documents, taking each
  one's sync lock itself, and queues a row in `pen_pal_endings`, so an
  account's deletion, an operator's SQL and a restore's replay end a pairing
  the way `pairings.end` does. The portal copies the queue into the account
  deletion log, as lines keyed `pen_pal_pairing` with the pairing's id and
  no student's, every five minutes and when it starts, deregisters or
  restores, and deletes a queued row after a week; a restore ends the logged pairings
  again and turns every switch off (`replay_endings`,
  `portal/app/restore.py`), and the backend ends them again as it starts
  (`pen_pals/endings.py`). A pairing the two make later has an id of its
  own, so a replay never ends it. Every write of that document (`settings_docs.py`) keeps
  only the writer's pairings (`pairings.kept`), so a device that was offline
  cannot put an ended one back. Locks, in this order: both students' pen pal
  locks (`pairings.lock`, the SQL function `pen_pal_lock`, by student ID,
  whether or not the ID has an account), then the code's row or the
  pairing's, then each student's sync lock (the trigger), then the document.
  Whatever writes a link, request, block, report, suspension or pairing
  takes the pen pal locks first; account deletion takes them after the
  account's own lock and before the `users` row. Issuing a one-time code
  takes an advisory lock of its own instead. A refusal that spends a
  code is returned as a response, not raised, or the rollback would undo it.
  No route takes a code or a student ID in its path: request paths are logged.
  A request has two rows, `pen_pal_sent` (what the sender reads) and
  `pen_pal_received` (what the target reads), and no answer to the sender may
  differ by whether the ID has an account, was refused or is blocked. These
  tables name students by student ID without a foreign key, so blocks,
  reports and suspensions outlive an account; the trigger on `users`
  withdraws a deleted account's requests. A restore empties links, requests
  and codes and keeps the running database's blocks, reports and suspensions
  (`keep_moderation`, `portal/app/restore.py`).
  `POST /pen-pals/codes/inviter` is the one route here without a session:
  the page a pairing link opens in a browser (tigerduck-app/web-share) asks
  it who a live code is from. It answers the owner's name and student ID
  for a one-time code, `null` for a persistent one, takes no lock, is limited by the caller's address, and
  is the only route that allows a browser origin.
  What a pen pal reads (`pen_pals/shared.py`) is what an app uploaded or
  Moodle returned, shown on another student's screen: add a field only to
  `SharedAssignment` or the two fixed dicts there, pass a value only in a
  strict form, and never serve a column an app can write as text. An
  assignment's title and description are served only from a row the
  backend's own Moodle read wrote (`moodle_read_at`), its times from
  `moodle_due_at` and `moodle_cutoff_at`, since `due_at` holds the student's
  extension. A course is hidden by a record of its key or of its term and
  number (`shared.class_tables`): a first upload stores rows under any key
  and beside any record. The list and the reads run in one REPEATABLE READ transaction
  (`shared.one_view`), which first commits what the request did so far, so
  call it before anything the route writes. Paused is read from the devices'
  switches (`shared.sharing`), never from which rows exist.
  An operator sees a student's pairings, without switches or nicknames
  (`GET /admin/students/{id}/pen-pals`), and ends one as the `end_pen_pal`
  intervention (`routes/student_interventions.py`), whose history row names
  the pairing's id and never the other student. It takes the account
  lock of the student it was asked about before the pairing's row, and can
  deadlock with the other student's account deletion as a student's own
  ending can; the operator runs it again. No portal route returns the
  `pen_pals` settings document.
- Course changes, bulletins and the school's calendar events need a session once the system setting
  `feeds_require_session` is on (`server/feed_access.py`, tigerduck-app
  `docs/decisions/0033`). Their GETs take `feed_session`
  (`auth/dependencies.py`): no `Authorization` is served as before while
  the setting is off and 401 while it is on, and a header that is not a live
  session is 401 in both. A session asks for course changes with
  `POST /calendar/course-changes`, its courses in the body because the
  request's address is logged; the GET then lists it nothing. A push that
  carries a bulletin (`carries_bulletin` in `push/pipeline.py`: the bulletin
  channel, or an operator's push recorded as one) then goes only to a device
  with a live session, and the anonymous fan-out sends none. A new route
  that serves school content takes `feed_session` or a Bearer dependency.
- The course change kinds are `cancelled`, `room`, `start`, `end`,
  `assessment`, `online` and `note`. `note_zh` / `note_en` hold a note's
  text, an assessment's two names (both required) or an online or cancelled
  class's optional description; released apps ignore a cancelled class's,
  so it goes out as it is. The feed sends `assessment` and `online`
  (`LISTED_KINDS`) only to a request that lists them in `kinds`, and any
  other request each as a note (`as_note`), since released apps drop a kind
  they do not know; a later kind joins `LISTED_KINDS` with a note fallback.
  A room change and an online class clash on one meeting; an assessment
  clashes with assessments alone (`course_change_violations`).
- An iOS alert's `thread-id` comes from its channel (`thread_id_for` in
  `push/payload.py`): `course`, `assignment`, or `other` for the rest.
  Class and homework reminders carry no collapse id: on iOS a shared one
  replaces the notification already on screen, so only one would show.
- A device with no live session that for 7 days was not seen
  (`last_seen_at`), did not announce itself (an announce of a phone linked to
  another student is theirs) and took no standard push is
  deregistered by the `device_retirement` job, daily at 04:00 Taipei
  (`auth/retirement.py`), the way the portal's deregister does it:
  soft-deleted, its active push tokens invalidated, one `device.deregister`
  audit row with actor `system` and the token ids. Signing in on it brings
  it back.
- A sign-in revokes, as `logout`, the live sessions of its own device row
  (one account, one `client_device_id`) before it adds its own
  (`_end_device_sessions` in `auth/service.py`); another account's sessions
  on the phone and the account's other devices keep theirs. It takes them
  after `lock_accounts` and the device row, in id order as a refresh does
  (`lock_contest`), and reads them without a lock until a read finds none:
  a locking read that waited on a refresh would miss the session it made.
  It takes only unexpired sessions, which no retention batch deletes.
- A sign-in leaves another account's row of the `client_device_id` it names
  alone. `POST /devices/register` signs out the student the device's
  anonymous registration is linked to, once it proves the device as linking
  does (`_may_link`) and only when that student signed in earlier
  (`_sign_out_previous_student`).
- Every accepted check of a Moodle token sets a new `verification_id` on the
  credential row, under the account's lock (`store_verified` in
  `auth/service.py`). A sign-in, `PATCH /auth/credentials` and a sync run
  each read it before they ask Moodle and write nothing about the token when
  it moved meanwhile, or, for the first two, when a sync run's token was
  refused meanwhile; the name Moodle gave is stored only while its own check
  is still the credential's (`store_profile`).
- A user's sync jobs are claimed only while a device with TigerSync on was
  seen within `sync_job_device_active_days` (90, the refresh token's
  lifetime, so a device that can still sign in counts) or took a standard
  push within `sync_job_device_push_days` (14). Until then they stay
  pending, and the first tick after a device comes back runs one already
  due. A job also needs a switch on that it serves, on any device with
  TigerSync on (`job_is_wanted` in `syncjobs/devices.py`; the portal's
  `_QUEUE_SQL` copies it): with course sync alone the assignments job
  refreshes `user_moodle_courses` and lists no assignment. A run whose
  switches changed during the fetch stores nothing and goes again. A
  preference update that turns assignments on makes the job due
  (`list_assignments_now`); a device that signs in uploads its own list.
- A user's `sync_trigger` jobs fire at least 20 minutes apart, Apple's
  budget for background pushes (`enqueue_sync_trigger` in
  `push/sync_trigger.py`, which every writer calls). A change while one has yet to go out rides on it, locked so the
  claim skips it until the change commits; a change after it waits for
  the next. Before each round the pipeline puts a trigger back until 20 minutes after the user's last
  recorded sync trigger send (`_last_sync_trigger_sent`), so downtime or
  a retry cannot bunch them.
  The check sees only committed sends: a forced tick and the scheduler's
  sending two of one user's triggers in the same round can both go out.
- The sync worker runs `sync_job_concurrency` (2) jobs at once, never two
  of one user, and every Moodle request it sends waits its turn in one
  `RequestBudget` (`syncjobs/budget.py`, `sync_job_requests_per_minute`,
  10): the fetchers it is built with send through the budget's
  `event_hooks`, so a new Moodle call goes through one of them. An HTTP 429
  pauses the whole worker for `sync_job_backoff_base_seconds`. The push
  pipeline's pre-send check has a fetcher of its own, outside the budget.
- Course announcements take three settings: `announcement_classifier_url`
  (the host's classifier service, `deploy/launchd/ai.tigerduck.classifier.plist`;
  empty turns them off), `course_announcement_requests_per_minute` (20, Moodle
  requests on a budget of their own beside the sync worker's) and
  `course_announcements_auto_apply` (false, read at start: a change that passes
  every check still waits for review in the portal). Extraction asks the
  bulletins' LLM (`llm_base_url`, `llm_model`); each extraction stores its
  model, so a model change needs a `--reextract` run.
- The `course_announcement_poll` job runs every minute when the classifier URL
  and credential keys are set (`course_announcements/poller.py`). It polls the
  news forums of the current term's Moodle courses in `user_moodle_courses`,
  which every `moodle_assignments` run refreshes from the course list it already
  fetches, that have an eligible holder: enrolled, an active credential and a
  device `has_syncing_device` accepts. Never-polled courses go first, then the
  longest overdue, as many as its budget allows; a course is due again an
  hour, 3 hours, 12 hours or a day after a poll, by the age of its latest
  post, or sooner or later by what the students' apps report
  (`course_announcements/reports.py`, behind the `moodle_reports` flag). It sends nothing while `is_moodle_available` says no or either budget
  is paused, and a 429 pauses both, since they share one Moodle limit. A
  rejected token, refused course or unseen news forum moves the course to the
  next holder, polled 15 minutes later until every holder has failed once
  since a poll that read the forum, then after its usual interval; Moodle
  failing on a course, or any other failure, defers it 15 minutes. The poll never marks a credential
  invalid. Each tick then classifies what is
  stored (`ingest.classify_pending`); a version the service gives no result
  for waits an hour and goes after the others. Ingest queues an extraction when
  it classifies a version, and only for one of the current term, so a post
  first classified after its term ended is never extracted; `--reextract`
  queues the current term's posts alone and does not bring it back. Both queue
  a post a course change came from whatever its route (`SENT_OR_SOURCED`), so
  an edit routed `not_sent` can still remove the change.
- `scripts/import_course_announcements.py` imports the announcement history
  from a local export through the same store and classification, and refuses
  the whole export, before storing anything, if a record holds a field outside
  its format, such as an author's (`course_announcements/history.py`).
  `--reextract` queues the current term's announcements again for a new model.
- The `course_announcement_extract` job runs every minute when the classifier
  URL is set (`course_announcements/extractor.py`). While no bulletin is
  claimable (`claimable_bulletins`, the LLM's one slot goes to bulletins first,
  checked before each claim) it claims queued extractions one at a time, the
  latest post first, until none is due, an attempt fails or 45 seconds of the
  tick have passed (`TICK_BUDGET`). It asks the LLM with no transaction open
  and keeps the answer only while the extraction still runs for the
  announcement's stored version. A failed attempt waits 1, 4 and 16 ticks,
  then the extraction fails; a claim older than 10 minutes counts as a failed
  attempt. A stored result supersedes the announcement's earlier pending
  and informational items and becomes review items (`items.py`) under the lock every
  `course_changes` writer takes (`checks.lock_courses`), checked with the
  database's `course_change_violations`. An exam dated on a class day of a
  course also becomes an `assessment` add item named by its kind
  (`checks.EXAM_NAMES`), a presentation by the half of the term its name
  states, and stays an informational item with its room,
  times and scope; one of another kind has no English name and waits for an
  operator, and so does one whose room or time no extracted room, start or
  end change of its day states (`checks.exam_details`). An exam the
  extraction marks as moved (`moved`), a quiz aside, fails `other_date`
  with the id of every assessment of its name the course has on another day
  and holds the extraction's adds for review: the operator removes the one
  the post moves, or approves the item when none is. An exam moved to a day
  without class from such a date becomes an item too, which can only be
  rejected; the portal offers no Approve the Course changes checks would
  refuse (`approvable`). A second exam, a make-up exam or another session of
  the same name is no move. A recorded lecture is a cancellation with the
  note 錄影授課 / Recorded lecture (`checks.RECORDED_LECTURE`), the only note
  an extracted cancellation keeps, also worded 改為錄影授課 or punctuated; a
  cancellation stated without it restates one that has it and keeps it when
  it replaces that one, and one stated with it still states one without it.
  A change the course already has, whoever
  recorded it, makes no item; one other than a cancellation for one day of
  a weekday the course never meets on, from a certain extraction whose
  evidence names no weekday or the date's, is a make-up class's
  informational item with its description and course code and holds the
  extraction's adds for review, make-up classes of one course, date and
  periods whose details agree merging into one (an extracted one takes the
  post's code when it lists one); a range ending up to a month past the
  term ends on its last day. A room is written as a room two students'
  timetables list in the term (`checks.listed_rooms`,
  `checks.normalize_room`: after a building's name, a one-letter code only
  at its hyphen; a room that reads as no listed room or as two stays as
  written), periods lose the letter of the one weekday a change or make-up
  class is for and ranges are spelt out, a time over 30 minutes before the
  configured first period breaks the rules, and a room change to the
  course's own room fails the `timetable` check. A day held as usual
  removes or contradicts a cancellation, and an online class when the
  evidence says in person (`checks.held_revokes`). A change its own post
  drops stays while another post of the course still states it, and gets
  one remove item when the last post that stated it drops it. An
  assessment takes
  `exam_info` or `exam_change` from both models in place of `class_change`,
  and an announcement's dated exams count as its assessments in the
  contradiction check. With automatic apply on, an
  extraction's add items are written all or none (`apply.py`), by and audited
  as `course-announcements`; replace and remove items always wait for review.
  `course_announcement_past` marks past the items whose days have passed,
  daily at 00:05 Taipei.
- Course announcement text may name students: it stays in the
  `course_announcements` tables and the portal, never in a log line, an
  exception, an error column or an app-facing response. Errors carry fixed
  codes, and tests use invented announcements only. A year after its term
  ends (`announcement_text_retention_days`), `retention.py` clears it
  together with everything that can quote it: subject, text, raw subject
  and message, extractions' `raw_output`, and items' `evidence` and the
  operator's rejection `reason`. Items' `checks` hold only flags, codes and
  ids, and stay. A version not yet classified takes the route `cleared`,
  which is never classified, extracted or listed in the portal; one
  classified keeps its route, and with its text gone is never extracted
  again. A new column that can hold announcement text joins that purge.
- An FCM token is `standard` only; Live Activity token kinds are APNs.
- Registering a push token retires the device's other active tokens of
  the same kind (`_retire_superseded_tokens`; scope-narrowed only for
  Live Activity update tokens); a rotated token must not keep its
  predecessor delivering.
- TigerSync resolves each synced field on its own by its stamp
  (`sync/merge.py`). A stamp is a clock value, integer microseconds since
  the epoch, kept exactly in the field's `*_updated_at` (a course name per
  locale in `custom_names_updated_at`, a holiday setting in `updated_at`)
  and sent back as `*_hlc`. Every `/v3` and `/v4` answer carries the
  server's clock in `X-TigerSync-Clock` (`main.py`), and `/sync/full` also
  in `server_hlc`. An edit sent with `age_ms`, the milliseconds its device
  counted from the edit to the send, is stamped its arrival less that age,
  held to 0 through `MAX_EDIT_AGE` (a year), whatever `hlc` it also sends.
  Arrival is when the request reached the app (`ArrivalDep`, set in
  `main.py`), so time spent authenticating or waiting on the database
  never makes an edit later; it is the handler's `now` too.
  A request's `hlc` alone, later than server time plus `MAX_CLOCK_SKEW`, is
  refused with 409 `clock_ahead` before anything is written, never
  clamped, so a retry keeps the stamp first stored. An edit sent with
  neither is stamped when it arrives, or refused with 422 `hlc_required`
  when the request carries `X-TigerSync-Protocol: 2` or is on `/v4`, which
  implies it. A value in a bulk upload sent without a time
  counts as `OLDEST`.
- A stamp no later than the stored one loses, so a tie keeps the stored
  value; a later stamp with the stored value moves only the stamp, and a
  field with no stamp takes any edit. A write takes `lock_sync_state`
  before it reads a stored stamp, so concurrent edits apply one after
  another, and logs a change and queues a `sync_trigger` only when a
  value changed. A cleared assignment mark stays as a stamped `none` on
  every row of the assignment, so an older mark sent late loses to it.
- Course membership is stamped per key (`sync/membership.py`): an add in
  `user_courses.added_at`, a hide or removal in its tombstone's
  `deleted_at` (kind `hide`, `remove`, or `reset` for the per-course
  reset tombstones), a term reset in `user_semester_resets`, a full reset
  in `users.courses_reset_at`. A delete or an upload's add wins only when
  later than the key's add, tombstone and covering resets. A reset wins
  only when later than the one it replaces; a released app's reset is
  recorded too, never moving a stored one back. Turning course sync
  off everywhere drops tombstones and term resets together.
- With `X-TigerSync-Protocol: 2`: a delete takes a stamp and `kind` and
  writes the tombstone even for a course the server lacks; a removal of a
  school row (`source` other than `user_added`) keeps the row and only
  clears its add. An upload's `adds` replace `force_keys`, and as with
  them a course an add brings back from a tombstone not marked
  `user_added` is stored as a school row; the rest of its `courses` is
  the school's roster, which marks a listed course as a school row, skips
  a hidden key, lifts a reset tombstone and shows a removed key beside
  its removal tombstone, which keeps refusing older edits. A reset clears
  only the term's choices stamped at or before it: a row with a later add
  stays, and so does a school row with a later override value, with its
  older choices emptied and stamped at the reset (a name as ""), so every
  writer refuses an older value. After a term
  reset each row that goes, and each key with an older tombstone and no
  row left, has a reset tombstone. The course override PATCH refuses
  edits stamped at or before the term's reset, and so does the roster's
  colour fill on the rows the server already had. Of two adds of one key, the later counts.
  `/sync/full` returns every tombstone with `hlc` and `kind`.
- Without the header, released apps get today's rules. `/sync/full`
  sends the last 30 days of tombstones, each tagged `deleted_by_reset`
  and `deleted_by_this_device`; a client ignores a tombstone that is
  both, the same rule `upload_courses` applies when it releases them. It
  leaves out a removal tombstone beside a roster row, or one no device
  wrote, which those apps would read as a hide, and their roster upload
  still updates that row and brings such a removal's course back.
  A course an upload's `force_keys` brings to the
  server is stored as `user_added`, unless the key brings back a course
  deleted while it was not; one already there keeps its `source`. A
  single delete of a `user_added` course leaves a tombstone marked
  `user_added`, which its author's snapshot leaves out and its author's
  next upload forcing no key releases. That helps only a removal that
  hides nothing on the device, today the iPhone's tap-again in Add
  course: the apps' other removals keep a local hide, so their rosters
  leave the course out. A semester reset needs a device id.
- Only a roster sets which school courses a student is enrolled in. An
  upload's `roster_terms` names the terms whose courses it carries are the
  school's whole roster, which the apps send only from course selection's
  answer or a final transcript. For each such term it lists a school course
  of, the listed courses become `enrolled` and the term's other
  `ntust_portal` rows `dropped`, except a row with `added_at` or with a
  hide or reset tombstone. A removal tombstone took back a hand-add and
  keeps nothing enrolled. Any other listing keeps a row's `enrollment_status`, since
  delete paths, adds and Android's Moodle fallback send partial or stale
  lists; a hand-add sets `enrolled`. A roster records its arrival in
  `user_course_rosters`, and `/sync/full` asks for the current term's in
  `roster_requests` once that is `sync_roster_request_days` old. Every job
  that reads a student's courses for course changes or a class table reads
  `enrolled` rows only.
- A course withdrawn from in the second round (二次退選) is a `dropped` row
  with `withdrawn` set (`sync/withdrawn_courses.py`), never a status of its
  own: released apps read a status they do not know as enrolled. Apps send
  these in an upload's `withdrawn_courses`, apart from `courses`. A roster
  without that field, from an app that lists one as any other course,
  takes no mark back; one with it, or a hand-add, enrolls the course again.
  Read it with `is_withdrawn`, which checks both columns: a rollback's
  release enrolls a row without clearing the mark. The mark decides only
  what the student's own apps show. Everything else treats the course as any
  dropped one: a pen pal reads nothing of it, and its assignments count as
  ignored in `push/reminders.ignored_courses`.
- An anonymous registration (`device_registrations`) belongs to the
  `device_secret` its app mints, since its `device_id` is shown in the
  apps' settings. The row keeps only the secret's SHA-256 hash
  (`secret_hash`), compared with `hmac.compare_digest`; no response, log
  line, metric or portal page carries either. `POST /devices/anonymous`
  binds the secret on create, changes a bound row only with it, and binds
  one to a row without one only with a push token the row stores (either
  column) or when it has no token its pushes go to. A secret or token taken
  without such proof clears the row's link. A request without a secret
  keeps that token, may not change `platform`, and is refused while
  `device_secret_required` is on. `POST /devices/register` links the row
  only by its secret, or, without one, by a token it stores. Every refusal
  is 403 `device_secret_invalid` and writes nothing, `updated_at` included
  (`register_anonymous_device`). `POST /v4/crashes/anonymous` takes reports
  only with that secret, so a report's claimed account rests on it too.
- `/v4` serves the same handlers, data and tokens as `/v3`
  (`docs/api-v4.md`); only the routes listed there are mounted
  (`_V4_SHARED` and the `v4_router`s in `main.py`). A route that differs
  on `/v4` gets a `v4_router` form in its module that calls the `/v3`
  code, so both versions log the same changes and queue the same
  `sync_trigger`. `/v3` keeps its bodies and `HTTPException` details byte
  for byte; `api_v4.py` turns a `/v4` error body into
  `{"error", "message", ...}`, so a new prose detail needs its code in
  `_PROSE` and every code a message in `CODES`.
- APNs topic for a Live Activity: `{bundle_id}.push-type.liveactivity`
  (the payload builder handles this — do not hardcode elsewhere)
- Scheduler runs IN-PROCESS in FastAPI's lifespan as a single worker.
  Never spin up a second replica: each would run every job, and every
  push would go out twice.

## ANTI-PATTERNS
- Do not handle Moodle/NTUST credentials outside `server/auth/`.
  v3 keeps the Moodle token (never the NTUST password) encrypted at
  rest via `CredentialCipher` so the server-side sync job can fetch on
  the user's behalf; it is decrypted only in `server/syncjobs/credentials.py`,
  never logged, and dropped with the account. Anything else that needs a
  credential goes through that path.
- Do not sign in to NTUST SSO or Moodle with a student's password. The
  apps sign in themselves and give `POST /v3/auth/login` the Moodle
  token; a login without one answers `400 moodle_token_required`, and
  the `password` older app releases still send is ignored.
- Do not send APNs pushes from inside request handlers. Scheduling
  goes through a `push_jobs` row and is delivered by the push pipeline
  (`server/push/pipeline.py`) on its APScheduler tick.
- Do not mount `server/signing` into the portal or any other service: it
  holds the TLS pin document's signing key and the App Store Connect key, and the portal, which has the
  Docker socket, already mounts `server/secrets`.
- Do not commit `.env`, `server/secrets/*.p8`, `server/signing/`, or anything under
  `server/migrations/versions/` without reviewing first (migrations are
  fine to commit; the warning is to avoid accidentally committing test
  SQL dumps).
- Do not write a migration statement that fails when it runs again: a
  rollback keeps the schema, and the next deploy upgrades over it. Use
  `IF NOT EXISTS` and `IF EXISTS`, `CREATE OR REPLACE`, and backfills that
  skip the rows they already did; the `test_migration_*` tests stamp the
  revision back and upgrade again.
- Do not alter or drop a `user_courses` column the `term_courses` view reads
  without dropping the view first and creating it again in the same
  migration: Postgres refuses the change while the view depends on it, and
  autogenerate does not see views.
- Do not use the standard `apns-topic: {bundle_id}` for Live
  Activities; iOS will silently drop the push.
- Do not commit `docker-compose.override.yml` — it's the gitignored
  per-machine tweak file. The canonical dev override is the committed
  `docker-compose.dev.yml`.
- Do not add sign-in, sessions or an admin list to the portal. It
  stays stateless: `portal/app/access.py` verifies the Cloudflare Access
  JWT (`Cf-Access-Jwt-Assertion`) on every `/api/*` request, the check
  Grafana makes, and only `TIGERDUCK_ENV=development` skips it. Paths
  outside `/api/` are served to anyone, so data goes under `/api/`.
- Do not trust `Cf-Access-Authenticated-User-Email` or any other identity
  header; a client that bypasses Access can set them. The operator is
  `request.state.actor`, taken from the verified token.
- Do not add a portal route that changes state, shows one account's or
  device's data, or lists many students or devices without an `audit()`
  or `audit_each()` call (`portal/app/audit.py`) inside its transaction;
  `portal/tests/test_audit_coverage.py` fails for one without it. A route
  that hands the change to the admin listener (the Links page) passes the
  operator in `X-Admin-Actor` instead, and the backend writes the row. `detail` takes counts, filters and the operator's
  reason, never a student id, a typed search, a push body or a token.
- Do not let the portal drive backend lifecycle (start/stop/restart).
  Its docker socket mount is read-only on purpose; container lifecycle
  belongs to the host operator running `./start.sh`. A restore checks that
  the operator stopped the backend and shows a "restart manually" banner
  after.

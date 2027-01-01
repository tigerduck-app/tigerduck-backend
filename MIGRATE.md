# MIGRATE.md

How to upgrade the backend to a new version without losing data.

Schema changes are managed by Alembic (`server/migrations/versions/`). Every
migration is forward-only and idempotent against `alembic_version` — running
`alembic upgrade head` against a database that is already current is a no-op.

The backend container's `entrypoint.sh` runs `alembic upgrade head` before
launching uvicorn, so the common case is just: pull, then `./start.sh`
(rebuild, restart).

---

## TL;DR

```bash
# Same host, same DB volume — the normal upgrade.
cd tigerduck-backend
git pull
git submodule update --init             # app-translation, built into the backend image
docker compose pull postgres            # only if Postgres image was bumped
./start.sh                              # rebuilds + restarts the stack; the backend migrates on start
```

`./start.sh` automatically picks the right compose files for the
`TIGERDUCK_ENV` in your `.env`, so the same upgrade flow works for both
development and production hosts without remembering `-f` flags.

The named volume `tigerduck_pgdata` survives `up -d --build` and even
`down` (without `-v`), so data is preserved.

---

## Linux devices (after 4.30.0)

- One migration runs on start, safe to run again: `d6f1b8a3e5c4` lets
  `user_devices.platform` be `linux`.
- Rollback: Linux devices and their sessions stay; 4.30.0 refuses new Linux sign-ins and
  sends pushes to a Windows or Linux device that holds a token. Stop the backend and stamp
  the database with the newer image, then check out 4.30.0 and run `./start.sh`:

  ```bash
  docker compose stop backend
  docker compose run --rm --no-deps backend alembic stamp d6e1a8c4f2b7
  ```

  `alembic downgrade` restores the old check only once no row of `user_devices` is `linux`,
  a deleted one included. It stops otherwise and changes nothing.

## Upgrading to 4.30.0

- No migration and no new settings.
- Register takes up to 128 `app_icons`, and `/v4/app-icons` draws 65 more icons. Upgrade before an
  app that ships more than 32 icons is released: 4.29.0 and earlier refuse its register with 422.
- Rollback: check out 4.29.0 and run `./start.sh`. An app that ships more than 32 icons cannot
  register with it.

## Upgrading to 4.29.0

- No migration. `GET /v4/app-builds/testflight` is new: the newest TestFlight builds, for apps
  installed from TestFlight to check for an update.
- It needs an App Store Connect team API key with the Developer role: put the .p8 at
  `server/signing/app_store_connect.p8` and set `TIGERDUCK_APP_STORE_CONNECT_KEY_ID` and
  `TIGERDUCK_APP_STORE_CONNECT_ISSUER_ID` before the upgrade. Without them the route answers 404
  and the apps report that they could not check.
- Rollback: check out 4.28.1 and run `./start.sh`. It ignores the two settings and the key.

## Upgrading to 4.28.1

- One migration, `d6e1a8c4f2b7`, runs on start, safe to run again. It turns the hide tombstones
  that 4.19.1 and later wrote on a 1152 course whose number the student also holds in 1151 into
  removals, which bind no roster. iOS up to 4.3.0 keeps such a course hidden until the backend
  lists it, or until the student resets the term.
- An upload no longer refuses such a course. Set the minimum versions to iOS 4.2.10 and Android
  4.2.0 or later first: older apps file the 1151 courses under 1152.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp c8d2f5a9b1e4`, check out
  4.28.0 and run `./start.sh`. While 1151 is in session, 4.28.0 hides such a course again at the
  next upload that lists it, and deletes its row with the student's color and name for it.

## Upgrading to 4.28.0

- No migration and no new settings.
- The `background_cache` flag is new and starts off. Apps from iOS 4.3.0 load Moodle pages
  ahead of time for the students it is on for; earlier apps do not read it.
- `sync_jobs.cursor` still stays, unused.
- Rollback: check out 4.27.0 and run `./start.sh`. 4.27.0 ignores a row the Feature flags page
  wrote for `background_cache`. Have operators reload the portal and leave a push they had not
  sent yet: 4.27.0 has no version filter, so one held for chosen versions also reaches the
  devices of that audience updated since.

## Upgrading to 4.27.0

- Two migrations run on start, safe to run again. `b3f7d1c8a5e2` splits the switch for class
  tables into the latest one and past ones: a pairing with the old switch on gets both on.
  It also adds `users.moodle_user_id`, filled at each student's next Moodle sign-in.
  `c8d2f5a9b1e4` adds the tables of pen pal links, requests, blocks, reports and suspensions,
  `user_devices.pen_pal_push_enabled`, and a trigger on `users` that withdraws the requests
  of a deleted account.
- Released apps keep working: they still pair with one-time codes and see one switch for
  class tables. The limit of pen pals is 100, from 50.
- The portal has a Pen pal reports page (Content), and the `Pen pal report waiting` alert
  fires while a report has no answer. Reload the sql-exporter and Grafana for its gauge
  and the rule.
- A restore, of a backup from before 4.27.0 too, empties the links and requests: every
  student gets a new link. One in the portal keeps the running database's blocks, reports
  and suspensions; one by hand (`deploy/backup/README.md`) loses those made since the backup.
- Rollback: 4.26.0 shares every term with a pen pal whose switch for the latest class table
  is on, shows the request of a blocked student on a one-time code, and would send a waiting
  pen pal notification without its words. Stop the backend first, end those codes and
  notifications, and turn that switch off for those who do not share the past class tables;
  they turn it on again themselves. Upgrading again also turns the switch for the past class
  tables off for those who shared only those, who turn that one on again, and leaves it off
  for pairs made meanwhile, who shared every term:

  ```sql
  UPDATE pen_pal_pairings SET
    low_allows_live_class_table = low_allows_live_class_table AND low_allows_past_class_tables,
    high_allows_live_class_table = high_allows_live_class_table AND high_allows_past_class_tables;
  DELETE FROM pen_pal_codes;
  DELETE FROM push_jobs WHERE scenario IN ('pen_pal_request', 'pen_pal_paired')
    AND status IN ('pending', 'processing');
  ```

  Then `docker compose run --rm --no-deps backend alembic stamp e7c2a9d4f6b1`, check out
  4.26.0 and run `./start.sh`. The tables and columns stay. Blocks and suspensions are not
  applied until 4.27.0 runs again, and a block between two students who paired meanwhile is
  dropped then: they block each other again themselves.

## Upgrading to 4.26.0

- One migration runs on start, safe to run again: `e7c2a9d4f6b1` adds `read_at`,
  `chased_discussion_id` and `chased_at` to `course_announcement_courses`, and an index
  of each announcement's discussion to `course_announcements`.
- The portal's Feature flags page (Operations) turns `moodle_reports` on for a share of
  the students. While it is off, the default, course announcements are polled as before.
  `tigerduck_moodle_report_courses_total{outcome="chase"|"hold"|"none"}` counts what the
  reports do to the polls.
- `sync_jobs.cursor` still stays, unused.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  d4b8e6f2a1c9`, check out 4.25.0 and run `./start.sh`. The columns and the index stay,
  and 4.25.0 leaves them alone.

## Upgrading to 4.25.0

- No migration and no new settings.
- `GET /v4/app-icons` and its pictures are public, so the proxy in front must let them
  through without a sign-in, as it does `/v4/app-home`.
- `sync_jobs.cursor` still stays, unused.
- Rollback: check out 4.24.0 and run `./start.sh`.

## Upgrading to 4.24.0

- One migration runs on start, safe to run again: `d4b8e6f2a1c9` adds
  `school_calendars`, the events of the school's published calendar per academic year.
- The new `school_events_refresh` job reads that calendar from the academic affairs
  office's page, the `ntust-calendar` link's target, at start and every
  `TIGERDUCK_SCHOOL_EVENTS_REFRESH_INTERVAL_MINUTES` (360; 0 turns it off).
  `GET /v4/calendar/school-events` serves it as the bulletin GETs are served
  (`feeds_require_session`), and answers 404 `school_events_not_found` until the first read. Released apps read the school's file
  themselves.
- `sync_jobs.cursor` still stays, unused.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  a6d2f8b4c1e7`, check out 4.23.0 and run `./start.sh`. The table stays, and 4.23.0
  leaves it alone.

## Upgrading to 4.23.0

- One migration runs on start, safe to run again: `a6d2f8b4c1e7` adds
  `user_departments`, empty until an app that reads the student's department sends it
  to `PATCH /v4/departments`. Released apps do not.
- `sync_jobs.cursor` still stays, unused.
- No new settings.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  c3a7e5d1f9b2`, check out 4.22.0 and run `./start.sh`. Once 4.22.0 runs, empty the
  table with `docker compose exec -T postgres psql -U tigerduck -d tigerduck -c
  'TRUNCATE user_departments'`: 4.22.0 leaves it alone, so it would keep the rows of a
  student who stops syncing. The apps send them again after the next upgrade.

## Upgrading to 4.22.0

- One migration runs on start, safe to run again: `c3a7e5d1f9b2` adds `withdrawn` to
  `user_courses`, false on every stored row.
- `POST /sync/courses/upload` takes an optional `withdrawn_courses`, and `/sync/full`
  sends `withdrawn` on each course. Released apps send and read neither: a course
  withdrawn from in the second round stays `dropped` for them.
- Assignments of a course the student dropped this term are no longer reminded of.
  Moodle keeps a withdrawn course, so until now they were.
- `sync_jobs.cursor` still stays, unused.
- No new settings.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  b9d3e7a1c5f2`, check out 4.21.0 and run `./start.sh`. The new column stays, and
  4.21.0 works with it.

## Upgrading to 4.21.0

- Two migrations run on start, each safe to run again:
  - `e2b6d4f8a1c7` drops `user_bulletin_states` and `user_course_skipped_dates`,
    which nothing has used since 4.20.0. `/sync/full` still sends
    `course_skipped_dates`, always empty.
  - `b9d3e7a1c5f2` adds `outcome` to `retention_runs`, `done` for the runs already
    recorded, so the Backup page tells a purge that failed.
- `sync_jobs.cursor` stays unused in this release, since 4.20.0 selects it after a
  rollback, and goes in the next.
- `GET /v4/app-home` answers `minimum_versions`, the oldest version each channel
  serves, so every app takes its answer again once after the upgrade (a new ETag).
  Released apps ignore the field. The apps that read it are blocked until they are
  updated: before raising a minimum in the portal, check that the version is in the
  store.
- The periodic Moodle fetches follow each device's category switches, not only its
  TigerSync switch, and a bulletin rule joined with OR whose other side is empty no
  longer matches every bulletin.
- A phone's next student signs the earlier one out of it at `/devices/register`,
  with the proof that links the phone's anonymous registration, not at sign-in.
- A pen pal no longer sees an assignment marked complete that was not handed in.
- No new settings.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  d7a3c9e1f5b8`, check out 4.20.0 and run `./start.sh`. The new column stays, and
  4.20.0 works with it. For an older release, run `alembic downgrade d7a3c9e1f5b8`
  with 4.21.0 instead of the stamp, which brings the dropped tables back empty, then
  follow 4.20.0's rollback. If the stamp ran already, `alembic stamp b9d3e7a1c5f2`
  with 4.21.0 comes first, or the downgrade finds nothing to do.

## Upgrading to 4.20.0

- Three migrations run on start, each safe to run again:
  - `b3f8d1c6a2e9` gives each stored Moodle credential a `verification_id`, so the
    latest check of a token stands.
  - `a4f7c2d9e6b3` drops what nothing has used since 4.15.0: `raw_payload` on
    `user_courses` and `user_assignments`, `last_used_at` on
    `external_account_credentials`, the `custom_push_dispatches` table and four
    indexes. The `raw_payload` columns are empty; `last_used_at` holds times from
    before 4.15.0, and the backup taken before the upgrade keeps them.
  - `d7a3c9e1f5b8` replaces the `term_courses` view: a course's class times and
    rooms are the ones a third student reported last, or while no three agree, the
    ones the most have.
- Routes no released app calls are gone and answer 404: `/v3/courses*`,
  `/v3/assignments*`, `/v3/bulletin-states*`, `/v3/sync/initial-upload` and
  `/v3/sync-jobs/run-now`. `/sync/full` still sends `course_skipped_dates`, always
  empty. `user_bulletin_states`, `user_course_skipped_dates` and
  `sync_jobs.cursor` stay unused in this release and go in the next.
- `TIGERDUCK_SYNC_JOB_MANUAL_COOLDOWN_SECONDS` and
  `TIGERDUCK_SYNC_MAINTENANCE_WINDOW` are no longer read. Sign-ins from one address
  have a limit of their own, `TIGERDUCK_AUTH_LOGIN_MAX_ATTEMPTS_PER_ADDRESS`
  (default 100 per window); `TIGERDUCK_AUTH_LOGIN_MAX_ATTEMPTS` counts per account.
- Uploads, settings documents and bulletin rules have size and count limits far
  above what the apps send; more is a 422.
- A student gets at most 400 assignment reminders in the scan's window and 60 in
  one hour.
- The portal's old Moodle and device pages are gone, replaced by the student page.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  15281b3a4f51`, check out 4.19.1 and run `./start.sh`. The new column and view
  stay, and 4.19.1 works with both. For a release before 4.15.0, run `alembic
  downgrade 15281b3a4f51` with 4.20.0 first, which brings the dropped columns and
  table back empty.

## Upgrading to 4.19.1

- One migration, `15281b3a4f51`, runs on start. It deletes the school course rows
  the apps filed under 1152 whose course number the same user holds in 1151, and
  leaves a hide tombstone for each, so every app hides the course. A rerun finds
  nothing.
- The course-selection site now lists the next term on a page of its own, and the
  released apps file the term in session's courses under the next term. An upload
  or a first import now refuses a school course of the next term whose number the
  user holds in the term in session, and leaves a hide tombstone in its place.
  Courses added by hand are kept.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  c5a8e2f7b9d4`, check out 4.19.0 and run `./start.sh`. The deleted rows and the
  tombstones stay, and 4.19.0 stores the copies the released apps send again.

## Upgrading to 4.19.0

- One migration, `c5a8e2f7b9d4`, runs on start: it adds `snow` to
  `home_settings`, off by default. Safe to run again.
- The portal's Home page has a Snow switch. `GET /v4/app-home` answers `snow`,
  so every app takes its answer again once after the upgrade (a new ETag); iOS
  shows the snow from its next release, and the apps already released ignore it.
- Portal dependency updates (radix-ui 1.9.0, React Query 5.108.7, React Virtual
  3.15.3, the Vite React plugin 6.3.1) and GitHub Actions updates.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  f4b9d2a7c1e8`, check out 4.18.0 and run `./start.sh`. The column stays and
  4.18.0 ignores it, so the switch's value is kept for the next upgrade.

## Upgrading to 4.18.0

- **No migration.** Course announcements of a course active in the last 7
  days are polled every hour instead of every 15 minutes; a failed poll is
  retried after 15 minutes as before.
- `PATCH /auth/credentials` stores a Moodle token without asking Moodle when
  the account's stored token is the same one and was verified within 24 hours
  and nothing failed since. `/v4/auth/credentials` also answers `verified`,
  whether Moodle was asked; `/v3` answers as before.
- The en course catalog keeps the zh teacher of a course whose teacher the
  school assigned after the last en sweep.
- Rollback: check out 4.17.2 and run `./start.sh`. Polls go back to every 15
  minutes at each course's next due time; nothing stored changes shape.

## Upgrading to 4.17.2

- **No migration.** The portal's minimum-version page lets an Android Play or
  F-Droid minimum of 4.1.0 or later be saved without waiting for 95% of the
  channel's devices to refresh their stored version: Android registers its
  version again after an update from 4.1.0 (tigerduck-app-android#822).
- Rollback: check out 4.17.1 and run `./start.sh`. A minimum saved meanwhile
  stays; only saving a new one waits for the refresh again.

## Upgrading to 4.17.1

- **No migration.** The course catalog refresh stores a course whose teacher
  the school has not assigned yet, sent as a null teacher, with an empty one.
  Such a row failed the whole term before, so a term with one never stored
  and the refresh alert fired. The job does not run at start: its first run
  whose zh requests all succeed, two hours after start at the earliest,
  stores the term.
- Rollback: check out 4.17.0 and run `./start.sh`. A term with such a course
  stops refreshing again; the snapshot already stored stays and is served.

## Upgrading to 4.17.0

- One migration, `f4b9d2a7c1e8`, runs on start: it creates
  `course_evaluation_reports`, the course evaluation pages the apps could not
  read, kept 90 days by the nightly crash report purge and deleted with the
  account. Safe to run again.
- `GET /v4/course-evaluations/rules` serves `server/course_evaluations/rules.json`,
  the tables the apps read the school's evaluation pages by, as loaded when the
  backend started. A change to that file reaches the apps once the backend is
  rebuilt and restarted (`./start.sh`), on their next list read; the backend
  refuses to start with a file its model does not accept.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  e9c4a7b2d5f1`, check out 4.16.1 and run `./start.sh`. The table stays and
  4.16.1 ignores it; apps fall back to the rules they stored or carry.

## Upgrading to 4.16.1

- **No migration.** The portal's Minimum versions page takes a minimum for
  Apple as it does for Play and F-Droid, once 95% of the Apple devices active
  in 7 days registered their version in those 7 days. No minimum is set by
  the upgrade. iOS takes `app_version_retired` as final only after its own
  version landed from 4.2.3, so an Apple minimum set while most devices run
  an earlier iOS release can show an updated app the update prompt once.
- The Devices filter menus list their values in a fixed order, app versions
  newest first, instead of by count. Students and Devices find a student id
  by any part of it, not only its start.
- Rollback: check out 4.16.0 and run `./start.sh`. A minimum set for Apple
  stays stored and keeps answering 410 below it; clear it on the portal
  first if the rollback is for it.

## Upgrading to 4.16.0

- One migration, `e9c4a7b2d5f1`, runs on start: it creates `captcha_reads`,
  one row per course evaluation captcha the backend read for an account,
  which holds each account to 20 reads in 30 days; older rows are deleted
  as new reads come in. Safe to run again.
- **A new container and network.** `captcha-ocr` (built from `ocr/`, ddddocr
  1.6.1 limited to digits) joins only `tigerduck-ocr`, an internal network
  the backend also joins; nothing outside reaches it and it has no route
  out. `./start.sh` builds and starts it. The backend finds it through
  `TIGERDUCK_CAPTCHA_OCR_URL`, which `docker-compose.yml` sets, so `.env`
  needs no change. Unset or down, `POST /v4/course-evaluations/captcha`
  answers 503 and the apps ask the student to type the code.
- **Reload the classifier's launchd job.** `ai.tigerduck.classifier.plist`
  now binds the classifier to 127.0.0.1 (OrbStack forwards
  `host.docker.internal` to the host's loopback). The installed plist is a
  link to the checkout's, so after the pull run
  `launchctl bootout gui/$UID/ai.tigerduck.classifier` and
  `launchctl bootstrap gui/$UID ~/Library/LaunchAgents/ai.tigerduck.classifier.plist`.
  The backend now sends it 16 posts a request instead of 64.
- **Stored Moodle tokens of students with no device go.** The daily
  retirement of silent devices now also forgets the stored Moodle token of a
  student left with no device and no session that ran out within the last
  day, as a sign-out does. Its first run after the upgrade also covers the
  students retired before it.
- The backup guard lets the R2 bucket reach 9.5 GB instead of 9 GB, and the
  portal's warning band moves to 8.5 to 9.5 GB. The launchd jobs run the
  checkout's script, so the pull is enough.
- The columns and the `custom_push_dispatches` table 4.15.0 stopped using
  still stay.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  d2b7f4a9c6e1`, check out 4.15.0, run `./start.sh`, then
  `docker rm -f tigerduck-captcha-ocr`, since 4.15.0's compose file does
  not list it and `up` leaves it running. The `captcha_reads` table stays
  and 4.15.0 ignores it. The classifier keeps its loopback bind, which
  4.15.0 reaches the same way. Moodle tokens the retirement forgot come
  back only from the backup, and those students have no device to use them.

## Upgrading to 4.15.0

- One migration, `d2b7f4a9c6e1`, runs on start: `auth_sessions` gets
  `signed_in_at`, filled for the sessions the purge will keep. Safe to run
  again.
- **Replaced sessions go sooner.** A rotated or superseded session is deleted
  14 days after it was replaced, once its successor is used, revoked or gone
  (`TIGERDUCK_AUTH_REPLACED_SESSION_RETENTION_DAYS`, at least 1). The first
  purge, as the backend starts, deletes most of the table in batches of
  5,000, and the next night's goes on if it stops early; take a backup
  first. The file does not shrink by itself; the space is reused.
- A replaced token sent again after that gets 401 `invalid_refresh_token`,
  not `session_revoked`, and is logged as `auth.refresh.unknown_token`
  without an account: it is no longer counted as a reuse. A session a reuse
  was marked on is kept two weeks from the mark.
- No row is rewritten without a change: the Moodle assignment job stamps an
  assignment only with a change, `PATCH /auth/credentials` keeps the stored
  credential when the token is the one it holds, and a course upload leaves
  an unchanged course's `version` and `updated_at`.
- `user_courses.raw_payload`, `user_assignments.raw_payload` and
  `external_account_credentials.last_used_at` are no longer read or written,
  and the `custom_push_dispatch` job is gone. The columns and the
  `custom_push_dispatches` table stay until the next release.
- Portal: the Users page counts active users from `device_active_days` and
  the sessions kept, not from sessions alone.
- **Postgres restarts once.** It now starts with
  `shared_preload_libraries=pg_stat_statements`, so `./start.sh` recreates
  its container; `monitor-role` creates the extension in a schema of its
  own, `stats`, and the Postgres dashboard lists the statements by total
  time. Backups taken before and after restore either way.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  c4e8b1a6d3f7`, check out 4.14.0 and run `./start.sh`. Postgres restarts
  without the library, and the extension stays unused. 4.14.0 ignores the
  new column; the sessions the purge deleted come back only from the backup,
  and none of them could still be used. While 4.14.0 runs, its portal dates
  a sign-in whose first session was deleted by the oldest one left.

## Upgrading to 4.14.0

- One migration, `c4e8b1a6d3f7`, runs on start. It builds a partial index on
  `auth_sessions.reuse_detected_at` concurrently, gives every Live Activity
  update token without an expiry one of 8 days from the upgrade, and moves
  the saved push trend days' `no_active_tokens` failures from failed to
  skipped. All three are safe to run again.
- **Shorter retention, applied by the purges that run as the backend starts
  and then nightly.** Take a backup first.
  - Push tokens: an inactive or expired token is deleted after 30 days, not
    365 (`TIGERDUCK_PUSH_TOKEN_RETENTION_DAYS`).
  - The sync detail log (`sync_log_entries`) is kept 90 days
    (`TIGERDUCK_SYNC_LOG_RETENTION_DAYS`, at least 1); sync runs keep 365
    (`TIGERDUCK_SYNC_HISTORY_RETENTION_DAYS`). The first purge deletes the
    entries between 90 and 365 days old in batches of 5,000, and the runs'
    purge waits for the next one if it stops early.
- A Live Activity update token now expires a day after its activity's end,
  or never when the end is more than 7 days ahead.
- Sync logs carry counts, not course numbers. `GET /sync/full` writes no log
  row.
- New request header `TigerDuck-App-State: background`
  (`docs/api-v4.md`): a signed-in request that carries it is left out of the
  active-student count. A request without it counts as before.
- Portal: the Overview's backend, sync queue and school lights read real
  data, and the push light and trends count a job with no active token as
  skipped. The portal reads `TIGERDUCK_SYNC_JOB_DEVICE_ACTIVE_DAYS` and
  `TIGERDUCK_SYNC_JOB_DEVICE_PUSH_DAYS` from the same environment as the
  backend. The live sync log opens on the newest lines.
- Monitoring: `tigerduck_sync_jobs_overdue` now counts by the worker's own
  rule, so it drops for jobs the worker would not run. Run
  `docker compose restart sql-exporter` after `./start.sh`; it reads its
  collectors only at start.
- Rollback: `docker compose run --rm --no-deps backend alembic stamp
  a9d2c7e4b1f8`, check out 4.13.0 and run `./start.sh`. The index and the
  token expiries stay and 4.13.0 ignores them; rows the purges deleted come
  back only from the backup.

## Upgrading to 4.13.0

- **No migration.** `GET /v4/pen-pals` also answers `last_sharing_device`:
  whether the calling device is the only one of the student's with TigerSync
  and course sync both on. An app asks before one of those switches pauses
  the student's pen pals only there. An app that does not know the field
  ignores it.
- Rollback: check out 4.12.0 and run `./start.sh`.

## Upgrading to 4.12.0

- **Course changes and bulletins can be made to need a session.** Nothing
  changes on upgrade: the `feeds_require_session` system setting is off, and
  the apps released so far, which ask without a session, are served as
  before.
- New: `POST /v4/calendar/course-changes` (also on `/v3`), for a session
  that names its courses in the body. `GET /calendar/course-changes` and the
  three `GET /bulletins` routes answer `Vary: Authorization`.
- Turn enforcement on only once the apps that send their session have been
  in the stores two weeks and the minimum app versions were raised to them
  (tigerduck-app `openspec/changes/signed-in-feeds`). In
  `docker compose exec postgres psql -U tigerduck -d tigerduck`:

  ```sql
  INSERT INTO system_settings (key, value, updated_at)
  VALUES ('feeds_require_session', '{"on": true}', now())
  ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now();
  ```

  Each worker reads it within 30 seconds, and a shared cache may serve a
  copy from before for another five minutes. From then on the four GETs
  answer 401 without a session, the course change GET lists nothing to a
  session, and a push that carries a bulletin goes only to a device with a
  live session; devices nobody is signed in on get none, and a bulletin
  push left pending from before is dropped, not sent.
- Turn it off again by storing `'{"on": false}'` the same way. That restores
  the feeds for apps without a session; the minimum app versions are a
  separate control. A bulletin published while it was on is not pushed
  afterwards to the devices that were left out.
- **Pen pals: pairing.** Migration `d4a7e2b9c6f1` adds `pen_pal_pairings`
  and `pen_pal_codes` and admits the `pen_pals` settings namespace. It runs
  as the backend starts and changes nothing for released apps: the routes
  under `/v4/pen-pals` are new and no app calls them yet.
- The nightly purges gain `pen_pal_code_retention` at 03:55, which deletes
  pairing codes a day after they expired.
- Migration `e8b3f1a6d2c4` adds `pen_pal_endings` and a delete trigger on
  `pen_pal_pairings`: however a pairing's row goes, an account's deletion
  included, both students' `pen_pals` documents lose it. The portal copies
  each ended pairing into `deletions.jsonl` as a line of its own kind, the
  pairing's id and the time, every five minutes. The host backup stores it
  with the account deletions, and `tigerduck-backup.sh` counts it among the
  entries a later copy of the log must still hold; deploy the script with
  this release. A restore from a backup ends the logged pairings again and
  turns every switch of every pairing off; each student turns on again
  what they share.
- **Pen pals: what a pen pal reads.** Migration `a9d2c7e4b1f8` adds three
  nullable columns to `user_assignments` for the backend's own Moodle read
  of an assignment: when it last wrote the text, and the due date and cutoff
  Moodle listed, without the student's extension. Existing rows stay
  unmarked, so a pen pal reads an assignment only after the student's next
  assignment sync on this release; nothing else reads the columns. Run again
  after a rollback, the migration unmarks every row, since 4.11.0 rewrites
  an assignment's text and dates without them.
- New without a session: `POST /v4/pen-pals/codes/inviter` answers the name
  and student ID of the owner of a pairing code that still waits, for the
  page a pairing link opens in a browser (tigerduck-app/web-share). It is the
  only route that names a browser origin, `https://share.tigerduck.app`; a
  proxy in front must pass its `OPTIONS` and the `Access-Control-*` headers
  through.
- A restore by hand (`deploy/backup/README.md`) has two new steps: stop
  the backend and restart the portal while the old database still runs, so
  every ending reaches the log, and turn the switches off before the backend
  starts. A host that lost its database has lost the endings of the minutes
  before: those pairings come back, with every switch off.
- Rollback keeps the schema: stop the backend, run
  `docker compose run --rm --no-deps backend alembic stamp 5c1e8a2f7d3b` on
  4.12.0, check out 4.11.0 and run `./start.sh`. The three tables, the three
  `user_assignments` columns, any
  `pen_pals` documents and the setting's row, if one was stored, stay and
  are ignored by 4.11.0; the trigger stays too and still cleans a document
  when 4.11.0's portal deletes an account. 4.11.0 logs
  `account_deletions.bad_line` for each ended pairing in the log as it
  starts and skips the line. Running `alembic downgrade 5c1e8a2f7d3b` in place
  of the stamp also drops the three tables, the trigger and the three columns and deletes every
  `pen_pals` settings document, so students lose their pen pals, nicknames and order.

## Upgrading to 4.11.0

- **Class reminders are retired.** The server no longer files or sends the
  class reminder push ("Class starting soon"); the class Live Activity
  stays. Migration `5c1e8a2f7d3b` cancels the class reminders still queued
  (`class_reminders_retired`) and skips their pending deliveries. It runs on
  start, once the old containers have stopped, as `./start.sh` does, so no
  old worker files new ones after it, and the pipeline cancels any job on
  that channel it still finds.
- Settings documents from apps that still send a `courses` section are
  stored as before and not read.
- `TIGERDUCK_COURSE_REMINDER_SCAN_INTERVAL_SECONDS`,
  `TIGERDUCK_COURSE_REMINDER_WINDOW_HOURS` and
  `TIGERDUCK_COURSE_REMINDER_DEFAULT_OFFSETS_MINUTES` are gone; a `.env`
  that still sets them is ignored. `TIGERDUCK_COURSE_REMINDER_TIMEZONE`
  stays, for the class Live Activity's day.
- The portal's push check loses its Class reminder kind, and the user,
  student and app version pages their Class reminders counts. Old `course`
  rows keep their label.
- Rollback: stop the backend, run
  `docker compose run --rm --no-deps backend alembic downgrade a3d8f2c6e1b7`,
  then check out 4.10.0 and run `./start.sh`. The downgrade changes no row:
  the class reminders it cancelled stay cancelled, and 4.10.0 files new ones.

## Upgrading to 4.10.0

- **Minimum app versions** (`docs/portal/MOCK-SPEC.md` 2.2): App versions
  gains Minimum versions, where an operator sets the oldest version Apple,
  Play and F-Droid still serve, with a reason. A signed-in request from a
  device whose stored version is older answers 410 `app_version_retired`;
  sign-in, register, credentials, sign-out and device delete never do. No
  channel has a minimum until one is set. Apple's is refused until the iOS
  app takes a 410 as final only for a request sent after its own version
  registered (`takes_minimum` in `portal/app/routes/app_minimums.py`), since
  today's latches on the first one.
- **Migration `2c1b9aad09e0`** adds `app_min_versions`, `min_version_history`
  and `user_devices.version_registered_at`, which every sign-in and register
  that sends a version now stamps; the readiness meter counts it against the
  devices active in 7 days (`device_active_days`), so it starts low and fills
  over the first 7 days.
- **The portal's Logs page** searches Loki (`docs/portal/MOCK-SPEC.md`
  2.9) instead of tailing containers, so the portal joins
  `tigerduck-monitoring`; `./start.sh` recreates it on the new network.
  Searching by student writes `logs.search_by_student` audit rows.
- **Student interventions** (`docs/portal/MOCK-SPEC.md` 2.7): the
  Student page's actions run on the admin listener
  (`server/routes/student_interventions.py`). Each previews its before and
  after, runs only on the before values the operator saw (409 otherwise),
  and writes a `student_interventions` row with the reason and an audit row
  with only `reason_code`. A sync switch change is an override in
  `admin_sync_overrides`, never the device's column. The server acts on it
  (sync claims, reminders, sync triggers, bulletins, custom push targeting,
  reauth pushes) until the app sends that switch again on register or
  preferences, which releases it.
- **Migration `8d4f1b6e2a90`** adds `admin_sync_overrides`,
  `student_interventions` (both deleted with the account) and
  `admin_audit_log.reason_code`. Audit rows were already kept 3 years
  (`admin_audit_retention_days`).
- **Student page records** (`docs/portal/MOCK-SPEC.md` 4, item 6): the
  backend records refused sign-ins, refreshes and Moodle token updates of an
  existing account (`auth_attempts`), each APNs or FCM send
  (`push_attempts`), each switch an app changes on register or preferences
  (`device_switch_changes`), and the sync results an app reports on the new
  `POST /v4/sync/applied` (`device_sync_applies`). Register and preferences
  take `notification_permission`. Neither app sends the last two yet. The
  nightly `timeline_record_retention` (03:40 Taipei) keeps them 30 days,
  push attempts 14.
- **Migration `b5e2d7c4a1f8`** adds those four tables (deleted with the
  account) and `user_devices.notification_permission` and
  `notification_permission_at`.
- **Crash reports** (`docs/portal/MOCK-SPEC.md` 2.8 and 3.2): the apps can
  upload crash reports to the new `POST /v4/crashes` and
  `POST /v4/crashes/anonymous`; neither app does yet. The portal's Recent
  crashes page and the Student and Device timelines read them, unsymbolicated
  until a release's dSYM or R8 mapping is uploaded. The nightly
  `crash_report_retention` (03:45 Taipei) keeps them a year.
- **Migration `c7d2e9a4f1b3`** adds `crash_reports` (deleted with the account
  it names).
- **The audit log** (`docs/portal/MOCK-SPEC.md` 2.10) is server-paged with
  filters. A row names its target by kind and internal id and whether it
  still exists, and no longer returns a student id or `detail`. Reading it
  writes `audit.list` rows instead of `user.list`.
- **Home** (`docs/portal/MOCK-SPEC.md` 2.12): the portal's Home page edits
  greeting rules and the default icon order, which the new unauthenticated
  `GET /v4/app-home` serves. Register takes `app_icons`, stored per app
  version in `app_version_icons`. Neither app reads or sends them yet.
- **Migration `e4b8c1d6a9f2`** adds `home_greetings`, `home_settings` (one
  row) and `app_version_icons`.
- **Backup status** (`docs/portal/MOCK-SPEC.md` 2.13): the Backup page reads
  `GET /api/backup/status`. `deploy/backup/tigerduck-backup.sh` now logs each
  part of a run (its start, exit status and numbers such as the full file's
  size) in `ops.backup_parts`, which `./start.sh`'s monitor-role creates; a
  run before that logs an error and goes on. Each nightly purge records what
  it deleted in `retention_runs`, kept a year.
- **Migration `f1a6c3e8b2d4`** adds `retention_runs`.
- **Trends** (`docs/portal/MOCK-SPEC.md` 2.3): each night at 00:30 Taipei
  the backend counts the last finished days of push outcomes and sync runs
  into `daily_trends`, kept forever; the first night reaches back over the
  raw rows' year, so the Push and Sync trend cards start with history. The
  school servers' card starts empty: Moodle, course system and bulletin
  requests are counted from this version on, into `school_checks_15m`,
  which the nightly `school_check_retention` (03:50 Taipei) keeps 90 days,
  and its first day appears after the first night.
- **Migration `a3d8f2c6e1b7`** adds `daily_trends` and `school_checks_15m`.
- **The redesigned portal pages are live**: the Student and Device pages,
  Recent crashes, the audit log, Home, the Backup status and the trend
  cards (`phase2` in `portal/web/src/shell/live.ts`).
- Rollback keeps the schema: stop the backend, run
  `docker compose run --rm --no-deps backend alembic stamp c7e5a1f3d9b2` on
  4.10.0, check out 4.9.1 and run `./start.sh`. 4.9.1's portal leaves
  `tigerduck-monitoring` and tails containers again; the
  `logs.search_by_student` rows stay in its audit log. 4.9.1 ignores the minimums
  and stamps no version, so after rolling forward again the meter reads low
  until devices register again.
  4.9.1 ignores the overrides, so the app's own switches apply; an override
  still held when 4.10.0 returns applies again until the app reports that
  switch. 4.9.1 writes none of the Student page records or crash reports
  (its `/v4/crashes` and `/v4/app-home` are 404, and register ignores
  `app_icons`) and does not purge them; 4.10.0's first
  nightly purge catches up. 4.9.1's backup script logs no parts and its
  purges record nothing, so after rolling forward the Backup page shows the
  runs and purges from before the rollback until 4.10.0 runs again. 4.9.1
  counts no trends or school requests, which leaves those days out; after
  rolling forward the nightly count fills the push and sync days again from
  the raw rows, but not the school days. 4.9.1's portal shows the old pages.

## Upgrading to 4.9.1

- **No migration.** The portal's Overview Students card offers 10m, 30m,
  1h, 12h, 1d and 7d intervals, aligned to Taipei time, in place of 10m,
  15m, 30m and 1h; narrow cards hide 7d, 12h and 30m in that order.
- Rollback: check out 4.9.0 and run `./start.sh`.

## Upgrading to 4.9.0

- **Not during a backup snapshot.** A running `pg_dump` holds every table,
  so the migrations wait out their 10-second lock timeout and the backend
  restarts until the dump ends; check that no `tigerduck-backup.sh` or
  `pg_dump` runs first.
- **The portal's phase 1** (`docs/portal/MOCK-SPEC.md`): the new shell with
  the Overview, Students, Devices, App versions, the course announcement
  review inbox and the moved pages replaces the old pages; nothing to set
  up. The sidebar's Grafana link reads `TIGERDUCK_GRAFANA_ROOT_URL`, the
  variable Grafana's root URL already uses, and defaults to
  `https://portal.tigerduck.app/grafana/` in production.
- **Three migrations run on start:**
  - `066db7bbd120`: `user_activity_5m`, one row per account, app family and
    5-minute bucket with a signed-in request, kept 365 days
    (`TIGERDUCK_USER_ACTIVITY_RETENTION_DAYS`). A signed-in request writes
    its row after the response, once per account, device and bucket in each
    worker. The nightly device history job writes each Taipei day's distinct
    accounts to `active_users_daily`, kept for good, before it deletes the
    expired buckets.
  - `b41d7e2c9a53`: `idx_push_jobs_custom_request`, built `CONCURRENTLY`
    outside a transaction, so push writes go on during the build; a build
    that failed leaves an invalid index, which the next start drops and
    builds again.
  - `c7e5a1f3d9b2`: the review inbox. Review items gain a version raised by
    a trigger, a reason code, note and hand handling, and the edit and
    choice columns; `course_announcement_item_decisions` starts with one row
    for each item already approved or rejected, so the Overview's 30-day
    counts keep them; `course_change_history` starts empty. An old
    rejection's `reason` becomes reason code `other` with the text as its
    note; the `reason` column stays until a later revision.
- Rollback keeps the schema, so nothing recorded since is lost and the next
  upgrade runs the migrations again over it:
  1. Stop the backend, so no extraction stores a new choice, and decide in
     the portal every review item still waiting on one: 4.8.1 shows them as
     plain pending items, and approving one writes over the hand edit.
  2. Stop the portal and run
     `docker compose run --rm --no-deps backend alembic stamp 985325bf4826`
     on 4.9.0.
  3. Give each later rejection the text 4.8.1 reads:
     `UPDATE course_announcement_items SET reason = COALESCE(note, reason_code)
     WHERE state = 'rejected' AND reason IS NULL`.
  4. Check out 4.8.1 (446158d) and run `./start.sh`.

  4.8.1's retention clears only `reason`: roll forward again, or downgrade,
  before a term's announcements pass their year, or that term's notes,
  decisions and change history outlive it. 4.8.1 also records no deleted
  change, so after rolling forward a re-extraction stating a change deleted
  on 4.8.1 is a plain add, as one stating a change deleted before 4.9.0 is.

  `alembic downgrade 985325bf4826` instead drops the activity, decision and
  history tables and the new item columns for good.

## Upgrading to 4.8.1

- **No migration; only the host's backup script changes.** The restic
  snapshot job (`deploy/backup/tigerduck-backup.sh`) stores the account
  deletion log while the portal has written none yet; restic refuses an
  empty stream, so 4.8.0's snapshots failed that part. After each
  repository's dump the job reads the log and stores it there, before the
  next dump starts, only when it still holds every entry of that
  repository's latest deletion snapshot; otherwise (a lost or recreated
  volume) that repository gets no log until it is put back
  (`deploy/backup/README.md`, Restore). The script also reads rclone's and
  restic's JSON answers with Perl's JSON::PP.
- **New kinds in `ops.backup_status`:** `deletions_offsite` and
  `deletions_r2`, for the log stored beside each repository's dump;
  `td-backup-failed` covers them like every kind.
- **Bringing back an account deregistered by mistake** now names it:
  `TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID=<user id>
  deploy/backup/tigerduck-backup.sh snapshot` lets that account go from
  the log, and no other; rerun it until both `deletions_*` parts succeed.
- Rollback: check out 4.8.0 and run `./start.sh`. The `deletions_*` rows
  stay in `ops.backup_status` until deleted by hand.

## Upgrading to 4.8.0

- **Not before the privacy policy changes.** The published policy promises
  server logs for 30 days and push records for 7; this release keeps both a
  year. Deploy it only once the updated policy is live.
- **History is kept a year.** Each window is a setting:

  | What | Before | Now | Setting (`TIGERDUCK_` prefix) |
  |---|---|---|---|
  | Finished push jobs and their deliveries, from creation | 7 days after the last update | 365 days | `PUSH_JOB_RETENTION_DAYS` |
  | Sync runs and the sync log | 30 days | 365 days | `SYNC_HISTORY_RETENTION_DAYS` |
  | Bulletin user matches, from matching | forever | 365 days | `BULLETIN_MATCH_RETENTION_DAYS` |
  | Device active days, by day | forever | 365 days | `DEVICE_ACTIVE_DAY_RETENTION_DAYS` |
  | App version reports (new), by day | | 365 days | `VERSION_REPORT_RETENTION_DAYS` |
  | Retired devices, from retirement | forever | 365 days | `RETIRED_DEVICE_RETENTION_DAYS` |
  | Push tokens no longer active, from their last update | forever | 365 days | `PUSH_TOKEN_RETENTION_DAYS` |
  | A course announcement's text, from its term's last day | forever | 365 days | `ANNOUNCEMENT_TEXT_RETENTION_DAYS` |
  | Portal audit log | 365 days | 1095 days | `ADMIN_AUDIT_RETENTION_DAYS` |
  | Sessions, past expiry | 30 days | 7 days | `AUTH_SESSION_RETENTION_DAYS` |

  An announcement's text is its subject and text, the raw subject and
  message of a version not yet classified, its extractions' `raw_output`,
  and its items' `evidence` and rejection `reason`, all of which can quote
  it. Course changes, extractions and their items' facts (kind, dates,
  periods, room) and checks stay, as before; a term with no
  `semester_terms` row keeps its announcement text. A version not yet
  classified takes the new route `cleared` and is never classified; no
  announcement whose text is gone is extracted again, and an extraction
  queued or running when it goes is stopped, and the portal's
  announcement list leaves the cleared versions out. A device's newest
  session stays while the session reauth scan reads it, 28 days past its
  end. A refresh token presented more than 7 days after it expired, and
  not its device's newest, gets `401 invalid_refresh_token` rather than
  `401 refresh_token_expired`. Retired
  devices and push tokens go by `delete_in_batches`; a deleted push token
  leaves its deliveries' `token_hash`. Two jobs join the nightly ones:
  `device_history_retention` at 03:30 and `announcement_text_retention` at
  03:35 Taipei.
- **A sent push job lets its dedupe key go after 7 days.** Kept a year, a
  sent or partly failed job held its key in `ux_push_jobs_dedupe_active`
  for as long, so a key that repeats, such as a reauth prompt's, could not
  be filed again. The nightly push job purge moves a job sent more than 7
  days ago to `<key>:finished:<id>` first, as a Live Activity end job
  already was; the job's `updated_at` stays.
- **Prometheus and Loki keep a year** (`docker-compose.yml`,
  `monitoring/loki/loki.yml`), up from 30 days, and one Loki query may
  span the year. Check the disk: both grow for a year before they level
  off.
- **Sign-in and device registration take `app_build`** beside
  `app_version` in `device_info`: the build number (Android's versionCode,
  Apple's CFBundleVersion) as a string or a JSON number, kept as text:
  printable ASCII up to 32 characters, or 422.
  It is stored in `user_devices.app_build` whenever `app_version` is, so a
  version sent without a build leaves the build unknown.
- **Days and app versions are kept as the backend sees the devices.** A
  sign-in, a refresh, a device registration or a sync writes the device's
  Taipei day to `device_active_days`, with the app version, build and
  channel (`apple`, `android_play`, `android_fdroid` by the `-fdroid`
  version suffix, `android` while the version is unknown, `other`) its
  `user_devices` row holds, instead of the session prune keeping the day.
  A sign-in and a registration also count, per Taipei day, endpoint and app
  family (Apple, Android, other), whether the request left the app version
  out, sent it blank or sent one (`version_reporting_days`). The Userbase
  dashboard reads its history from `device_active_days` only, a year back.
  `tigerduck_push_jobs` counts only unfinished jobs, pending or processing.
  The Push dashboard's Jobs by channel and Jobs by scenario tables count
  the jobs that finished in the time range instead of every job kept.
- **Migration `985325bf4826`**, after `03d951d0be92`, adds `user_devices.app_build` and
  `device_active_days.app_version`, `app_build` and `channel`, regroups
  the table's rows by Taipei day with the days of the sessions still kept,
  creates `version_reporting_days`, lets `course_announcements.route` be
  `cleared`, and indexes `push_jobs`, `push_deliveries`,
  `sync_log_entries`, `user_change_log` and `bulletin_user_matches` for the purges, the metrics, a
  user's jobs, pending jobs and latest sync trigger, a deregister and the
  due-time wake, and every sync table's device column for a retired
  device's delete, without blocking writes. Do not deploy during a backup (the nightly one
  at 04:30 and the snapshots at 06:30, 14:30 and 22:30 Taipei) or another
  long transaction: the concurrent builds wait for it, and past the
  10-second lock timeout the upgrade fails and restarts with the container.
- **Backups (deploy/backup/README.md).** Not before the privacy policy
  changes, like the rest of this release. Once the snapshot job is
  installed, `pg_dump` runs at 06:30, 14:30 and 22:30 Taipei besides the
  04:30 nightly dump, each streaming into restic for as long as the upload
  takes. Deploy a release whose migration builds an index or takes a lock
  outside all four, as for the 04:30 one: the concurrent builds wait for the
  dump, and past the 10-second lock timeout the upgrade fails and restarts
  with the container.
- **The nightly backup checks the disk.** As soon as this checkout is on the
  host, `nightly` first checks for 20 GiB free on the host and in the
  database volume, for a restore. Under that it still backs up, but exits 1
  and records `disk` as failed, so `td-backup-failed` fires.
- **Deregister and custom push run on a stored preview.** `admin_previews`
  (migration `c4e1a7b9d2f6`) keeps what the operator was shown, and the
  action runs only on it, within 10 minutes and once; the nightly audit
  purge drops a preview a day after it expires, or once a recorded push
  sent to it has gone out. The backend runs the
  migration as it starts, and the portal does not wait for the backend:
  until the migration has run, the new portal's deregister answers 500.
- **Deregister.** `POST /api/deregister/preview` counts every table the
  account's deletion cascades to and the rows it only unlinks, and fails
  when a count fails. `POST /api/deregister` takes `preview_id`,
  `student_id` and a `reason` that does not name the student id, checked by
  the portal's reason rule (`portal/app/operator_text.json`).
  A repeat on a used preview answers with the first report when it names
  the same student id, and 409 otherwise. The report counts the devices
  and lists none of them, and the preview keeps only the counts once used.
  The lookup lists a student id's earlier receipts also when an account
  holds that id again.
- **Custom push.** The backend's admin listener (`/admin/custom-push`) now
  counts, holds and sends, by the push pipeline's own rule: a device with
  only an expired token or a Mac no longer counts.
  `POST /api/custom-push/audiences` holds the audience, and the send names
  it by the `request_id` it returns, with a `reason` the portal checks by
  the same rule; a push to one student or device takes no reason naming
  that student's id.
  Sending the same id again answers the first send, or 409 when the
  title, body, sound or reason differ, and
  `GET /api/custom-push/{request_id}` says whether it was sent. The send
  goes to the devices held that still take pushes, and a recorded push to
  the anonymous devices held, not to those registered since; the bulletin
  row names its audience, not the devices.
- **New `.env` key `TIGERDUCK_PORTAL_DEREGISTER_KEY`.** A deregister's
  audit row keeps an HMAC of the student id under it and lists what was
  deleted; the Deregister page's lookup finds that receipt by the id.
  The lookup is now `POST /api/deregister/lookup` with `q` in its body,
  so no student id or name reaches a URL or an access log.
  `./start.sh` generates the key into `.env` when it is missing. Keep it:
  a new key no longer finds earlier receipts. A production portal without
  it refuses to deregister.
- **A cancelled class may carry a note (#288).** A `cancelled` course change
  takes an optional `note_zh` / `note_en`, as an online class does; a
  recorded lecture is a cancellation with 錄影授課 / Recorded lecture,
  which the extraction now writes. `GET /calendar/course-changes` sends the
  note to every client, and released apps ignore it. The portal's change
  dialog shows the note fields for a cancellation, with the preset 錄影授課,
  and the change list shows the note. Migration `03d951d0be92`, after
  `c4e1a7b9d2f6`, replaces the `chk_course_change_note` check so a
  cancelled change may hold a note; every other kind keeps its rule and no
  row changes.
- **A sign-in ends the device's older sessions (#48).** Signing in revokes
  the live sessions the same account holds on that device
  (`client_device_id`), as `logout`, so a copied older refresh token stops
  working at the next sign-in. A refresh of one gets `401 session_revoked`,
  as after a sign-out, and marks no reuse. The apps keep only the pair a
  sign-in returns. Another account's sessions on the device and the
  account's other devices are left alone. `auth.login.success` lists the
  ended sessions in `ended_session_ids`; a refresh of one logs
  `auth.refresh.revoked_token` with `reason=logout`. Two installs that
  share a device id and an account now end each other's session at every
  sign-in.
- **Course announcement extraction.** The prompt and schema gain the
  `presentation` exam kind, an exam's `moved` mark and rules for changes
  that reach only some students, what is no exam, a postponed exam, a class
  held as usual or back in person, recorded lectures (cancelled), periods
  written as W2 and 24-hour times. New items leave out a change the course
  already has, show a class on a weekday the course never meets as a
  make-up class with its course code (holding the post's other changes for
  review, a room and a time stated apart as one class) when the post is
  certain and names no weekday or the date's, end a range up to a month
  past the term on its last day, write a room as one two students'
  timetables list in the term (EE503 becomes EE-503; one upload changes no
  room), read W2 and 9-10 as periods, and fail a room change to the
  course's own room (`timetable`), a time over 30 minutes before the
  configured first period and an exam the post moves while the course has
  its name on other days, also when it moves to a day without class
  (`other_date`, listing every such date and holding the post for review;
  the operator removes the one the post moves). A class held as usual
  revokes a cancellation, and an online class only when held in person. A
  change its own post drops stays while another post still states it,
  until the last one drops it. The
  portal lists an extraction that was not certain as "Not certain" and
  offers no Approve the Course changes checks would refuse.
  Extractions stored before keep their items and values;
  `scripts/import_course_announcements.py --reextract` asks the current
  term's posts again, and gives a replace item for each applied change
  whose room was stored without its hyphen (EE503) where two students'
  timetables list the room, which an operator approves or rejects.
- **Production refuses to start without APNs or FCM.** With
  `TIGERDUCK_ENV=production`, a missing APNs key id, team id or key file, or
  a missing FCM project id or service account, stops the backend at startup
  instead of recording pushes it never sends as sent. Development still
  records them. The backend's start log names the senders it uses
  (`apns.using_real_sender`, `fcm.using_real_sender`).
- **The portal's Retry jobs lists the jobs it takes** in the chosen scope,
  the first 20,000 with the failed ones newest failure first, and retries
  only those still in that scope and not held by the sync worker, with a
  one-line reason; the result counts a job another transaction holds as
  busy and one that left the scope since the preview as changed. It leaves
  out a job whose credential is not active or has no stored row; it cannot
  see a credential without a Moodle token or one that will not decrypt,
  which the worker refuses at the job's next run, disabling it and asking
  the student to sign in. It keeps each job's last error until a run
  succeeds, starts the jobs in the order listed, spaced by the sync
  worker's Moodle budget (12 seconds apart at the default
  `TIGERDUCK_SYNC_JOB_REQUESTS_PER_MINUTE` of 10, which the portal now reads
  too), a pending one no later than it was due, and writes one `sync.retry`
  audit row per job under one `operation_id`, plus one without a student
  holding the reason and the busy and changed ids when there are any or it
  changes nothing. The expire notice goes only to students whose disabled
  jobs the dialog listed, whose credential the worker refuses and who have
  not had it for their current credential, with one `sync.expire_notice`
  row each, and can be sent with no job to retry. A reason refuses bidi
  controls and stray tag characters and one that shows nothing; the
  dialogs check it by the same rule (`portal/app/operator_text.json`).
  `POST /api/moodle/retry-all` and `/retry-all-jobs` are replaced by
  `/api/moodle/retry`.
- **Data inspection's Clear queue cancels only the pushes ticked** in the
  list the dialog opened with, Live Activity ends unticked by default, and
  takes a one-line reason. A push a tick is sending, or claiming to send, is
  left alone and counted apart; an id that is not one of the student's
  pushes counts as not found. Its `push.clear` audit row, written even when
  nothing is cancelled, lists each cancelled push. **Run push tick** is now
  audited by the backend: a `push.tick` row before the tick starts and a
  `push.tick_result` row with its outcome when it ends, under one
  `operation_id`; a tick shutdown stops waiting for is recorded as
  `interrupted`.
- **The portal's Restore takes only an export of this environment, with
  the backend stopped.** An export's manifest now names the schema revision
  its dump holds (bundle version 2). Restore refuses a bare dump, an export
  from another environment, one without a revision (every export taken
  before this release), one whose dump is at another revision than its
  manifest, and one at a revision `server/migrations/versions` does not hold
  (the portal mounts that folder read-only, so `./start.sh` once). It also
  refuses while `tigerduck-internal` runs or another database session is
  open or a portal request is mid-transaction, and every other portal
  request, Export included, answers 503 while a restore runs: `docker stop
  tigerduck-internal`, restore, then `./stop.sh && ./start.sh`. The
  writer check sees one moment: a portal request already waiting on a
  push or Moodle when the restore starts can still write after it, and
  so can a backend started during it, so restore with no other portal
  work running and the backend left stopped until the restore answers.
  Until the restart the portal runs this release's code on the restored
  schema, so a page that needs a table the dump lacks fails. An older
  export or an R2 backup goes back by hand, as "Restore from R2 by hand"
  under 3.4.0 shows, without these checks, and so does a pre-restore dump
  kept by an earlier release: it has no manifest, so the portal neither
  offers nor prunes it; delete it by hand once it is not needed.
- **An export from before a migration restores.** The live tables and views
  the dump lacks are dropped first, as the preview lists under "Dropped
  tables", and the backend's `alembic upgrade` makes them again from the
  dump's revision; the pre-restore dump keeps their rows.
- **Restores are journaled and can be rolled back.** Each pre-restore dump
  keeps its manifest beside it, and `journal.jsonl` in the
  `tigerduck_portal_pre_restore` volume records every restore: operator,
  reason, file, schema revisions, dropped tables, pre-restore dump and
  outcome. The Backup page lists them, each with a Roll back that restores
  its kept dump the same way. After `pg_restore` the portal puts back the
  audit rows the dump lacks, in the transaction that writes the restore's
  own audit row, with a 300 s limit per statement, and tries that
  transaction twice. When both tries fail, or the portal stops
  mid-restore, only a rollback is accepted next, and until one succeeds
  every other portal request but the Backup page's list answers 503,
  after a portal restart too. The page offers the dump taken before the
  first restore that did not finish; a rollback that fails keeps the hold
  and that offer. If that rollback is refused because its revision is
  gone from `server/migrations/versions` (the code moved back past it),
  check out the release that has it, or restore that dump by hand with
  `pg_restore --clean --if-exists --single-transaction` and then add
  `{"id": "<restore id>", "event": "restored"}` as a line of
  `journal.jsonl`. A restore that finished but could not write that line
  says so and gives the line to add before the portal restarts. While
  `journal.jsonl` cannot be read, every portal request answers 503 with
  the reason.
- **Deleted accounts stay deleted after a restore on this host.** Once a
  Deregister commits, the portal appends the account's id and the time to
  `deletions.jsonl` in the new `tigerduck_account_deletions` volume, and
  the Deregister refuses to start without the volume or when it cannot
  write there. As it starts, and
  after each Deregister and before each restore, the portal also appends
  every account a `user.deregister` audit row names and the log lacks, so
  a line lost to a crash comes back; the first start reaches back as far as
  the audit log keeps rows, 365 days. A portal restore or rollback deletes
  every account the log names before it reopens the portal, the way
  Deregister does, and journals their ids. The backend mounts the volume
  read-only and, as it starts, deletes them again, one at a time, so no
  restore on this host, the portal's or one by hand, can bring a
  deregistered account back; outside development it does not start
  without the volume, and it does not start while a logged account fails
  to delete, after deleting the others, so the container restarts and
  tries again. To bring back an account deregistered by mistake:
  stop the portal and the backend, delete its line from `deletions.jsonl`,
  restore by hand a dump taken before the Deregister, then `./start.sh`,
  and once restic snapshots run, store the shorter log once with
  `TIGERDUCK_BACKUP_BROUGHT_BACK_USER_ID=<its user id>
  deploy/backup/tigerduck-backup.sh snapshot`, again until both
  `deletions_*` parts succeed; until then each snapshot refuses a log
  missing an account of the last one.
  The log lives in a volume on this host. A rebuilt host replays it only
  once the log itself is restored from the host backup that keeps it
  beside each database dump, as the restore section of
  `deploy/backup/README.md` says; from a database backup alone, an
  account deregistered after that dump comes back, since the restored
  audit log does not name it.
- **The backend starts the retention purges as it starts,** in the
  background beside its scheduler, so the expired rows a restored dump
  brings back go without holding the port closed. A purge that fails logs
  `retention.startup_failed` and waits for its nightly run. The health
  check's start period is now 300 s, for deleting many logged accounts.
- **`./start.sh` creates the `tigerduck_account_deletions` volume.**
  `logout` is an existing revoked reason. Before deploying, check that
  `.env` sets `TIGERDUCK_APNS_KEY_ID`, `TIGERDUCK_APNS_TEAM_ID`,
  `TIGERDUCK_APNS_KEY_PATH`, `TIGERDUCK_FCM_PROJECT_ID` and
  `TIGERDUCK_FCM_CREDENTIALS_PATH`, and that the APNs key and the FCM
  service account they name are in `./server/secrets`.
- Rollback: stop the backend, run
  `docker compose run --rm --no-deps backend alembic downgrade fefd80be557b`,
  which drops the notes of cancelled changes, `admin_previews`, the new
  indexes and columns and `version_reporting_days`, then check out 4.7.0,
  put back this release's `monitoring/loki/loki.yml` and the
  `--storage.tsdb.retention.time=365d` line in `docker-compose.yml`, and
  run `./start.sh`: with 4.7.0's 30 days, Prometheus and Loki delete
  everything older at their next compaction. The days stay on Taipei days,
  which 4.7.0 reads only for their times. The `cleared` announcement
  versions stay, under route checks put back `NOT VALID`: 4.7.0 lists them
  as not sent and never classifies or extracts them. Rows the purges
  deleted stay deleted, sessions already ended stay ended, the deletion log
  volume stays unused and the deregister key stays in `.env`, unread.
  Exports taken on this release carry bundle version 2, which the 4.7.0
  portal refuses.

## Upgrading to 4.7.0

- **Course change kinds `assessment` and `online`.** An assessment marks a
  class meeting in which the whole course is assessed and carries both
  names; an online class carries an optional description. `GET
  /calendar/course-changes` sends them only to a request listing them in
  `kinds`; released apps get each as a note with the same text. A room
  change and an online class on one meeting clash.
- **Migration `fefd80be557b`** replaces the `chk_course_change_kind` and
  `chk_course_change_note` checks and `course_change_violations`, then
  converts term 1151's notes by id, each only while it is still a note
  with its Chinese text: 14, 17, 18, 19,
  20, 21, 33 (期中考) and 23 (期末考), 16 (期中分組簡報, given the English
  name Midterm group presentation) and 54 (期末報告, renamed 期末簡報 /
  Final presentation) to `assessment`, and 35 and 36 to `online` with their
  text as the description. Before the deploy, list those rows read-only and
  compare.
- **Class pushes.** A class reminder for an assessment begins with its name
  in the device's language (`期中考 · 09:10 · IB-101`); an online class shows
  線上 / Online for its room in reminders and class Live Activity starts,
  which also carry `assessment`.
- **Course announcements.** An exam dated on a class day also becomes a
  pending `assessment` item, which waits for review when the exam states a
  room or time no extracted change does, and a class moved online an
  `online` item. The prompt
  and schema gained the online kind and an exam's name; extractions stored
  before keep their items, and `scripts/import_course_announcements.py
  --reextract` asks the current term's posts again.
- **Portal.** The change dialog offers both kinds, with the assessment
  presets 期中考, 期末考, 小考, 期中簡報 and 期末簡報; the note keeps 補課.
- The `app-translation` submodule adds `course_change_assessment` and
  `course_change_online`: run `git submodule update --init` before
  `./start.sh`. No `.env` change.
- Rollback: stop the backend, run
  `docker compose run --rm --no-deps backend alembic downgrade 22370b5daa3b`
  on 4.7.0, which turns every assessment and online change into the note a
  released app reads and gives the converted rows their texts back, then
  check out 4.6.0 and run `./start.sh`.

## Upgrading to 4.6.0

- **Assignment reminders state the time left** in their title, per recipient
  locale (`作業提醒：還有 2 小時`, `Assignment reminder: 2 hr left`), instead of
  the course name, which stays in the body. A reminder whose due time has
  passed is not sent in any round.
- **Time Sensitive.** An assignment reminder carries
  `interruption-level: time-sensitive` to an iPhone or iPad app at 4.0.0 or
  later (`TIME_SENSITIVE_MIN_VERSION` in `server/push/client_versions.py`).
- **Wake at the due time.** A new scheduler job, `assignment_due_wake`, files
  one sync trigger per user and due time once a sent reminder's due time has
  passed, so the app runs and removes the reminder. It runs every
  `TIGERDUCK_ASSIGNMENT_DUE_WAKE_INTERVAL_SECONDS` (default 30; 0 turns it
  off). The first pass after the upgrade wakes the users whose reminders came
  due in the hour before it.
- `babel` is now a declared dependency; the image rebuild installs it from
  the lock.
- No migration and no `.env` change.
- Rollback: check out 4.5.1 and run `./start.sh`.

## Upgrading to 4.5.1

- **Course announcement extraction** keeps extracting queued announcements,
  one at a time, for up to 45 seconds of each minute while no bulletin waits
  for the LLM, instead of one a minute. A failed extraction still ends the
  minute.
- **Portal search** of course announcements finds the matching course names
  once per request instead of once per announcement.
- No migration and no `.env` change.
- Rollback: check out 4.5.0 and run `./start.sh`.

## Upgrading to 4.5.0

- **Portal, Course announcements page** (under Moodle): the review queue of
  extracted changes with approve, edit and approve, and reject with a
  reason; the term's announcements with search and extraction filters; each
  announcement's scores, checks and extracted facts, its text behind the
  reveal; and Re-extract. The nav shows how many items wait for review.
- **Course changes.** Approving an item writes the change through the same
  check as a manual one. Editing or deleting a change an announcement wrote
  marks its item edited or removed, and a delete supersedes the pending
  replace and remove items naming that change.
- **Admin route** `POST /admin/course-announcements/{id}/extract`, on the
  internal admin listener: queues a classified announcement of any term or
  route for extraction again. The portal's Re-extract calls it.
- No migration and no `.env` change.
- Rollback: check out 4.4.0 and run `./start.sh`.

## Upgrading to 4.4.0

- **Course announcements.** With `TIGERDUCK_ANNOUNCEMENT_CLASSIFIER_URL`
  set, the backend polls each current-term Moodle course's news forum on its
  own request budget (`TIGERDUCK_COURSE_ANNOUNCEMENT_REQUESTS_PER_MINUTE`,
  default 20, counted by
  `tigerduck_course_announcement_moodle_requests_total`), scores each post
  with the classifier service and extracts class changes, exams and make-up
  classes with the LLM, one post a minute while no bulletin waits.
  `TIGERDUCK_COURSE_ANNOUNCEMENTS_AUTO_APPLY` (default false) keeps it in
  shadow mode: extracted changes wait for review and nothing is written to
  `course_changes`. Unset the classifier URL to turn it all off.
- **Classifier service.** Install it on the host before the upgrade, as
  `deploy/launchd/README.md` describes (`ai.tigerduck.classifier`, port
  40002), and append to `.env`:
  `TIGERDUCK_ANNOUNCEMENT_CLASSIFIER_URL=http://host.docker.internal:40002`
  and `TIGERDUCK_COURSE_ANNOUNCEMENTS_AUTO_APPLY=false`.
- **History import.** After the upgrade, once:
  `docker compose exec -T backend python scripts/import_course_announcements.py - < history.jsonl`.
  It refuses an export holding author fields, is safe to run again and
  while polling runs, and prints counts only. `--reextract` queues the
  current term again after an LLM model change.
- **One course-change validation.** The portal's course-change rules now
  live in the database function `course_change_violations`, over the new
  `term_courses` view, which the portal and the announcement writer share.
- **Shared LLM.** The LLM is an external OpenAI-compatible server with
  strict `json_schema` support. `TIGERDUCK_LLM_MODEL` now defaults to
  `qwen3.5-9b`, and `TIGERDUCK_LLM_API_KEY` is sent as a Bearer token by the
  backend and by the portal's status check.
  `deploy/launchd/ai.tigerduck.llm.plist` is gone: discard any local edit to
  it (`git checkout -- deploy/launchd/ai.tigerduck.llm.plist`) before
  `git pull`.
- **Migrations** `bbb33844e87e` (the function and the view), then
  `22370b5daa3b` (the announcement tables and
  `course_changes.source_announcement_id`). `./start.sh` does not wait for
  them: for the few seconds until the backend finishes migrating, the
  portal's course-change pages answer 500.
- Rollback: stop the backend, run
  `docker compose run --rm --no-deps backend alembic downgrade 9e90a76a367e`
  on 4.4.0, then check out 4.3.0 and run `./start.sh`. The downgrade drops
  the announcement tables.

## Upgrading to 4.3.0

- **TigerSync edit stamps from `age_ms`.** Every write that takes `hlc` also
  takes `age_ms`, the milliseconds the device counted from the edit to this
  send. The backend stamps the edit at the request's arrival less that age,
  held to 0 through 365 days, and never answers `409 clock_ahead` for it.
  With both fields, `age_ms` wins. `hlc` alone works as before, and `/v3`
  without either is unchanged.
- No migration and no `.env` change.
- Rollback: check out 4.2.1 and run `./start.sh`.

## Upgrading to 4.2.1

- **v3 bulletin subscription PATCH.** `PATCH /v3/bulletin-subscriptions/{id}`
  takes `base_revision` as optional, as DELETE already did. With it, a stale
  revision is still 409 with the server copy; without it, the last writer
  wins. Android's released builds send none, so their edits to an existing
  rule failed with 422 until now.
- **Portal, TLS pins page.** Publish now with no pending pin asks "Publish
  the pin sets?", and each served certificate shows its full expiry date.
- No migration and no `.env` change.
- Rollback: check out 4.2.0 and run `./start.sh`.

## Upgrading to 4.2.0

- **Settings namespace `club_subscriptions`.** `GET` and `PUT
  /settings/club_subscriptions` (`/v3` and `/v4`), the initial upload and
  both `/sync/full` snapshots take it like every other namespace: the clubs
  whose activities a student shows in the class table, with each club's
  colour, written only by the apps.
- **Migration `bdeb139d9662`** replaces the `chk_settings_namespace` check
  on `user_settings_documents` with one that admits the namespace. The check
  reads every row once; nothing is rewritten.
- **TLS pin set `clubs`.** Migration `9e90a76a367e` seeds it for
  `clubs.ntust.edu.tw` alone, which serves a Let's Encrypt chain the
  `ntust` set's TWCA pins do not cover: ISRG Root X1, X2, YR and YE,
  expiring 2027-07-21, the host monitored, `auto_publish` off. A re-sign
  keeps the served document's sets, so after `./start.sh` press Publish
  now on the portal's TLS pins page (`POST /tls-pins/publish` on the admin
  listener). TLS pins published then fires once for `clubs`.
- No `.env` change.
- Rollback: stop the backend (`docker compose stop backend`), run
  `docker compose run --rm --no-deps backend alembic stamp 9aa3f2c27919`,
  then check out 4.1.0 and run `./start.sh`. 4.1.0 answers the namespace's
  own routes with 422, its snapshots still return the stored documents,
  and it keeps watching and publishing the `clubs` set; the next upgrade
  keeps both. `alembic downgrade 9aa3f2c27919` instead deletes every
  `club_subscriptions` document and the `clubs` set, and a document signed
  with the set keeps it until the next publish.

## Upgrading to 4.1.0

- **Migration `9aa3f2c27919`** adds `device_registrations.secret_hash`
  (nullable, no backfill), the SHA-256 hash of the `device_secret` an
  updated app mints and sends on `POST /devices/anonymous` and
  `POST /devices/register` (`/v3` and `/v4`). It adds the column without
  rewriting the table.
- **Anonymous registrations follow their secret.** A row with a secret
  changes only with that secret. A row without one, which every row from a
  released app (iOS 2.9.1, Android 2.4.0) is, binds an updated app's secret
  only when the request names a push token the row stores, in either token
  column, or when the row has no token its pushes go to (an Apple row's
  device token, an Android row's FCM token). Every refusal is 403
  `device_secret_invalid` (on `/v4` in the error envelope) and writes
  nothing, `updated_at` included. The log shows `device.secret_bound` and
  `device.secret_refused` with the device id and a reason.
- **Released apps from this deploy.** A request without a secret still sets
  `device_class` and `server_push_enabled`, but no longer replaces a stored
  push token, and one naming another `platform` is refused. A released app
  whose push token changed stores its new one after the dispatcher drops
  the refused one. `POST /devices/register` links the anonymous row only
  by its secret, or, for a row without one, by a push token the row
  stores; released apps send that token, and a request that proves
  neither still registers the signed-in device.
- **`TIGERDUCK_DEVICE_SECRET_REQUIRED`** (default `false`) refuses every
  anonymous request without a secret the row holds or can bind; an updated
  app can still claim its row with its token. Leave it off until both
  updated apps have been in their stores for 30 days and rows without a
  secret are under 5% of those announced in the last 14 days, and turn it
  on 90 days after the later release in any case. Set it in `.env` and run
  `./start.sh`. Released apps then get 403 and keep running without
  anonymous pushes.
- **Gauge.** `tigerduck_anonymous_devices` (sql-exporter) counts rows
  announced in the last 14 days by `platform` and `secret_bound`. Run
  `docker compose restart sql-exporter` after `./start.sh`; it reads its
  collectors only at start.
- Rollback: stop the backend (`docker compose stop backend`), run
  `docker compose run --rm --no-deps backend alembic stamp 452fe3a32c93`,
  then check out 4.0.1 and run `./start.sh`. 4.0.1 ignores the column, and
  the next upgrade keeps the secrets bound in it. `alembic downgrade
  452fe3a32c93` instead drops the column and every bound secret.

## Upgrading to 4.0.1

- **Client address behind the proxy.** uvicorn no longer reads forwarding
  headers itself (`entrypoint.sh`). The backend takes the client address
  from `X-Forwarded-For` only when the request comes from an address in
  `TIGERDUCK_FORWARDED_ALLOW_IPS`, which `docker-compose.yml` sets to
  Docker's private ranges, where nginx-proxy-manager sits. Login rate-limit
  keys whose window has passed are dropped.
- **Accounts that are not active.** Their sessions are refused with 401,
  on every request and on refresh.
- **Targeted custom pushes.** A custom push sent to chosen users stays out
  of the stored records and the public feed.
- **TLS pin watcher.** It logs a pinned host becoming unreachable and
  recovering. The Grafana alert is split into the watcher job not running
  and a pinned host not reached; run `docker compose restart grafana` so
  provisioning loads the new rules.
- No migration and no `.env` change. Rollback: check out 4.0.0 and run
  `./start.sh`.

## Upgrading to 4.0.0

- **`/v4` beside `/v3`.** The contract is `docs/api-v4.md`. `/v4` runs on
  the same handlers, database, change log, `sync_trigger` queue, JWT and
  rate limits as `/v3`, so a token works on either and a `/v4` write is
  seen by `/v3` devices as its `/v3` twin would be. `/v3`, its bodies and
  every push payload are unchanged, and released apps keep working.
- **What `/v4` changes.** Course colours go only through
  `PATCH /v4/sync/courses/{course_key}/override`; the upload takes no
  `course_overrides` or `force_keys`. Every stamped write needs `hlc`
  (422 `hlc_required`). Bulletin subscription rules carry a `client_id`,
  and the PUT updates each rule in place. Every non-2xx answer is
  `{"error", "message", ...}`; an expired revision is 409
  `sync_revision_expired`. `/version` gains `api_v4_base_path`.
- **Migration `452fe3a32c93`** adds `client_id` to
  `user_bulletin_subscriptions` with a random default for every existing
  row, and a partial unique index on `(device_id, client_id)` for live
  rows. It rewrites that table under a short lock at startup. No `.env`
  change. Rollback: stop the backend first, since 4.0.0 reads the column
  the downgrade drops (`docker compose stop backend`), run `docker compose
  run --rm --no-deps backend alembic downgrade 9f599ff4ebb6`, then check
  out 3.10.1 and run `./start.sh`; the downgrade drops the column and the
  ids apps stored for it.

## Upgrading to 3.10.1

- **Enrollment follows the school's roster.** A course upload names in
  `roster_terms` the terms whose courses it carries are the school's whole
  roster; the apps send a term there only from course selection's answer,
  or on iOS from a past term rebuilt from the final transcript. For each
  such term the backend sets the listed school courses `enrolled` and the
  term's other school courses `dropped`, unless the user added one by hand
  or it has a tombstone. A roster term the upload lists no school course
  of changes nothing. Any other upload keeps each existing course's status;
  a hand-add sets `enrolled`, and a new course starts `enrolled`. Released
  apps send no `roster_terms`, so their uploads drop nothing.
- **Dropped courses stop ringing.** Class reminders, the check right
  before one goes out, the course changes and the assignment sync's class
  table read enrolled courses only.
- **Roster requests.** `/v3/sync/full` returns `roster_requests`: the
  current term when no roster of it arrived in the last
  `TIGERDUCK_SYNC_ROSTER_REQUEST_DAYS` days (default 7), otherwise `[]`.
  An app that reads it fetches course selection and uploads the roster.
- **Rows already stale.** On 2026-10-30, before this release, the operator
  marked the current term's stale rows `dropped` by hand. Earlier terms get
  no class reminders and are left as they are.
- **Migration `9f599ff4ebb6`** adds `user_course_rosters`, when each
  user's roster of a term last arrived. No `.env` change. Rollback: run
  `docker compose exec backend alembic downgrade 8184b299cf8e`, then check
  out 3.10.0 and run `./start.sh`. 3.10.0 ignores `roster_terms` and keeps
  every course's status as it is.

## Upgrading to 3.10.0

- **Production refuses example or empty secrets (#94).** With
  `TIGERDUCK_ENV=production`, or unset, the backend stops at startup and
  names each setting when `TIGERDUCK_API_SHARED_SECRET`,
  `TIGERDUCK_AUTH_JWT_SECRET`, `TIGERDUCK_AUTH_REFRESH_HMAC_KEY` or
  `TIGERDUCK_CREDENTIAL_KEYS` is empty, or when one of them or
  `TIGERDUCK_DATABASE_URL` still holds a `CHANGE_ME` placeholder from
  `.env.example`. The error prints no values.
- **No API docs in production (#94).** `/docs`, `/redoc` and
  `/openapi.json` answer 404 unless `TIGERDUCK_ENV=development`.
- **The backend runs as an unprivileged user (#94).** The image runs as
  `tigerduck`, uid and gid 10001, and writes no files. It reads the
  bind-mounted `server/secrets` and `server/signing`. On OrbStack, the
  production host's engine, a bind-mounted file is read with the macOS
  user's access whatever the container's uid, so nothing changes. On a
  Linux host the files keep their host owner and mode; make them the
  container user's (the portal runs as root and still reads them):

  ```bash
  sudo chown -R 10001:10001 server/secrets server/signing
  ```

  A configured key or CA file the backend cannot read now stops it at
  startup, naming its setting (`TIGERDUCK_APNS_KEY_PATH`,
  `TIGERDUCK_FCM_CREDENTIALS_PATH`, `TIGERDUCK_TLS_PIN_SIGNING_KEY_PATH`,
  `TIGERDUCK_BULLETIN_CA_BUNDLE`); a missing key file still turns its
  feature off.
- **Bulletin scraping verifies TLS (#94).** It checks against certifi's
  roots and the TWCA intermediates NTUST's certificates come from, bundled
  in `server/bulletins/ntust_intermediates.pem`, and fetches an intermediate
  neither bundled nor sent through the certificate's AIA URL; it no longer
  falls back to `verify=False`. A list page that fails to load logs
  `bulletins.scrape_job.fetch_failed` at error level, and the "Bulletin
  scrape reads nothing" alert fires within the hour. A detail page whose
  chain cannot be completed fails its fetch (`detail fetch:` in
  `processing_error`).
  `TIGERDUCK_BULLETIN_CA_BUNDLE` now adds certificates to those instead of
  replacing them, and when set, its file must exist. Leave it unset unless
  NTUST moves to a CA the bundle lacks.
- **uv pinned (#94).** The image builds with uv 0.12.24, pinned by digest;
  Renovate bumps it.
- **Check before deploying.** Build the image and run the startup checks
  with the real `.env` and mounts, as the new user, beside the running
  stack:

  ```bash
  docker compose build backend
  docker compose run --rm --no-deps backend python -c \
    "from server.config import Settings, require_readable_files; require_readable_files(Settings()); print('ok')"
  ```

  It prints `ok`, or the settings to fix.
- **Assignment reminders follow the iPhone app's list (#81).** The server's
  sync also reads the student's Moodle courses now, one more Moodle request
  per run, and classifies each fetched assignment as the iPhone app files
  it. The reminder scan then files only for an assignment of a course of
  the term in progress or of the term's class table. Another term's course
  still open on Moodle, or a course without a term, gets none. When the
  course list fails, the run still stores the assignments, keeps the rows'
  links and backs off.
- **Rows are classified at each user's next sync.** Migration
  `9ba5a424fff6` adds `user_assignments.moodle_semester`, which no stored
  data can fill. A row no fetch has classified, every existing row and
  every row an app uploads, is reminded of as before until then.
- **Deleting an account deletes its sync log (#90).**
  `sync_log_entries.user_id` gets a foreign key to `users` that deletes the
  log with the account, as every other table of an account does. Migration
  `8178548f185e` adds the key without checking the rows, deletes the log
  rows of accounts deleted before, then validates the key with nothing
  blocked meanwhile. The portal's audit log still names a deleted
  account by its id, and the device's anonymous registration stays,
  unlinked, as it did.
- **Pruning (#95).** Nightly, 5,000 rows per transaction:
  - `sync_log_entries` and finished `sync_runs` older than
    `TIGERDUCK_SYNC_HISTORY_RETENTION_DAYS` (default 30) are deleted;
  - `auth_sessions` rows more than `TIGERDUCK_AUTH_SESSION_RETENTION_DAYS`
    (default 30) past their expiry are deleted, about 120 days after their
    token was issued. A token of a deleted row is answered 401
    `invalid_refresh_token` rather than `refresh_token_expired`. Each
    device's first and last session of a UTC day stays in the new
    `device_active_days` table (migration `4f13b23279f1`), which the Userbase
    dashboard reads, so its history still reaches back to launch.

  Migration `8184b299cf8e` indexes `auth_sessions.replaced_by_session_id`
  without blocking writes; deleting a session sets that column null on the
  rows pointing at it, which read the whole table per row before. Do not
  deploy during the 04:30 backup or another long transaction: the
  concurrent build waits for it, and past the 10-second lock timeout the
  upgrade fails and restarts with the container. The first night deletes
  everything already past the windows.
- **The retention jobs run at fixed times.** Every retention job now runs
  daily from 03:00 Taipei, five minutes apart, rather than 24 hours after
  the backend started, which each deploy put off again.
  `TIGERDUCK_BULLETIN_RETENTION_INTERVAL_HOURS`,
  `TIGERDUCK_PUSH_JOB_RETENTION_INTERVAL_HOURS` and
  `TIGERDUCK_SYNC_CHANGELOG_RETENTION_INTERVAL_HOURS` are gone and ignored
  if set.
- **The Moodle sync runs jobs side by side under a request budget (#80).**
  Two jobs at once (`TIGERDUCK_SYNC_JOB_CONCURRENCY`, default 2), and never
  more than `TIGERDUCK_SYNC_JOB_REQUESTS_PER_MINUTE` (default 10) Moodle
  requests a minute across them. `TIGERDUCK_SYNC_JOB_MIN_INTERVAL_SECONDS`
  is no longer read. An HTTP 429 pauses the whole worker for
  `TIGERDUCK_SYNC_JOB_BACKOFF_BASE_SECONDS`, logged as
  `syncjobs.rate_limited_pause`. While the overdue jobs drain, the worker
  runs at the ceiling for an hour or two; watch
  `tigerduck_sync_moodle_requests_total` and
  `tigerduck_sync_jobs_overdue{job_type="moodle_assignments"}`.
- **Push follow-ups (#91).** The anonymous bulletin fan-out records each
  device, or each FCM batch of 500, before the next, so a restart no longer
  resends to everyone reached; a token APNs or FCM reports dead is cleared
  until the app registers again. A user's background sync triggers go out
  at least 20 minutes apart, counted from actual sends (the portal's force
  button excepted). A second re-login prompt for a newer failing credential
  is no longer held back for a week.
- **Sign-in and uploads (#48, #62, #65, #93).** Login trims and upper-cases
  the student ID before matching the account. Before deploying, check that
  `SELECT count(*) FROM external_accounts WHERE provider = 'ntust_sso' AND
  external_user_id <> upper(btrim(external_user_id))` and
  `SELECT count(*) FROM users WHERE student_id <> upper(btrim(student_id))`
  are 0. A refused
  request body answers 422 with only `type`, `loc` and `msg` per error,
  and an upload field longer than its column answers 422 rather than 500.
  The assignment override PATCH answers 404 `assignment_not_found` for an
  unknown assignment. The unused password token obtainer is removed.
- **School course re-added on a stamped upload (#202).** A protocol-2 add
  of a school course whose hide was not the user's own comes back as a
  school row.
- **Portal (#209).** Clicking a class day in a course's term strip opens
  Add change for that day; existing changes are edited from the table.
- **Migrations `9ba5a424fff6`, `8178548f185e`, `4f13b23279f1` and
  `8184b299cf8e`, in that order.** A `.env` change only for a setting the
  check names. Rollback: run
  `docker compose exec backend alembic downgrade 199cfb4bbb49`, then check
  out 3.9.0 and run `./start.sh`. If the backend is not running (it
  migrates before the startup checks, so a refused start leaves the schema
  at head), run the downgrade as
  `docker compose run --rm --no-deps backend alembic downgrade 199cfb4bbb49`. The downgrade drops the sync log key, the
  index and `device_active_days`, and with it the Userbase dashboard's
  activity before the window; rows already deleted stay deleted.

## Upgrading to 3.9.0

- **Course changes feed (#192).** `GET /v3/calendar/course-changes?term=`
  serves a term's course changes, the current term by default, each with
  the class days the server works out, behind an ETag. It needs no token.
- **Course changes at send time (#192).** Class reminders and class Live
  Activity starts take the school's course changes. The scan applies them
  when it files a reminder, and the pipeline again right before the first
  delivery: a cancelled class, or a reminder whose class moved since, is
  cancelled (`class_changed`). A start takes the new room and times and
  waits for a later start, checked again at least every 5 minutes. A check
  that cannot answer cancels the push (`unverified_before_send`). Android
  paths read none of it.
- **Portal.** A start or end change names one meeting, for a single day or
  a date range.
- **No migration and no `.env` change.** Rollback: check out 3.8.2 and run
  `./start.sh`.

## Upgrading to 3.8.2

- **Names spelled name first.** Some users' Moodle spells the full name
  "name student ID@", with nothing after the `@`, which 3.8.1 stored whole.
  `users.display_name` now holds the name before the ID for it, as the iOS
  app reads it. The stored names change at each user's next sign-in or
  sync.
- **No migration and no `.env` change.** Rollback: check out 3.8.1 and run
  `./start.sh`.

## Upgrading to 3.8.1

- **Class reminders are sent.** The scan now reads the weekday-keyed
  schedule both apps upload, which it took as no meetings before, so it had
  never filed a class reminder. iPhone and iPad accounts with class
  reminders on, the iOS default, get one before each meeting. Accounts with
  only Android devices still get none from the server. The reminders do not
  take the school's course changes into account yet.
- **Stored names without the student ID.** NTUST's Moodle spells a full
  name "student ID @ name", and 3.8.0 stored it whole. `users.display_name`
  now holds the part after the first `@`, as the apps show it, and so does
  the sign-in response. Migration `199cfb4bbb49` cuts the student ID off
  the names already stored.
- **No `.env` change.** Rollback: run
  `docker compose exec backend alembic downgrade ea77513de257`, then check
  out 3.8.0 and run `./start.sh`. The downgrade leaves the names as they
  are; 3.8.0 stores full names again at each user's next sign-in or sync.
  Its first scan cancels the class reminders still pending, since it finds
  no meetings again.

## Upgrading to 3.8.0

- **Course changes (#177).** Migration `ea77513de257` adds
  `course_changes`, a course's class changes per term (cancelled, room,
  start, end, note) for one day or a date range, and the SQL functions
  `course_meetings` and `course_class_days`, which resolve a change's
  class days. Operators edit them on the portal's Course changes page. A
  term that still has changes cannot be deleted (409). Nothing outside the
  portal reads the table yet.
- **Stored names.** `users.display_name` holds the name Moodle reports. It
  is written at sign-in, on `PATCH /auth/credentials` and by the course
  sync and submission check, each time after the main work commits, and a
  failed write only logs a warning. The sign-in response's `display_name`,
  always null before, now carries it.
- **Portal redesign (#178).** The portal is rebuilt on a new shell, with
  new routes for users, course changes, the deregister lookup and the
  Moodle student search and timetable. The user list, a user page, the
  lookups and the timetable write audit entries. `/api/version` answers
  503 when the backend cannot be reached.
- **Deregister signs devices out (#176).** It revokes the devices'
  sessions, unlinks their anonymous registrations and drops the stored
  Moodle token once the student has no device left.
- **Custom push to a course.** `POST /api/custom-push` takes `course_code`
  and reaches the devices of the course's students this term, as a popup
  only (422 when it asks to keep a record). A new bulletin's source URL
  must be http or https (422).
- **Class reminder scan (#174)** reads only the terms that run in its
  window.
- **No `.env` change.** Rollback: run
  `docker compose exec backend alembic downgrade 8d70b4ee9cc7`, then
  check out 3.7.0. The downgrade drops `course_changes` and the two
  functions; names already written to `users.display_name` stay.

## Upgrading to 3.7.0

- **TigerSync last-writer-wins (tigerduck-app#689).** Every `/v3` answer
  carries `X-TigerSync-Clock`, the server time in integer microseconds
  since the epoch, and `/v3/sync/full` also sends `server_hlc`. The
  override PATCHes, the holiday PUT, `DELETE /v3/sync/courses/{course_key}`
  and the course upload's `adds` take TigerSync stamps. The later stamp wins per
  field (colour, ignore setting, each locale of a course name, assignment
  mark, holiday setting) and per course key (add, hide, removal, term
  reset, full reset), and a tie keeps the stored value. A stamp more than
  5 s ahead of the server is refused with 409 `clock_ahead` before anything
  is written. A request with `X-TigerSync-Protocol: 2` must send its stamps
  (422 `hlc_required`). Without the header, a direct edit with no stamp
  counts at the time it arrives, so released apps keep today's behaviour
  and need no update. A value in a bulk upload, which has no stamp (the
  initial upload, the roster's colour fill), counts as the oldest and only
  fills a value that is not set.
- **Migration `88dbb93dba99`** adds `user_course_overrides.custom_names_updated_at`,
  one stamp per course-name locale, and fills each stored value that has
  no stamp with its row's `updated_at`. The column is added without
  rewriting the table.
- **Migration `8d70b4ee9cc7`** adds `user_courses.added_at`, set to
  `created_at` for courses added by hand, and `user_semester_resets`, one
  row per user and term holding the latest reset, filled from the reset
  tombstones.
- **Sync jobs wait for a device in use.** A user's Moodle jobs run only
  while a device with TigerSync on was seen within
  `TIGERDUCK_SYNC_JOB_DEVICE_ACTIVE_DAYS` (default 90) or took an accepted
  standard push within `TIGERDUCK_SYNC_JOB_DEVICE_PUSH_DAYS` (default 14).
  The other users' jobs stay `pending`; a sign-in, launch, full sync,
  upload or run-now moves the device and runs any job already due.
- **Daily device retirement.** The `device_retirement` job runs at 04:00
  Asia/Taipei and deregisters, as the portal does, every device with no
  live session that for 7 days was not seen, did not announce itself and
  took no accepted standard push. Signing in on the device brings it back.
  The first run after the upgrade retires every device that already
  qualifies.
- **No `.env` change.** Rollback: `alembic downgrade 5d2a9c7e4f1b`, then
  check out 3.6.0. The downgrade drops the new column and table and the
  removal tombstones kept beside a school-listed course.

## Upgrading to 3.6.0

- **The course catalog (tigerduck-app#547).** `GET
  /v3/course-catalog/{semester}?language=zh|en` (JWT) serves a term's whole
  course list with its colleges, departments and general-education
  dimensions, for the app's on-device course search. It is sent gzip
  compressed (plain to a client that does not accept gzip) with a weak
  `ETag` and `Cache-Control: private, no-cache`, answers 304 to a matching
  `If-None-Match`, and answers 404 `course_catalog_not_found` until a
  refresh has stored the term. The ETag hashes the content without the
  body's `fetched_at`, so a refresh that finds the same catalog keeps the
  snapshot as it is, `fetched_at` included, and a device that holds it gets
  a 304 on later days too.
- **Migration `5d2a9c7e4f1b`** adds `course_catalog_snapshots`, one row per
  term and language holding the gzip-compressed JSON served, and
  `course_catalog_en_texts`, one row per term holding the en course names,
  teachers and notes of the day's en sweep.
- **The refresh.** The `course_catalog_refresh` job runs every
  `TIGERDUCK_COURSE_CATALOG_REFRESH_INTERVAL_MINUTES` (default 120; 0 turns
  it off), the first time one interval after the backend starts, so a
  restart puts the next run up to an interval out. It fetches the current
  term from the academic calendar and every later term
  `querycourse.ntust.edu.tw` lists, three at most. Each run sweeps zh as 281
  course-number prefix queries, three in flight at most, and sends one
  `OnlyIntensive` query and the option lists. A zh run takes about a minute
  and some 200 s of the school's time per term, a run with en twice that.
  Until the first run has stored a term, the app keeps querying the school
  itself.
- **The en text.** en is swept too only on the first run after 05:00 Taipei
  time each day, or when a term has no en text stored. The runs between
  build the en snapshot from their zh rows and the stored en text: a new
  course shows its zh text until the next en sweep, and a course already
  there, with the same course number and periods, keeps its stored en
  name, teacher and notes until then, even when zh has changed them.
- **Failures.** A request is retried twice with backoff; a term with any
  failed zh request keeps its last snapshot, and the job reports an error.
  So does a term whose zh courses drop by more than 10% from its stored
  snapshot or lose every intensive course, since the school can answer a
  query with nothing in a hiccup; a term's first snapshot has nothing to
  compare with and is stored. An en sweep that fails, or that has under 90%
  of the run's zh course numbers, still lets zh be stored, with en built
  from the stored text; en stays due, so the next run sweeps it again, and
  the job reports an error. A term listed after the
  current one with no course yet is skipped with a log line and is not an
  error.
- **Alert.** Grafana's new rule `Course catalog not refreshed` posts when
  the job has not completed for over 6.5 hours, three missed runs, while it
  is scheduled. Grafana reads its provisioning only at start, so after
  `./start.sh` run `docker compose restart grafana`.
- No change to `.env` is needed.
- **Rollback.** `alembic downgrade 8996a3bf992f` drops both tables; the
  previous release neither reads nor writes them.

## Upgrading to 3.5.1

- **Link checks complete a chain that leaves out its intermediate
  (#156).** A host such as `www.academic.ntust.edu.tw` sends only its leaf
  certificate, so 3.5.0 failed `ntust-calendar` on every check. The checker
  now fetches the missing intermediates from the leaf's AIA CA Issuers URL,
  as the TLS pin watcher already did, and verifies the chain against the
  certifi roots; a fetched intermediate never becomes a trust anchor. The
  AIA fetch connects only to public addresses and ends with the check's
  deadline.
- No migration and no app update. The next check of `ntust-calendar`
  after the restart passes and sends the recovery alert.

## Upgrading to 3.5.0

- **Links at `/links/<name>` (#108).** `GET
  https://api.tigerduck.app/links/<name>` answers `307` to the link's
  target with `Cache-Control: no-store`, without auth and outside `/v3`; an
  unknown or disabled name, or a target off the allowed hosts, answers
  `404`. nginx-proxy-manager already forwards the path; nothing changes
  there.
- **Migration `35df7613737a`** adds `links` and seeds `ntust-calendar`,
  which goes to `https://www.academic.ntust.edu.tw/p/404-1048-78935.php`
  and is checked for status 200, the final host
  `www.academic.ntust.edu.tw` and at least one `.ics` link. A row already
  there is kept.
- **Allowed hosts.** A target must be `https` on a host in
  `TIGERDUCK_LINKS_ALLOWED_HOSTS` (a JSON list, default `["ntust.edu.tw"]`,
  each with its subdomains), on the default port, with no user name,
  password, whitespace or control character. It is checked when saved, when
  served, before each check and on every redirect the checker follows.
- **The portal's Links page** lists the links and creates, edits, enables,
  disables and tests them. It goes through new routes on the admin listener
  (`/admin/links` on `:9001`), which record `link.create`, `link.update`,
  `link.enable`, `link.disable` and `link.test` in `admin_audit_log`.
  Rebuild both with `./start.sh`.
- **The link checker.** The `link_check` job (every minute,
  `TIGERDUCK_LINK_CHECK_TICK_SECONDS`, 0 turns it off) fetches each enabled
  link at its interval (60 minutes unless set) from the backend container,
  with that container's trust store, and runs its rules. The first check of
  `ntust-calendar` runs right after the deploy; press Test on the Links
  page to see it. A certificate error there means the container cannot
  validate the school's chain, and the alert below fires until it can.
- **Alerts.** Grafana's new rule `Link check failing` posts to Discord once
  when a link fails, naming the rule it failed and what was found in the
  check that started the failure, and again when it passes or is disabled.
  That detail and the alert state are kept on the row, and the rule reads
  the last value of the past 15 minutes, so a restart or an outage of the
  backend shorter than that neither repeats nor clears the alert; a longer
  one clears it and the next start posts it again. Grafana reads its
  provisioning only at start, so after `./start.sh` run
  `docker compose restart grafana`.
- **The apps switch later.** They keep following
  `https://r.xinshou.tw/ntust-calender` until their releases move to
  `/links/ntust-calendar` (tigerduck-app#687, tigerduck-app-android#375);
  keep `r.xinshou.tw` serving until old versions fade.

- **The TLS pin document.** `GET /.well-known/tigerduck/tls-pins.json`,
  public and outside `/v3`, serves the signed pin document the apps take
  their TLS pins from, with `Cache-Control: public, max-age=300` and an
  `ETag`, answering 304 to a matching `If-None-Match`. It answers 404 until
  the first document is published. Migration `8996a3bf992f`, which follows
  the links migration, adds `tls_pin_sets` and `tls_pin_documents` and seeds
  the `ntust` and `library` sets with the apps' built-in pins, expiries and
  monitored hosts, all with `auto_publish` off.

- **Move the signing key before starting 3.5.0.** The key now lives in its
  own folder, `server/signing/`, which `docker-compose.yml` mounts read-only
  into the backend only. The portal mounts `server/secrets` and has the
  Docker socket, so the key must not stay there. On the host, before
  `./start.sh`:

  ```bash
  mkdir -m 700 server/signing
  mv server/secrets/tls-pins-*.pem server/signing/
  ls -l server/signing    # the key stays -rw------- (0600)
  ```

- **The signing key.** The document is signed with the Ed25519 key
  `server/signing/tls-pins-td-pins-2026a.pem` (PKCS #8 PEM, mode 0600),
  which is the default of the new `TIGERDUCK_TLS_PIN_SIGNING_KEY_PATH`, so
  `.env` needs nothing. The key_id the apps know it by, `td-pins-2026a`, is
  the file name between `tls-pins-` and `.pem`. Without the file the backend
  starts, logs `tls_pins.signing_disabled` and publishes nothing; the apps
  keep their built-in pins. To make a new key, on the host (the container
  mounts `server/signing` read-only):

  ```bash
  uv run python scripts/generate_tls_pin_key.py <key_id>
  # or, the same format:
  openssl genpkey -algorithm ed25519 -out server/signing/tls-pins-<key_id>.pem
  chmod 600 server/signing/tls-pins-<key_id>.pem
  ```

  The script writes into `server/signing`, refuses to overwrite a file and
  prints only the key_id and the raw public key in base64. The standby key
  `td-pins-2026b` stays offline. To rotate, first ship apps that embed the
  new public key, then point `TIGERDUCK_TLS_PIN_SIGNING_KEY_PATH` at the new
  file and `./start.sh`.

- **The first document.** With the key in place the backend publishes the
  first document as it starts (reason `initial`). Its serial is the apps'
  `baseline_serial`: it is the first row under Documents on the portal's new
  TLS pins page, and in `docker compose logs backend | grep tls_pins.published`.
  A document is valid for 30 days and is signed again under a new serial
  when 7 days are left, by an hourly job that runs even with the watcher
  off.

- **The pin watcher.** Every hour, starting a minute after the backend
  starts, it opens TLS to each monitored host (ports 443, 993 and 465 on the
  NTUST hosts) with the container's trust store, completing a chain NTUST
  sends short through its AIA address over HTTP. A chain that shares no pin
  with its set gets its intermediates and root added to the set; with
  `auto_publish` off they are marked "not published" and left out of every
  document, whatever else publishes, until an operator presses Publish now,
  and the chain mismatch alert keeps firing until then. The portal saves, and
  the watcher connects to, only host names under their set's domains, on
  ports 443, 465 or 993, that resolve to public addresses.
  `TIGERDUCK_TLS_PIN_WATCH_INTERVAL_SECONDS` (3600; 0 turns it off) and
  `TIGERDUCK_TLS_PIN_WATCH_TIMEOUT_SECONDS` (30, per host) tune it.
  The portal's TLS pins page shows each pin's first and last seen, each
  host's last result and chain, and the document history, and carries the
  pin actions; each one is recorded in `admin_audit_log`.

- **TLS pin alerts.** Six rules in `monitoring/grafana/provisioning/alerting/rules.yml`
  go to the Discord channel: the watcher not reaching a host for 3 hours, a
  chain failing system trust, a chain sharing no pin with the served
  document, a published change to a set, the document within 3 days of
  expiry, and a set within 60 days of expiry. A route in `policies.yml`
  repeats the set expiry alert weekly instead of every 4 hours. Grafana reads
  both files only at start: `docker compose restart grafana` after
  `./start.sh`.

- **Turning on `auto_publish`.** Leave it off until the watcher has run for
  a while without alerts you did not expect. First check that the
  container's trust store validates every monitored host's chain, TWCA
  CYBER Root CA included:

  ```bash
  docker compose exec backend sh -c 'ls /etc/ssl/certs | grep -i twca'
  docker compose exec backend python -c "from server.tls_pins.watcher import probe; r = probe('www.ntust.edu.tw'); print(r.status, r.detail, [c.subject.rfc4514_string() for c in r.chain])"
  ```

  and that every host on the portal's TLS pins page shows `trusted`. Then
  tick Auto-publish for each set there.

- **Rolling back.** Before any app uses the link, run
  `docker compose exec backend alembic downgrade c5e8a2f71d40` first; it
  drops `links` and both TLS pin tables. After an app release uses the link,
  a rollback leaves that release without the calendar. To roll back only the
  TLS pins, downgrade to `35df7613737a` instead. The apps keep the last pin
  document they verified until it expires, then use their built-in pins.

---

## Upgrading to 3.4.1

- **Assignment reminders count from the student's own due date.** An
  assignment's `due_at` is now the date that applies to the student: the
  later of Moodle's due date and the student's extension. An extension
  past the cutoff moves `cutoff_at` to it too. Moodle's list already
  applies a user or group override; the extension comes from the
  submission probe (`mod_assign_get_submission_status`), the call that
  already checks for a submission, so there is no new kind of request.
  The iPhone app from 2.6.5 uploads the same date for its placeholders,
  and a fetch that takes one over keeps it.
- **The probe asks about more assignments.** Besides those due in the
  next `TIGERDUCK_SUBMISSION_STATUS_WINDOW_HOURS` (72), it now asks about
  those due in the past 72 hours and not submitted, since an extension
  granted after the due date moves it forward, and about every one with an
  extension, so a withdrawn one moves the date back. It also asks, whatever
  the due date, about each one whose stored date the sync just moved back to
  Moodle's (an app's upload of the extended date, or a teacher moving the
  date earlier): an extension in the answer moves it forward again. Each is
  one request per assignments sync, as before.
- **A long reminder can miss an early extension.** The server learns of an
  extension only once its assignment is within 72 hours of the due date,
  unless an app uploaded the extended date, so a reminder offset longer
  than that (3 or 7 days) is still filed against Moodle's date.
- **A probe that fails keeps the dates.** An assignment the probe gets no
  answer for keeps its last known extension, as does one whose answer gives
  the extension in a shape that cannot be read. An answer without one moves
  the dates back to Moodle's.
- **The pre-send check follows.** A reminder or countdown at the
  student's extension goes out; one at an extension Moodle no longer
  gives, or shortened, is cancelled as `stale_before_send` (reason
  `extension_withdrawn`); its reminders are filed again once the next
  sync stores the new date. One whose student now has a later extension
  is cancelled as before (`extension`).
- **Migration `c5e8a2f71d40`** adds `extension_due_at` (nullable) to
  `user_assignments` without rewriting the table. Existing rows start
  without an extension; the first probe of each fills it in, so an
  extension already granted shows up within one sync interval (8 h) of
  its assignment entering the probe window.
- **A send that raises is retried alone.** An APNs connection error used
  to roll back a job's whole delivery round, so its next round pushed again
  to the devices it had already reached. The delivery is now recorded as
  failed (`failure_code` `exception`, log event `push.send_raised`) and
  retried in the next round like any other transient failure.
- **A re-synced Live Activity start takes its new time.** `/schedule/sync`
  moves a pending start to the fire time and snapshot the device posts
  again (a changed lead time, a moved deadline, a renamed course), and
  cancels one moved into the past. Before, the old ones stayed.
- **A countdown start aimed at a moved deadline is cancelled.** The
  pre-send check cancels an `assignmentUrgent` start whose
  `countdownTarget` no row of the assignment is due at, as
  `stale_before_send` (reason `due_changed`); the device's next sync files
  it for the new date.
- **Operator announcements stay.** The bulletin stale sweep marks only
  scraped bulletins (`source = 'ntust_general'`), so portal announcements
  (`manual`) and kept custom pushes (`custom_push`) no longer disappear
  about 30 minutes after posting. Ones already hidden stay hidden; the
  upgrade does not bring them back.
- **Class reminders are titled in each device's language.** The title is
  `notification_class_preparing_title` ("即將上課：…", "Class starting soon:
  …") and the body the class's start time and room ("10:20 · TR-212"), in
  place of the Chinese-only "上課提醒：…" and "10 分鐘後上課 · …".
  Reminders filed before the upgrade, up to 48 hours ahead, go out with the
  old text. None of these five changes needs a migration.
- **Rolling back.** With 3.4.1 running, run
  `docker compose exec backend alembic downgrade d07bc39dde6c` first; it
  drops the column. 3.4.0 then writes Moodle's dates back on its next
  sync of each account.
- **A client's sync no longer holds back the server's (#24).** `GET
  /v3/sync/full` leaves the server's Moodle sync where it is. An
  assignment upload holds back only the assignment sync, and a course
  upload only the course sync, by 2 hours as before, but never moves a run
  earlier and never holds back a job a policy interval (8 h) past its last
  success. An app uploading every 15 minutes, as Android does, delays the
  server's sync by at most 2 hours past its schedule.
- **No server fetch for a student no device syncs (#85).** The worker
  claims a job only while the student has a device with TigerSync on.
  Until then the job stays `pending` and is left alone, and it runs at the
  next tick once a device signs in or turns sync on. Signing out of the
  last device (the apps delete it) also deletes the stored Moodle token;
  the next sign-in stores a new one. Until 3.8.0 the portal's deregister
  kept it: it left the device's sessions live, and the app's next request
  brought the device back. From 3.8.0 it signs the devices out and drops
  the token as well (#176).
  The overdue metric and the Moodle sync dashboard's Overdue panel leave
  such jobs out: restart `sql-exporter` after `./start.sh`, which reads
  its collectors only at start.
- **Suspend sync stops the fetch (#86).** While the portal's suspension
  runs, the sync tick claims nothing, and a tick the suspension lands in
  hands back the jobs it has not started (their runs `cancelled`, error
  `sync_suspended`). The Moodle maintenance window from `.env` still only
  reschedules a run that failed inside it.
- **Assignment sync off keeps the assignment list (#30).** With
  Assignments off on every device, only the marks (done, ignored) are
  deleted; the list goes too only once assignment reminders are off on
  every device as well.
- **Retry all's expire notification (#54)** goes only to the students
  with a `disabled` job, the ones waiting for a sign-in, and an iPhone or
  iPad syncing, rather than to every student with a healthy job.
- These five need no migration; rolling back to 3.4.0 brings the old
  behavior back. A token deleted at sign-out stays deleted.

---

## Upgrading to 3.4.0

- **The admin endpoints moved to an internal port.** `POST /push-tick` and
  `GET/PATCH /v3/admin/sync-policies` are no longer served on `:40000`;
  they listen on `:9001` (`TIGERDUCK_ADMIN_PORT`), bound to the backend's
  alias `tigerduck-internal-admin` on a new internal network,
  `tigerduck-admin`, that only the portal joins. They still check
  `X-Push-Token`. `docker-compose.yml` adds the network and sets
  `TIGERDUCK_ADMIN_HOST`, and the portal now calls
  `http://tigerduck-internal-admin:9001`, so rebuild both with `./start.sh`;
  nothing changes in nginx-proxy-manager. Anything else that called these
  paths through `api.tigerduck.app` must call them from inside the stack
  instead, for example:

  ```bash
  docker compose exec backend python -c "import httpx, os; print(httpx.get('http://tigerduck-internal-admin:9001/v3/admin/sync-policies', headers={'X-Push-Token': os.environ['TIGERDUCK_API_SHARED_SECRET']}).text)"
  ```

- **An unset `TIGERDUCK_ENV` now means production** for the backend and the
  portal, as it already did for `./start.sh`. A production backend refuses
  to start without `TIGERDUCK_API_SHARED_SECRET`. A development `.env`
  must say `TIGERDUCK_ENV=development` (`.env.example` does).

- **The portal checks the Cloudflare Access token.** Outside
  `TIGERDUCK_ENV=development`, every `/api/*` request to the portal needs a
  `Cf-Access-Jwt-Assertion` that verifies against
  `TIGERDUCK_CF_ACCESS_TEAM_DOMAIN` and `TIGERDUCK_CF_ACCESS_AUD`, the two
  values Grafana already uses; `docker-compose.yml` now passes them to the
  portal. With either unset, or `TIGERDUCK_ENV` missing from `.env` (now
  read as production), the portal logs an error at start and answers 403
  to every API request. A request that skips Access (LAN straight to NPM,
  another container on `proxy-net`) gets 403 too.

- **Migration `d07bc39dde6c`** adds `admin_audit_log`, where the portal
  records each change it makes, each look at one student's data and each
  list of students or devices. It
  applies on backend start. Rows older than
  `TIGERDUCK_ADMIN_AUDIT_RETENTION_DAYS` (default 365) are deleted daily.

- **After deploying**, open the portal through Access: the status page
  should load and show your email at the top. Then open
  `https://<portal host>/api/audit` in the same browser; it lists the
  actions recorded so far, with your email as the actor. A 403 there means
  the two Access values are unset or do not match the portal's Access
  application.

- **Off-site backups run nightly from launchd.** A launchd job on the host
  (`deploy/launchd/ai.tigerduck.backup.plist`) runs
  `deploy/backup/tigerduck-backup.sh nightly` at 04:30: `pg_dump -Fc` of the
  compose Postgres, encrypted with gpg (AES-256) on its way to a Cloudflare
  R2 bucket under `postgres/`, and backups there older than 30 days deleted.
  On Sundays it then restores the newest backup into a throwaway
  `postgres:17-alpine` container with no network and logs the alembic
  revision and row counts of the core tables. Each outcome is written to
  `ops.backup_status` (created by the `monitor-role` service on every
  `./start.sh`), which sql-exporter exports for the alerts. The host needs
  `rclone`, `gpg` and `docker`, all from Homebrew.

  1. In Cloudflare R2, create a bucket and an API token with Object Read &
     Write on that bucket only. Add to `.env`:

     ```bash
     TIGERDUCK_BACKUP_S3_ENDPOINT=https://<account id>.r2.cloudflarestorage.com
     TIGERDUCK_BACKUP_S3_BUCKET=<bucket>
     TIGERDUCK_BACKUP_S3_ACCESS_KEY_ID=<token access key id>
     TIGERDUCK_BACKUP_S3_SECRET_ACCESS_KEY=<token secret access key>
     TIGERDUCK_BACKUP_PASSPHRASE=<python -c "import secrets; print(secrets.token_urlsafe(32))">
     ```

     Keep the passphrase in the password manager, next to `.env`'s
     `TIGERDUCK_CREDENTIAL_KEYS` and `TIGERDUCK_AUTH_REFRESH_HMAC_KEY` and the
     files in `server/secrets/`. Without the passphrase no backup can be
     read; without the others a restored database has Moodle tokens nothing
     can decrypt, refresh tokens that no longer verify and no APNs key.
  2. Pull and `./start.sh`, restart `sql-exporter` (it reads its collectors
     only at start, and `./start.sh` leaves an unchanged container running),
     then run a backup and a drill by hand and install the job:

     ```bash
     export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
     docker compose restart sql-exporter
     deploy/backup/tigerduck-backup.sh backup
     deploy/backup/tigerduck-backup.sh drill
     ln -sf "$(pwd)/deploy/launchd/ai.tigerduck.backup.plist" ~/Library/LaunchAgents/
     launchctl bootstrap gui/$UID ~/Library/LaunchAgents/ai.tigerduck.backup.plist
     ```

     The plist points at the checkout in
     `/Users/xinshoutw/selfhost/Docker/tigerduck-backend`; edit it if yours
     is elsewhere. Its log is `~/Library/Logs/tigerduck-backup.log`.
  3. Check: `deploy/backup/tigerduck-backup.sh list` names the new backup,
     and `docker compose exec -T postgres psql -U tigerduck -d tigerduck -c 'TABLE ops.backup_status'`
     has a `backup` and a `drill` row, and Prometheus has
     `tigerduck_backup_last_success_timestamp_seconds` for both kinds. `launchctl kickstart
     gui/$UID/ai.tigerduck.backup` runs the job now. To remove it:
     `launchctl bootout gui/$UID ~/Library/LaunchAgents/ai.tigerduck.backup.plist`,
     then delete the symlink.

- **Restore from R2 by hand.** List the backups (the names sort by UTC
  time) and download one, decrypted, into the current directory:

  ```bash
  deploy/backup/tigerduck-backup.sh list
  deploy/backup/tigerduck-backup.sh fetch                                # the newest
  deploy/backup/tigerduck-backup.sh fetch tigerduck-20261101T203000Z.dump.gpg
  ```

  That writes `tigerduck-<UTC>.dump`, a plain `pg_dump` file. The portal's
  Restore takes only its own exports, so restore it with the backend stopped:

  ```bash
  docker compose stop backend
  docker compose exec -T postgres pg_restore -U tigerduck -d tigerduck \
    --clean --if-exists --no-owner --single-transaction < tigerduck-<UTC>.dump
  ./start.sh
  ```

  Then delete the `.dump` file: it holds every account's data unencrypted.

- **The portal's Restore keeps a copy.** Before it restores an upload, the
  portal dumps the live database to `pre-restore-<UTC>-<suffix>.dump` in
  the new `tigerduck_portal_pre_restore` volume, and restores nothing if
  that dump fails; a second restore started meanwhile is refused. To get
  one back, list them with
  `docker compose exec portal ls /var/lib/tigerduck-portal/pre-restore`,
  then `docker cp tigerduck-portal:/var/lib/tigerduck-portal/pre-restore/<name> .`
  The volume keeps the newest five. When `pg_restore` itself fails, the
  error names the dump taken just before.

- **Alerts go to Discord.** Grafana now provisions alert rules
  (`monitoring/grafana/provisioning/alerting/rules.yml`) and sends every
  alert to one Discord channel. In that channel, create a webhook (Server
  Settings → Integrations → Webhooks) and add its URL to `.env`, then
  `./start.sh`:

  ```bash
  TIGERDUCK_ALERT_DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/<id>/<token>
  ```

  Without it Grafana still starts and evaluates the rules, but every
  notification fails (its log says `Notify for alerts failed`). To check
  delivery: Grafana → Alerting → Contact points → `tigerduck-oncall` → Test.
  The backup rules read `tigerduck_backup_last_success_timestamp_seconds`
  and `tigerduck_backup_last_failure_timestamp_seconds` from the off-site
  backup job; on a host without that job the staleness rules fire half an
  hour after the deploy.

- **Readiness checks.** The backend and the portal answer `GET /ready` with
  200 when they reach Postgres (the backend also needs its scheduler
  running) and 503 otherwise, and compose health-checks both, so `docker ps`
  and the portal's Status page show `unhealthy` when one is wedged.
  `/health` is unchanged.

- **Database timeouts.** Every backend connection now carries
  `statement_timeout` (`TIGERDUCK_DATABASE_STATEMENT_TIMEOUT_SECONDS`, 30)
  and `idle_in_transaction_session_timeout`
  (`TIGERDUCK_DATABASE_IDLE_IN_TRANSACTION_TIMEOUT_SECONDS`, 60); 0 turns
  one off. The push sends and the retention purges lift both for their own
  transactions. Migrations use their own connection and are not affected.

- **A second connection pool.** Scheduled jobs and the sync and push
  workers use a pool of their own (5 + 5 overflow, like the API's), so the
  backend may hold up to 20 Postgres connections instead of 10. The
  `tigerduck_db_pool_*` metrics still describe the API's pool only.

---

## Upgrading to 3.3.6

- **A course added by hand and removed can come back with the roster.**
  Removing a course added by hand left the tombstone that hiding an
  enrolled course leaves, so once the student really took the course, both
  apps kept it hidden until it was added by hand again. A course an
  upload's `force_keys` brings to the server is now stored as `user_added`,
  unless the key brings back a course deleted while it was not; a course
  the server holds already keeps its `source`. Deleting a `user_added`
  course, by hand or with a semester reset, leaves a tombstone marked
  `user_added`. The device that deleted it by hand does not get that
  tombstone in `/sync/full`, and the first upload from it with no
  `force_keys` that lists the course releases it. Every other device stays
  bound, and hiding an enrolled course binds every device as before.
- **Only a removal that hides nothing on the device benefits**, which today
  is the iPhone's tap-again in Add course (`removeUserAddedCourse`).
  Android's delete and the iPhone's and Mac's timetable Delete keep a hide
  on the device, so that device's roster uploads leave the course out, and
  the course stays hidden as before until the apps let go of that hide.
- **When the release moves.** Another account signing in on the same
  install deletes the first account's device row, so the tombstone loses
  its author and binds every device again. Another device's semester reset
  turns the tombstone into its own reset tombstone, which only that device
  releases. An upload the removing device put together before the removal
  and sent after it brings the course back: that window is one request.
- **A cleared course name reaches the other devices.** Clearing a course's
  name in one language used to drop that language from `custom_names`, so
  `/sync/full` no longer listed it and every other device kept the old name;
  clearing the last one left no names at all, which the iPhone skipped. The
  cleared language now stays as `""`, which the override PATCH answer and
  `/sync/full` send, and `PUT /v3/courses/{id}/override` and the initial
  upload clear a name the same way. Clearing a language that never had a
  name stores `""` too, which the other devices apply as a clear that
  changes nothing. The iPhone already reads `""` as cleared; an Android
  build that does not keeps the old name, as before. Class reminders and
  the portal's data panel read `""` as no custom name. A name cleared before
  the upgrade is not sent again: a device that kept the old name keeps it
  until the name is cleared once more.
- **Migration `a463951f49a7`** adds `user_added` (not null, default false)
  to `user_course_tombstones` without rewriting the table. Nothing recorded
  which courses were added by hand before this release, so there is no
  backfill: a course with a tombstone from before 3.3.6 keeps today's
  behaviour, also once it is added by hand again and removed.
- **Rolling back.** The 3.3.5 code cannot start on a database at
  `a463951f49a7`, so stamp it back to `d899fe7d1f79` first: with 3.3.6
  running, `docker compose exec backend alembic stamp d899fe7d1f79`; with
  3.3.5 already built,
  `docker compose run --rm --entrypoint alembic backend stamp --purge d899fe7d1f79`.
  The column stays and 3.3.5 never reads it: every tombstone binds and goes
  to every device again, and a device that syncs meanwhile hides the course
  it removed for good, as before.
- **A refresh token that comes back no longer signs the device out.** A
  rotated token sent again is rotated again each time while nothing has
  used a session it was rotated into, until the token itself expires (90
  days), instead of once within 24 hours. The pairs it gets stay live until
  one of them is used, the 16 newest at most: a send that would leave a
  seventeenth supersedes the oldest, so a copy or a broken client that
  keeps sending the token does not keep adding live sessions. From then on
  the token and the other pairs get `401 session_revoked`, and nothing is
  revoked: the session the app uses keeps working. Such a reuse used to
  revoke the chain and every session of the device, which signed out
  phones that had only lost replies, some for good.
- **A copied refresh token is no longer contained.** A copy sent before the
  app uses its pair gets a pair of its own; whichever pair is used first
  keeps working until it expires, and the other is refused. Signing out in
  the app removes the device, which still ends every session on it, now
  including one a refresh in flight adds while the removal runs.
- **Monitoring.** A reuse refused past the 60-second grace still logs the
  warning `auth.refresh.reuse_detected`, now with a `cause`
  (`successor_used`, `superseded` or `successor_revoked`) and
  `seconds_since_rotation`, and still sets `reuse_detected_at`, which the
  "Token reuse" panel and `tigerduck_auth_reuse_detected_24h` count. One
  refused within the grace is logged at info as
  `auth.refresh.duplicate_refused`, as before. `auth.session.superseded` is
  one line per use, with every session it superseded in `session_ids`;
  `auth.refresh.grace_retry` and `auth.refresh.lost_rotation_recovered`
  list the oldest pairs a send superseded in `superseded_ids`. Nothing sets
  the revoked reason `reuse_detected` any more.
- **Logins while Moodle is down.** `POST /v3/auth/login` answers
  `503 moodle_unreachable` when the backend cannot reach Moodle to check
  the token, or Moodle answers with an error that is not about the token,
  as in maintenance mode; the backend logs its `errorcode` as
  `moodle.verify.moodle_error`. `401 moodle_verification_failed` now means
  only that Moodle refused the token (`invalidtoken`, or `accessexception`
  for an expired one), or that it belongs to another student. Both count
  against the login limit. After a 401, Android's automatic sign-in
  harvests a new token with the stored password; after a 503 it waits five
  minutes and tries again, as iOS does after either.
- **Settings.** `TIGERDUCK_AUTH_REFRESH_RECOVERY_WINDOW_SECONDS` is gone,
  and with it the way 3.3.1 gave to turn the recovery off; a line left in
  `.env` is ignored. `TIGERDUCK_AUTH_REFRESH_REUSE_GRACE_SECONDS` now only
  decides how a send of a replaced token is recorded: a refused one as
  `auth.refresh.duplicate_refused`, or as the `auth.refresh.reuse_detected`
  warning with its `reuse_detected_at`; one rotated again as
  `auth.refresh.grace_retry` or `auth.refresh.lost_rotation_recovered`. It
  no longer decides whether a token is rotated again or refused.
- **Rolling back, sessions.** After the stamp above, 3.3.5 takes a token
  this release rotated again for stolen when it comes back, and revokes the
  device's sessions as before. When one of three or more pairs one token
  was rotated into is used, the others stay live until they expire.
- **A device left without a session is asked to sign in again.** A device
  whose TigerSync session is gone, and whose app cannot sign in again by
  itself, stayed out of TigerSync while the app still showed the account as
  signed in, and nothing told the user (tigerduck-backend#125). Every 10
  minutes the backend now looks for a device announced in the last 3 days,
  with TigerSync on and an active push token, whose newest session (leaving
  out the rivals a duplicate refresh left, which the one used first
  superseded) did not end in a logout, and that either has no live session
  and was announced more than an hour after its newest session was revoked
  or expired, or has a live session not replaced for 24 hours before an
  announce. An announce under 10 minutes old waits for a later scan, so the
  refresh or sign-in the app makes right after it lands first. It files a
  `reauth_required` push with `reason: "session"` for that device alone,
  its title and body app-translation's `notification_reauth_session_*` in
  the device's language. A device is asked at most once every 7 days, and
  no more once its newest session ended more than 28 days before, after
  about four pushes; one with a live session it does not use is asked on.
  Pushes are filed only between 09:00 and 21:00 at school
  (`course_reminder_timezone`). Before each try to send it, a retry
  included, the pipeline checks the device again, and cancels the push as
  `stale_before_send` when the device signed in again, signed out, was
  removed or turned TigerSync off. A try that falls at night at school, as a
  retry after 21:00 or a job left pending over a restart, waits for 09:00,
  and one within 10 minutes of an announce waits out those 10 minutes;
  neither spends an attempt, and the device is checked again then. iPhone,
  iPad and Android; `server_push_enabled` is not read, as for the credential
  reauth push. On Android it goes at normal FCM priority, so a dozing phone
  gets it at its next maintenance window: the app shows nothing for it while
  signed out, and FCM demotes an app whose high-priority messages show
  nothing.
- **Expect a first round.** tigerduck-backend#125 counted about 115 such
  devices on 2026-10-21. The first daytime scan after the upgrade asks them,
  and one still without a session is asked again each week, until 28 days
  after its session ended.
- **Update the submodule.** Run `git submodule update --init` after
  `git pull`: this release pins `app-translation` to a commit with the new
  copy.
- **Migration `516f9bad27f0`** adds `user_devices.session_reauth_pushed_at`,
  null on every device, without rewriting the table, and the index
  `idx_auth_sessions_device` on `auth_sessions (device_id, id)`, which the
  scan reads each device's newest session by. Building the index blocks
  writes to `auth_sessions` while it runs, about half a second per million
  sessions, and the backend migrates before it starts. Schema only; a second
  run changes nothing.
- **Turning it off** without a rollback: set
  `TIGERDUCK_SESSION_REAUTH_SCAN_INTERVAL_SECONDS=0` in `.env` and run
  `./start.sh`. A push already filed still goes out.
- **Rolling back, pushes.** The stamp to `d899fe7d1f79` above also covers
  `516f9bad27f0`. 3.3.5 does not read the column or the index, and the next
  upgrade keeps the times the column recorded.
- No app update: both apps show a `reauth_required` push as a plain
  notification, and a tap opens the app. Android drops one that arrives
  while the app is signed out; an iPhone shows it even then, if its sign-out
  never reached the server.

## Upgrading to 3.3.5

- **One row per assignment.** An app's upload of an assignment was stored as
  a placeholder with course id 0 beside the row the server's own Moodle fetch
  keeps under the real course id. A mark made before the fetch first listed
  the assignment went out of `/sync/full` without its Moodle id, so the apps
  dropped it, and the reminder scan read neither that mark nor a submission
  an app reported. The fetch now takes the placeholder over, and once the
  server has its row an upload only reports a submission and a grade there,
  and an initial upload only a submission. Neither takes a submission back,
  and a new one cancels the assignment's pending reminders and countdowns at
  once.
- **Migration `d899fe7d1f79`** merges the placeholders already stored. The
  server's row takes the submission if either row has one, the
  placeholder's grade where it has none, and the placeholder's override;
  where both rows have one, the later mark and the later note win. The
  placeholder is then deleted. A soft-deleted placeholder whose mark
  `/sync/full` has not shown since the server's row came stays as it is, mark
  and note, when the server's row holds no mark or only a clear older than
  that mark: such a mark may be one the user cleared under 3.2.0. Each user
  whose `/sync/full` the merge changes gets one change entry. A moved or
  winning mark or note makes the apps fetch again; a folded submission or a
  copied grade alone only moves their cursor, though an Android build older
  than the one that passes over `assignment` changes runs one full sync.
  Data only; a second run changes nothing.
- **Rolling back.** The 3.3.4 code cannot start on a database at
  `d899fe7d1f79`, so stamp it back to `df3948adb76a` first: with 3.3.5
  running, `docker compose exec backend alembic stamp df3948adb76a`; with
  3.3.4 already built,
  `docker compose run --rm --entrypoint alembic backend stamp --purge df3948adb76a`.
  3.3.4 reads the merged rows as they are, and its uploads add placeholders
  again, which the migration merges when 3.3.5 starts again.
- No app update and no setting.

## Upgrading to 3.3.4

- **One alert per moment for an assignment.** When the "due soon" Live
  Activity's lead time equals an assignment reminder offset (both 8 hours by
  default), the `assignmentUrgent` start and the reminder come due together
  and the iPhone rang twice. With the skip on, the reminder leaves out an
  iPhone that the start went to, from `push_countdown_dedupe_window_seconds`
  before the reminder's fire time on, once the app there registered the
  activity the start created. A reminder due within 30 seconds of such a
  start waits once, 60 seconds, for that registration, when the pre-send
  grace leaves room for it; an iPhone still unregistered then gets the
  reminder, as does one whose start did not go out. A reminder left out on
  every device ends `cancelled` as `countdown_start_sent`. A reminder that
  waited asks Moodle again at its next round, so it costs two pre-send
  checks.
- **The skip ships off** (`push_countdown_dedupe_window_seconds` defaults to
  0), since the start's alert has a title and body and no sound field. Send
  a test countdown from the portal to an iPhone and listen to its alert. If
  it makes a sound, set `TIGERDUCK_PUSH_COUNTDOWN_DEDUPE_WINDOW_SECONDS=300`
  in `.env` and run `./start.sh` (a plain restart does not read `.env`
  again); if not, leave it off.
- **Turning the skip off** again without a rollback: remove that line, or set
  it to 0, and run `./start.sh`.
- New metric: `tigerduck_push_countdown_dedupe_total`, by `outcome`:
  `left_out` (devices), `held` (reminders that waited) and `unregistered`
  (devices that got the reminder after their start went out).
- No migration and no app update.

## Upgrading to 3.3.3

- **Assignment reminders are checked right before they go out.** Before an
  assignment reminder or an `assignmentUrgent` Live Activity start is first
  delivered, the push pipeline checks that the assignment still needs a
  submission: the database first, then one `mod_assign_get_submission_status`
  request with the student's stored token. A submitted assignment cancels the
  job as `submitted_before_send`; one marked done or ignored, in an ignored
  course, gone, past or moved from its due date, closed to submissions, locked
  or extended cancels it as `stale_before_send`. When no answer comes, the job
  is retried every `push_presend_retry_seconds` (60) until
  `push_presend_grace_minutes` (10) after its fire time, then cancelled as
  `unverified_before_send`. Expect about one more Moodle request per reminder;
  once Moodle fails as a whole, a breaker stops asking for the rest of the
  tick.
- New optional settings, shown with their defaults:
  `TIGERDUCK_PUSH_PRESEND_RETRY_SECONDS=60`,
  `TIGERDUCK_PUSH_PRESEND_GRACE_MINUTES=10`,
  `TIGERDUCK_PUSH_PRESEND_TIMEOUT_SECONDS=5`.
- New metric: `tigerduck_push_presend_checks_total`, by `verdict`.
- No migration and no app update.

## Upgrading to 3.3.2

- **The 48-hour reminder sees early submissions.** The submission probe now
  reaches assignments due within 72 hours (`submission_status_window_hours`,
  was 48). At 48 an assignment entered the probe only as its 48-hour
  reminder fired, so a submission made before then was never seen and the
  reminder went out. Each assignment sync now also probes the assignments
  due 48 to 72 hours ahead, one Moodle request each. A deployment that set
  `TIGERDUCK_SUBMISSION_STATUS_WINDOW_HOURS=72` in `.env` as a stopgap can
  remove that line.

## Upgrading to 3.3.1

3.3.1 is a fix release. Sessions survive a lost refresh reply, class
reminders follow the published term, sync jobs keep retrying through a
school outage, reminders and bulletin pushes scale past the database's bind
limit, logins need a Moodle token, and several sync routes answer correctly.
The bullets below say what each change needs at upgrade time.

The session change: an app that sends a rotated refresh token again, while nothing has used the token
that replaced it, gets one more rotation up to 24 hours after the first,
instead of having every session on the device revoked as stolen. Both pairs
work until one of them is used, so a late duplicate of a refresh no longer
ends the session the app keeps; a duplicate that arrives within 60 seconds,
after the app used its pair, is refused. A token revoked for another reason
(logout, device removal, expiry) gets `401 session_revoked` and revokes
nothing else. It has one migration and no new settings to set. On top of
the normal upgrade:

- **Update the submodule.** Run `git submodule update --init` after
  `git pull`. This release pins `app-translation` to a newer commit.
- **Migrations.** `cc54925b7852` adds `first_used_at` and `rerotated_at` to
  `auth_sessions` and allows the revoked reason `superseded`. Postgres adds
  the columns without rewriting the table; the replaced check constraint
  reads every row once under the table lock, about 0.1 seconds per million
  sessions. `bab460b19cc9` adds `local_status_received_at` to
  `user_assignment_overrides` and fills it from `updated_at`, which writes
  every row of that table once. `df3948adb76a` adds `fanout_retry_at` and
  `match_retry_at` to `bulletins`.
- **Sessions from before the upgrade** start with `first_used_at` empty,
  and one in use gets it on its next request. For 24 hours after the
  upgrade, a session the app has not used since may still be replaced when
  the token before it comes back.
- **Monitoring.** `reuse_detected_at` now marks theft revocations only.
  The grace retry no longer sets it, so the "Token reuse" panel and
  `tigerduck_auth_reuse_detected_24h` count fewer; rows from before keep
  theirs.
- **No app update needed.** Both apps treat any 4xx from
  `/v3/auth/refresh` as a lost session, the new `session_revoked` too.
- **Sync answers.** `PATCH /v3/sync/courses/{moodle_id}/override` answers
  a course the server does not have with `404 {"detail": "course_not_found"}`
  instead of `{"detail": "Not Found"}`. A request time the server compares
  with its clock gets 422 instead of a 500 when it has no time zone: the
  override times of the initial upload and the override PUTs, the bulletin
  state times, the schedule sync's `fire_at` and the Live Activity
  register's `countdown_target`. `GET /v3/courses` and
  `PUT /v3/courses/{id}/override` fill each override's `moodle_id`,
  `course_no` and `semester`, and the PUT takes `ignore_assignments`.
  Neither app needs an update: iOS sends these times with a zone and
  Android sends none of them, both count any 404 from the PATCH as a
  refusal, and neither calls the `/v3/courses` routes.
- **Check the semester dates.** Class reminders now go to the courses of
  the term both apps show, the published term that began most recently,
  and they and class Live Activity starts stay quiet on days no published
  term runs on, as both apps already do. A term without dates gets no
  reminders, even once its classes begin. Before upgrading, check that the
  portal's Semester dates page has dates for 1151, and give 1152 its dates
  before its first day of classes. With no term published at all nothing
  changes.
- **Turning the recovery off** without a rollback: set
  `TIGERDUCK_AUTH_REFRESH_RECOVERY_WINDOW_SECONDS=0` in `.env` and restart
  the backend. The 60-second grace retry stays.
- **Sync jobs outlast a school outage.** A Moodle or SSO outage, or a
  Moodle rate limit, that lasts past a job's retries (about 15 minutes with
  the default backoff) no longer leaves the job `failed`: it runs again
  after its policy interval, 8 hours by default, with its attempts reset.
  A job still ends `failed` on our own errors: an unexpected exception, a
  database error while it records submission status, or a worker that
  died during each of its attempts. 3.3.0 runs a job left waiting this way
  at its next run, so a rollback has nothing to undo here.
- **Jobs that failed before the upgrade** stay `failed`. Once the backend
  is up, start them again:

  ```bash
  docker compose exec postgres psql -U tigerduck -d tigerduck -c \
    "UPDATE sync_jobs SET status = 'pending', attempts = 0, run_after = now() WHERE status = 'failed'"
  ```

  The portal's Retry all failed would start them too, but it also starts
  the `disabled` jobs, which fail again at once and can send their users
  another sign-in reminder.
- **Retry buttons.** On the portal's Moodle page, Retry all failed now
  also starts the jobs waiting out an outage: pending jobs whose last run
  failed. Retry all retried only failed and disabled jobs; it now starts
  every Moodle job that is not running.
- **Sync job counts.** An outage no longer raises the number of `failed`
  jobs, on the portal's Moodle page or in "Jobs by status". It shows as
  failed runs ("Failed runs", "Failure reasons"), and the jobs it caught
  stay `pending` with their last error, listed after the failed ones in
  the Jobs table. `tigerduck_sync_oldest_success_age_seconds` now counts
  those jobs, so it keeps climbing through a long outage.
- **TA courses behind a refusal.** When Moodle refused every course a user
  can submit to (courses hidden from their students, for one), the fetch
  kept every stored assignment, so a course the user is a TA in kept its
  assignments from before 3.3.0 and their reminders. Such an answer now
  soft-deletes the assignments of the courses Moodle left out without a
  warning, as any other answer does, and keeps those of the courses it
  refused, and the user's sync log notes how many it deleted. A TA course
  refused along with the rest, as under an unaccepted site policy, keeps
  its assignments until a fetch succeeds. Nothing to do on upgrade or
  rollback.
- **Logins need a Moodle token.** `POST /v3/auth/login` without
  `moodle_token` answers `400 moodle_token_required` and still counts
  against the login limit. A login with a password and no token answered
  500 before, because the code meant to sign in with the password could
  not load. The password the apps send is ignored. No app update is needed.
- **Cleared marks stay cleared.** Under 3.2.0, clearing an assignment's
  done or ignored mark kept a mark made on it before the server's Moodle
  fetch first returned it, which the apps no longer showed. 3.3.0 shows
  that mark again once a fetch soft-deletes the assignment, as it does to
  every assignment of a course the user is a TA in. 3.3.1 does not, and the
  apps drop such a mark on their next full sync; a mark made after that
  first fetch still shows. The rule compares the time each mark reached
  the server, which `bab460b19cc9` records, so editing an assignment's
  note does not bring its cleared mark back. After a rollback 3.3.0 shows
  those marks again.
- **A failing bulletin waits.** A bulletin whose push to devices or match
  to users fails is tried again 15 minutes later instead of on the next
  pass, so the bulletins after it are not held back while it keeps failing.
  Nothing to do on upgrade or rollback.
- **Rolling back.** The 3.3.0 code cannot start on a database at
  `df3948adb76a`: its startup `alembic upgrade head` cannot find that
  revision. Stamp the database back to `ddf188f91a15`, then deploy 3.3.0.
  The new columns stay and 3.3.0 never reads them; a superseded token
  that comes back takes its theft path. Stamp with the image you have:
  - 3.3.1 running: `docker compose exec backend alembic stamp ddf188f91a15`.
  - 3.3.1 restarting in a loop, which `exec` cannot reach:
    `docker compose run --rm --entrypoint alembic backend stamp ddf188f91a15`.
  - 3.3.0 already built:
    `docker compose run --rm --entrypoint alembic backend stamp --purge ddf188f91a15`.
    Without `--purge` it fails with "Can't locate revision identified by
    'df3948adb76a'", since 3.3.0 does not have that migration.

  Returning to 3.3.1 needs no stamp: its migrations skip the columns that
  already exist. Sessions 3.3.0 made in between start with `first_used_at`
  empty, as at the first upgrade, and an override 3.3.0 changed takes its
  `updated_at` as the time its mark reached the server. So does one whose
  note 3.3.1 edited before the rollback, so a cleared mark under it can
  show again, as under 3.3.0.

  `alembic downgrade ddf188f91a15` instead drops the new columns. First it
  writes what 3.3.0 reads in place of the session ones: a token rotated a
  second time gets `reuse_detected_at`, where 3.3.0 marks a grace retry, so
  neither release rotates it again, and a superseded session becomes
  `rotated` with no successor. Upgrading again starts every session without
  `first_used_at`, as the first upgrade did. Stop the backend first
  (`docker compose stop backend`) and run it with
  `docker compose run --rm --entrypoint alembic backend downgrade ddf188f91a15`:
  under a running 3.3.1 every authenticated request answers 500 until
  3.3.0 is deployed.

---

## Upgrading to 3.3.0

3.3.0 lets a user ignore every assignment of a course: the apps send the
setting through the course override PATCH, the full sync returns it, and
the reminder scan skips those assignments. It has one migration and no new
settings. On top of the normal upgrade:

- **Update the submodule.** Run `git submodule update --init` after
  `git pull`. This release pins `app-translation` to a newer commit, and
  the backend image is built from the checkout.
- **Let a backup or restore finish.** This release rebuilds the portal
  image, so `./start.sh` replaces the portal container and stops whatever
  backup download or restore it is running. Start the upgrade once none is.
- **Migration.** `ddf188f91a15` adds `ignore_assignments` (not null,
  default false), `ignore_assignments_updated_at`,
  `ignore_assignments_device_id` and `moodle_course_id` to
  `user_course_overrides`. It applies on backend start. Postgres adds these
  columns without rewriting the table. From this release a migration waits
  at most 10 seconds for a lock: if another transaction holds it longer,
  the backend exits, restarts and tries again.
- **Deploy before the apps.** Ship this backend before any app version
  that ignores courses. Older apps keep working: the new request fields are
  optional and they skip the new response fields.
- **Rolling back.** The 3.2.0 code cannot start on a database at
  `ddf188f91a15`: its startup `alembic upgrade head` cannot find that
  revision. To go back and keep the saved settings, stamp the database
  back to `f3c8a1d5b927`, then deploy 3.2.0. The new columns stay, and
  3.2.0 never reads them. Stamp with the image you have:
  - 3.3.0 running: `docker compose exec backend alembic stamp f3c8a1d5b927`.
  - 3.3.0 restarting in a loop, which `exec` cannot reach:
    `docker compose run --rm --entrypoint alembic backend stamp f3c8a1d5b927`.
  - 3.2.0 already built:
    `docker compose run --rm --entrypoint alembic backend stamp --purge f3c8a1d5b927`.
    Without `--purge` it fails with "Can't locate revision ddf188f91a15",
    since 3.2.0 does not have that migration.

  Returning to 3.3.0 needs no stamp: its migration skips the columns that
  already exist.

  `alembic downgrade f3c8a1d5b927` instead drops the columns and every
  saved ignore setting. Stop the backend first
  (`docker compose stop backend`) and run it with
  `docker compose run --rm --entrypoint alembic backend downgrade f3c8a1d5b927`:
  under a running 3.3.0 every full sync answers 500 and every reminder scan
  fails until 3.2.0 is deployed.

---

## Upgrading to 3.2.0

3.2.0 adds the monitoring stack (Grafana, Prometheus, Loki) and two
migrations. On top of the normal upgrade:

- **Migrations.** `e7b2c9d41f63` adds a partial index on `push_jobs` for
  the stale-lock sweep. `f3c8a1d5b927` moves pending Live Activity jobs
  (channel `schedule`) from priority 100 to 10. Both apply on backend
  start, like every migration.
- **Use `./start.sh`, not a bare `docker compose up`.** `./start.sh`
  writes a `TIGERDUCK_MONITOR_DB_PASSWORD` into `.env` when it is missing.
  Without it the one-shot `monitor-role` service exits with an error, and
  Grafana, `postgres-exporter` and `sql-exporter`, which wait for it, do
  not start.
- **Production: Cloudflare Access.** Set `TIGERDUCK_CF_ACCESS_TEAM_DOMAIN`
  and `TIGERDUCK_CF_ACCESS_AUD` (the AUD tag of the portal's Access
  application) in `.env`. Grafana signs people in from the Access token;
  with these unset, nobody gets in. If the portal host is not
  `portal.tigerduck.app`, also set
  `TIGERDUCK_GRAFANA_ROOT_URL=https://<portal host>/grafana/`.
- **Production: route `/grafana`.** On the portal host, send `/grafana`
  to `tigerduck-grafana:3000`, keeping the `/grafana` prefix. The README's
  Monitoring section has the nginx-proxy-manager and cloudflared steps.

---

## Before any upgrade: take a backup

Even though migrations are reversible in principle, it is cheap insurance
and the only thing that protects you from operator error.

**Preferred path — portal export button.** Visit the portal (dev:
`http://localhost:40010/backup`, prod: through your auth-proxy URL),
click "Download backup." You get a `tigerduck-export-<timestamp>.tar.gz`
containing `pg_dump --format=custom` of the tigerduck DB plus a
manifest. To restore: same page, "Restore" form — then restart the
backend as prompted.

**Manual fallback** — when the portal isn't running (fresh install or
upgrade from a pre-portal commit):

```bash
# From the repo root, while the postgres container is running:
docker compose exec -T postgres \
  pg_dump -U tigerduck -d tigerduck --format=custom --no-owner \
  > "backup-$(date +%Y%m%d-%H%M%S).dump"
```

`--format=custom` is restorable with `pg_restore` and supports parallel
restore. `--no-owner` makes the dump portable across roles. The portal
also accepts this bare `pg_dump` file (no `.tar.gz` wrapper) so you can
import a manual dump through the UI.

To restore that dump into an empty database directly (bypassing the
portal):

```bash
docker compose exec -T postgres \
  pg_restore -U tigerduck -d tigerduck --clean --if-exists --no-owner \
  < backup-YYYYMMDD-HHMMSS.dump
```

---

## Scenario A: in-place upgrade (same host, same DB)

This is what `start.sh` automates. The volume `tigerduck_pgdata` keeps the
data; Alembic walks the version chain from whatever `alembic_version` says
up to `head`.

```bash
cd tigerduck-backend
git pull
git submodule update --init
./start.sh
```

If you want to apply migrations manually (e.g. to inspect SQL first):

```bash
# Dry-run: print the SQL that would run between current and head.
docker compose exec backend alembic upgrade head --sql

# Actually apply:
docker compose exec backend alembic upgrade head

# Inspect state:
docker compose exec backend alembic current
docker compose exec backend alembic history --verbose
```

---

## Scenario B: move to a new host / new Postgres instance

You have an old DB with real data and want the same data inside a freshly
provisioned Postgres on another machine (or a new volume). **Do not**
`cp -r` the Postgres data directory between different Postgres versions —
use `pg_dump` / `pg_restore`.

1. **Dump from the old host** (while it is still running):

   ```bash
   docker compose exec -T postgres \
     pg_dump -U tigerduck -d tigerduck --format=custom --no-owner \
     > tigerduck.dump
   ```

   The dump includes the `alembic_version` table, so the new database
   will know exactly which migration it is on after restore.

2. **Bring up the new stack with an empty DB**:

   ```bash
   # On the new host
   # The backend image is built with the app-translation submodule.
   git clone --recurse-submodules git@github.com:tigerduck-app/tigerduck-backend.git
   cd tigerduck-backend
   cp .env.example .env   # fill in secrets, POSTGRES_PASSWORD, etc.
   # Use the compose files ./start.sh would (the dev override when
   # TIGERDUCK_ENV=development), but start only postgres for now.
   source ./_compose-files.sh
   docker compose "${COMPOSE_FILE_ARGS[@]}" up -d postgres
   docker compose exec postgres pg_isready -U tigerduck -d tigerduck
   ```

3. **Restore the dump** into the new (empty) `tigerduck` database:

   ```bash
   docker compose exec -T postgres \
     pg_restore -U tigerduck -d tigerduck --no-owner \
     < tigerduck.dump
   ```

4. **Start the stack** with `./start.sh`, not a bare `docker compose up`:
   it writes `TIGERDUCK_MONITOR_DB_PASSWORD` into `.env` (see
   [Upgrading to 3.2.0](#upgrading-to-320)) and starts every service. The
   backend's `entrypoint.sh` runs `alembic upgrade head`. Because the dump
   carried `alembic_version` forward, this either does nothing (you were
   already at head) or applies any migrations newer than the dump:

   ```bash
   ./start.sh
   ./logs.sh              # backend logs
   ```

5. **Verify**:

   ```bash
   docker compose exec backend alembic current
   docker compose exec postgres psql -U tigerduck -d tigerduck -c \
     "select count(*) from device_registrations;"
   ```

---

## Scenario C: imported a dump that has no `alembic_version`

This happens if the dump came from a pre-Alembic snapshot or someone
exported only the data tables. Tell Alembic where the schema currently
stands without re-running migrations:

```bash
# Stamp to a specific revision that matches the schema you imported:
docker compose exec backend alembic stamp <revision_id>

# Or, if the imported schema is fully up to date:
docker compose exec backend alembic stamp head
```

`stamp` only writes to `alembic_version` — it does not run any DDL.
After stamping, `alembic upgrade head` will apply only the migrations
newer than the stamped revision.

---

## Scenario D: rolling back a bad migration

```bash
# Roll back one revision:
docker compose exec backend alembic downgrade -1

# Roll back to a specific revision:
docker compose exec backend alembic downgrade <revision_id>
```

Downgrade only works if the migration's `downgrade()` is implemented
(check the file under `server/migrations/versions/`). For destructive
migrations (column drops, type changes), restore from the `pg_dump` you
took in the "Before any upgrade" step instead.

---

## API version compatibility (clients across an upgrade)

`/v1/*` and `/v2/*` are fully retired. A middleware in `server/main.py`
answers every request to them with **410 Gone**, naming the current API
base path (`/v3`). Clients on an old build must update the app; no
setting brings either version back.

---

## Things that do **not** require a migration

- Bumping `api_v3_base_path` (URL change only).
- Adding a new env var in `config.py` with a default value.
- Code-only changes to dispatcher / scheduler / push routers.

If `alembic upgrade head` reports "no new upgrade operations", you are
already current — no action needed.

---

## Useful commands

```bash
# Show current revision in the live DB:
docker compose exec backend alembic current

# Show full migration history:
docker compose exec backend alembic history --verbose

# Generate a new migration after editing models.py:
docker compose exec backend alembic revision --autogenerate -m "describe change"
# Then review the generated file under server/migrations/versions/ before
# committing — autogenerate is a starting point, not the final answer.
```

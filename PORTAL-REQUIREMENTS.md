# Portal redesign: requirements agreed with the owner

Settled in the requirements interview of 2026-11-30 (questions Q1-Q46). Open items are marked
**Open**. Read with `MOCK-SPEC.md`; where the two differ, this file wins.

## Scope and users

- **Q1.** The whole portal is redesigned: navigation, page groups and the shared layout. It ships in
  phases. Phase 1 is the shared layout (responsive, done in the mock) and the pages below; the other
  pages move into the new groups unchanged.
- **Q2.** The users are the two maintainers, no other roles. The home page answers "is everything
  OK".
- **Q39.** It shows seven status lights, each opening its detail:
  - the backend and background jobs;
  - the Moodle sync queue;
  - the 24-hour push delivery rate;
  - the school's servers (R24);
  - course announcements waiting for review;
  - the last backup (R10);
  - the TLS pin expiry.
- **Q12.** The UI framework is shadcn's dashboard and sidebar blocks and charts (Recharts), with
  TanStack Table v9 and TanStack Virtual, on the portal's existing Radix components. A shared data
  table component keeps sorting, filters and pagination in the URL. react-admin was rejected after
  the side-by-side spike (`SPIKE-COMPARISON.md`): a second component system, larger bundle, failed
  accessibility checks, and no help on the custom flows.
- **Q41.** The portal UI stays in English. Content that the apps show (course change notes,
  greetings) keeps zh-Hant and en fields side by side.
- **Q44.** Backend API changes in phase 1:
  - server-side pagination, sorting and filtering for the device and user lists (today the page
    loads 10,000 rows and breaks beyond that);
  - the review endpoint returns items grouped by announcement;
  - rejection takes a reason code, a note and the handled-manually flag as fields;
  - a batch approve endpoint.
- **Q13.** Infrastructure monitoring (servers, database, logs) stays in Grafana; the portal links to
  its dashboards. Product trends (app versions, sync and push success) come from backend APIs and are
  drawn in the portal.

## Navigation groups

- **Q3, Q6.** Separate areas:
  - Overview: the status lights.
  - Analytics: trends and distributions.
  - Diagnostics: entered from one student search.
  - Content: course announcements, course changes, semester dates, custom push, the home greeting,
    the default app icon.
  - Operations: backup, logs, TLS pins, deregister, stack.

## Analytics

- **Q4.** Trends over time, at least 7- and 30-day ranges, longer where retention allows (Q17).
- **Q14.** Record each device's app version per day, so adoption curves exist from now on (past
  history cannot be rebuilt).
- **Q29.** New records, from `_handoff/reviews/portal-pick-list.md` (details in
  `codex-portal-records-retention.md`): R1-R15, R17, R18, R20-R26. Not R16 (feature use), R19 (push
  opens), R27 (bulletin tag samples) or R28 (push token transitions). R3, R4, R17 and R18 need both
  apps to send something new.
- **Q15.** Both apps report their build number with the version; builds without one show as
  "unknown". **Decision for later:** the backend will reject requests that report no app version,
  which forces old clients to update and blocks malformed or malicious clients. Needs Sam's
  agreement and the Android app's support before it ships.
- **Q16.** The app version chart:
  - It groups versions by app family (Apple: iOS, iPadOS, macOS; Android), not one row per platform.
  - Every version gets its own visible colour however small its count.
  - Clicking a version shows its split by platform, build and OS version.
  - **Q26.** There is no "Older" bucket. The bar has one segment per minor release (4.2, 4.1, 4.0,
    3.9 ...), shaded from newest (darkest) to oldest; each segment opens its patch versions and
    builds.
- **Q27.** The portal sets a minimum supported version per app family. The backend answers older
  clients with 410 `app_version_retired`, which the iOS app already turns into an update prompt
  (`APIVersionGate`). Saving first previews how many devices would be cut off. Rejecting requests
  with no version (Q15) uses the same path once Sam agrees.
- **Q30, Q33.** Storage budget: 100 GB on the server, 500 GB off-site for backups only, R2 within
  its free tier (10 GB) only.
  - On the server, history is kept 1 year: push jobs and deliveries, sync runs, the sync detail log,
    the new event records, course announcements, items and changes, retired devices, invalidated
    push tokens, device active days.
  - Daily aggregates (R11, R12, R24) are kept forever; the admin audit log 3 years.
  - Prometheus and Loki keep 1 year.
  - Exceptions: sessions 7 days past expiry (refresh tokens live 90 days at most); `user_change_log`
    30 days (it serves incremental sync, not history).
  - Estimate: about 35 GB after a year, about 50 GB with 1.5x user growth.
- **Q33, Q46.** Backups are both incremental and full, with different tools and formats so that
  either survives the other failing:
  - **Incremental:** a logical dump twice a day into a restic repository, which deduplicates and
    encrypts. Every snapshot is kept for 3 years (`--keep-within 3y`, about 2,190 points),
    estimated 25-70 GB. The off-site side is a rest-server in append-only mode, so the server
    cannot delete snapshots; pruning runs off-site.
  - **Full:** Sunday's dump is also stored as a standalone encrypted file outside restic, kept 3
    years (156 files, up to about 120 GB). It restores without restic.
  - Off-site total about 145-190 GB of 500 GB.
  - **R2, free tier only:** the last 30 days of the restic repository plus the latest full file,
    about 4 GB, held under 9 GB.
  - **Verification:** every Sunday the week's full file and the latest snapshot are each restored
    into a throwaway database; every month `restic check` reads a 10% data subset.
  - Dumps include all history tables.
- **Q34.** Two backups a day, at 06:30 and 22:30 Taipei time.
- **Q42.** The retention changes, writing device active days on activity, the twice-daily backups and
  the restic move ship as one backend change ahead of the redesign. The off-site part follows Q35.
  Installing restic on the server and deploying need the owner's word at that time.
- **Q35. Open.** The off-site machine's connection details come from the owner later.
- **Q17.** Retention is lengthened where the data is small, for every table, not only pushes.
  Analysis running. Production facts (2026-11-30): database 522 MB, Docker volumes 656 MB
  (Postgres), 2.0 GB (Prometheus), 122 MB (Loki), 471 GiB free.

## Diagnostics

- **Q5.** The questions it answers: why a student got no push, why their data did not sync, why a
  course change or announcement is wrong.
- **Q40.** The diagnostics search finds a student by student id, name or device id and opens the
  student page. The diagnostics area also lists the devices that crashed recently.
- **Q45.** Crashes reach the backend from the platforms' own reports, with no third-party service:
  - iOS uses MetricKit: the system hands over the previous crash at the next launch, up to 24 hours
    later.
  - Android uses ApplicationExitInfo (Android 11 and later).
  - Each app uploads what it gets. The backend stores the device, app version and build, OS, time,
    exception type and a short stack summary, for 1 year.
  - Crashes show in the diagnostics area's recent-crash list and on the student timeline.
  - Both apps change; Android follows Sam's side.
- **Q19.** One student page, keyed by student id, replaces `/users/:id` and `/inspect`:
  - Top: a summary and the student's devices.
  - Middle: one timeline of sign-ins, syncs, pushes, course changes and admin interventions.
  - The advanced tools of `/inspect` move into tabs.
- **Q18.** Why no push:
  - Pushes that were created but skipped or cancelled show their reason on the timeline.
  - Pushes that were never created are not logged one by one. A "check" action instead takes a push
    kind (for example a class reminder), evaluates on the spot whether this device would get it
    now, and names the condition that blocks it.
- **Q8, Q5.** Admin interventions on the student page:
  - change the student's sync switches recorded on the backend;
  - re-run a sync;
  - clear stuck sync jobs;
  - resend a push or send a test push;
  - end a session or deregister a device;
  - reset the Moodle sign-in failure state.

  More kinds are added as cases come up. No generic database editor.
- **Q32.** Changing a student's sync switch from the portal stores a separate, reversible admin
  override. It never runs the cleanup that deletes the student's shared sync data; deleting that
  data is a separate action that previews what it removes first.
- **Q31.** The live-risk gaps G1, G3, G4, G5, G6 and G22 (`codex-portal-gaps.md`) are fixed in the
  backend before the redesign. G2 needs no fix of its own: the cleanup is the student's own switch
  working as designed, and Q32 keeps admin changes from triggering it.
- **Q9.** Every intervention that changes a student's state:
  - takes a one-line reason;
  - shows before and after values before it runs;
  - writes the audit log and appears on the student's timeline;
  - does not notify the student.

  Reversible ones get one-click undo from the timeline.
- **Q20.** Logs read Loki:
  - a time range within what Loki keeps (1 year, Q33);
  - a filter by student or device, on lines that already carry those ids (no new ids written to
    logs);
  - live mode is kept;
  - the Grafana dashboards are linked from the navigation.
- **Q21.** Close these gaps:
  - an audit log page, whose rows also appear on the student timeline;
  - a course change shows and links the announcement it came from;
  - each custom push records its delivered and failed counts.

  A deeper gap hunt is running.

## Content

- **Q7.** Course announcement review works like an inbox:
  - The announcement detail lists its extracted changes, which can be edited, deleted or added to
    (several per announcement, the course code and announcement link prefilled) in place.
  - "Done" moves to the next announcement.
  - **Q43.** The button names how many items it approves ("Approve 3 and next") and approves the
    remaining undecided items as shown. Rejections are always made one item at a time.
- **Q22.** Rejecting takes one fixed reason; the note is optional, and required for "other". A
  separate checkbox marks "handled on Course changes". The reasons are in
  `_handoff/copy-review/portal-reject-reasons.md` (approved).
- **Q23.** Record review details:
  - how an item was approved and the submitted values (the field-level edits);
  - the reject reason code;
  - the "handled manually" flag;
  - the source announcement of a hand-added change;
  - a change's values before each edit or delete, in a history table of its own (not the audit
    log, since notes can hold names).
- **Q24.** Re-extraction never replaces a change a maintainer edited by hand. The review page marks
  it "edited by you" and shows both versions side by side for a choice.
- **Q10, Q11, Q25.** Extraction errors found in the review history
  (`_handoff/reviews/course-announcement-review-analysis.md`) are fixed in the backend extraction
  rules, one kind at a time, as a backend change of their own ahead of the portal. **Q28:** a recorded
  lecture is `cancelled` with a note; `presentation` becomes an exam kind; an item on a weekday the
  course never meets is stored as make-up information; giving the LLM the timetable is a later
  change with a benchmark rerun.
- **Q37.** The backend's icon priority list only sets what the app's "Default" icon option shows.
  A user who picked any other icon is never affected.
- **Q38.** A greeting rule also takes a date range (exam weeks, holidays, the first week of term)
  and an app family with a minimum version. Greetings are fixed text, never the student's name.
- **Home greeting and default icon** (from the first brief):
  - Greeting rules: time windows, weekdays, weights, zh-Hant and en text, an on/off per rule, and a
    preview. The app falls back to today's greeting when no rule matches or the app is too old.
  - The default icon is a priority list (A > B > C) chosen from icons the app ships. Neither iOS nor
    Android can use a downloaded image as the home screen icon.

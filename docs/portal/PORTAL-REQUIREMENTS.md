# Portal redesign: requirements agreed with the owner

Settled in the requirements interview of 2026-11-30 (questions Q1-Q69). Open items are marked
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
  - On the server, history is kept 1 year: push jobs and deliveries, sync runs,
    the new event records, course announcements, items and changes, retired devices,
    device active days.
  - Daily aggregates (R11, R12, R24) are kept forever; the admin audit log 3 years.
  - Prometheus and Loki keep 1 year.
  - Exceptions: sessions 7 days past expiry (refresh tokens live 90 days at most), a replaced one
    14 days after its replacement; `user_change_log`
    30 days (it serves incremental sync, not history); the sync detail log 90 days; push tokens
    30 days after they expire or are invalidated.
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
    about 4 GB, held under 9.5 GB.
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
    kind (for example an assignment reminder), evaluates on the spot whether this device would get it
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

## Review round (Q50-Q69)

Settled after an independent Opus and Codex review of this file
(`_handoff/reviews/codex-portal-requirements-review.md`). Where an item here refines an earlier one,
this one wins.

### Privacy and backups

- **Q50.** The published privacy policy (tigerduck-web `src/lib/messages.ts`) promises four things these
  requirements break:
  - backups kept 30 days;
  - server logs kept 30 days;
  - push records deleted after 7 days;
  - no crash reports from the App Store build.

  Before Q42 (retention, backups) or Q45 (crash reports) deploys, the policy (zh-Hant and en), the
  App Store privacy label and `PrivacyInfo.xcprivacy` (crash data), and Play's data safety form are
  updated and published. The new text is reviewed by the owner first.
- **Q51.** Backup formats:
  - restic receives an uncompressed plain dump (`pg_dump --format=plain`), because compressed
    dumps do not deduplicate;
  - the weekly standalone file is a compressed custom-format dump, GPG-encrypted, taken from
    Sunday's 06:30 run;
  - R2 has its own complete restic repository.

  Keeping every snapshot for 3 years is confirmed only after two weeks of measured growth (restic's
  added size per snapshot). If growth would exceed the budget, fall back to every snapshot for 14
  days, one a day for 1 year and one a week for 3 years.
- **Q52.** Keys and the transition:
  - Both maintainers keep offline copies of the restic password and the GPG passphrase.
  - Until the off-site machine exists, today's R2 daily backup keeps running beside the new restic
    backups. The old path stops only after the new one has passed a real restore.
  - Restores run only on the host. The portal never holds restic credentials.
- **Q53.** Every account deletion also appends a minimal record (internal id and time) outside the
  database. A restore replays these deletions before writers resume. This is part of the G1 restore
  fix.
- **Q69.** Three backups a day, at 06:30, 14:30 and 22:30 Taipei time, replacing Q34's two.

### Phasing and navigation

- **Q54.** Phase 1 contains:
  - the new shell, with every existing page placed in a group;
  - server-side paging for the device and user lists;
  - the review inbox (Q7, Q22-Q24, Q43, Q44);
  - an Overview with the lights whose data exists today: pending reviews, TLS pin expiry,
    backup status, the push rate and, from the records later releases added, backend jobs, the
    sync queue and the school servers. A light shows "no data" while its record is empty.

  Every light has written green, amber and red thresholds and a stale or unknown state. The push
  rate is labelled as accepted by Apple or Google, not as delivered. The student page and the
  interventions are phase 2; they need Q56 and records R1, R2 and R20.
- **Q55.** Navigation:
  - Overview.
  - Analytics: App versions, Activity, Push, Sync.
  - Diagnostics: Students, Devices, Recent crashes, Logs, Audit log.
  - Content: Course announcements, Course changes, Semester dates, Bulletins, Custom push, Device
    lists, Home (greeting, icon).
  - Operations: Moodle sync, Stack, Backup, TLS pins, Links, Deregister.
- **Q68.** Lists use numbered pages with the page in the URL. "Select all N matching" runs on the
  server by filter, without loading every row.

### Interventions and audit

- **Q56.** An admin change to a sync switch holds until the student changes that switch in the app,
  or the app reports it again; after that the app's value wins. No app change is needed.
  - An admin change never runs the shared-data cleanup and never counts in its "does any device
    still need this data" decision.
  - Q9's "no notification" means no extra notice about the intervention. A resend or test push
    still reaches the student.
  - Only the sync switch has one-click undo. Undo refuses when the value changed since.
- **Q57.** Audit rows are kept 3 years and outlive the account, so they hold only the actor, the
  action, the target's internal id and a reason code. The free-text reason and the before and after
  values live in a per-student table that is deleted with the account.
- **Q63.** Student ids stay out of URLs and logs:
  - URLs and API paths use internal ids. A search by student id or name sends the text in a POST
    body.
  - Device search takes either device id.
  - A device without an account opens a device page. A student with no devices still opens.
  - A deleted account shows its deletion receipt, without the student id.
  - A log search by student needs a time range and is audited, without storing the search text.

### Review inbox

- **Q58.** "Approve N and next":
  - approves only the shown, undecided change items that pass every hard check (term, class day,
    clash, contradiction). Items failing a check are approved one at a time;
  - needs unsaved edits to be saved first;
  - runs in one transaction and, on any conflict, approves nothing and names the item;
  - names removals in the button ("Approve 3 (1 removal) and next"). With nothing to approve, the
    button reads "Next".
- **Q64.** "Edited by you" names the maintainer who edited ("Edited by <name>"). Decisions are
  appended, never overwritten. If re-extraction brings back a change that was reviewed and then
  deleted, recreating it takes an explicit choice.
- **Q65.** Student-visible effects of the extraction fixes, accepted:
  - A recorded lecture is a cancellation, so that class gets no reminder.
  - Presentations appear among the app's assessments.
  - A single-day change on a weekday the course never meets becomes make-up information, outside
    the change feed.
  - Auto-apply stays off until the extraction benchmark is rerun and passes.

### Versions, crashes, home

- **Q59.** The minimum-version gate:
  - checks the version stored for the device (`user_devices.app_version`), on signed-in requests
    only;
  - leaves sign-in, registration and other recovery routes alone;
  - cannot set a minimum above the newest version seen in the last 14 days;
  - gives F-Droid its own minimum.

  R9 (requests without a version) and Q14's daily version per device ship in the first backend
  change.
- **Q15, with Sam (2026-11-30).** A missing app version is rejected only at sign-in and device
  register, where both apps already send it (Android since 2.4.0); no other request needs a version.
  It switches on only after R9 shows how many sign-ins and registers arrive without one. Android
  sends `app_version` as "4.1.0" (Play) or "4.1.0-fdroid" (F-Droid) and will send the build as
  `app_build` (VERSION_CODE text) once the backend confirms the name. Whether Sam agrees
  with Q59's minimum-version gate on signed-in requests. *(Settled the same day: Sam agrees.)*
- **Q59, with Sam (2026-11-30).** Sam agrees to the gate on signed-in requests, with sign-in and
  device register never blocked and separate Play and F-Droid minimums. Android will register again
  at the first start after an app update (both flavours); until that build is the minimum enforced,
  or the daily counts show F-Droid devices refreshing their stored version, a channel's gate stays
  off. iOS registers at every launch once onboarded, and the Mac registers passively at every launch.
  The `app_build` field name is confirmed.
- **Q60.** Crash records:
  - keep the exception type and symbolicated top frames, never the exception message;
  - the release pipelines upload iOS dSYMs and Android R8 mappings so frames can be symbolicated;
  - Android adds its own uncaught-exception handler that saves the trace for the next launch,
    because ApplicationExitInfo has no Java or Kotlin traces and Android 10 lacks it;
  - the Watch, widgets and Wear OS are out of scope;
  - a crash belongs to the account signed in when it happened, or only to the device when that is
    unknown.
- **Q61.** A change to the default icon list applies once, at the app's next launch or return to
  it. The effects are accepted and documented:
  - iOS shows a system alert;
  - Android may close the window that is open;
  - macOS does not support it.
- **Q62.** Greeting rules:
  - Times are Taipei time.
  - Among matching rules one is drawn by weight, and it stays fixed for that time window that day.
  - Chinese-family locales show the zh-Hant text and English shows en; every other locale shows
    the app's built-in greeting.
  - The app revalidates the rules at launch and on every return to it (changed from once a day on
    2026-12-02) and falls back to the built-in greeting after 7 days without a fetch.

### Charts and retention details

- **Q66.** Chart definitions:
  - "Active" means the backend saw a signed-in request from the device on that Taipei day. It is
    not R17's foreground retention.
  - The version chart has one segment per minor release with exact counts, drilling down to
    patches and builds.
  - Watch and Wear OS count within their family and are listed separately in the drill-down.
  - Every chart shows the date its data starts.
- **Q67.** When retention starts counting:
  - history: 1 year from creation;
  - announcement text, which can name people: 1 year after its term ends;
  - course changes and extracted items have no personal data and stay forever, as today;
  - Q23's edit history: 1 year after its term ends;
  - R24's 15-minute buckets: 1 year, with daily aggregates kept forever;
  - 20 GB of disk always stays free for a restore.

### After the mock (2026-11-30)

- **Course announcement text.** The inbox detail always shows the announcement's text, with the
  extraction evidence marked; there is no Show text / Hide text toggle.
- **Q72.** Q52's host-only restores cover the restic, off-site and R2 backups. The portal keeps
  restoring its own exports, with G1's safety checks.
- **Q73.** An extracted item's evidence snippet and the extraction's raw output can quote the
  announcement, so they are cleared together with its text, 1 year after the term ends. The items'
  structured fields (date, periods, room, kind) stay forever.
- **Q74.** The privacy policy states that sync activity records are kept 1 year.
- **Q75.** The off-site restic repository is pruned by a maintainer by hand, monthly, from their own
  computer. The restic password lives only on the backup host, which needs it to write snapshots, and
  in each maintainer's offline copy, never on the off-site machine.
- **Overview layout (2026-11-30).** The Overview is a bento grid. It has no Grafana or Infrastructure
  section, and the cards fill the page. Card sizes follow importance:
  - The largest card is user activity: total users as a line and active users per interval as bars,
    with 10 min, 30 min, 1 h, 12 h, 1 d or 7 d intervals (owner, 2026-12-01; first 10, 15, 30 or
    60 minutes). This needs a new record of active users per 5-minute
    bucket.
  - A small course announcement card shows what is left to review, what was reviewed, and the
    approve and reject rates. It turns yellow while anything waits.
  - The other lights are sized by weight.

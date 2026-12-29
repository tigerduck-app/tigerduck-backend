# Portal redesign: spec for the implementing agent

The mock on branch `mock/portal-redesign` of tigerduck-backend is the design. This file says what
to build behind it: per page, its phase, the API, the tables and migrations, the iOS and Android
work, and the tests. Read it with `PORTAL-REQUIREMENTS.md` (the decisions, Q1-Q75, which win over
this file) and `SPIKE-COMPARISON.md` (why shadcn blocks and TanStack Table, and the clean-up the
CLI leaves).

- Phase 1 (Q54) is fully interactive in the mock: the shell, Overview, App versions, Students and
  Devices lists, and the review inbox. Existing pages move into the shell unchanged.
- Which pages and sections came with phase 2 is said only here.
- Pages carry no explanatory text (the owner's review of 2026-11-30): only labels, values, units,
  times, counts and errors. Thresholds, record ids, phases and the reasons behind a value live in
  this file. The only mock-only controls are the Overview's layout and data switches.

## 0. Running the mock

```bash
cd portal/web
npm ci
npm run dev:mock      # http://127.0.0.1:5180/
```

- `vite --mode mock` makes `api()` (`src/lib/api.ts`) hand every call to `mockApi()`
  (`src/mock/index.ts`). It loads every module in `src/mock/` and joins each export named
  `...Routes`; a path no fixture answers fails with 404 "Not in the mock".
- Fixtures share one invented population (`src/mock/people.ts`): 1,618 students (ids B990... and
  M990..., placeholder names), 1,715 signed-in devices built from the version table, and 412
  devices with no account. App versions, Students, Devices, the student page and the Overview
  count from it, so a number on one page matches the list behind it. Writes stay in memory until a
  reload; numbers come from fixed seeds.
- The production build is unchanged by mock mode: the mock branch is dead code there and `dist/`
  holds no fixture.
- `src/mock/util.ts` has `listPage()`, the reference behaviour of a server-paged list (filter by
  facets and search, facet counts under the other filters, sort, slice). The backend's list
  endpoints must answer the same way.

Run it with `npm run dev:mock` in `portal/web`: every page answers from `src/mock`, with no backend.

## 1. Shared

### 1.1 Shell and navigation (Q12, Q55), phase 1

- `src/App.tsx`: the shadcn sidebar (`src/components/ui/sidebar.tsx`) around every page; a skip
  link; `<main id="main">`. The sidebar collapses to an icon rail (Cmd/Ctrl+B, kept in a cookie)
  and is a drawer under 768 px that closes on navigation.
- `src/shell/nav.ts`: daily work first, then Q55's groups, each from frequent to rare (the owner,
  2026-11-30). Untitled top group: Overview, Course announcements, Students, Devices, App versions.
  Content: Course changes, Custom push, Bulletins, Semester dates, Home, Device lists. Diagnostics:
  Recent crashes, Logs, Audit log. Analytics: Activity, Push, Sync. Operations: Moodle sync, Stack,
  Backup, TLS pins, Links, Deregister. Grafana is the footer link (Q13, Q20).
- Sidebar header (`src/shell/AppSidebar.tsx`): the app icon in effect as the apps' Default, then
  "TigerDuck" and the backend version (`GET /api/version`) in small monospace ("v4.8.0"). The
  icon is the first name of `icon_order` from `GET /api/app-home` (2.12), the same query Home's
  icon tab writes after a save, so the header follows a new order at once; with no order it is
  "TigerDuck". The previews are bundled with the portal in `src/assets/app-icons/`, light and
  `-dark` PNGs copied from `swift/AppIcons/Previews.xcassets/<Name>Preview.imageset/` and
  downscaled to 128 px; `src/components/app-icon.tsx` shows the dark one in dark theme. A new app
  icon needs its two previews added there too, or the portal shows a placeholder.
- Sidebar width: the expanded sidebar's edge is a resize handle (`role="separator"`): drag it, or
  arrow keys in 16 px steps and Home/End, between 200 and 400 px; double-click or Enter returns to
  256 px. The width is kept per browser (`localStorage` `sidebar_width`). The handle is absent on
  phones (the drawer) and in the icon rail.
- `src/shell/SiteHeader.tsx`: breadcrumb (group > page), environment, theme. Each page has its own
  h1 through `PageHeading` (title, optional meta and actions; no group line or badge).
- `src/shell/Page.tsx`: `PageFrame` (the page column, `@container/app` for the pages' `phone:` and
  `tablet:` variants, 1440 px cap).
- Old addresses redirect: `/users/*` and `/inspect` to `/students`, `/announcement` to
  `/bulletins`, `/analytics` to `/analytics/versions`.
- The Course announcements badge counts pending items from
  `GET /api/course-announcements/pending` every 60 s (unchanged).
- `GRAFANA_URL` is a placeholder. Add `grafana_url` to `GET /api/env` and read it there.

### 1.2 The shared server-paged list (Q44, Q63, Q68), phase 1

`src/components/list-table.tsx`, used by Students, Devices, Recent crashes and the Audit log.

- URL state: `page`, `per_page` (left out at the default), `sort` (`-last_seen_at` is descending) and
  one comma list per filter
  (`?platform=ios,android&push=off`). Any change but the page returns to page 1. Search text never
  enters the URL (Q63): pages keep it in state and send it in a POST body.
- Request, as a POST body for lists that search people (Students, Devices) and as query parameters
  for the others:

  ```ts
  type ListQuery = { page: number; per_page: number; sort: string; filters: Record<string,
  string[]>; q?: string };
  type ListPage<R> = {
    items: R[]; total: number; page: number; per_page: number;
    // Each filter's values, counted under every other filter and the search; most rows first
    // unless the list orders them (Devices, 2.5).
    facets?: Record<string, { value: string; count: number }[]>;
  };
  ```

  `per_page` defaults to 50 and is capped at 200. An out-of-range page answers the last page.
- Selection is by id across pages, or "every row the filters match" (`SelectionBar`), which the
  server resolves by the same filter body; the client never loads every row. A bulk action on
  "matching" sends the filter body and the count the operator confirmed, and the server refuses
  with 409 when the count changed (Devices' deregister does this). Changing the search, a filter
  or the sort clears the selection, so an action never reaches rows the operator cannot see.
- Rows link to their page from one cell (`linkColumn`) so the keyboard reaches them; a click
  anywhere on the row follows the same link.
- Student ids and names are dotted out until the eye reveals them (`src/lib/reveal.ts`,
  `PiiToggle`; the owner, 2026-11-30). One reveal state serves the whole tab: every table's eye
  and the student page's eye show and change it, so a page change keeps it and its countdown. It
  locks again after `REVEAL_IDLE_MS` (60 s) without interaction (pointer move or press, key,
  wheel, scroll, touch), or when the eye is pressed again. Each interaction restarts
  the 60 s, and a reload of the tab within them keeps the names shown. Time with the tab hidden counts as idle, so a tab shown again after more than 60 s is
  locked. While revealed, a ring 4 px outside the eye's outline empties from 12 o'clock over the time left and refills
  on interaction; under reduced motion it moves in 5-second steps. The button has `aria-pressed`
  and the labels "Show student ids" and "Hide student ids"; the ring is `aria-hidden`, and a
  refill announces nothing. This is client side only: the server sends the ids either way, and
  the audit of a student search (Q63) is unchanged.
- `Pager`, shared by every table: the range shown ("201–300 of 2,127"), a rows-per-page select
  (10, 25, 50, 100, 200, plus a table's own default), the numbered pages (first, last and two either
  side of the current page) and a go-to-page box ("3 / 22") that jumps on Enter or blur, clamped to
  the range. Under 640 px only the arrows and the box show. On the server-paged lists both values
  live in the URL; the client-side tables (`components/data-table.tsx`: Stack, Course changes,
  Semester dates, Bulletins and the like) keep them in state with their sort and filters. A live
  region announces the match count.
- The scroll box is `relative` so its `sr-only` text cannot escape it sideways (the a8add66 rule:
  a sideways-scrolling container holding `sr-only` text must be positioned).

### 1.3 Framework clean-up before building (SPIKE-COMPARISON.md)

- Done in the mock: `zod`, `@tabler/icons-react`, `next-themes` and `vaul` are uninstalled, the
  CLI's unused `sonner`, `drawer`, `breadcrumb`, `avatar` and `lib/utils` files are gone, and
  `components.json` points `utils` at `lib/cn`. `@dnd-kit/*` stays for the Home icon list.
  The Moodle inspection components nothing routed to (`pages/moodle/Inspection.tsx`,
  `InspectDialogs`, `StudentSearch`, `DevicePanel`, `History`, `LiveLog`, `BackendPanel`,
  `Topology`) are deleted; the student page replaces them (Q40).
- `card`, `section`, `dialog`, `badge` and `table` under `components/ui/` were already unused on
  `origin/dev`; delete them or use them.
- Add `tw-animate-css`; the sheet and dialog have no animation without it.
- Settle on one Radix import style (the CLI's `radix-ui` beside the portal's `@radix-ui/react-*`)
  and one `cn` (the CLI's npm `cn` beside `src/lib/cn.ts`).
- Move the portal's `--destructive` and `--muted-foreground` to values that pass AA, so generated
  styles pass contrast without per-use overrides.
- Never run the shadcn CLI over existing primitives: it overwrites them. Add missing shapes
  (`CardAction`, `SelectTrigger` `size`, `DropdownMenuItem` `variant`) to the portal's own files.
- `SidebarInset` renders a `div`, not shadcn's `main`, so the page keeps one main landmark, and
  the skip link comes before the sidebar. Keep both if the sidebar file is regenerated.
- The production bundle is one 1.49 MB script (Vite warns over 500 kB). Load each page with
  `React.lazy` by route; Recharts, dnd-kit and TanStack Virtual then load only where used.

### 1.4 Checks every page passed in the mock

axe-core (wcag2a, wcag2aa, wcag21a, wcag21aa) clean in light and dark at 1440 and 375 px; no
horizontal page scroll at 375 px; every control reachable by keyboard. Keep these as the release
bar; there is no browser test runner in the portal today (see 5.3). axe's best-practice
rules pass too; a column of hidden student ids keeps its header name for screen readers.

## 2. Pages

Every path is under the portal's `/api`. "New" marks an endpoint that does not exist today. Types
are in each page's `types.ts`; the fixture in `src/mock/` is the reference answer.

### 2.1 Overview `/`, phase 1 (Q2, Q39, Q54)

A one-line summary ("2 need attention · 3 no data · updated 14:05"), then a bento the owner chose
on 2026-11-30, sized by weight, with no orphan cell: 4 columns from 896 px of page width, 2 below
that, 1 on phones (`grid-flow-row-dense` fills the gaps). The page fills the window height: the
cards keep their natural height and the Students row is the grid's `1fr` row, so the chart takes
what is left (`grid-rows-[minmax(min(250px,28svh),1fr)]`, with `PageFrame` stretching to the
window). Measured with no blank band and no scroll at 1288x701, 1280x800, 1440x900, 1920x1080
and 2560x1440; below about 700 px of height the chart stops shrinking and the page scrolls. On
phones the Students card is 380 px tall.

- Students, full width: the account total as a line (right axis) and active accounts per interval
  as bars (left axis) in one chart. The two headline numbers sit top left, the active count with
  the bars' marker; the legend ("Total", "Active · 1 h") sits top right beside the interval
  switch.
  Interval 10 min, 30 min, 1 h, 12 h, 1 d or 7 d (1 h by default), spanning 6, 24 and 48 hours,
  24 and 48 days and 48 weeks. Points start on Taipei's clock: half days at 00:00 and 12:00,
  weeks on Monday. A narrow card drops 7 d, then 12 h, then 30 m from the switch.
- Announcements to review, one cell: waiting now, then two lines at the other cards' secondary
  size, "182 reviewed · 30 d" and "92% approved · 8% rejected". Amber while anything waits.
- Push, two cells: accepted share and counts, with the 24-hour sparkline beside them.
- Backend and jobs, Sync queue (Moodle), School servers, Last backup, TLS pin expiry: one cell each,
  the value and only the detail the state needs (Backend and jobs shows none while all is well).
  Titles never truncate: the measured time stays top right, and a title wraps under itself where
  both do not fit on a line.

Each card links to the page that fixes it. A light's dot always comes with its state word for screen
readers. A light with no data shows "No data", nothing more; which record it waits for (`needs`)
stays in the API and in this file. Grafana is the sidebar's footer link (Q13); the Overview has no
Grafana panel.

- `GET /api/overview` (new) → `{ generated_at, lights: Light[], reviews: ReviewStats }`, where
  `Light = { key, state, value, detail, as_of, stale_after_s, needs, last_state, error, history }`.
  - `key`: `backend | moodle_queue | push | school | reviews | backup | tls`.
  - `state`: `ok | warn | bad | no_data | stale | unknown`. `no_data` names the missing record or
    the empty table in `needs` (R10, `retention_runs`, `sync_jobs`, `school_checks_15m`). `stale` means the newest measurement is older than
    `stale_after_s`, and `last_state` is what it said then; a light whose numbers are bad now
    stays `bad`, since a stopped backup job is both. `unknown` means the check itself failed,
    with `error`.
  - `history`: `[{ at, value }]`, oldest first, or null: push accepted per hour over 24 h. The
    others have none.
  - `ReviewStats = { pending, oldest_pending_at, changed_at, reviewed_30d, approved_30d, rejected_30d }`.
    `pending` counts the undecided items, as the inbox's sidebar count does, and
    `oldest_pending_at` is the oldest of them.
    `reviewed_30d` counts announcements with an approval or a rejection in the last 30 days;
    `approved_30d` and `rejected_30d` count those decisions in
    `course_announcement_item_decisions`: an approval alone, with the announcement or by a
    choice, and a rejection, keeping an edit or a deletion included. A `superseded` item was
    replaced by a newer extraction before anyone decided it, so it counts as neither, and an item
    whose change is later edited or deleted keeps its decision. The page
    shows each as a share of their sum. `reviews` is null when its query fails, and the reviews
    light is then `unknown`.
- `GET /api/overview/activity?interval=10|30|60|720|1440|10080` (new) → `{ interval_min, from, to, points:
  [{ at, active, total }] }`. Points run from `from` to the last complete interval (36 to 48 of
  them). `active` is the distinct signed-in accounts with a request in that interval (accounts,
  not devices: one student on a phone and a Mac counts once); `total` is the accounts that exist
  at the interval's end (created at or before it, and deleted after it or never), from `users`. Deregister
  deletes the `users` row and its activity rows, so a deregistered account leaves every point.
  Optional
  `family=apple|android` narrows `active`. 422 for another interval.
- Activity record (new, migration 10): `user_activity_5m (bucket timestamptz, family text, user_id
  uuid)`, PK (`bucket`, `family`, `user_id`), one row per account, app family and 5-minute bucket
  with a signed-in request, other than the requests an app marks `TigerDuck-App-State:
  background` (sent while the student is not using it; a release older than the header sends
  none and counts as before). Every interval is `count(distinct user_id)` over
  `date_bin` of those buckets, which a sum of per-bucket counts could not give. Written on the
  signed-in request path: the first request of an account in a bucket inserts with `ON CONFLICT
  DO NOTHING`, and each worker keeps the current bucket's (`family`, `user_id`) pairs in memory
  to skip the rest, so it costs at most one insert per active account per 5 minutes per worker; a
  request that finishes after its bucket has passed writes without touching that memory.
  About 1,000 accounts active in some 8 buckets a day is 8,000 rows a day, near 3 million a year.
  Kept 1 year (Q30). Before a day expires, the daily cleanup writes `active_users_daily (day date,
  family text, users int)`, PK (`day`, `family`), the distinct accounts of each Taipei day,
  kept forever. A night whose count fails keeps the expired buckets for the next night and still
  runs the other cleanups.
- The backend computes every state; the page only draws it. The page shows a light's count of
  pending reviews from `GET /api/course-announcements/pending`, which it polls anyway.
- Phase 1 lights with data today: push (sent against sent plus failed over 24 h, labelled
  accepted by Apple or Google, never delivered, from the outcomes the Push page counts:
  deliveries, failed jobs with no sent or refused delivery other than those whose deliveries were
  all skipped or that found no token to send to, which the detail counts apart, and bulletin
  dispatches), reviews, backup (the snapshot job in `ops.backup_status`
  until `backup_runs` exists; see 6.3) and TLS (measured at the oldest of the hosts' last
  successful checks, so a host failing its checks for a day turns it stale, as does a host no
  check has reached yet, unless the light is bad). Backend and jobs reads the last run of each
  nightly purge in `retention_runs`, by the list the scheduler runs (a job without a run counts
  as missed), and the due pushes still pending; the sync queue reads the jobs the worker would
  claim (`has_syncing_device`), as the exporter counts them; school servers reads
  `school_checks_15m`, leaving a server with under 20 requests in the day out of the daily share but not out of the last hour's check.
  These three and reviews are counted at the request, so reviews shows when its inbox last
  changed and backend and jobs when a job last ran.
- The mock's "Today / All records / Degraded" switch (`?variant=`) exists only in mock mode, to show
  each state. The real endpoint takes no parameter.

Thresholds, evaluated by the backend and written here, not on the page:

| Light | Green | Amber | Red | Stale after |
| --- | --- | --- | --- | --- |
| Backend and jobs | every nightly job finished within 26 h; no due push waiting 5 min | a job last finished over 26 h ago | a job last finished over 50 h ago, or a due push waiting over 5 min, or a claimed one unsent over 10 min | counted at the request |
| Moodle sync queue | no claimable job over 10 min past its time | the oldest 10-60 min past | over 60 min, paused, or a job locked over 30 min | counted at the request |
| Push, last 24 h | 99% or more accepted | 97-99% | under 97% | 30 min |
| School servers | each answered 97%+ of 24 h's requests | any 90-97% | any under 90%, or one answering under half of the last hour's 10 or more | 30 min |
| Announcements to review | nothing waiting over 24 h | oldest 1-3 d, or over 20 waiting | oldest over 3 d | counted at the request |
| Last backup | success within 8 h 30 min (daily backup: 26 h) | 8 h 30 min-16 h 30 min, or the last run failed (daily: 26-50 h) | over 16 h 30 min, or the last two runs failed (daily: over 50 h) | 9 h (daily: 26 h) |
| TLS pin expiry | every pin set valid over 60 d | a set expires in 30-60 d | under 30 d, or a host's chain matches no pin | 1 d |

Tests: one case per threshold edge and per state; `no_data` while the source table is empty;
`stale` when the newest row is older than its limit; `unknown` when the source query raises; the
push light counts only accepted and failed (never skipped or cancelled) and says "accepted".

### 2.2 App versions `/analytics/versions`, phase 1; minimum versions, phase 2 (Q14-Q16, Q26, Q27,
Q59, Q66)

One card per app family (Apple: iOS, iPadOS, macOS, watchOS; Android: phones, Wear OS). A bar with
one segment per version, shaded newest (darkest) to oldest, among more than 8 every other one a
step lighter; every segment at least 6 px wide, or less where
they would not fit, and a button. Below it one row per version: its builds ("4.1.0 (134,
135)"), devices, share and a Details button (dialog: platforms, builds, OS versions, models by
product name, feature switches, last seen; a segment opens the same dialog), and a "Not reported"
row. Then the adoption chart and, phase 2, the minimum versions. By version since 2026-12-23 (the owner);
minor releases grouped them before.

- `GET /api/analytics/app-versions` (new) → `VersionsResponse`: families → versions →
  builds and platforms, plus `not_reported`. Counts signed-in, non-deleted devices by the version
  stored on `user_devices`. An F-Droid build ("4.1.0-fdroid") is its own version row.
  A build of `null` is "unknown" (Q15).
- `GET /api/analytics/app-versions/{family}/{version}` (new; replaces today's per-platform detail)
  → `VersionDetail`. Every share is out of the version's devices.
- `GET /api/analytics/app-versions/daily?family=&days=7|30|90` (new) → `{ family, since, days: [{
  day,
  versions: { "4.2.10": 812, ... } }] }`. "Active" is a sign-in, refresh or sync that Taipei day (Q66),
  read from `device_active_days`, which keeps each device's day with its version and channel
  (see 4). `since` is the first recorded day with a version; the chart shows "Since <date>" and
  draws only the days from then on: every day of the range, one with no active device at 0, and
  every version of the range on each day.
Minimum versions (phase 2) is one table with a row per channel the backend lists: icon, name,
current minimum (who set it and when on hover), the newest version seen in 14 days, a readiness bar
and a select with Save. Every option of the select reads "version · blocked · share", for example
"4.0.3 · 214 · 7.9%": the devices active in the last 30 days on a lower version, and their share of
that channel's active devices; "None · 0 · 0.0%" clears the minimum. Options the gate would refuse
are disabled. The readiness bar fills to the refreshed share with the 95% threshold marked, green
once ready, with the counts in its tooltip ("3 / 8 · needs 95% or 4.1.0+"). Save asks for a reason
in a confirm dialog.

Channels are data, so a new one (Windows, web) needs no portal change: the backend adds it to the
list, with its platforms (the first picks the icon) and its own counts.

- `GET /api/app-versions/minimums` (new, phase 2) → `MinimumsResponse`:

  ```ts
  type MinimumsResponse = { channels: MinimumChannel[]; missing_version: { sign_in: number;
  register: number; other: number } };
  type MinimumChannel = {
    id: string; name: string; platforms: string[];          // "apple", "Apple", ["ios", ...]
    minimum: string | null; set_at: string | null; set_by: string | null;
    newest_14d: string; active_30d: number;
    options: { version: string; blocked: number }[];       // newest first, none above newest_14d
    refresh: { active_7d: number; refreshed_7d: number; threshold: number; safe_from: string | null };
  };
  ```

  `options` lists each version active in 30 days at or below `newest_14d`, with `blocked`, the
  channel's devices active in 30 days below it. `missing_version` is R9's count over 7 days; the
  page does not show it (Q15).
- `PUT /api/app-versions/minimums/{id} { minimum | null, reason }` → the channel. 422 without a
  reason. 409 when the minimum is not allowed (below), or above `newest_14d`. Clearing a minimum
  (`null`) is always allowed. Audited (actor, action,
  channel); the reason is stored with the setting, as `min_version_history` (see 4).

The gate (Q15, Q27, Q59, and Sam's agreement of 2026-11-30):

- It acts on signed-in requests only, reading the version stored for the device
  (`user_devices.app_version`), and answers 410 `app_version_retired`, which iOS already turns into
  an update prompt (`APIVersionGate`). Sign-in, device register and the other recovery routes are
  never gated.
- Apple, Play and F-Droid have separate minimums. A version ending `-fdroid` is the F-Droid channel.
- A stored version is current only if the app registers again after an update. iOS registers at
  every launch and the Mac registers passively at every launch. Android registers at the first start
  after an update, in both flavors, from 4.1.0 (tigerduck-app-android#822).
- So a minimum is allowed when the channel is ready, or when it is at or above `safe_from`, the
  first release of that channel that registers again after an update (4.1.0 for Play and F-Droid,
  null for Apple). Ready: of the devices active in the last 7 days, the share whose stored version
  a register wrote in those 7 days (`refreshed_7d / active_7d`) is at least `threshold` (95%).
- Right after an update, signed-in requests can reach the gate before the new version's register
  lands, and the stored version is still the old one. A client therefore takes
  `app_version_retired` as final only for a request sent after this build's version landed. A busy
  server (429 or 5xx) is not an answer, and `api_retired` latches as before. Android does this from
  tigerduck-app-android#822, and iOS from 4.2.3. An Apple minimum set while most devices run an
  earlier iOS release can show an updated app the update prompt once, on its first launch.
  `src/pages/analytics/minimum.ts` holds the rule the page and the mock share; the backend applies
  the same one.
- A missing version (R9) is rejected only at sign-in and device register, and only after R9's
  counts show how many arrive without one (Q15). The switch is not in the portal.

### 2.3 Activity, Push and Sync `/analytics/activity|push|sync`, phase 1; trends, phase 2 (Q4, Q13,
Q17, R11, R12, R24)

Today's charts from `GET /api/users/stats`, split by page: Activity (students, active users, new
students, devices, feature switches), Push (accepted in 24 h, by kind, per day), Sync (school
accounts, cloud sync). Each page ends with a phase 2 trend card.

- `GET /api/analytics/trends/{push|sync|school}?days=7|30|90|365` (new, phase 2) → `{ since,
  series: [{ key, label }], days: [{ day, values }] }`. Push (R11): accepted, failed, skipped by a
  rule, cancelled. Sync (R12): succeeded, partly, failed, needed sign-in. School (R24): success
  percent per day for Moodle, the course system and bulletins. Read from the daily aggregate tables
  of R11, R12 and R24, kept forever.
- As built: one table, `daily_trends (metric, day, key, value)`, counted each night at 00:30
  Taipei from push_deliveries, push_jobs, bulletin_dispatches and sync_runs (the last three finished
  days again, the raw rows' year on the first night), and from `school_checks_15m (bucket, target,
  ok, failed)`, kept 90 days, which the event hooks of the backend's Moodle, course system and
  bulletin clients fill (`school_hooks` in `server/trends.py`), one count per request sent, retries
  included. A request counts as failed when it cannot connect, times out or answers 429 or 5xx; a
  refusal of one account is the server answering. Sync has no partly series: a run that saved part
  of its data records success. `since` is null before the first night; the days are the
  last finished Taipei days the nightly count has reached (a `counted` row per metric), a count's
  missing day 0 and a percentage's missing day absent. One metric that fails to count leaves the
  others counted.

### 2.4 Students `/students`, phase 1 (Q6, Q40, Q44, Q63, Q68)

The diagnostics entry: one search box (student id, name or device id), filters, and a server-paged
table: student (dotted until revealed), name, devices (one platform chip per device), school
account, cloud sync, last active, joined. A row opens `/students/{internal id}`.

- `POST /api/students/query` (new; replaces `GET /api/users`, which loads up to 10,000 rows) with
  `{ page, per_page, sort, filters, q }` → `ListPage<StudentRow>`.
  - `StudentRow = { id, student_id, display_name, created_at, platforms[], last_active_at, account,
    cloud_sync }`.
  - Filters: `account` (`signed_in`, `needs_sign_in`, `failing`, `no_device`), `active` (`today`,
    `week`, `older`, `never`), `family` (`apple`, `android`, `both`, `none`), `cloud_sync` (`on`,
    `off`).
  - Sorts: `last_active_at`, `created_at`, `student_id`, `display_name` (Chinese by stroke count),
    `devices`.
  - `q` matches a student id or name substring, or either device id exactly.
- This list search is the diagnostics search of Q40; no separate search endpoint is needed.
- Each query writes `user.list` with its row count and never the search text, at most one row per
  operator and route per 10 minutes (`portal/app/audit.py`); opening a student page writes
  `user.view` (see 2.7).

### 2.5 Devices `/devices`, phase 1 (Q44, Q63, Q68)

Search (device id, student id or name), the eye toggle, a column menu, filters, and a server-paged
table: device, student, name, platform, model (hidden by default), app "4.1.0 (134)" or "(unknown)",
OS, push, cloud sync, last seen, registered (hidden). Rows with a student open the student; rows
without open `/devices/{id}`. Selecting rows, or "Select all N matching", offers Deregister.

- `POST /api/devices/query` (new; replaces `GET /api/devices` for this page) with
  `{ page, per_page, sort, filters, q }` → `ListPage<DeviceListRow>`.
  - Filters: `account` (`signed_in`, `none` for an app that never signed in), `platform`, `app_version`, `push` (`on`, `off`,
    `no_token`), `cloud_sync` (`on`, `off`). Each menu lists its values in these orders, platforms
    by name and app versions newest first, not by count.
  - Sorts: `last_seen_at`, `created_at`, `student_id`, `display_name`, `platform`, `app_version`,
    `os_version`, `model`.
- `POST /api/devices/deregister` takes `{ device_ids, registration_ids }` (signed-in devices, and
  apps that never signed in, whose ids can coincide) or `{ match: DeviceQuery, expect }`.
  With `match`, the server reads the matching devices in the same transaction, locks them with
  their accounts and push tokens, reads the filters again, and answers 409 "The filters now match N
  devices, not M. Nothing was deregistered." unless the same rows match and their count is
  `expect`, or when the writes reach another count; a 409 rolls everything back. Soft delete and push token invalidation as today; an app that never signed in has its push
  token cleared and keeps its registration, secret and subscriptions, so its pushes stop until it
  registers again (an app from before secrets can then be claimed by its id, as after a refused
  token); one audit row with the count and the filters, never the search text.
- `GET /api/devices?search=` stays only for Device lists' "Add members" until it moves to this
  query (see 2.12).

### 2.6 Course announcements `/course-announcements/:id?`, phase 1 (Q7, Q22-Q24, Q43, Q44, Q58, Q64)

A two-pane inbox: Inbox and All on the left (j and k move, the list keeps its scroll), the open
announcement on the right with its subject, Moodle link, its text always shown (highlighted
evidence), its changes, "Add change", and the primary button. Each change edits, rejects or
deletes in place.

- `GET /api/course-announcements/terms/{term}/inbox` (new; replaces `/terms/{term}/review`, which
  the page grouped in the browser) → `{ term, auto_apply, polled_at, announcements: [{ id, subject,
  posted_at, course_codes, pending, removals, held, choices }] }`, newest first, only announcements
  with an undecided change item. The list shows "N pending" plus "N removals", "N held" and "N to
  choose".
- `GET /api/course-announcements/announcements/{id}` gains, per item: `version` (optimistic
  concurrency), `hard_ok`, `edited_by`, `edited_at`, `reextracted` (the differing payload),
  `deleted_before: { by, at } | null`, `rejection: { reason_code, note, handled_manually } | null`
  and `history: Decision[]`; and per announcement `added`: the changes added by hand from it
  (`course_changes.source_announcement_id`) that no item made.
- The primary button (Q43, Q58):
  - It approves the shown, undecided change items that pass every hard check (term, class day,
    clash with another change, contradiction) and wait on no choice. Its label counts them and
    names removals: "Approve 3 and next", "Approve 3 (1 removal) and next", or "Next" when there
    is nothing to approve. Ctrl or Cmd+Enter presses it outside a form.
  - Items failing a hard check show "One at a time" and are approved with their own button.
  - While an edit or add form is open the button is disabled with "Save or cancel the open form
    first".
  - `POST /api/course-announcements/announcements/{id}/approve { item_ids, versions }` (new) →
    `{ approved }`. One transaction: each item must still be pending at the version the page
    showed, pass the hard checks and not clash. On any refusal nothing is approved and the 409
    carries `item_id`, which the page shows on that row ("Nothing was approved. ...").
  - Success opens the next announcement in the inbox.
- Reject (Q22): `POST /api/course-announcements/items/{id}/reject { reason_code, note,
  handled_manually }`. The reasons and their labels are
  `_handoff/copy-review/portal-reject-reasons.md`.
  `note` is optional, and required for `other` (422). Today's single `reason` string goes.
- Edited by hand (Q24, Q64): re-extraction never overwrites a change a maintainer edited. The item
  shows "Edited by <name>" and both versions side by side: Keep edit, or Use re-extracted.
- Deleted, then brought back (Q64): re-extraction that produces a change a maintainer deleted shows
  "Deleted by <name> on <date>" with Re-create and Keep deleted.
- `POST /api/course-announcements/items/{id}/resolve { choice }` (new), `choice` one of
  `keep_edited`, `take_reextracted`, `recreate`, `keep_deleted`. Keeping records a rejection with
  `superseded` and the note "Kept <name>'s edit" or "Kept deleted"; taking applies the item. An
  item waiting on a choice is refused by approve and batch approve alone (409 "the item waits on
  a choice"), and a choice it does not wait on is 409.
- History (Q23, Q64): each item lists its decisions oldest first: approved (alone or with the
  announcement), rejected with its reason, edited, deleted, re-extracted, and the choices. Rows are
  appended, never updated. Each holds the submitted values or the reason. An item's history also
  holds the decisions on the announcement's other items that wrote, or wrote and lost, the same
  change, so a re-extracted item shows the approval and the edit before it. Re-extraction is
  recorded by `course-announcements`; an approval the backend applies by itself records none.
- Add change: `POST /api/course-changes/terms/{term}/changes` accepts `announcement_id`, stored as
  `source_announcement_id` (2.11).
- Names: the mock's two maintainers are "Alex" and "Kai". The backend names a maintainer by a
  display name per Cloudflare Access email (see 6).

### 2.7 Student page `/students/:id`, phase 2 (Q5, Q8, Q9, Q18, Q19, Q32, Q56, Q57, Q63)

Replaces `/users/:id` and `/inspect` (both redirect to `/students`). Keyed by the internal id, not
the student id Q19 names, because Q63 keeps student ids out of URLs.

Heading (name, and student id with the departments, dotted until the eye toggle), "Check a push", an Actions menu (re-run
sync, clear stuck jobs, reset Moodle sign-in, delete shared sync data); four tiles (school account
with the last failure's count and code, devices, joined and locale); the devices
table (platform, model, app version and build, OS, push token, notification permission, switches
with admin overrides marked, last seen, a row menu: change a sync switch, send a test push,
deregister); then tabs in the URL (`?tab=`): Timeline (default), Timetable, Sync, Push queue,
Sessions, Pen pals.

| Method and path (all new) | Request | Response |
| --- | --- | --- |
| `GET /students/{id}` | | `StudentDetail`; `DeletedStudent` for a deleted account; 404 for none |
| `GET /students/{id}/timeline?before=&kinds=` | `before` ISO cursor, `kinds` comma list | `{ entries: TimelineEntry[], next_before }`, 40 a page, newest first |
| `POST /students/{id}/push-check` | `{ device_id, kind }` | `{ verdict: "would_send" \| "blocked", blocked_by, checks: [{ id, label, ok, detail }], next_at }` |
| `POST /students/{id}/interventions/preview` | `InterventionBody` | `{ title, target, rows: [{ label, before, after }], removes: [{ label, count }] \| null, notifies, request_id, expires_at }` |
| `POST /students/{id}/interventions` | `{ request_id, reason_code, reason }` | `{ entry: TimelineEntry }`; 422 without `reason_code` or `reason`, 410 once the preview expired |
| `POST /students/{id}/interventions/{intervention_id}/undo` | `{ reason_code, reason }` | `{ entry }`; 409 unless a sync override that still holds |
| `GET /students/{id}/timetable` | | `{ term, week_start, courses, changes }` |
| `GET /students/{id}/sync` | | `{ jobs, runs, applies, shared }` |
| `GET /students/{id}/push-queue` | | `{ queued: [{ id, kind, title, fire_at, recipients: [{ device_id, token_ready }] }], attempts }` |
| `GET /students/{id}/sessions` | | `{ sessions: [{ id, device_id, created_at, refreshed_at, expires_at, reuse_detected }] }` |
| `GET /students/{id}/pen-pals` | | `{ pen_pals: [{ id, user_id, student_id, paired_at }], suspension: { id, since, by, reason } \| null }`, oldest first, from the backend's admin listener |

- `StudentDetail.departments`: `[{ kind, name, guessed }]`, the major first, `kind` one of `major |
  double_major | minor`. A student whose app sent no major gets the one their student id names,
  `guessed` and shown with a `*`.
- `StudentDetail.account.failure`: `{ stage, code, at, count }` from R1, cleared by a successful
  sign-in. `StudentDevice.notifications`: `"allowed" | "denied" | "provisional" | null` (R18).
  `switches` are what the server acts on; `overrides` lists the switches an admin override holds,
  with `at` and `by`.
- `TimelineEntry`: `{ id, at, kind, title, detail, tone, status, device_id, intervention?,
  push_job_id?, link? }`, `kind` one of `sign_in, sync, push, course_change, switch, session, crash,
  intervention`. `intervention` is `{ id, action, actor, reason_code, reason, before, after, undo,
  switch }`, `undo` one of `available | released | undone | null`.
- `InterventionBody`: `{ action, device_id?, session_id?, push_job_id?, switch?, value?, pairing_id? }`; undo
  takes `{ reason_code, reason }`. The preview is held as an `admin_previews` row for 15 minutes,
  and the run takes it once: a repeat answers with the first result, or 409 with another reason.
  `switch`: `cloud_sync, server_push, bulletin_push`. `action`: `sync_switch, rerun_sync, clear_stuck_jobs, resend_push,
  test_push, end_session, deregister_device, reset_moodle_sign_in, delete_sync_data, end_pen_pal`. Reason codes:
  `student_request, support_case, bug_investigation, data_repair, test`. `reason` is one line, at
  most 200 characters.
- Opening the page writes an audit row `student.view` (target internal id, no search text), as each tab's read
  does, once per operator and account in 10 minutes.
- `account.failure` is the newest of the account's `auth_attempts` since its last sign-in, with
  their count, leaving out duplicate refreshes, a refused refresh a later session answered and a
  refused Moodle token a later stored one answered. Only 4xx refusals are recorded, not an outage. `attempts` lists `push_attempts`, one per APNs or FCM send; a send that raised is
  `error`. A job is `stuck` while running with a lock older than `sync_job_stale_lock_minutes`
  (10), `queued` when pending and due, `idle` otherwise. The timeline shows sign-ins (a session no
  rotation replaced) and refused ones, session ends other than rotations, sync runs and the
  applies an app reports, settled pushes, switches an app changed, the changes to the student's
  enrolled courses, interventions and the crashes the account's devices reported.

Behaviour the backend must keep:

- `switches` are what the server acts on: an override's value while it holds, else the app's;
  `overrides` marks the held ones. An override replaced by a later one is released as `replaced`.
- `test_push` goes to a device only as a custom push to it would (`resolve_signed_in_targets`):
  with a push token and server push on. `resend_push` refuses Live Activity updates
  and sync triggers. `reset_moodle_sign_in` refuses (409) when no Moodle token is stored, since
  the next sync would fail at once; the student signs in again in the app instead.
- Each intervention runs in one transaction that also writes the audit row and the
  `student_interventions` row. Preview and run compute before and after the same way; the run is
  refused (409) when the before values the held preview showed changed.
- No intervention sends its own notice (Q9, Q56). `resend_push` and `test_push` do reach the
  student, and the preview says so (`notifies: true`).
- `sync_switch` writes an admin override, never the device's column: it holds until the student
  changes that switch in the app or the app reports it again, then the app's value wins and the
  override is released. It never runs the shared-data cleanup and never counts in "does any device
  still need this data". Only this action has undo, refused once released or changed.
- `delete_sync_data` is separate; its preview counts what it deletes (courses, colours, custom
  names, assignments, departments, tombstones) live.
- `end_session` revokes the refresh token; `deregister_device` is today's soft delete.
- `end_pen_pal` ends one pairing for both students, as either student's own ending does. Its
  preview and history row name the pairing by its id and date, never the other student, whose
  account may be deleted while the row stays; the dialog shows the other student's ID from the
  list, which is not sent. The other student's page gets no row. A pairing that ended
  after the preview answers 409. The Pen pals tab shows who each pairing is with; what
  each student allows and their nicknames are never shown, and no route returns the `pen_pals`
  settings document.
- The push check's kinds are `assignment_reminder`, `bulletin`, `live_activity` and `sync_wake`;
  no course change push exists (a change holds or rewrites a class Live Activity start). It
  evaluates `recipient_rules` (server/push/pipeline.py), which the pipeline applies to its token
  query, and adds the notification permission once migration 6 stores it.
- The push check calls the push pipeline's own predicates in order (account, token, platform
  support, server push switch, the kind's switch, the reported notification permission, something
  due) and names the first that fails. It must import the pipeline's code, not copy it (G8).
- A deleted account answers its receipt (`receipt`, `at`, `by`, devices and rows removed) and
  nothing that identifies the student.

Device page `/devices/:id`, phase 2: a device without an account (bulletins only). Device, its
bulletin push state (switch, subscriptions, last push), a push and crash timeline, Deregister. A
device with an account links to its student.

- `GET /devices/{id}` → `{ device: StudentDevice, user_id, bulletin: { enabled, subscriptions,
  last_push_at } }`; `GET /devices/{id}/timeline?before=&kinds=` → the student timeline's shape.
  Deregister reuses `POST /devices/deregister { device_ids: [id] }`.

### 2.8 Recent crashes `/crashes`, phase 2 (Q40, Q45, Q60)

Tiles (crashes and devices in 7 days against the 7 before, the two most common signatures),
filters (platform, app version, exception type, source), a server-paged table (time, exception,
top frame, app version and build, platform, student or "Device only", OS, source) and a detail
dialog opened by `?crash=<id>` with the top frames, whether they are symbolicated, and how often
the signature occurred in 30 days. "Since <date>" shows where the data starts.

- `GET /crashes?page=&per_page=&sort=-at&platform=&app_version=&exception_type=&source=` →
  `ListPage<CrashRow>` with `facets`. Each filter's values repeat (`platform=ios&platform=android`),
  since an exception type can hold a comma.
- `GET /crashes/summary` → `{ last_7d, devices_7d, previous_7d, top: [{ exception_type, top_frame,
  count }], starts_at }`.
- `GET /crashes/{id}` → `CrashDetail` (`frames: [{ index, image, symbol, location }]`,
  `symbolicated`, `same_signature`).
- Upload from the apps: `POST /v4/crashes` with a session or `POST /v4/crashes/anonymous` with the
  anonymous registration's device secret, at most 20 reports a call, deduplicated by the device and
  a client report id (`docs/api-v4.md`). Never the exception message or reason string (Q60). A
  report keeps the account it names only when it is the uploading session's, and a signed-out
  upload names none. Its top frame is the
  first in-app frame and its signature hashes the exception type and that frame.
- Symbolication: Xcode Cloud uploads each build's dSYMs and the Android release workflow its R8
  `mapping.txt`, keyed by version and build; a worker symbolicates on arrival and again when a
  mapping lands.

### 2.9 Logs `/logs`, phase 2 (Q20, Q63)

Range (15 minutes to one year, Loki's retention), Contains, a student-or-device field, Search;
level and service menus; Live, polling every 2 seconds for lines newer than the newest; a
virtualized list (TanStack Virtual, 1,000 lines at most, newest first); a Grafana Explore link on
the same range and labels. Range, levels and services are in the URL; the contains text and the
student or device text only in the POST body. Services are the compose services Alloy labels
lines with; levels map onto Loki's `detected_level` (a line without one shows as info). The
portal joins `tigerduck-monitoring` to reach Loki. The docker tails (`/api/logs/tabs`,
`/api/logs/data`) are gone.

- `POST /logs/query { from, to, levels, services, contains, subject: { kind: "student" | "device",
  text } | null, limit, after? }` → `{ lines: [{ id, ts, level, service, event, kv: [[key, value]] }],
  truncated, subject: { kind, found } | null, facets: { level, service } }`.
- The backend resolves the subject to internal ids and filters, by equality, on the `user_id` and
  `device_id` fields the backend's lines already carry; no new ids go into logs. A student (student
  id or exact name) matches their `users.id` and their devices' `user_devices.id`, not the client
  ids, which a phone keeps across accounts; a device matches either id, or an anonymous device's
  `device_registrations.device_id`. Finding a student writes an audit row
  `logs.search_by_student` with the internal id and no text, whatever Loki answers, once per
  operator and account in 10 minutes as `user.view` does, since Live polls. 422 when `from` is
  older than one year or not before `to`; a `to` ahead of now ends now.
- `facets` count each level within the chosen services and each service within the chosen levels,
  over the whole range, or over the lines returned when that count fails. A Live poll sends the
  newest line shown as `after` and gets the lines from 30 seconds before it, since Alloy ships
  each container's lines in batches; each line's `id` stays the same across answers, so the page
  drops those it shows already. A Live poll's facets are empty.

### 2.10 Audit log `/audit`, phase 2 (Q21, Q57)

Filters (actor, action, target kind, reason code) and a server-paged table (time, actor, action,
target, reason code). A student or device target links to its page; a deleted account shows
"Deleted account" and links to the receipt; an announcement links to the review inbox.

- `GET /audit?page=&per_page=&sort=-at&actor=&action=&target_kind=&reason_code=` →
  `ListPage<AuditRow>`, `AuditRow = { id, at, actor, action, target_kind, target_id,
  target_exists, reason_code }`. Replaces today's `limit`/`offset` list, which returns
  `student_id` and `detail`; the new one returns neither (Q57). Free text and before and after
  values live in `student_interventions`, on the student's timeline.
- Today's list writes an audit row named `user.list` for reading the audit log; name it
  `audit.list`.

### 2.11 Pages moved unchanged, phase 1 (Q1, Q21)

Each renders inside `PageFrame` with its `PageHeading`. Their explanatory lines (page descriptions,
dialog hints, captions) are gone, per the owner's review.

| Page | Route | Group | Change |
| --- | --- | --- | --- |
| Course changes | `/course-changes` | Content | Source column (Q21); weekday chip contrast |
| Semester dates | `/semester-dates` | Content | none |
| Bulletins | `/bulletins` (`/announcement` redirects) | Content | renamed from Announcement; "New bulletin", "Broadcast bulletin?" |
| Custom push | `/custom-push` | Content | Accepted and Failed columns (Q21) |
| Device lists | `/lists`, `/lists/:id` | Content | none |
| Moodle sync | `/moodle` | Operations | renamed from Sync |
| Stack, TLS pins, Links, Deregister | `/stack`, `/tls-pins`, `/links`, `/deregister` | Operations | none |

Pen pal reports (`/pen-pal-reports`, Content) lists the reports nobody answered, oldest first, who is
suspended, and the last 50 answered. Dismiss and Suspend answer a report, each with a reason; Lift
ends a suspension, here or on the Student page's Pen pals tab.

| Route | Request | Response |
|---|---|---|
| `GET /pen-pal-reports` | | `{ waiting, handled, suspended }` (`PenPalReports` in `types/api.ts`) |
| `POST /pen-pal-reports/{id}` | `{ outcome: dismissed \| suspended, reason }` | `{ id, outcome }`; 409 when it was answered already |
| `POST /pen-pal-reports/suspensions/{id}/lift` | `{ reason }` | `{ id }`; 409 when it was lifted already |

Feature flags (`/feature-flags`, Operations) lists the rollout flags the apps read, each off or on for a
share of the students. Editing one takes a reason and refuses a save from a page shown before another
change. A restore keeps the flags as they were before it.

- "Announcement" now means a course announcement everywhere, hence Bulletins.
- Two axe failures already on `origin/dev` are fixed: the Course changes weekday chip (white on
  `--chart-1`) uses the info badge tokens, and each month in the Semester dates dialog, a
  `role="grid"` with no rows or cells, is a labelled group.

A custom push records what became of it (Q21):

- `GET /api/custom-push/recent` adds `accepted` and `failed` per item, counted from the request's
  push jobs (`custom:<request_id>:<device>`) and, for a record push, its bulletin's dispatches to
  apps with no account, once none is pending or processing, and null until then or when none is
  kept: a job that ended `sent` or `partial_failed` is accepted, one that ended `failed` failed
  unless all its deliveries were skipped, a dispatch `sent` or `failed`; cancelled counts in
  neither. An index on the request id in the dedupe key of custom jobs
  (`idx_push_jobs_custom_request`) keeps that cheap. The table shows "Accepted" (tooltip "Accepted by Apple or Google"; Q54 forbids
  "delivered") and "Failed".

A custom push can go to some app versions only:

- `POST /api/custom-push/preview` and `/audiences` take `versions`, a rule per app (`apple`,
  `android`): `{ op, versions }`, where `op` is `in` (the versions listed) or `lt`, `lte`, `gt` or
  `gte` (one version). An app without a rule takes every version, and a rule for an app none of the
  chosen classes runs is dropped. Both answer with the rules they counted by.
- Versions compare by number: `4.2` is `4.2.0`, and an F-Droid build is its number. A device that
  reported no version, or one that does not parse, matches no rule.
- Such a push is a popup, as one with any other target: a record is in every user's feed.
- The send's audit row keeps the rules.

A course change links its announcement (Q21):

- `course_changes.source_announcement_id` exists and approval fills it; every change the course
  change routes return carries it.
- `POST /api/course-changes/terms/{term}/changes` accepts `announcement_id` (checked to exist and
  be of the same term and course, 422 otherwise); `item_id`, when given, wins.
- Both change tables gain a Source column: an icon link "Source announcement" to
  `/course-announcements/<id>`, or a dash.

Follow-ups these pages need, not in the mock:

- Q63: Deregister sends the student id in query strings (`/api/deregister/lookup?q=`,
  `/preview?student_id=`), and Device lists' "Add members" searches `GET /api/devices?search=`.
  Both move to POST bodies and internal ids, with Deregister's G5 fix (key by internal id, full
  preview, audit the student).
- G4: the Moodle sync retry and suspend audits record only counts.

### 2.12 Home `/home`, phase 2 (Q37, Q38, Q61, Q62)

Tabs in the URL: Greeting (`/home`) and Default icon (`/home?tab=icon`). The heading says which
releases read the settings: "Read by Apple 4.2.0+ and Android 4.1.1+", and holds the Snow switch,
which makes the apps' Home tab snow from the first release that reads it.

- Greeting: rules with an on/off switch, zh-Hant and en text, chips for time window, weekdays,
  dates, app and minimum version, and weight; New rule, edit, delete (confirm) and toggle. A
  preview beside it takes date, time, app, version and language (Chinese, English, Other) and
  shows the matching rules with their chances, the one drawn, "Another device" to redraw, and why
  the built-in greeting shows when it does.
- Default icon: the priority list with drag handles (pointer and keyboard, dnd-kit), move up, move
  down and remove; "Add icon" lists the icons the reporting versions ship. A Result panel shows,
  per app version that reads the setting, the icon a device on the Default option shows (the
  previous one struck through while unsaved) and one row for older versions. Save confirms each
  version whose icon changes, with its device count.

Portal API (all new, every write audited):

- `GET /api/app-home` → `{ greetings: Greeting[], icon_order, snow, floors: { apple, android }, versions:
  [{ family, app_version, platforms, icons | null }], updated_at, updated_by }`.
- `Greeting = { id, enabled, start, end, weekdays, date_from, date_to, family, min_version, weight,
  text_zh, text_en, updated_at, updated_by }`. Times are Taipei "HH:MM"; `end` before `start` runs
  past midnight, equal is all day. `weekdays` ISO 1-7, empty for every day. Dates inclusive,
  nullable. `family` null for every app, Windows and Linux too; `min_version` only with a family. `weight` 1-100.
- `POST /api/app-home/greetings`, `PUT /api/app-home/greetings/{id}` (the whole rule; the switch
  sends it with `enabled` flipped), `DELETE /api/app-home/greetings/{id}` → `{ deleted }`. 422 for a
  bad time, an empty text, `text_zh` over 24 or `text_en` over 48 characters, `{ } < >` in the text
  (fixed text, never a name or placeholder, Q38), a weight outside 1-100, a bad date or
  `date_from > date_to`, a bad family, or `min_version` without a family. 404 for an unknown id.
- `PUT /api/app-home/icon-order { order, expected_updated_at }` → the whole `AppHome`. 422 for a
  name no reporting version ships or more than 10; 409 when `expected_updated_at` is stale.
- `PUT /api/app-home/snow { snow }` → the whole `AppHome`; `GET /v4/app-home` then answers
  `snow` with the new value and a new ETag.

App API: `GET /v4/app-home?platform=&app_version=`, no sign-in (anonymous devices show greetings
too). It drops disabled rules, the other family's and those above the caller's version, and
answers `{ greetings: [{ id, start, end, weekdays, date_from, date_to, weight, text_zh, text_en }],
icon_order, snow, minimum_versions: { apple, play, fdroid }, fetched_at }` with an `ETag` of its own
for each `app_version`, so an updated app reads fields its last version did not know. Device register gains `app_icons: [String]`.

Platform limits: an alternate icon must be built into the signed app (`CFBundleAlternateIcons`;
Android `<activity-alias>` resources), so the list chooses only among shipped icons and a new icon
needs a release. macOS changes only the running Dock tile; watchOS cannot change it.

### 2.13 Backup `/backup`: status phase 2, export and restore unchanged (R10, Q30, Q33, Q46,
Q51-Q53, Q67, Q69)

Status (phase 2, marked) above today's Export and Restore cards, which move unchanged into
`Transfer.tsx` (mock mode only adds a branch, since they call `fetch` directly).

- Tiles, each with a state dot and word: last backup (next run, 06:30, 14:30 and 22:30 Taipei),
  off-site (Not set up until Q35), R2 usage against 9.5 GB, Sunday restore tests, monthly
  `restic check`, the account-deletion log (Q53), server disk against 100 GB with 20 GB reserved.
- Copies: off-site restic (append-only, every snapshot 3 years), R2 restic (30 days and the latest
  full file), weekly full file (Sunday 06:30, custom format, GPG, 156 kept), and today's daily R2
  backup, which runs beside the new path until a restore from restic passes (Q52).
- The off-site repository is pruned by a maintainer by hand, monthly, from their own computer, and
  its restic password never sits on the off-site machine or an unattended host (Q75); no job here
  prunes it, so the status shows no prune for it.
- Verification, recent runs (a failed run names its stage and error code), disk by part (Postgres,
  Prometheus, Loki, staging, images and system, reserve hatched), and retention rules (Q30, Q67)
  with the rows the last cleanup deleted.

`GET /api/backup/status` (new, read only) → `{ checked_at, times, next_at, last_success_at,
copies: [{ id, state, last_at, bytes, items }], r2_cap_bytes, checks: [{ id, state, last_at,
due_at, duration_s, error }], runs: [{ id, kind, target, started_at, duration_s, state,
failed_stage, error, dump_bytes, added_bytes }], deletion_log: { state, entries, since, last_at },
disk: { budget_bytes, reserve_bytes, free_bytes, state, parts }, retention: { last_run_at, rules:
[{ key, label, keep_days, counted_from, deleted_last_run, last_at, state }] } }`. States: `ok |
stale | failed | not_configured`, and `partial` for a purge that stopped early.

The host's backup script writes the rows (it already holds the database connection; restic and
GPG secrets stay on the host, Q52): each kind's last success and failure in `ops.backup_status`,
each restic snapshot's size in `ops.backup_snapshots`, and each part of a run (start, exit status,
numbers such as the full file's size or the host's free space) in `ops.backup_parts`, which
monitor-role creates beside the other two. A failed run's `error` is its exit status
(`exit_1`), and `failed_stage` names the restic repository of an incremental run; the script
does not tell a full file's stages apart, nor record dump sizes, so `dump_bytes` is null and the
disk lists only Postgres. A run that ended before its first snapshot has only its `run_snapshot`
row and is listed as an incremental run with `failed_stage` `start`. A repository the last run got
through without is no longer in the host's settings: its copy is Not set up, and its failures,
tests and checks count for nothing. Each nightly purge records what it deleted and how it ended in
`retention_runs`; the rules are the backend's purges. The backend only reads. Thresholds, shared with the Overview:

| Item | OK | Overdue | Failed |
| --- | --- | --- | --- |
| Last backup | success within 8 h 30 min | 8 h 30 min to 16 h 30 min, or the last run failed | over 16 h 30 min, or the last two runs failed |
| R2 usage | under 8.5 GB | 8.5 to 9.5 GB | over 9.5 GB |
| Restore tests | passed within 8 days | older than 8 days | the last one failed |
| restic check | within 35 days | older than 35 days | the last one failed |
| Deletion log | copied within 8 h 30 min | older than 8 h 30 min | the last copy failed, or an account is missing from it |
| Disk | free above the 20 GB reserve | measured over 8 h 30 min ago | free at or below it, or the check measured nothing |
| Purge | ran within 26 h | older than 26 h, or it stopped early (Unfinished) | the last one failed |

## 3. iOS and Android work

Each item is its own app change; the backend accepts the new fields first (deploy the backend
first, as every sync change does).

### 3.1 Version and build (Q14, Q15, Q59), both apps, phase 1

- iOS sends `app_version` (`CFBundleShortVersionString`) at sign-in (`AuthRequests.swift`) and
  device register (`PushDeviceRequests.swift`), and no build. Add `app_build` from
  `CFBundleVersion` to both bodies. The backend adds `app_build` (string, at most 16) to the
  sign-in and register schemas and to `user_devices`.
- Android sends "4.1.0" (Play) or "4.1.0-fdroid" (F-Droid) and will send `app_build` as the
  VERSION_CODE text; the name `app_build` is confirmed (Q59, with Sam).
- iOS registers at every launch and the Mac passively at every launch, so their stored version is
  current. Android adds a register at the first start after an app update, in both flavors (Sam,
  2026-11-30). Until that release is the Play minimum, or the daily counts show F-Droid devices
  refreshing, the gate for that channel stays refused (2.2).
- The backend already accepts `watchos` and `wearos` as platforms; the version cards count them in
  their family and list them in the drill-down (Q66). Each of those apps sends `app_build` too.

### 3.2 Crash reports (Q45, Q50, Q60), phase 2

- Before either ships: the privacy policy (zh-Hant and en), the App Store privacy label,
  `PrivacyInfo.xcprivacy` (crash data) and Play's data safety form change, reviewed by the owner
  (Q50).
- iOS: subscribe to `MXMetricManager`; from each `MXDiagnosticPayload` take every
  `MXCrashDiagnostic`: the exception type, code and signal as the type, and the call stack tree's
  top frames, never the termination reason text. MetricKit delivers the previous crash at the next
  launch, up to 24 hours later. Store the signed-in internal user id at each launch so a crash
  after sign-out is not attributed to the wrong account; send null when unknown. Upload to
  `POST /v4/crashes` with a client report id. Watch, widgets and extensions are out of scope.
- Android: at launch read `ActivityManager.getHistoricalProcessExitReasons` (Android 11+) for
  `REASON_CRASH`, `REASON_CRASH_NATIVE` and `REASON_ANR`, and add an uncaught-exception handler
  that writes the Java or Kotlin trace's type and top frames to disk for the next launch
  (ApplicationExitInfo has no Java traces and Android 10 lacks it). Wear OS out of scope.
- Release pipelines: Xcode Cloud uploads dSYMs and the Android release workflow its R8 mapping,
  keyed by version and build.

### 3.3 Notification permission (R18), both apps, phase 2

Report it at register and when it changes: iOS `UNUserNotificationCenter.getNotificationSettings`
(authorized, denied, provisional), Android `NotificationManagerCompat.areNotificationsEnabled`.
The student page and the push check read it.

### 3.4 Home greeting (Q38, Q62), both apps, phase 2

- iOS: a `GreetingProvider` replaces `AppClock.now().greetingText()` in `HomeTitleBar`.
  Revalidate `/v4/app-home` with the stored ETag at launch and on every return to the app (an
  unchanged answer is a 304) and keep the rules and `fetched_at` in Defaults. Evaluate on every
  render: a window past midnight belongs to the day it began, whose weekday and dates are checked;
  draw by weight seeded by the device id, that start day and the sorted ids of the matching rules,
  so the greeting holds while the same rules match that day.
- zh-Hant, zh-Hans and yue locales show `text_zh`, English locales `text_en`, every other locale
  the built-in greeting. No rules, no match, 7 days without a fetch, or an older app: the built-in
  greeting.
- Android (Sam): the same rules, draw and locale rule. Whether Wear OS shows a greeting is open.
- Shared JSON test vectors for matching and the draw, used by the portal (`greeting.ts`) and both
  apps.

### 3.5 Default icon (Q37, Q61), both apps, phase 2

- iOS: the Default choice (`Defaults[.appIcon] == nil`) now means the first name in `icon_order`
  that `AppIcon` has, else the primary icon. Apply it once per changed order at the next launch or
  return, through `AppIconSwitch` (which already guards the system alert), and store the order
  applied. Any other choice is never touched. macOS (no icon switch,
  `tools/macos-excluded-sources.txt`) and watchOS keep theirs.
- Register sends `app_icons`: `AppIcon.allCases.map(\.rawValue)`.
- Android (Sam): `<activity-alias>` and `setComponentEnabledSetting(..., DONT_KILL_APP)`; the
  launcher may close the open window or drop pinned shortcuts (accepted, Q61). Once per changed
  order, only on Default. Report the alias names as `app_icons`.

## 4. Migrations, in order

One Alembic revision each, in this order; each ships with the backend change that first writes it.

1. **Versions (phase 1, with R9 and Q14 in the first backend change).**
   - `user_devices.app_build text null` (landed in backend 4.8.0);
     `user_devices.version_registered_at timestamptz null`, set whenever a sign-in or register
     writes `app_version`, comes with the minimum versions (the refresh meter of 2.2 reads it).
   - The per-device day with its version: `device_active_days` took `app_version`, `app_build`
     and `channel` in backend 4.8.0, kept 1 year (Q30); the adoption chart reads it, so no
     `device_app_versions_daily`.
   - R9: `version_reporting_days (day, endpoint, family, missing, blank, present)` (backend 4.8.0)
     counts requests by whether they sent the version, kept 1 year; no `missing_version_daily`.
2. **Minimum versions (phase 2).** `app_min_versions (channel text PK, min_version text null,
   updated_at, updated_by)` with `channel` in (`apple`, `play`, `fdroid`), and
   `min_version_history (id, channel, min_version, reason, at, by)`. The gate reads the first
   table through a cached setting.
3. **Review inbox (phase 1).** On `course_announcement_items`:
   - `version integer not null default 1`, raised by a trigger whenever the item's state,
     payload, checks, change or choice changes, whichever writer changes it;
   - `reason_code varchar(16) null`, `note text null`, `handled_manually boolean null`; backfill
     `reason_code = 'other'`, `note = reason` where `reason` is set, then drop `reason` in a later
     revision;
   - `edited_by text null`, `edited_at timestamptz null` (copied from the change's last hand edit);
   - `reextracted_payload jsonb null`, `deleted_change_id integer null` (as `course_changes.id`).
   New `course_announcement_item_decisions (id bigserial, item_id bigint FK, decided_at,
   decided_by, action, payload jsonb null, reason_code varchar(16) null, note text null,
   handled_manually boolean null)`, append only (Q23, Q64), with one row backfilled for each item
   already approved or rejected; the API names `decided_at`,
   `decided_by` and `payload` `at`, `by` and `values`. New `course_change_history (id, change_id,
   term_code, changed_at, changed_by, action, before jsonb)`, a change's values before each edit
   or delete (Q23), with no foreign key so it outlives the delete. Both go with the announcement
   text 1 year after their term ends (Q67), and a rejection's `note` with them.
4. **Custom push counts (phase 1).** No column: `idx_push_jobs_custom_request` on
   `split_part(dedupe_key, ':', 2)` where `channel = 'custom'`.
5. **Interventions (phase 2).**
   - `admin_sync_overrides (id bigserial, user_id uuid, device_id uuid, switch text, value bool,
     app_value_before bool, created_at, created_by, released_at null, released_by null)`, unique
     on (`device_id`, `switch`) where `released_at is null`. `switch` is `cloud_sync`,
     `server_push` or `bulletin_push`; `released_by` is `app_change`, `app_report`, `undo`,
     `replaced` or `signed_out`.
   - `student_interventions (id bigserial, user_id uuid FK ON DELETE CASCADE, device_id uuid null,
     action, reason_code, reason, before jsonb, after jsonb, actor, created_at, undone_by bigint
     null FK)`.
   - `admin_audit_log.reason_code text null`; audit retention 365 days to 3 years.
6. **Timeline sources (phase 2, with R1, R3, R15, R18, R20, R21).** `auth_attempts` (user,
   device, stage `login | refresh | credentials`, code, at; a refused refresh of a rotated token is
   `refresh_duplicate` or `refresh_reuse`, R15), `device_sync_applies` (device, at, result, error
   code; `POST /v4/sync/applied`), `push_attempts` (job, device, provider, attempt, result, provider
   code), `device_switch_changes` (device, switch as its `user_devices` column, value, at),
   `user_devices.notification_permission text null` and `notification_permission_at`. Kept 30
   days, push attempts 14. The timeline merges these with `sync_runs`, `push_jobs`,
   `course_changes`, `auth_sessions`, `crash_reports` and `student_interventions` at read time by
   one cursor; no copy table.
7. **Crashes (phase 2).** `crash_reports (id, client_device_id, client_report_id, device_id uuid
   null, user_id uuid null, platform, app_version, app_build, os_version, model, source,
   exception_type, top_frame, signature, frames jsonb, symbolicated bool, occurred_at,
   received_at)`, unique (`client_device_id`, `client_report_id`), indexes on (`occurred_at desc`),
   (`user_id`, `occurred_at desc`) and (`signature`, `occurred_at`), kept 1 year; `symbol_maps (platform, app_version, app_build,
   kind, uploaded_at, path)`.
8. **Home (phase 2).** `home_greetings` (columns as `Greeting`, checks: weekdays 1-7, `date_from
   <= date_to`, family in (apple, android), `min_version` only with a family, weight 1-100,
   `text_zh` varchar(24), `text_en` varchar(48)); `home_settings` (one row: `icon_order text[]` of
   at most 10, `snow boolean`, `updated_at`, `updated_by`); `app_version_icons ((family, app_version) PK, icons
   text[], first_seen_at, last_seen_at)`, upserted at register.
9. **Backup status (phase 2, with Q42's backup change).** `ops.backup_parts (id, kind,
   started_at, finished_at, exit_status, detail jsonb)`, one row per part of a run (runs and
   checks alike), kept 3 years by the script, outside Alembic like `ops.backup_status`;
   `retention_runs (rule_key, ran_at, deleted, keep_days)`, kept 1 year. The retention rules stay
   constants in the cleanup job.

10. **Students activity (phase 1, with the Overview).** `user_activity_5m (bucket timestamptz,
    family text, user_id uuid)`, PK (`bucket`, `family`, `user_id`), kept 1 year (Q30), and
    `active_users_daily (day date, family text, users int)`, PK (`day`, `family`), kept forever;
    written as 2.1 says.

R11, R12 and R24's daily aggregate tables (the phase 2 trend cards) come from
`codex-portal-records-retention.md`; their shapes there stand.

## 5. Tests to add

### 5.1 Backend (pytest, `server/tests` and `portal/tests`)

- Lists (2.4, 2.5, 2.8, 2.10): each filter, each sort both ways, facet counts under the other
  filters, `per_page` capped at 200, an out-of-range page, `q` by student id and name substring and either
  device id; the search text never appears in the access log or an audit row.
- Deregister by `match`: the count is resolved in the transaction; a changed count is 409 and
  deregisters nothing; picked ids deregister only those.
- Overview (2.1): every threshold edge, `no_data`, `stale`, `unknown`; the push light counts only
  accepted and failed. Activity: an account active in two 5-minute buckets counts once in their
  10-minute point; an account on two families counts once overall; repeated requests in one bucket
  write one row; deleted accounts leave `total` from their deletion on; 422 for interval 20. Review
  stats: rates from the decisions of the last 30 days only.
- Versions (2.2): grouping by family and version with F-Droid rows; `null` builds; Watch and Wear OS
  in their family; the daily table is written once per device per Taipei day; R9 counts per route.
- Minimum versions: an option's `blocked` equals the active devices the gate then refuses; a new
  channel in the list needs no other change; 422 without a reason; 409 when the minimum is not
  allowed (not ready and below `safe_from`) and when above `newest_14d`; the gate answers 410 `app_version_retired` on a
  signed-in route for a stored version below the channel's minimum, never on sign-in or register;
  an F-Droid version is judged by the F-Droid minimum only.
- Review inbox (2.6): the inbox groups and counts (pending, removals, held, choices); batch approve
  applies every item in one transaction; a stale version, a failed hard check or a clash approves
  nothing and names the item; reject stores the three fields and requires the note for `other`;
  re-extraction never overwrites an edited change and sets `reextracted_payload`; a deleted change
  brought back waits on `resolve`; every decision appends one row.
- Custom push counts and course change sources (2.11): as listed there, plus the migrations' upgrade
  and downgrade.
- Student page (2.7): every route 404s for a student id in the path; an intervention without a
  reason or code is 422; with both it writes one audit row (no free text) and one
  `student_interventions` row in one transaction, and a failing action writes neither; a sync
  override holds across a sync, is released by an app report or change, never triggers the shared
  cleanup, and undoes once; the push check names each predicate in turn and imports the pipeline's
  functions; a deleted account's receipt has no student id or name; timeline paging returns every
  entry once across sources.
- Crashes: upload rejects a message field, deduplicates by report id, stores `user_id` null when
  unknown; summary counts; symbolication picks the mapping by version and build.
- Logs: a student search writes one audit row without the text; ranges older than one year are
  422; `after` returns only newer lines.
- Audit: the list never returns `detail` or a student id; a deleted account's rows remain with
  `target_exists: false`.
- Home: each 422 and 409 of 2.12; `/v4/app-home` drops the other family, rules above the caller's
  version and disabled rules; register stores `app_icons` per version; every write audited.
- Backup status: each threshold edge; Not set up without an off-site address; `next_at` across
  midnight; a failed run carries its stage and code; no secret, path or host name in the response.
  Cleanup: each rule deletes only rows past its window, a term-counted row stays while its term
  runs, each run writes `retention_runs`.

### 5.2 Apps

- iOS: `app_build` in the sign-in and register bodies; MetricKit payload to upload body (no message
  or reason); the account at crash time survives a sign-out; greeting vectors shared with the
  portal; the 7-day fallback; Default icon applies once per order and never touches another
  choice. Follow the `writing-tests` skill.
- Android (Sam): the register after an update in both flavors; `app_build`; exit info and the
  uncaught handler; the greeting vectors; the alias switch.

### 5.3 Portal

- The portal has no test runner today. Add Vitest for the pure modules the mock already isolates:
  `lib/version.ts` (`compareVersions`, F-Droid after Play), `pages/review/AnnouncementDetail.tsx`
  `batchOf` (labels "Approve 3 and next", "Approve 3 (1 removal) and next", "Next"; held and
  choice items excluded), `pages/home/greeting.ts` (midnight windows, weekday and date on the start
  day, all-day windows, a stable draw spread by weight, older versions and Other language fall back)
  and `IconTab`'s `shownBy`, `components/list-table.tsx` `pageItems`, and `mock/util.ts`
  `listPage` as the reference for the backend's list behaviour.
- Add Playwright with axe-core for every route at 1440 and 375 px in both themes (no horizontal
  scroll, no violations), run against `npm run dev:mock`. The scripts used for the mock's checks
  can seed it.

## 6. Open items and assumptions

### 6.1 Open items

- **Q35.** The off-site machine's connection details come from the owner. Until then the Backup
  page shows off-site as Not set up, the weekly full files exist only as the latest one in R2, and
  `--keep-within 3y` has nowhere to keep them.
- **Q51 fallback.** If two weeks of measured growth exceed the budget, the off-site copy changes
  from "every snapshot, 3 years" to "14 days all, 1 year daily, 3 years weekly".
- **Q15.** When the missing-version rejection switches on, after R9's counts.
- **Home (Sam).** Android's first release that reads the settings, its alias names, and whether
  Wear OS shows a greeting. Whether `/v4/app-home` stays open to anonymous devices (assumed yes,
  like bulletins).
- **Who ends the old daily backup.** Q52 stops it after a real restore from restic passes; who marks
  that restore, and where, is not decided.

### 6.2 Assumptions

Made to complete the mock; each is a default to confirm, not a decision.

- Android's first release that registers again after an update is **4.1.0**, confirmed
  (tigerduck-app-android#822).
- "Refreshed" means: an active device (a signed-in request in the last 7 days) whose stored version
  was written by a sign-in or register in those 7 days. The gate needs **95%** per channel, or a
  minimum at or above `safe_from`.
- The Overview thresholds and stale limits in 2.1 and the Backup thresholds in 2.13 are proposals;
  the requirements ask for written thresholds but give no numbers.
- Overview's backup light reads the restic snapshot job's last success and failure in
  `ops.backup_status` (kind `snapshot`, every 8 hours) until `backup_runs` exists (6.3). The
  table keeps no run history, so "the last two runs failed" shows as the 16 h 30 min limit.
- The diagnostics search of Q40 is the Students list search; there is no separate search endpoint.
- The student page is keyed by internal id (Q63 over Q19's "keyed by student id").
- `q` on Students matches a student id and a name by substring; Logs matches a student
  only by exact id or exact name.
- The review's hard checks are `term`, `class_day`, `rules` (clash) and `contradiction`; other
  checks (labels, weekday, certainty) do not hold an item back from the batch.
- Keeping an edited change or a deleted one records a rejection with `superseded`.
- Maintainers are named by a display name mapped from their Cloudflare Access email; the mock uses
  "Alex" and "Kai". The mapping's home (config or a table) is open.
- Intervention reason codes are five: `student_request`, `support_case`, `bug_investigation`,
  `data_repair`, `test`; each intervention takes the code and a one-line reason.
- The timeline merges its sources at read time.
- Crash tiles compare the last 7 days with the 7 before.
- Home's floors are Apple 4.2.0 and Android 4.1.1; Apple 4.2.0 ships TigerDuck, Naihu and
  TigerDuckChristmas, Android 4.1.1 TigerDuck and Naihu. Text limits 24 and 48 characters; at most
  10 icons. The preview's Other language shows English as a stand-in for the device language.
- Backup sizes follow production's 522 MB database; today's daily backup runs at 03:00 and keeps 30
  files.
- "Delivered" in Q21 is stored and shown as accepted by Apple or Google (Q54).
- Fixture numbers (1,618 students, 1,715 signed-in devices, the version mix) are invented and only
  roughly production's scale.

### 6.3 Requirements that do not work as written

- **Q19 vs Q63.** Q19 keys the student page by student id; Q63 keeps student ids out of URLs. The
  mock follows Q63.
- **Q59 needs a fresh stored version.** The gate reads the version stored at the last register, but
  Android does not register again after an update today (Sam, 2026-11-30), so an updated Android
  device keeps its old version and a minimum would prompt users who already updated. Hence Sam's
  register after
  update and the refresh meter; until then the Play and F-Droid gates cannot be enabled safely.
- **Q54's backup light today.** `deploy/backup/tigerduck-backup.sh` records each kind's last
  success and failure in `ops.backup_status`, which the portal reads for the snapshot job; the
  light shows "no data" where that table or its `snapshot` row is missing.
- **Q63's deleted-account search.** "A deleted account shows its deletion receipt, without the
  student id" means the receipt cannot be found by student id: a search by student id finds no
  deleted account, so the receipt is reachable only from audit rows.
- **Q66 "Active".** Defined as a signed-in request that Taipei day, which `device_active_days`
  records only from the Q42 change on; before it lands the adoption chart and "active" counts have
  no history, and Q14 says it cannot be rebuilt.
- **Q52 vs today's Restore card.** Settled by Q72: host-only restores cover the restic, off-site and
  R2 backups; the portal keeps restoring its own exports, with G1's safety checks.
- **Q21 "delivered"** contradicts Q54's "never delivered"; the columns say Accepted.
- **Q43 vs Q58.** Q43's button approves "the remaining undecided items"; Q58 narrows it to items
  passing the hard checks. The mock follows Q58 and shows the rest as "One at a time".

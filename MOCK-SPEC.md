# Portal redesign mock: spec for the implementing agent

Status: in progress. The owner is settling the requirements for the Status
version detail, inline course changes on Course announcements, and the app's
home greeting and default icon. Until then this spec covers only the parts that
hold whatever is decided: the mock mode and the responsive layout. The paused
drafts are listed at the end.

Branch `mock/portal-redesign` of tigerduck-backend, from `origin/dev` 514e587.

## 1. Mock mode (portal/web)

Runs the portal with no backend, from invented fixtures.

```bash
cd portal/web
npm ci
npm run dev:mock      # http://127.0.0.1:5180/
npm run build:mock    # dist-mock/index.html, opens from a folder (file://)
```

- `vite --mode mock` sets `import.meta.env.MODE` to `"mock"`. `api()` in
  `src/lib/api.ts` then hands every call to `mockApi()` in `src/mock/index.ts`,
  which matches the method and path against each fixture module's routes and
  answers after 150 ms. A path no fixture answers fails with HTTP 404
  "Not in the mock", which the page shows as its load error.
- `src/main.tsx` uses `HashRouter` in mock mode, since a page opened from a
  folder has no server to answer deep paths.
- The mock build inlines its script and stylesheet into `index.html`
  (`inlineBuild` in `vite.config.ts`): Chrome refuses module scripts loaded
  from `file://`. Code splitting is off, and the plugin fills Vite's
  `__VITE_PRELOAD__` placeholder that code splitting would otherwise fill.
- The production build is unchanged: the mock branch is dead code there and
  `dist/` holds no fixture (checked by grepping the bundle).
- Fixtures keep their state in memory: approving, rejecting, adding, editing
  and deleting show until a reload. Numbers come from fixed seeds, so every
  load and screenshot matches.

Fixture coverage today:

| Module | Endpoints |
| --- | --- |
| `src/mock/index.ts` | `/api/env` (env "mock", operator `operator@example.com`), `/api/version` (4.8.0), `/api/status` |
| `src/mock/devices.ts` | `/api/devices` (10,000 devices; `limit`, `offset`, `search`), `POST /api/devices/deregister` |
| `src/mock/status.ts` | `/api/users/stats`, `/api/users`, proposed `/api/users/stats/versions/{family}/{version}` |
| `src/mock/academic.ts` | `/api/academic-calendar`, `/api/course-changes/terms/{term}/courses`, `.../changes` (GET, POST), `/api/course-changes/changes/{id}` (PUT, DELETE), `/api/course-announcements/pending`, `.../terms/{term}/review`, `.../terms/{term}/announcements`, `.../announcements/{id}`, `.../items/{id}/approve`, `.../items/{id}/reject`, `.../announcements/{id}/reextract` |
| `src/mock/home.ts` | proposed `/api/app-home` and its writes (draft, paused) |

Not covered yet, so these pages show their load error in mock mode: Logs,
Announcement, Custom push, Device lists, Deregister, Semester dates,
Moodle sync, Data inspection, Stack, Links, TLS pins, Backup and a user's page.

Fixture data is invented: student ids start with `B990`/`M990` (no real
cohort), names are generic placeholders, devices and counts are made up,
announcements are written for the mock with course codes like `CS1001301`,
and the Moodle links point at `moodle.example.edu`. The release history (Apple
2.1.2 to 4.2.0, Android 1.9.0 to 2.6.1, Wear OS) only looks real and includes
the long tail the owner described: dozens of versions, builds per version,
versions with 1 to 3 devices, an F-Droid suffix and devices that report none.

## 2. Responsive shared layout

The owner: at some window widths and zoom levels the portal stays pinned to
the top left and leaves a blank band on the right.

Cause: `src/components/layout.tsx` capped the page column at 1180px with no
centring, so on a wide window, or a normal window at a low zoom, everything
right of 1180px was empty.

Change (commit 02a962d): the column is `mx-auto w-full max-w-[1440px]`. It
fills the space beside the nav up to 1440px and stays centred beyond that. The
nav already collapses to an icon rail at 1100px and below and to a top bar at
720px and below (`tablet`, `rail` and `phone` variants in `src/index.css`);
that is unchanged. No page needed its own change.

Checked with headless Chromium, light theme, no horizontal page overflow at
any size:

- Widths 375, 768, 1024, 1440 and 1920 on Status and Course announcements,
  plus Status at 1920 in dark.
- Browser zoom 50%, 67%, 80%, 100%, 125%, 150% and 200% on a 1440 by 900
  window, emulated as a viewport of 1440/zoom by 900/zoom CSS pixels at a
  device scale factor equal to the zoom. 200% lands in the phone layout.

Screenshots: `_handoff/screens/portal-mock/layout/`
(`layout-<page>-<width>.png`, `layout-zoom-<percent>-status.png`).

Known, not part of the layout: at 768 wide the Course announcements Review
table is wider than its panel and scrolls inside it; its Posted column and
actions sit past the edge until scrolled.

To implement: keep the one-line change in `layout.tsx`. A test is not
practical in the portal's tooling (no browser tests); check by eye at the
widths above.

## 3. Platform findings for the default app icon (for when item 3 resumes)

From Apple's documentation JSON (developer.apple.com/tutorials/data/documentation/...):

- `UIApplication.setAlternateIconName(_:completionHandler:)`,
  `supportsAlternateIcons` and `alternateIconName` exist on iOS, iPadOS, Mac
  Catalyst, tvOS and visionOS (10.3 and later). watchOS is not listed. Apps
  built with the visionOS SDK cannot change their icon.
- An alternate icon is named in `CFBundleAlternateIcons` (generated from the
  "Alternate App Icon Sets" build setting), so every icon must be inside the
  signed app bundle. The API takes only such a name; there is no API that sets
  a Home Screen icon from an image downloaded at run time.
- The current page does not mention the system alert, but iOS shows one on
  each change; `swift/TigerDuck/App/AppIconSwitch.swift` in the app already
  works around it.
- Native macOS (AppKit): `NSApplication.applicationIconImage` changes the Dock
  tile only while the app runs. `NSWorkspace.setIcon(_:forFile:options:)`
  needs a file the user can write, which an installed app bundle normally is
  not. The app's macOS build already leaves the icon switch out
  (`tools/macos-excluded-sources.txt`).
- Android: the launcher icon comes from `<activity-alias>` entries whose
  `android:icon` is a drawable resource, switched with
  `PackageManager.setComponentEnabledSetting` (`DONT_KILL_APP` keeps the app
  alive). Icons must be resources in the APK. A pinned shortcut
  (`ShortcutManager.requestPinShortcut`) is a separate icon and asks the user
  to confirm, so it cannot replace the app icon.

So a backend-set default can only choose among icons each build already ships;
"sending the image over the network" is not possible on iOS or Android.

## 4. Paused drafts (committed, not finished)

- Commit 892237e: Status "Signed-in devices by app version" redrawn per app
  (Apple, Android), one row per minor release that opens into its versions,
  stacked by platform with each segment at least 3px wide, and a version
  detail dialog (platforms, builds, system versions, models, last seen,
  switches). Mock-only violet pills name the API fields the detail would need.
- `src/mock/home.ts` and the `Greeting`/`AppHome` types: fixtures for a home
  settings page that is not built.
- `source_announcement_id` on `Change` and in the course-changes fixtures: for
  listing an announcement's changes on its detail, not used by any page yet.

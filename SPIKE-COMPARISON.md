# Portal UI framework spike: shadcn blocks or react-admin

Decides PORTAL-REQUIREMENTS.md Q12. Both variants were built from `mock/portal-redesign` at
27c5d29 on the same mock fixtures, with the same three screens. Behaviour and structure were the
goal, not pixel polish.

| | Variant A | Variant B |
| --- | --- | --- |
| Stack | shadcn sidebar and dashboard-01 blocks, shadcn chart (Recharts 3.8), TanStack Table 9.3.1, TanStack Virtual 3.14.30, on the portal's Radix components | ra-core 5.15.7 with marmelab's shadcn-admin-kit (its `admin` registry block), shadcn chart |
| Branch, head | `spike/shadcn-blocks`, a8add66 | `spike/react-admin`, 769734a |
| Worktree | `TigerDuck-worktrees/portal-spike-shadcn` | `TigerDuck-worktrees/portal-spike-ra` |
| Running at | http://127.0.0.1:5181/ | http://127.0.0.1:5182/ |

Start each with `npm run dev:spike` in its `portal/web`. Today's portal in mock mode stays at
http://127.0.0.1:5180/.

## Recommendation: Variant A

Take shadcn blocks with TanStack Table v9 and TanStack Virtual, on the portal's own Radix
components. Reasons, most important first:

1. **The screens this portal needs are workflows, not CRUD lists.** The requirements centre on the
   review inbox, the student page with its timeline, the "would this push go out" check and the
   interventions with a reason and before/after values (Q5, Q7, Q8, Q9, Q18, Q19). ra-core is built
   around resources with list, edit and show pages. On the inbox, the screen that matters most, B's
   worker used ra-core only as plumbing and wrote the screen much as A did. Its record model also
   got in the way: an inbox row and a detail are two shapes of one resource, and ra's cache seeded
   the detail from list rows that had no items, which crashed the detail. The fix was a second
   resource name. Only Devices-style lists gain from ra, and the portal has few of them.
2. **10,000 rows.** A renders all 10,000 devices in one virtualised grid with 29 rows in the DOM.
   A jump through the list took about 35 ms per step. The kit's DataTable cannot virtualise, so B
   pages instead: 50 rows per page by default, 140-180 ms per sort or page change in the dev build,
   and 270-355 ms with a 92 ms long task at 250 rows.
3. **Accessibility out of the box.** axe-core (WCAG 2.0 and 2.1, A and AA) finds nothing on any of
   A's three screens. B fails on the kit's own parts:
   - 51 unnamed row checkboxes on Devices
   - unnamed refresh and table buttons (critical)
   - 3 contrast failures
   - a list whose markup is invalid, and no h1 on Devices

   B's worker also found that the kit's fields point `aria-describedby` at ids that do not exist.
4. **One component system instead of two.** B installs shadcn's Base UI primitives next to the
   portal's Radix ones:
   - 13 primitives exist twice; Base UI composes with a `render` prop where Radix uses `asChild`.
   - There are three class-merge helpers.
   - Two theme stores (ra's `RaStore.theme` and the portal's `tigerduck.portal.theme`) give a wrong
     first paint when they differ.
   - The kit's toaster replaces the portal's for the old pages too.
   - The production `<Admin>` sends the hostname to marmelab's telemetry unless `disableTelemetry`
     is set.

   A stays on Radix. Its friction was with the shadcn CLI, not at run time (see below).
5. **Size.** Over today's portal, A adds 133 kB gzip of JavaScript and B adds 265 kB, about twice
   as much. B adds 2.6 times as much CSS, because Tailwind scans every kit file, used or not. B also
   leaves 15,852 lines of kit code in the repository that the team then owns, against A's 2,324.

What B does better, and what A must therefore build itself:
- On Devices, B got sort, filter and page in the URL, the "Add filter" menu, the columns menu, the
  bulk actions toolbar and "select all that match" almost for free once the data provider existed.
  B's hand-written code is about 30% smaller overall (1,450 against 2,050 non-blank lines), and most
  of the saving is on Devices.
- A wrote that state itself and did not yet put sort and filters in the URL.
- A also owns the keyboard and screen-reader behaviour of its virtualised grid: roving focus, row
  count, keeping the focused row rendered.
- A shared table component written once covers every later list, so the gap does not repeat per
  page.

## Measurements

The production build is `npm run build`, measured with `gzip -9`. Both spikes still bundle every
existing page, since their shells host the old pages, so compare the growth over the baseline. Line
counts are non-blank lines under `portal/web/src/spike/`. A's wiring is in `main.tsx` and
`App.tsx`; B's is in `main.tsx`.

| | Today's portal | A | B |
| --- | --- | --- | --- |
| JS gzip | 240.6 kB | 373.9 kB (+133.3) | 505.3 kB (+264.8) |
| CSS gzip | 14.5 kB | 20.2 kB (+5.7) | 29.8 kB (+15.2) |
| JS raw | 861 kB | 1,283 kB | 1,664 kB |
| Hand-written lines, three screens | | 2,050 in 16 files | 1,450 in 12 files |
| Generated or vendored lines kept | | 2,324 (3,872 added, dashboard-01 demo files then deleted) | 15,852 (87 kit files, 29 Base UI primitives, chart) |
| Devices at 10,000 rows | | virtualised, 29 rows in the DOM | paged, 50 per page |
| axe-core violations (Overview, Devices, review) | 1 serious on each page checked (Devices, Course announcements) | 0, 0, 0 | 1 critical; 57 nodes in 4 rules; 1 critical |
| Page sideways overflow at 375 px | | none (after a8add66, see below) | none |

Where the hand-written lines went:

- A: shell 228; Overview 159; Devices 572 (columns 191, grid 152, page 229); review 1,017 (detail
  211, list 65, change form 173, change row 168, model 128, reject form 85, page 187).
- B: shell, layout and app 314; data provider 165; Overview 120; Devices 145; review 678 (detail
  338, inbox 158, change form 119, reject form 38, reasons 25); CSS and type shims 28.

## What each framework gave and what was written

**Shell**

- A:
  - *Free:* the shadcn sidebar gave the icon rail (Cmd/Ctrl+B, remembered in a cookie), the
    drawer under 768 px, rail tooltips and menu badges.
  - *Not usable as-is:* dashboard-01 is a demo (Acme branding, tabler icons, fake data). Only its
    layout and its chart's range toggle were kept.
  - *Written:* the nav groups with the pending badge and the Grafana link, closing the drawer on
    navigation, the header (title, env badge, version, theme), a `<nav>` landmark (the sidebar
    renders plain divs), and a wrapper that hosts the old pages.
- B:
  - *Free:* the kit gave the sidebar, drawer, rail, theme menu, refresh and error boundary.
  - *Written:* its own sidebar, because the kit's is a flat list hard-coded to "Acme Inc."; an i18n
    override so "Dashboard" reads "Overview"; and a fix for the rail, where group labels covered the
    item above and swallowed its clicks.
  - *Still broken:*
    - the collapse state is written to a cookie that is never read;
    - the rail hides the pending badge;
    - the kit hides theme and refresh below 640 px.

**Devices**

- A:
  - *Free from TanStack Table v9:* multi-column sorting, faceted filter menus with counts, global
    search, column visibility, and selection including "all that match".
  - *Written:* the virtualised `role=grid` and its keyboard model, the masked student id and name,
    the toolbar, and the deregister confirm step.
  - *Behaviour:* a new search or filter clears the selection, so a deregister never reaches rows the
    filter hides.
  - *Not done:* column resizing and sort and filters in the URL.
- B:
  - *Free:* `List`, `DataTable`, URL-synced sort, filter and page, filters, the columns menu, the bulk
    toolbar, "select all that match" and `Confirm`.
  - *Written:* the data provider, the app version choices and a deregister button.
  - *Why a custom deregister:* the kit's bulk delete is undoable with no confirm, and ra replaces its
    message with "N elements deleted".

**Review inbox**

- Both workers wrote nearly all of it themselves: grouping review items into announcements, the
  split list and detail, inline edit, add, reject with the fixed reasons, Done and keyboard moves.
- A:
  - *Free from shadcn:* `Field` (labels, `role=alert` errors), ToggleGroup for periods and Kbd hints.
  - *Reused from the portal:* `statusOf`, `markRuns`, `STATE_PILL`, `KindPills`, `ChangeDetail`,
    `CheckPills`, `DetailCell`, `changeError` and the portal's query keys. The Course changes page
    therefore shows edits made in the inbox.
  - *Extras:* the open announcement, view, page and search are kept in the URL.
- B:
  - *Free:* `ListBase` URL state, and the `Form` with text, select and date inputs.
  - *Written:* a checkbox input (the kit has only a switch).
- *Both, not done:* single-day changes only (no fixture has a range item); no Q24 "edited by you"
  side by side; exam and make-up items read-only.

Both workers checked in the browser:
- a pending add saved with `item_id` (POST) and a pending replace (PUT);
- PUT and DELETE on an approved item;
- a 409 clash shown at the form that caused it;
- the note required for "other";
- Done moving to the next announcement.

## Where the API shape fought back

These apply to whichever variant is chosen and are worth fixing in the backend during phase 1.

- **Devices:** `/api/devices` takes only `limit` (at most 10,000), `offset` and `search`, in a fixed
  `updated_at desc` order. Both variants load all 10,000 once and sort and filter in the browser,
  then reload all of them after a deregister. Past 10,000 devices this breaks; server-side sort,
  filter and cursor paging would fix it.
- **Review endpoint:** it returns pending items, not announcements, so both group them in the
  browser.
  - An announcement drops out once its last item is decided.
  - Course codes come from the items, not the announcement.
  - A review endpoint that returns announcements with their items would remove that code.
- **All-announcements list:** paged by the server at a fixed 10 with no sort. B had to hide ra's
  sort and read the total from `counts[extraction]`.
- **Reject:** it has one free `reason` string, so the reason code, note and "handled on Course
  changes" flag (Q22, Q23) were folded into it, as JSON in A and as `code +handled: note` in B.
  The backend needs real fields.
- **No bulk approve:** Done sends one approve per pending item, in order, and stops on the first
  failure.
- **Hand-added changes** are only findable by joining `/changes` on `source_announcement_id`.
- **B only:**
  - ra's `getList`, `getOne` and `deleteMany` contracts needed adapters: deregister returns
    `{ deleted }`, not the ids; and one resource has two shapes.
  - Every mutation ends in a refetch of everything.
  - ra logs every failed call to the console in development.

## Compatibility with React 19, Tailwind v4, Vite 8 and TypeScript 7

Neither variant broke at run time.

- A:
  - The shadcn CLI 4.23.1 has no "skip existing files" mode. It overwrote 11 portal primitives and
    `src/components/data-table.tsx`, which had to be restored by hand.
  - It imports `cn` from the npm package `cn` instead of the `utils` alias.
  - New components import the unified `radix-ui` package next to the portal's `@radix-ui/react-*`.
  - It did not add `tw-animate-css`, so the sheet and dialog have no animation.
  - The chart registry pins Recharts 3.8.0.
  - dashboard-01 pulled in next-themes, zod, dnd-kit and tabler icons. They are unused and out of the
    bundle but still in package.json.
  - The portal's `--destructive` and `--muted-foreground` tokens are lighter than shadcn's, so the
    generated error and destructive styles fail contrast until they use the portal's tokens.
- B:
  - TypeScript 7 no longer loads Node types by default, so the kit's `process.env.NODE_ENV` needed a
    two-line declaration.
  - The CLI wrote no CSS: `shadcn/tailwind.css` and `tw-animate-css` had to be added.
  - react-dropzone came in at 20, while the kit's own repo uses 14.
  - `<Admin>` runs inside the portal's router, which the mock build needs as a hash router. Because
    that router is not a data router, ra's unsaved-changes warning cannot work.
  - Adding a filter logs a React setState-during-render warning from the kit.
  - The portal's HSL-triplet tokens make some kit variants (secondary hover, sonner, the outline
    sidebar) produce invalid colours.

## Keyboard and screen reader

- A:
  - *Devices grid:* one Tab stop with roving focus, which bends the ARIA grid pattern (focus sits on
    rows, not cells).
    - Arrow keys, PageUp and PageDown, Home and End move; Space selects.
    - It carries `aria-rowcount` 10001, `aria-rowindex`, `aria-sort` and `aria-selected`.
    - The focused row stays rendered while rows recycle.
    - A polite live region gives "1,600 of 10,000 devices, 12 selected".
  - *Inbox:* the list is a listbox with roving focus.
    - j and k work outside fields; Done is on Ctrl or Cmd+Enter (`aria-keyshortcuts`).
    - Moving announces "subject, n of m".
    - Forms carry `aria-invalid` and `aria-describedby`; Escape cancels.
  - *Gaps:*
    - the Done hint shows the Mac symbol on every platform;
    - the drawer keeps shadcn's generic name "Sidebar";
    - focus falls to the body after deleting a hand-added change.
- B:
  - *Works:* focus order runs sidebar, header, content, with visible rings. Inputs are labelled,
    selections carry `aria-current`, the list has roving focus, Done is in the tab order, and errors
    use `role=alert`.
  - *Gaps:*
    - the unnamed checkboxes and buttons above;
    - no skip link;
    - the chart takes focus with no ring;
    - nothing announces a change of list or selection.
- Neither variant had a real VoiceOver or NVDA pass, and neither was tried in Firefox or Safari.

## At 375 px and 1440 px

- **Both:**
  - At 1440 the sidebar collapses to an icon rail, the inbox shows two columns and the Devices table
    fits.
  - At 375 the sidebar is a drawer that closes on navigation, and the inbox shows the list or the
    detail with a way back.
- **A at 375:** Devices scrolls in both directions inside its own box, and Overview cards stack.
  - My check found the whole page scrolling 284 px sideways into a blank band, which is the owner's
    complaint about today's portal. The cause: the screen-reader labels in the sideways-scrolling
    filter row escaped it because the row was not a positioned container.
  - Fixed in a8add66 with `relative` on that row. It is worth a rule for the real build: a
    sideways-scrolling container holding `sr-only` text must be positioned.
- **B at 375:** the Devices table scrolls sideways inside its card, and the theme toggle moves to the
  drawer footer.

## If Variant A is chosen

- **Clean up after the CLI:**
  - remove next-themes, zod, dnd-kit and tabler icons;
  - add `tw-animate-css`;
  - settle on one Radix import style and one `cn`;
  - add the missing primitive shapes (`CardAction`, the `size` on `SelectTrigger`, the `variant` on
    `DropdownMenuItem`) to the portal's own components instead of letting the CLI replace them.
- **Build once and share:** extract the Devices grid into a shared table component with sort and
  filters in the URL (B's strongest point).
- **Tokens:** move the portal's danger and muted tokens to values that pass AA, so generated styles
  pass contrast.
- **Before release:** a real VoiceOver pass on the grid and the inbox.

## Assumptions made in both spikes

- "Done" approves every item still pending as it stands, then moves on.
- The reject note and flag go into the one `reason` string until the API has fields.
- Grafana's address is a placeholder.
- Student search, Home greeting and App icon are placeholders. The other entries render the
  existing pages inside the new shell.

## Screenshots

All in `/Users/xinshoutw/IdeaProjects/TigerDuck-worktrees/_handoff/screens/portal-mock/spike/`:

- `a-*.png` and `b-*.png`: the same three screens (`overview`, `devices`, `review`) at 1440 and
  375 wide, and at 1440 in dark, taken by the same script on the running servers.
- `a-worker-*.png` and `b-worker-*.png`: the workers' shots of interactions, such as the selection
  and the deregister confirm, inline edit, a 409 clash, reject, Done, the drawer and the collapsed
  rail.

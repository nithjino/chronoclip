# Chronoclip UI redesign — Studio + Workbench

**Design selected and implemented.** See the notes at the end for choices made outside the screenshots.

Open **Create** by default. Use Workbench’s collapsible camera sidebar on the left, Studio’s frame comparison and timeline in the center, and export settings on the right. Give **Exports** and **Daily Automations** their own views. Keep active work visible across all three.

## Visual references

**[Studio + Workbench](docs/redesign/studio-workbench.png) is the primary reference** for Create and the visual style across the application. The screenshot shows Exact range with both frames loaded and one export running.

![Studio + Workbench with the camera sidebar open, split comparison, timeline, export settings and progress strip](docs/redesign/studio-workbench.png)

Use the earlier mockups below for workflow and layout details only. Apply Studio’s typography, orange accents, navigation and progress treatment throughout. The [original Create mockup](docs/redesign/create.png) is retained for history and has been superseded.

| Supporting mockup | What to keep |
| --- | --- |
| [Exports](docs/redesign/exports.png) | Filtered history beside a large inline player, row actions and file details |
| [Daily Automations](docs/redesign/daily.png) | Existing automations beside an independent creation form, with recovery actions beside errors |
| [Phones](docs/redesign/phones.png) | Compact camera picker, bottom navigation and progress at 402 × 874 CSS pixels. Use the Studio comparison viewer on Create. |

The desktop references use a 1440 × 900 CSS viewport. Compare at the viewport size, allowing for higher resolution PNGs. All imagery and data are fictional. Keep these files in documentation only. The [screenshot guidelines](docs/screenshots/README.md) apply to future captures.

## Implementation boundaries

- Keep FastAPI, server-rendered Jinja, htmx, plain JavaScript and local CSS. Reuse the existing authentication, origin checks, content security policy, local assets and filesystem state. No new build step or data migration.
- Preserve multi-camera exports, existing filenames, collision handling, validation, retries, retention, quota enforcement and Daily Automation behavior. Keep existing MP4 links working.
- Use [PRODUCT.md](PRODUCT.md) and [CONTEXT.md](CONTEXT.md) for product behavior and terminology. Studio + Workbench replaces the amber palette and dashboard layout in [DESIGN.md](DESIGN.md). Update that document when the new UI ships.
- Treat the choices below for behavior outside the screenshots as implementation proposals. Keep each phase usable and tested before starting the next.

## 1. Establish the shared layout and navigation

**Files** — `chronoclip/templates/index.html`, `templates/partials/` under `chronoclip/`, `chronoclip/static/app.css`, `chronoclip/static/app.js`, `chronoclip/web.py`.

- [x] Extract Create, Exports and Daily Automations into separate Jinja partials. Start by moving the existing controls into these views. Use `/#create`, `/#exports` and `/#automations` with normal links, browser history, a default of Create and an accessible current-view indicator.
- [x] Keep one page shell, one event stream, notifications, server details, connection and disk warnings, account controls and logout. Preserve drafts when switching views. Pause playback when leaving Exports. Avoid polling hidden lists.
- [x] Use Geist for interface text, locally hosted IBM Plex Mono for timecodes and transfer figures, and local Lucide icons. Include the font license. Recreate Studio’s two bars and play triangle in SVG. Carry the identity through login and the favicon. Retain the project independence disclaimer.
- [x] Use canvas `#0a0a0b`, sidebar `#161618`, panels `#19191b`, controls `#242427`, dividers `#313134`, text `#f1f1f2` and muted text `#a3a3a9`. Use orange `#ff7647` for the active tab, selections, time handles, progress and primary action. Use dark text on orange and pair status colors with labels.
- [x] At 1440 × 900 CSS pixels, match the 62 px header and 64 px bottom activity strip. On Create, allocate 254 px to cameras and 342 px to export settings. Center a 16:9 viewer in the remaining space with 24 px side padding. Let the viewer expand when the sidebar closes. Keep the camera list independently scrollable.
- [x] As space narrows, collapse the sidebar first. On phones, open cameras from a compact picker and stack the viewer, timeline and settings above compact progress and bottom navigation. Allow vertical scrolling, safe-area padding and touch targets of at least 44 px. Keep fixed controls clear of content and focus.

**Check** — Reload each link, use Back and Forward, switch views mid-edit and sign out. Confirm that the correct heading, focus and form values survive navigation.

## 2. Make active exports visible everywhere

**Files** — `chronoclip/web.py`, `chronoclip/web_state.py`, `partials/jobs.html`, `partials/status.html`, `app.js`.

- [x] Render a lightweight activity partial from queued and running Export Jobs. Update it and the Exports count together using the existing `/api/events` state signal and a polling fallback. Coalesce updates. Avoid scanning Older Exports on progress events.
- [x] Show camera, range, speed, bytes, transfer rate and progress when known. Use indeterminate progress for unknown totals. Identify rate-limited jobs explicitly. For multiple jobs show a running job, the remaining count and a link to the full queue. Collapse when idle and announce completion or failure.
- [x] Separate cancellation from deletion. The current `cancel_or_remove_job` deletes terminal jobs. Add a cancel-only action that leaves a newly completed MP4 intact, even when the displayed job state is stale. Require explicit confirmation for permanent deletion.
- [x] Show export directory usage against the configured quota separately from host disk space. Reuse the server's usage calculation off the event loop on a slow refresh. Show an unavailable state on measurement failure. Keep server capacity checks authoritative.

**Check** — Exercise simultaneous jobs, reconnects, unknown sizes, a full queue and a full quota. Test a job finishing between rendering Cancel and receiving the request. Its file and history entry must survive.

## 3. Build the Studio + Workbench Create view

**Files** — Create partial, `partials/cameras.html`, `app.js`, `app.css`, range helpers in `chronoclip/web.py`.

### Camera sidebar

- [x] Show the selection count, Select all, Clear and Refresh above thumbnail rows with camera name, model and checkbox. Anchor export storage usage at the bottom. Keep camera selection in one place. Preserve valid selections after refresh.
- [x] Provide an accessible collapse button next to Cameras and a reopen button in the viewer toolbar. Preserve the selected cameras, preview camera, comparison position and draft settings when toggling. Changing the preview camera in the toolbar must leave the export selection intact.

### Comparison viewer and timeline

- [x] Place the camera selector, **Start / Compare / End**, Refresh frames and Expand above one viewer. In Compare, align both frames at the same scale and crop. Show the start on the left and end on the right, with IN and OUT timestamps in the upper corners. Start and End each show the corresponding frame at full width.
- [x] Start the white vertical divider at 50%. Drag or swipe across the image to reveal either frame. Support arrow keys on a labeled slider and a reset to center. Moving the divider only changes the visible portions of the two images. It must never change export times or fetch new frames. Support Escape to exit the expanded view.
- [x] Load visible camera thumbnails lazily with bounded concurrency. Reuse the existing thumbnail endpoint, explicit Load frames action, in-memory caching, debouncing and request cancellation. Discard stale responses and release old image URLs. Label live fallbacks clearly. If either historical frame is missing, explain which one, keep the available frame viewable and allow export without comparison.
- [x] Below the viewer, show the date, selected duration and time ruler with orange handles and time labels. Synchronize both handles with the start and end fields. Support pointer, touch and keyboard input. Keep direct entry available for precision, overnight and multi-day ranges. Hide the ruler for spans it cannot represent accurately. Never clamp a valid range to the displayed day.

### Export settings

- [x] Keep yesterday, Full day and 600× as defaults. Full day uses one date and server-local midnight boundaries. Exact range exposes start and end dates and times. Show the server timezone, then playback speeds. Anchor estimated length, camera or MP4 count and Start export at the bottom of the settings panel.
- [x] Derive elapsed seconds from the server's parsed boundaries converted to UTC. Return a small range summary on committed changes, including validation errors. Divide elapsed seconds by the selected speed multiplier for the estimated length per MP4. Use the speed multiplier rather than Protect's FPS parameter. Update the `HH:MM:SS` estimate immediately on speed changes.
- [x] Submit the existing export fields to `/actions/export`. Show how many MP4s will be created, prevent duplicate submissions and retain the draft on errors. Keep Start export reachable without scrolling at the reference desktop size.

**Check** — Select two cameras and switch the preview between them. Move the divider, toggle the sidebar and switch among all three preview modes. Verify that the selection and export times stay unchanged. At 600×, 07:00–19:00 estimates `00:01:12` per camera. Verify 1×, overnight ranges, 23- and 25-hour days, different browser and server timezones, unavailable frames, no cameras and a long camera list.

## 4. Turn Exports into a playback library

**Files** — Exports partial, `partials/jobs.html`, `chronoclip/web.py`, `app.js`.

- [x] Put the active queue above history on phones. On desktop, let the activity strip open the queue. Keep all running and queued jobs reachable regardless of history filters.
- [x] Filter recent jobs by camera ID, recording date in server time and status. Include jobs overlapping the selected day. Keep newest first, distinguish Daily Automation jobs and provide clear filters, empty and no-match states.
- [x] Keep one native video player outside the refreshed list. Select by stable job ID or older filename. Preserve playback position, selection, filters and scroll during updates. Stop and clear the player when its file disappears. Use a neutral placeholder when a representative frame is unavailable. Avoid requesting a Protect frame for every history row.
- [x] Offer Retry for failed or cancelled jobs and Play, Save MP4 and confirmed Delete for completed files. Preserve file details and the existing `/exports/{job_id}` and `/files/{name}` routes with their `/play` variants. Keep Older Exports separate because only filename, size and modified time are available.

**Check** — Play and seek while another job progresses. Test retry, deletion during playback, missing files, older files, an empty library and restored history after restart.

## 5. Give Daily Automations an independent workflow

**Files** — Daily Automations partial, `partials/automations.html`, `partials/automation_edit.html`, `chronoclip/web.py`, `app.js`.

- [x] Separate the creation form from Create. Scope camera selection, validation and speed controls to their own form. Show expected MP4 count and approximate length per ordinary 24-hour day. Stack the list and form on phones with a direct link to the form.
- [x] Show cameras, speed, last Processed Day, stored timezone, next run or retry, and specific errors. Use the automation's captured timezone for its next midnight. Prioritize paused items. Show Stop, Start, Resume, Edit and Remove only where valid, including a pending removal state.
- [x] Preserve offline cameras and progress on edit. Explain that camera changes apply from the next exported day and speed is fixed after creation. Confirm removal and clarify that existing MP4s remain. Keep forms outside refreshed lists.

**Check** — Create a two-camera automation, edit it during a refresh, stop, restart, recover from a quota pause and remove it. Verify catch-up, retained MP4s and unchanged Processed Day semantics.

## 6. Verify and document the release

- [x] Extend [web tests](tests/test_web.py) with the existing fake camera, thumbnail and exporter dependencies. Cover new partials, range calculations, cancellation races, file access, session expiry and actionable errors. Retain the existing job and automation regression suites.
- [x] Run `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` and `uv run pytest -q`.
- [x] Reproduce the [Studio + Workbench reference](docs/redesign/studio-workbench.png) at 1440 × 900 with the sidebar open. Check the collapsed layout separately. Test dragging the comparison divider and timeline handles independently with mouse, touch and keyboard. Confirm that moving the divider generates no thumbnail requests.
- [x] Exercise the complete workflow in a browser with fictional data and a playable test MP4. Check 402 × 874, 1280 × 720, tablet widths, 320 px phones and 200% zoom. Verify keyboard-only operation, focus restoration, readable status labels, reduced motion and no horizontal overflow.
- [x] Confirm that idle views make no repeated thumbnail requests, progress refreshes leave video and drafts intact, and all assets load locally. Check the packaged application includes the new templates and assets.
- [x] Update [README.md](README.md), [DESIGN.md](DESIGN.md) and the documentation screenshots to show the implemented UI. Keep the original mockups in [docs/redesign/](docs/redesign/) for comparison.

## Implementation notes

- The stack is unchanged: FastAPI, Jinja, htmx 2 and hand-written CSS and JavaScript. IBM Plex Mono is self-hosted next to Geist.
- New server routes: `GET /api/range` (elapsed seconds between the server-parsed boundaries, or the validation error), `GET /partials/activity` (active jobs, the Exports count and the queue in one response), `GET /partials/storage` (export folder usage against the quota), and `POST /actions/jobs/{job_id}/cancel`. `DELETE /actions/jobs/{job_id}` now only deletes finished, failed or cancelled jobs and returns 409 for active ones.
- `/api/events` sends `state` when lists or statuses change and `progress` when only byte counts move. Progress refreshes the activity strip at most once a second and never reloads history or scans Older Exports.
- History rows use a neutral placeholder instead of a Protect frame. On desktop, Save MP4 and Delete for a ready export are in the player; failed and cancelled rows keep Retry and Delete. Older Exports are deleted from the player too.
- Time fields are native inputs, so they show 12- or 24-hour time according to the browser's locale.
- `.impeccable/design.json` is regenerated from the new DESIGN.md.
- Success notifications clear after six seconds so they never keep covering controls; errors stay until dismissed.

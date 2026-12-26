# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Any UniFi Protect owner who self-hosts Chronoclip from GitHub: someone comfortable with `.env` files and Docker, who may run several cameras and arrives with no context beyond the README. Design for that stranger first. The author's own setup (one camera, one Daily Automation at 600x, Docker web) is one real case among theirs, not the target.

The dashboard is used mostly in desktop sessions: choosing cameras, setting a time range, checking start and end thumbnails, watching export progress, and managing Daily Automations. Phones are supported but secondary.

## Product Purpose

Chronoclip turns recorded UniFi Protect footage into MP4 timelapses from a local web dashboard. It covers exact ranges, full local calendar days, and Daily Automations that export every completed day. Success means the export finishes, the file is valid, and nothing is silently lost: downloads stream to a `.part` file, existing files are never overwritten, and an interrupted day is simply run again.

## Positioning

A small, local, self-hosted exporter built on Protect's own export and thumbnail endpoints. It runs on the owner's LAN, keeps state on the filesystem, and needs no cloud account. Throughput is limited by Protect, not by Chronoclip.

## Operating Context

- Runs as the `chronoclip` Docker container or `./start-web.sh`, reached at a LAN address, behind a VPN, or behind an HTTPS reverse proxy. Never exposed directly to the internet.
- Optional web login (`TIMELAPSE_WEB_USERNAME` / `TIMELAPSE_WEB_PASSWORD`) with week-long sessions.
- Needs a Protect Integration API token (camera list, live snapshot fallback) and a dedicated local Protect user (exports, historical thumbnails).
- Exports, job history, and Daily Automations live in `./data`. A storage quota pauses automations; optional retention deletes old MP4s.
- Protect rate-limits logins (HTTP 429), so the app retries and limits concurrency itself.

## Capabilities and Constraints

- Web: camera picker with refresh, Full day or Exact range, speeds from 1x to 600x, start and end thumbnail previews, a job queue with progress, retry, cancel and notifications, in-browser playback, Older Exports, Daily Automations for full days or set hours (start, stop, resume, edit), Long-Term Timelapses, Keep, optional compression, webhook alerts, and a server information dialog.
- Stack: FastAPI with Jinja templates, htmx, and one hand-written `app.css` and `app.js`. ffmpeg encodes video. No frontend build step.
- Terms from `CONTEXT.md`: **Daily Automation**, **Export Job**, **Export Artifact**, **Processed Day**. Avoid "schedule", "download" or "output file" for these.
- The owner wants a simple codebase (see `docs/adr/0002-web-and-cli-with-filesystem-state.md` and `docs/adr/0003-web-only.md`). New UI should not add a build pipeline or framework without a strong reason.

## Brand Commitments

- Independent project, not affiliated with or endorsed by Ubiquiti. Never borrow UniFi or Ubiquiti branding, logos or visual identity, and keep the disclaimer.
- The name "Chronoclip" is chosen. The "UniFi Protect exporter" tagline and the corner-bracket mark are in use but are not fixed.

## Evidence on Hand

- README screenshots: `docs/screenshots/web-dashboard.jpg`, `docs/screenshots/web-login.jpg`.
- Fictional camera frame for previews: `docs/screenshots/assets/demo-front-door-thumbnail.png`. Per `docs/screenshots/README.md`, documentation captures use fictional connection details, camera names, paths and feeds only.
- No users, testimonials, metrics or press exist beyond the author's own deployment. Do not invent them.

## Product Principles

1. The export is the product: state, progress and failure for every Export Job must be plain without digging.
2. Never lose or overwrite footage, and say clearly when something is paused, refused or deleted.
3. A newcomer should get from a configured `.env` to a first export without reading more docs.
4. Keep it small: every screen and control earns its place against the simplification goal.

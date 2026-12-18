# Chronoclip

Turn recorded UniFi Protect footage into MP4 timelapses from a web page on your own network.

![Chronoclip web dashboard](docs/screenshots/web-dashboard.jpg)

Pick one or more cameras and a day or an exact time range, choose a speed, and Chronoclip asks Protect to build the video and saves it to disk. A full day at 600x becomes a 2 minute 24 second video. A Daily Automation does this every night for the day that just ended.

Chronoclip runs on your LAN, keeps its state in plain files, and needs no cloud account.

> Independent project. Not affiliated with or endorsed by Ubiquiti Inc.

## What it does

- Exports a full local calendar day or an exact start and end time.
- Exports several cameras in one go, with progress, cancel, retry and notifications.
- Shows the first and last frame side by side before you export, so you can check the range.
- Offers five speeds: 1x, 60x, 120x, 300x and 600x. The page shows how long each video will be before you start.
- Plays finished videos in the browser and lists older ones with filters.
- Runs Daily Automations that export each finished day. If the server was off, an automation catches up on the days it missed while Protect still has the footage.
- Never overwrites a file. Each download goes to a `.part` file and gets its real name only when it finishes, so a cancelled export leaves nothing half-written behind.

## What you need

- Docker, or Python 3.11 or newer with [uv](https://docs.astral.sh/uv/).
- A UniFi Protect console that the Chronoclip server can reach.
- A Protect Integration API token.
- A local Protect user made for Chronoclip.

### Protect access

Chronoclip signs in to Protect two ways, because Protect splits the work between them. The Integration API token lists cameras and grabs live snapshots. The local user downloads recordings and past thumbnails.

Create a local user in Protect. Do not use your owner account or a UI.com single sign-on account. Give that user access to each camera you want, plus these permissions:

| Permission | Chronoclip uses it for |
| --- | --- |
| Livestream | Thumbnails from the past |
| Playback | Recorded footage |
| Playback Download | MP4 exports |

## Setup

Get the code and make a settings file:

```bash
git clone https://github.com/nithjino/chronoclip.git
cd chronoclip
cp .env.example .env
```

Put your Protect details in `.env`:

```dotenv
UNIFI_PROTECT_URL=https://protect.local/proxy/protect/integration/v1
UNIFI_PROTECT_TOKEN=your-integration-api-token
UNIFI_PROTECT_USERNAME=chronoclip-user
UNIFI_PROTECT_PASSWORD=your-local-user-password
UNIFI_PROTECT_VERIFY_SSL=true
```

Set your time zone, a login password, and every hostname or IP address you will type into the browser to reach Chronoclip. Leave the port out of the address list:

```dotenv
TZ=America/New_York
TIMELAPSE_WEB_TRUSTED_HOSTS=timelapse-server.local,192.168.2.17
TIMELAPSE_WEB_USERNAME=timelapse
TIMELAPSE_WEB_PASSWORD=a-long-random-password
```

Without `TZ`, days start and end at midnight UTC.

### Run with Docker

```bash
mkdir -p data
docker compose up --build -d
```

Open `http://<server-address>:8000` and sign in.

![Chronoclip web login](docs/screenshots/web-login.jpg)

Videos, job history and Daily Automations are saved in `./data`. After you change `.env`, recreate the container so it picks up the change:

```bash
docker compose up -d --force-recreate chronoclip
```

### Run without Docker

```bash
./start-web.sh
```

Open `http://127.0.0.1:8000`. This only listens on the computer it runs on. To reach it from other devices, set `TIMELAPSE_WEB_HOST=0.0.0.0` and a `TIMELAPSE_WEB_PASSWORD`.

### Keep it off the internet

Run Chronoclip on a trusted home network, behind a VPN, or behind an HTTPS reverse proxy. Do not open its port to the internet. Behind an HTTPS proxy, also set `TIMELAPSE_WEB_COOKIE_SECURE=true`.

## Using it

1. Under **Create**, choose cameras, then a day or an exact range, then a speed.
2. Select **Load frames** to see the first and last frame.
3. Select **Start export**. Progress shows on every page.
4. Watch finished videos under **Exports**.
5. To export every day automatically, set one up under **Daily Automations**.

## Settings

Every setting lives in `.env`. `.env.example` lists them all with notes. These are the ones you are most likely to change:

| Variable | Default | What it does |
| --- | --- | --- |
| `TIMELAPSE_WEB_MAX_ACTIVE_EXPORTS` | `2` | Exports that run at the same time |
| `TIMELAPSE_WEB_MAX_QUEUED_EXPORTS` | `20` | Exports that can wait in line |
| `TIMELAPSE_WEB_MAX_EXPORT_HOURS` | `168` | Longest range one export can cover |
| `TIMELAPSE_WEB_STORAGE_QUOTA_MIB` | `102400` | Total space videos may use, 100 GiB by default |
| `TIMELAPSE_WEB_RETENTION_DAYS` | `0` | Delete videos older than this many days. `0` keeps them all |
| `TIMELAPSE_MAX_DOWNLOAD_MIB` | `10240` | Largest single video. `0` means no limit |
| `TIMELAPSE_REQUEST_TIMEOUT_SECONDS` | `0` | Give up on one export after this long. `0` means never |
| `TIMELAPSE_WEB_SESSION_HOURS` | `168` | How long a login lasts |

### When the disk fills up

Once videos reach the storage quota, Chronoclip refuses new manual exports and pauses Daily Automations with a message saying why. Free some space, then select **Resume**. The automation exports the days it missed while Protect still has their footage.

If Protect has already deleted some of those days, the automation stops at the oldest one. Choose the first day Protect still has and select **Skip to date**.

Retention deletes every MP4 in the export folder older than the limit, manual exports included. It runs at startup and before each export.

## Troubleshooting

**Cameras show up, but exports fail with 401 or 403.** Check the local user's password, its camera access, and its Playback and Playback Download permissions.

**A preview shows a live snapshot instead of the past frame.** The local user could not fetch the past thumbnail. Check its camera access and Livestream permission.

**Protect returns HTTP 429.** Protect is limiting sign-ins. Chronoclip waits and tries again on its own. Run only one copy of Chronoclip against the same console.

**The certificate check fails.** Give the console a valid certificate if you can. For a console you trust that uses a self-signed certificate, set `UNIFI_PROTECT_VERIFY_SSL=false`.

## Upgrading

### To version 5

TimeLapse is now called Chronoclip. The `timelapse-web` command is now `chronoclip`, and the Docker Compose service and container are now `chronoclip`.

If you run it with Docker, stop the old container before you start the new one. Otherwise both try to use port 8000:

```bash
docker compose down
git pull
docker compose up --build -d
```

Your settings, videos and Daily Automations carry over. Settings keep their `TIMELAPSE_` names, so your `.env` file needs no changes.

### To version 4

Version 4 removes the command-line tool, the `timelapse` command and saved connection profiles. Use the web dashboard. `timelapse-web` and the Docker image work as before.

Daily Automations made with the command-line tool, stored in `cli-automations.json`, no longer run. Their videos stay where they are. Create them again in the dashboard to continue. Saved connection profiles stay in your system's password store until you delete them.

`web-automations.json` keeps working, and version 3 can still read it if you roll back.

### To version 3

Version 3 removes the Qt, macOS and Windows apps. Existing `web-automations.json` and `cli-automations.json` files keep working and are rewritten in a smaller format the next time they change. Old batch and job history in those files is dropped. Finished videos and each automation's progress are kept.

Version 3 also drops the `--daily` flag, `TIMELAPSE_MAX_QUEUED_EXPORTS`, and the conversion of version 1 web schedules and daily checkpoints. If you still have version 1 files, start version 2 once before you upgrade.

## Development

```bash
uv sync --group dev
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest -q
```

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
- Runs Daily Automations that export each finished day, or only the hours you choose. If the server was off, an automation catches up on the days it missed while Protect still has the footage.
- Builds long-term timelapses that span months or years, from frames it saves before Protect deletes the footage.
- Can shrink finished timelapses, on a GPU if you have one.
- Sends an alert when an automation pauses.
- Never overwrites a file. Each download goes to a `.part` file and gets its real name only when it finishes, so a cancelled export leaves nothing half-written behind.

## What you need

- Docker, or Python 3.11 or newer with [uv](https://docs.astral.sh/uv/). Without Docker, also install [ffmpeg](https://ffmpeg.org/) for compression and long-term timelapses. Choosing quality by VMAF needs an ffmpeg built with libvmaf; others use a fixed quality.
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
docker compose pull
docker compose up -d
```

This uses the published image for amd64 and arm64. To build it yourself, run `docker compose up --build -d` instead. Set `CHRONOCLIP_VERSION=5.1.0` in `.env` to stay on one version.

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
5. To export every day automatically, set one up under **Daily Automations**. Choose **Set hours** to leave out the night.
6. To follow something for months, set it up under **Long-Term**.

### Long-term timelapses

Protect deletes old footage, so a video of a whole year has to be collected as it happens. A long-term timelapse saves one camera's frame at the times you choose, every day, at full resolution. Pick an earlier first day to include footage Protect still has.

Build a video whenever you like, from any range of saved days. It appears under **Exports**, in **Older exports**. Saved frames live in `data/frames`, do not count toward the export quota, and stay until you delete the long-term timelapse.

### Smaller files

Protect stores every frame of a timelapse as a full image, so files are large. Set `TIMELAPSE_COMPRESS` to shrink each new timelapse after it downloads:

| Value | Size of a still garden's day | Good for |
| --- | --- | --- |
| `off` | 100% | Keeping Protect's original, in H.265 |
| `h264` | about 50% | Playing anywhere, and encoding on most GPUs |
| `av1` | about 13% | The smallest files, on devices from about 2020 on |

Busy scenes shrink less. A porch with moving trees came out at 63% in H.264.

Chronoclip picks the quality for each video. It encodes a short sample from four points of the day at several settings, compares each with the original using [VMAF](https://github.com/Netflix/vmaf), and uses the smallest that scores at least 95 out of 100, which is hard to tell from the original. Change the target with `TIMELAPSE_VMAF`: 90 makes clearly smaller files, and `0` skips the comparison and uses a fixed quality.

The original is replaced only when the new file has every frame and is smaller. 1x exports are left alone because Protect already compresses them well.

One export is compressed at a time, at low priority. On a 2012 laptop processor, one day at 600x takes about 11 minutes in AV1 and 5 in H.264, plus about 3 minutes to pick the quality.

### Use a GPU

Set `TIMELAPSE_GPU=true`. If no GPU encoder works, Chronoclip uses the CPU and says so in the log. In Docker, also give the container the GPU in `docker-compose.override.yaml`. For Intel and AMD, use the group number that `stat -c %g /dev/dri/renderD128` prints:

```yaml
services:
  chronoclip:
    devices:
      - /dev/dri:/dev/dri
    group_add:
      - "105"
```

For NVIDIA, install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) and use:

```yaml
services:
  chronoclip:
    environment:
      NVIDIA_DRIVER_CAPABILITIES: compute,video,utility
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities: [gpu]
```

H.264 works on nearly every GPU. AV1 needs a recent one, such as Intel Arc, NVIDIA RTX 40 or AMD RX 7000. A GPU is faster, but the CPU gives better quality at the same size. Only an Intel GPU has been tested.

### Alerts

Set `TIMELAPSE_WEBHOOK_URL` to hear when a Daily Automation pauses, or when a long-term timelapse has failed five times in a row. Try it with **Send test alert** in the server information window.

| Service | Address |
| --- | --- |
| ntfy | `https://ntfy.sh/your-topic?template=yes&title={{.title}}&message={{.message}}` |
| Discord | The channel's webhook URL |
| Slack | The app's incoming webhook URL |
| Home Assistant | `http://homeassistant.local:8123/api/webhook/your-id`, then use `trigger.json.message` |

Chronoclip posts JSON with the text in `message`, `text` and `content`, so other services that read one of those also work.

## Settings

Every setting lives in `.env`. `.env.example` lists them all with notes. These are the ones you are most likely to change:

| Variable | Default | What it does |
| --- | --- | --- |
| `TIMELAPSE_WEB_MAX_ACTIVE_EXPORTS` | `2` | Exports that run at the same time |
| `TIMELAPSE_WEB_MAX_QUEUED_EXPORTS` | `20` | Exports that can wait in line |
| `TIMELAPSE_WEB_MAX_EXPORT_HOURS` | `168` | Longest range one export can cover |
| `TIMELAPSE_WEB_STORAGE_QUOTA_MIB` | `102400` | Total space videos may use, 100 GiB by default |
| `TIMELAPSE_WEB_RETENTION_DAYS` | `0` | Delete videos older than this many days. `0` keeps them all |
| `TIMELAPSE_COMPRESS` | `off` | Shrink timelapses: `off`, `h264` or `av1` |
| `TIMELAPSE_VMAF` | `95` | Lowest quality score to accept when shrinking, up to 99. `0` uses a fixed quality |
| `TIMELAPSE_GPU` | `false` | Encode on a GPU when one works |
| `TIMELAPSE_WEBHOOK_URL` | | Where to send alerts |
| `TIMELAPSE_MAX_DOWNLOAD_MIB` | `10240` | Largest single video. `0` means no limit |
| `TIMELAPSE_REQUEST_TIMEOUT_SECONDS` | `0` | Give up on one export after this long. `0` means never |
| `TIMELAPSE_WEB_SESSION_HOURS` | `168` | How long a login lasts |

### When the disk fills up

Once videos reach the storage quota, Chronoclip refuses new manual exports and pauses Daily Automations with a message saying why. Free some space, then select **Resume**. The automation exports the days it missed while Protect still has their footage.

If Protect has already deleted some of those days, the automation stops at the oldest one. Choose the first day Protect still has and select **Skip to date**.

Retention deletes every MP4 in the export folder older than the limit, manual exports included. Select the bookmark on an export to keep it. It runs at startup and before each export.

## Troubleshooting

**Cameras show up, but exports fail with 401 or 403.** Check the local user's password, its camera access, and its Playback and Playback Download permissions.

**A preview shows a live snapshot instead of the past frame.** The local user could not fetch the past thumbnail. Check its camera access and Livestream permission.

**Protect returns HTTP 429.** Protect is limiting sign-ins. Chronoclip waits and tries again on its own. Run only one copy of Chronoclip against the same console.

**The certificate check fails.** Give the console a valid certificate if you can. For a console you trust that uses a self-signed certificate, set `UNIFI_PROTECT_VERIFY_SSL=false`.

## Upgrading

### To version 5.1

Docker now uses a published image, so upgrading no longer needs a build:

```bash
git pull
docker compose pull
docker compose up -d
```

`TIMELAPSE_UID` and `TIMELAPSE_GID` now take effect when the container is recreated, without a rebuild. If you go back to version 5.0, automations with set hours export full days there.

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

The encoding tests are skipped when ffmpeg is not installed.

Pushing a tag such as `v5.1.0` publishes the Docker image to `ghcr.io/nithjino/chronoclip`.

## License

[MIT](LICENSE). The Docker image also includes [ffmpeg](https://github.com/BtbN/FFmpeg-Builds), which is under the GPL. The bundled fonts, icons and htmx keep their own licenses, next to them in `chronoclip/static`.

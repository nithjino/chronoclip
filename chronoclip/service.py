"""UI-neutral orchestration for camera discovery and timelapse exports."""

from __future__ import annotations

import asyncio
import logging
import tempfile
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import ClientError, ClientTimeout
from uiprotect.exceptions import UnifiProtectError

from chronoclip import ChronoclipError, OperationTimeoutError
from chronoclip.config import Config
from chronoclip.download import download_timelapse
from chronoclip.encode import save_first_frame
from chronoclip.protect import RecordingSnapshotNotFound, load_cameras, parse_connection

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from datetime import datetime

    from chronoclip.config import ConnectionSettings
    from chronoclip.download import ProgressCallback
    from chronoclip.protect import CameraInfo, ProtectClients

_LOGGER = logging.getLogger(__name__)
THUMBNAIL_TIMEOUT = ClientTimeout(total=30)
FRAME_CLIP_LENGTH = timedelta(seconds=10)


@dataclass(frozen=True)
class CameraThumbnail:
    """Thumbnail image plus whether it represents the selected or current time."""

    image: bytes
    source: str


@asynccontextmanager
async def _operation_timeout(seconds: int, operation: str) -> AsyncIterator[None]:
    """Apply the configured whole-operation deadline; zero disables it."""
    deadline = asyncio.timeout(seconds or None)
    try:
        async with deadline:
            yield
    except TimeoutError as exc:
        if not deadline.expired():  # a socket read timeout, not this deadline
            raise
        message = f"{operation} exceeded the configured {seconds}-second operation timeout."
        raise OperationTimeoutError(message) from exc


async def list_available_cameras(clients: ProtectClients, config: ConnectionSettings) -> list[CameraInfo]:
    """Load cameras with the runtime's shared client."""
    client = clients.get(config, parse_connection(config.instance_url))
    try:
        async with _operation_timeout(config.request_timeout_seconds, "Camera discovery"):
            return await load_cameras(client)
    except (UnifiProtectError, ClientError, TimeoutError) as exc:  # uiprotect leaks errors raised mid-response
        message = f"Could not load cameras from UniFi Protect: {str(exc) or type(exc).__name__}"
        raise ChronoclipError(message) from exc


async def fetch_camera_thumbnail(
    clients: ProtectClients,
    config: ConnectionSettings,
    camera: CameraInfo,
    timestamp: datetime,
    *,
    width: int = 384,
    height: int = 216,
    live_fallback: bool = True,
) -> CameraThumbnail:
    """Fetch an exact historical snapshot, falling back to the API-token live image when allowed.

    Without the fallback, Protect's 404 for a missing recording reaches the caller.
    """
    connection = parse_connection(config.instance_url)
    client = clients.get(config, connection)
    async with _operation_timeout(config.request_timeout_seconds, f"Thumbnail request for {camera.name}"):
        try:
            async with clients.thumbnail_slots:
                await client.ensure_authenticated()
                image = await client.api_request_raw(
                    f"cameras/{camera.id}/recording-snapshot",
                    params={"ts": int(timestamp.timestamp() * 1000), "w": width, "h": height},
                    raise_exception=True,
                    timeout=THUMBNAIL_TIMEOUT,
                )
            if image:
                return CameraThumbnail(image, "exact")
        except RecordingSnapshotNotFound:
            if not live_fallback:
                raise
        except Exception as exc:
            _LOGGER.warning("Exact thumbnail failed for %s: %s: %s", camera.name, type(exc).__name__, exc)

        if live_fallback:
            try:
                image = await client.api_request_raw(
                    public_api=True,
                    raise_exception=True,
                    url=f"/v1/cameras/{camera.id}/snapshot",
                    params={"highQuality": "false"},
                    timeout=THUMBNAIL_TIMEOUT,
                )
            except Exception as exc:
                _LOGGER.warning("Live thumbnail failed for %s: %s: %s", camera.name, type(exc).__name__, exc)
                image = None
            if image:
                return CameraThumbnail(image, "live")
        message = (
            f"Could not load a thumbnail for {camera.name}. Exact historical previews require the local "
            "Protect account's Livestream permission (readmedia/livestream); the live fallback requires "
            "the Integration API token to have access to this camera. Update the permissions or token, "
            "then change the date or time to retry."
        )
        raise ChronoclipError(message)


async def fetch_recorded_frame(
    clients: ProtectClients, connection: ConnectionSettings, camera: CameraInfo, timestamp: datetime
) -> bytes | None:
    """Return a recording's frame at full camera resolution, or None when nothing was recorded then."""
    try:
        # Protect says clearly when a snapshot has no recording; its video export does not.
        await fetch_camera_thumbnail(clients, connection, camera, timestamp, live_fallback=False)
    except RecordingSnapshotNotFound:
        return None
    config = Config.from_connection(connection, speed="1x", start=timestamp, end=timestamp + FRAME_CLIP_LENGTH)
    with tempfile.TemporaryDirectory() as directory:
        clip, image = Path(directory, "clip.mp4"), Path(directory, "frame.jpg")
        await export_timelapse(clients, config, camera, clip)
        await save_first_frame(clip, image)
        return await asyncio.to_thread(image.read_bytes)


async def export_timelapse(
    clients: ProtectClients,
    config: Config,
    camera: CameraInfo,
    output: Path,
    progress_callback: ProgressCallback | None = None,
) -> None:
    """Export one camera; the caller limits how many run at once."""
    connection = parse_connection(config.instance_url)
    _LOGGER.info(
        "Timelapse export started: camera=%s, range=%s to %s, speed=%s, output=%s",
        camera.name,
        config.start.isoformat(),
        config.end.isoformat(),
        config.speed,
        output,
    )
    client = clients.get(config, connection)
    try:
        async with _operation_timeout(config.request_timeout_seconds, f"Timelapse export for {camera.name}"):
            await client.ensure_authenticated()
            await download_timelapse(config, connection, client, camera, output, progress_callback)
    except Exception:
        _LOGGER.exception("Timelapse export failed for %s", camera.name)
        raise

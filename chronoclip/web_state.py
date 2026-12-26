"""In-process state and background work for the web interface."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import shutil
import stat
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Protocol, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from chronoclip import ChronoclipError
from chronoclip.alerts import send_alert
from chronoclip.automation_registry import (
    AutomationCamera,
    AutomationRegistry,
    DailyAutomation,
)
from chronoclip.config import (
    DEFAULT_MAX_DOWNLOAD_MIB,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    SPEED_TO_FPS,
    Config,
    ConnectionSettings,
    is_truthy,
)
from chronoclip.download import MEBIBYTE, DownloadProgress, default_output_path, format_bytes, validate_mp4
from chronoclip.encode import CPU_ENCODERS, compress_video
from chronoclip.jobs import (
    DEFAULT_MAX_ACTIVE_EXPORTS,
    TERMINAL_JOB_STATUSES,
    CoordinatorJob,
    ExportJobCoordinator,
    ExportJobSpec,
    JobStatus,
)
from chronoclip.longterm import FrameLoader, LongTermTimelapse, LongTermTimelapses
from chronoclip.protect import CameraInfo, ProtectClients, RecordingSnapshotNotFound
from chronoclip.schedule import (
    DailyAutomationEngine,
    ResolvedAutomation,
    elapsed_time,
    local_day_bounds,
    seconds_until_next_local_day,
)
from chronoclip.service import (
    CameraThumbnail,
    export_timelapse,
    fetch_camera_thumbnail,
    fetch_recorded_frame,
    list_available_cameras,
)
from chronoclip.storage import write_atomically

ALL_JOB_STATUSES: frozenset[JobStatus] = frozenset({"queued", "running", *TERMINAL_JOB_STATUSES})
CAMERA_CACHE_SECONDS = 60.0
MAX_VISIBLE_JOBS = 100
DEFAULT_MAX_QUEUED_EXPORTS = 20
DEFAULT_MAX_EXPORT_HOURS = 24 * 7
DEFAULT_STORAGE_QUOTA_MIB = 100 * 1024
UNCOMPRESSED = "off"
DEFAULT_VMAF = 95
MAX_VMAF = 99
ALERT_RETRY_SECONDS = (30.0, 300.0)
_LOGGER = logging.getLogger(__name__)

CameraLoader = Callable[[ConnectionSettings], Awaitable[list[CameraInfo]]]


class ThumbnailLoader(Protocol):
    """Load a camera preview for one instant."""

    def __call__(
        self, config: ConnectionSettings, camera: CameraInfo, timestamp: datetime, /, *, live_fallback: bool = True
    ) -> Awaitable[CameraThumbnail]:
        """Without the live fallback, a missing recording raises RecordingSnapshotNotFound."""
        ...


Exporter = Callable[[Config, CameraInfo, Path, Callable[[DownloadProgress], None] | None], Awaitable[None]]


class WebCapacityError(ValueError):
    """The bounded web export queue or storage budget is full."""


def _environment_integer(name: str, default: int, *, minimum: int = 0) -> int:
    try:
        return max(int(os.environ.get(name, str(default))), minimum)
    except ValueError:
        return default


def _environment_codec() -> str:
    codec = os.environ.get("TIMELAPSE_COMPRESS", "").strip().casefold() or UNCOMPRESSED
    if codec != UNCOMPRESSED and codec not in CPU_ENCODERS:
        message = f"TIMELAPSE_COMPRESS must be off, {' or '.join(CPU_ENCODERS)}; got {codec!r}."
        raise ValueError(message)
    return codec


def _environment_timezone() -> ZoneInfo:
    name = os.environ.get("TZ", "").strip() or "UTC"
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        message = f"TZ must be a valid IANA timezone name, such as America/New_York; got {name!r}."
        raise ValueError(message) from exc


def _stored_datetime(value: object) -> datetime:
    parsed = datetime.fromisoformat(cast("str", value))
    if parsed.utcoffset() is None:
        message = "stored datetime must include a timezone"
        raise ValueError(message)
    return parsed


@dataclass(frozen=True)
class WebSettings:
    """Server configuration loaded from the environment without exposing secrets."""

    instance_url: str
    token: str = field(repr=False)
    username: str
    password: str = field(repr=False)
    verify_ssl: bool
    request_timeout_seconds: int
    max_download_mib: int
    data_dir: Path
    output_dir: Path
    web_username: str = "timelapse"
    web_password: str | None = field(default=None, repr=False)
    web_session_hours: int = 168
    web_cookie_secure: bool = False
    web_host: str = "127.0.0.1"
    web_trusted_hosts: tuple[str, ...] = ()
    web_max_active_exports: int = DEFAULT_MAX_ACTIVE_EXPORTS
    web_max_queued_exports: int = DEFAULT_MAX_QUEUED_EXPORTS
    web_max_export_hours: int = DEFAULT_MAX_EXPORT_HOURS
    web_storage_quota_mib: int = DEFAULT_STORAGE_QUOTA_MIB
    web_retention_days: int = 0
    compress: str = UNCOMPRESSED
    vmaf: int = DEFAULT_VMAF
    gpu: bool = False
    webhook_url: str = field(default="", repr=False)
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo("UTC"))

    @classmethod
    def from_environment(cls) -> WebSettings:
        """Load connection, storage, and web access settings."""
        data_dir = Path(os.environ.get("TIMELAPSE_WEB_DATA_DIR", "data")).expanduser().resolve()
        output_dir = Path(os.environ.get("TIMELAPSE_WEB_OUTPUT_DIR", str(data_dir / "exports"))).expanduser().resolve()
        trusted_hosts = os.environ.get("TIMELAPSE_WEB_TRUSTED_HOSTS", "").split(",")
        return cls(
            instance_url=os.environ.get("UNIFI_PROTECT_URL", "").strip().rstrip("/"),
            token=os.environ.get("UNIFI_PROTECT_TOKEN", ""),
            username=os.environ.get("UNIFI_PROTECT_USERNAME", ""),
            password=os.environ.get("UNIFI_PROTECT_PASSWORD", ""),
            verify_ssl=is_truthy(os.environ.get("UNIFI_PROTECT_VERIFY_SSL", "true")),
            request_timeout_seconds=_environment_integer(
                "TIMELAPSE_REQUEST_TIMEOUT_SECONDS", DEFAULT_REQUEST_TIMEOUT_SECONDS
            ),
            max_download_mib=_environment_integer("TIMELAPSE_MAX_DOWNLOAD_MIB", DEFAULT_MAX_DOWNLOAD_MIB),
            data_dir=data_dir,
            output_dir=output_dir,
            web_username=os.environ.get("TIMELAPSE_WEB_USERNAME") or "timelapse",
            web_password=os.environ.get("TIMELAPSE_WEB_PASSWORD") or None,
            web_session_hours=_environment_integer("TIMELAPSE_WEB_SESSION_HOURS", 168, minimum=1),
            web_cookie_secure=is_truthy(os.environ.get("TIMELAPSE_WEB_COOKIE_SECURE", "false")),
            web_host=os.environ.get("TIMELAPSE_WEB_HOST", "127.0.0.1").strip() or "127.0.0.1",
            web_trusted_hosts=tuple(host.strip().casefold() for host in trusted_hosts if host.strip()),
            web_max_active_exports=_environment_integer(
                "TIMELAPSE_WEB_MAX_ACTIVE_EXPORTS", DEFAULT_MAX_ACTIVE_EXPORTS, minimum=1
            ),
            web_max_queued_exports=_environment_integer("TIMELAPSE_WEB_MAX_QUEUED_EXPORTS", DEFAULT_MAX_QUEUED_EXPORTS),
            web_max_export_hours=_environment_integer(
                "TIMELAPSE_WEB_MAX_EXPORT_HOURS", DEFAULT_MAX_EXPORT_HOURS, minimum=1
            ),
            web_storage_quota_mib=_environment_integer(
                "TIMELAPSE_WEB_STORAGE_QUOTA_MIB", DEFAULT_STORAGE_QUOTA_MIB, minimum=1
            ),
            web_retention_days=_environment_integer("TIMELAPSE_WEB_RETENTION_DAYS", 0),
            compress=_environment_codec(),
            vmaf=min(_environment_integer("TIMELAPSE_VMAF", DEFAULT_VMAF), MAX_VMAF),
            gpu=is_truthy(os.environ.get("TIMELAPSE_GPU", "false")),
            webhook_url=os.environ.get("TIMELAPSE_WEBHOOK_URL", "").strip(),
            timezone=_environment_timezone(),
        )

    @property
    def missing_connection_values(self) -> tuple[str, ...]:
        """List required Protect environment variables that are empty."""
        values = {
            "UNIFI_PROTECT_URL": self.instance_url,
            "UNIFI_PROTECT_TOKEN": self.token,
            "UNIFI_PROTECT_USERNAME": self.username,
            "UNIFI_PROTECT_PASSWORD": self.password,
        }
        return tuple(name for name, value in values.items() if not value)

    @property
    def connection_ready(self) -> bool:
        """Return whether all Protect credentials are configured."""
        return not self.missing_connection_values

    @property
    def timezone_name(self) -> str:
        """Return the configured IANA timezone name."""
        return self.timezone.key

    def now(self) -> datetime:
        """Return the current time in the server's configured local timezone."""
        return datetime.now(self.timezone)

    def localize(self, value: datetime) -> datetime:
        """Interpret a wall time in, or convert an instant to, the server timezone."""
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=self.timezone)
        return value.astimezone(self.timezone)

    def day_bounds(self, day: date) -> tuple[datetime, datetime]:
        """Return configured-local midnights surrounding one calendar day."""
        return local_day_bounds(day, self.timezone)

    def validate_export_range(self, start: datetime, end: datetime) -> timedelta:
        """Return the elapsed duration of an allowed export range."""
        elapsed = elapsed_time(start, end)
        if elapsed <= timedelta():
            message = "End time must be after start time."
            raise ValueError(message)
        if elapsed > timedelta(hours=self.web_max_export_hours):
            message = f"Exports are limited to {self.web_max_export_hours} hours."
            raise WebCapacityError(message)
        return elapsed

    @property
    def storage_quota_bytes(self) -> int:
        """Return the configured export storage limit in bytes."""
        return self.web_storage_quota_mib * MEBIBYTE

    def connection_settings(self) -> ConnectionSettings:
        """Resolve server connection facts without choosing export policy."""
        if self.missing_connection_values:
            missing = ", ".join(self.missing_connection_values)
            message = f"Server configuration is incomplete. Set {missing} and restart the web server."
            raise ValueError(message)
        return ConnectionSettings(
            instance_url=self.instance_url,
            token=self.token,
            username=self.username,
            password=self.password,
            verify_ssl=self.verify_ssl,
            request_timeout_seconds=self.request_timeout_seconds,
            max_download_mib=self.max_download_mib,
        )

    def config(self, start: datetime, end: datetime, speed: str, *, full_day: bool = False) -> Config:
        """Build an export configuration without leaking connection values."""
        return Config.from_connection(self.connection_settings(), speed=speed, start=start, end=end, full_day=full_day)


@dataclass
class ExportJob:
    """One web-managed camera export."""

    id: str
    camera: CameraInfo
    start: datetime
    end: datetime
    speed: str
    output: Path
    daily: bool = False
    full_day: bool = False
    status: JobStatus = "queued"
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    bytes_per_second: float = 0.0
    created_at: datetime = field(default_factory=lambda: datetime.now().astimezone())
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    note: str | None = None
    compress_percent: float | None = None

    @property
    def terminal(self) -> bool:
        """Return whether the job has stopped changing state."""
        return self.status in TERMINAL_JOB_STATUSES

    @property
    def progress_percent(self) -> float | None:
        """Return determinate progress when the server reported a size."""
        if self.compress_percent is not None:
            return self.compress_percent
        if not self.total_bytes:
            return None
        return min(self.downloaded_bytes / self.total_bytes * 100, 100.0)

    @property
    def display_file_size(self) -> int | None:
        """Return the size shown below active and ready status labels."""
        if self.status == "running":
            return self.total_bytes
        if self.status != "completed":
            return None
        try:
            return self.output.stat().st_size
        except OSError:
            return None

    @property
    def kept(self) -> bool:
        """Return whether retention must leave this export alone."""
        return _keep_marker(self.output).exists()


def _keep_marker(output: Path) -> Path:
    # A file beside the video, so the export folder stays the only record of what is there.
    return output.with_name(f".{output.name}.keep")


@dataclass(frozen=True)
class ExportFile:
    """A finished video on disk that no retained job describes."""

    name: str
    size: int
    modified: datetime
    kept: bool


class WebState:
    """Own camera cache, export jobs, and Daily Automation tasks."""

    def __init__(
        self,
        settings: WebSettings,
        *,
        camera_loader: CameraLoader | None = None,
        thumbnail_loader: ThumbnailLoader | None = None,
        exporter: Exporter | None = None,
        frame_loader: FrameLoader | None = None,
    ) -> None:
        """Initialize state with overridable service operations for tests."""
        self.settings = settings
        self.jobs: dict[str, ExportJob] = {}
        self.version = 0
        # Changes to lists and statuses, without byte progress, so browsers can skip reloading history.
        self.list_version = 0
        self._protect = ProtectClients()
        self._camera_loader = camera_loader or partial(list_available_cameras, self._protect)
        self._thumbnail_loader = thumbnail_loader or partial(fetch_camera_thumbnail, self._protect)
        self._exporter = exporter or partial(export_timelapse, self._protect)
        self._cameras: list[CameraInfo] = []
        self._cameras_loaded_at = 0.0
        self._camera_lock = asyncio.Lock()
        self._thumbnail_tasks: dict[str, asyncio.Task[bytes | None]] = {}
        self._coordinator = ExportJobCoordinator(
            max_active=settings.web_max_active_exports,
            before_admission=self._admit_jobs,
            on_transition=self._coordinator_transition,
        )
        self._job_mutation_lock = asyncio.Lock()
        self._job_state_file = settings.data_dir / "web-jobs.json"
        self._encode_slot = asyncio.Semaphore(1)
        self._alert_tasks: set[asyncio.Task[None]] = set()
        self._automation_registry = AutomationRegistry(
            settings.data_dir / "web-automations.json",
            on_pause=lambda item: self._alert(f"The Daily Automation {item.name!r} is paused. {item.last_error}"),
        )
        self._automation_tasks: dict[str, asyncio.Task[None]] = {}
        self._automation_wakes: dict[str, asyncio.Event] = {}
        self._automation_engine = DailyAutomationEngine(
            self._automation_registry,
            self._coordinator,
            resolve_connection=self._resolve_web_automation,
            exporter=self._run_export,
            check_storage=self._daily_storage_problem,
        )
        self.long_term = LongTermTimelapses(
            settings.data_dir,
            settings.output_dir,
            load_frame=frame_loader or self._load_recorded_frame,
            on_change=self._changed,
            alert=self._alert,
            now=settings.now,
        )
        self._long_term_task: asyncio.Task[None] | None = None

    @property
    def automations(self) -> dict[str, DailyAutomation]:
        """Return retained automations by ID."""
        return {item.id: item for item in self._automation_registry.list()}

    async def start(self) -> None:
        """Prepare storage and resume persisted automations."""
        for directory in {self.settings.data_dir, self.settings.output_dir}:
            try:
                await asyncio.to_thread(self._prepare_storage_directory, directory)
            except OSError as exc:
                message = (
                    f"Web storage directory {directory} is not writable by the server process. "
                    "For Docker bind mounts, set TIMELAPSE_UID and TIMELAPSE_GID to the host directory owner's "
                    "numeric IDs, then recreate the container."
                )
                raise RuntimeError(message) from exc
        await self._load_jobs()
        await self.prune_exports()
        # shortcut: thumbnails of jobs trimmed or pruned while running stay until the next start; they are ~20 KB each.
        await asyncio.to_thread(self._delete_orphan_thumbnails)
        self._automation_registry.load()
        for automation in self._automation_registry.list():
            if automation.status == "active":
                self._start_automation_task(automation.id)
        self.long_term.load()
        self._long_term_task = asyncio.create_task(self.long_term.run(), name="long-term-timelapses")

    async def close(self) -> None:
        """Cancel background work during server shutdown."""
        tasks = [task for task in self._automation_tasks.values() if not task.done()]
        tasks += self._alert_tasks
        if self._long_term_task is not None:
            tasks.append(self._long_term_task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        thumbnails = list(self._thumbnail_tasks.values())
        for task in thumbnails:
            task.cancel()
        if thumbnails:
            await asyncio.gather(*thumbnails, return_exceptions=True)
        await self.long_term.close()
        await self._coordinator.close()
        try:
            async with self._job_mutation_lock:
                await self._persist_jobs()
        finally:
            await self._protect.close()

    async def cameras(self, *, refresh: bool = False) -> list[CameraInfo]:
        """Return cached cameras, refreshing them when stale or requested."""
        loop = asyncio.get_running_loop()
        async with self._camera_lock:
            if refresh or not self._cameras or loop.time() - self._cameras_loaded_at >= CAMERA_CACHE_SECONDS:
                self._cameras = await self._camera_loader(self.settings.connection_settings())
                self._cameras_loaded_at = loop.time()
            return list(self._cameras)

    async def camera(self, camera_id: str) -> CameraInfo:
        """Resolve an allowed camera by its exact identifier."""
        cameras = await self.cameras()
        camera = next((item for item in cameras if secrets.compare_digest(item.id, camera_id)), None)
        if camera is None:
            message = "The selected camera is no longer available. Refresh the camera list and try again."
            raise ValueError(message)
        return camera

    async def thumbnail(self, camera_id: str, timestamp: datetime) -> CameraThumbnail:
        """Fetch a timestamp preview using server-held credentials."""
        camera = await self.camera(camera_id)
        return await self._thumbnail_loader(self.settings.connection_settings(), camera, timestamp)

    async def job_thumbnail(self, job_id: str) -> bytes | None:
        """Return the export's first-frame snapshot, fetched from Protect once and then kept on disk."""
        job = self.jobs.get(job_id)
        if job is None or job.status != "completed":
            return None
        task = self._thumbnail_tasks.get(job_id)
        if task is None:
            task = asyncio.create_task(self._cache_job_thumbnail(job))
            self._thumbnail_tasks[job_id] = task
            task.add_done_callback(self._observe_thumbnail_result)
        return await asyncio.shield(task)

    @staticmethod
    def _observe_thumbnail_result(task: asyncio.Task[bytes | None]) -> None:
        # The shared fetch may finish after every requesting browser disconnects.
        if not task.cancelled():
            task.exception()

    async def _cache_job_thumbnail(self, job: ExportJob) -> bytes | None:
        path = self._thumbnail_path(job.id)
        try:
            with suppress(FileNotFoundError):
                return await asyncio.to_thread(path.read_bytes) or None

            connection = self.settings.connection_settings()
            # A live image would show the camera now, not this export, so only the exact frame is useful.
            try:
                image = (await self._thumbnail_loader(connection, job.camera, job.start, live_fallback=False)).image
            except RecordingSnapshotNotFound:
                image = b""  # Protect confirmed the recording is gone: remember it instead of asking again.
            async with self._job_mutation_lock:
                if self.jobs.get(job.id) is not job or job.status != "completed":
                    return None
                await asyncio.to_thread(write_atomically, path, image)
            return image or None
        finally:
            self._thumbnail_tasks.pop(job.id, None)

    def _thumbnail_path(self, job_id: str) -> Path:
        return self.settings.data_dir / "thumbnails" / f"{job_id}.jpg"

    def _delete_orphan_thumbnails(self) -> None:
        for path in (self.settings.data_dir / "thumbnails").glob("*.jpg"):
            if path.stem not in self.jobs:
                path.unlink(missing_ok=True)

    async def _selected_cameras(self, camera_ids: list[str]) -> list[CameraInfo]:
        by_id = {camera.id: camera for camera in await self.cameras()}
        selected = [by_id[camera_id] for camera_id in dict.fromkeys(camera_ids) if camera_id in by_id]
        if not selected:
            message = "Select at least one available camera."
            raise ValueError(message)
        return selected

    async def create_jobs(
        self,
        camera_ids: list[str],
        start: datetime,
        end: datetime,
        speed: str,
        *,
        daily: bool = False,
        full_day: bool = False,
    ) -> list[ExportJob]:
        """Durably queue one bounded export job per selected camera."""
        self.settings.validate_export_range(start, end)
        selected = await self._selected_cameras(camera_ids)
        await self.prune_exports()
        config = self.settings.config(start, end, speed, full_day=full_day)
        specs = []
        for camera in selected:
            job_id = secrets.token_urlsafe(9)
            specs.append(
                ExportJobSpec.create(
                    output=self.settings.output_dir / default_output_path(config, camera).name,
                    operation=partial(self._run_export, job_id, config, camera),
                    job_id=job_id,
                    config=config,
                    camera=camera,
                    daily=daily,
                )
            )
        admitted = await self._coordinator.submit(specs)
        return [self.jobs[job.id] for job in admitted]

    async def cancel_job(self, job_id: str) -> JobStatus:
        """Cancel a queued or running job; a job that already finished keeps its file and history."""
        job = self.jobs.get(job_id)
        if job is None:
            message = "That export is no longer in the job list."
            raise ValueError(message)
        if not job.terminal:
            await self._coordinator.cancel(job.id)
        return job.status

    async def remove_job(self, job_id: str) -> None:
        """Delete a terminal job and the artifact it completed, if any."""
        async with self._job_mutation_lock:
            job = self.jobs.get(job_id)
            if job is None:
                message = "That export is no longer in the job list."
                raise ValueError(message)
            if not job.terminal:
                message = "Cancel this export before deleting it."
                raise ValueError(message)
            if job.status == "completed":
                await asyncio.to_thread(self._delete_export, job.output)
            await asyncio.to_thread(self._thumbnail_path(job_id).unlink, missing_ok=True)
            del self.jobs[job_id]
            try:
                await self._persist_jobs()
            except Exception:
                self.jobs[job_id] = job
                raise
            self._changed()

    async def export_storage_bytes(self) -> int | None:
        """Measure the export directory off the event loop, or None when it cannot be read."""
        try:
            return await asyncio.to_thread(self._output_storage_bytes)
        except WebCapacityError:
            _LOGGER.warning("Could not measure export storage", exc_info=True)
            return None

    async def unlisted_exports(self) -> list[ExportFile]:
        """Return finished videos with no job in the list, newest first."""
        return await asyncio.to_thread(self._read_export_files, self._listed_exports())

    async def unlisted_export_path(self, name: str) -> Path | None:
        """Look up one archive file using the same eligibility rules as the listing."""
        if Path(name).name != name or name in self._listed_exports():
            return None
        path = self.settings.output_dir / name
        return path if await asyncio.to_thread(self._export_file, path) is not None else None

    def _listed_exports(self) -> set[str]:
        return {job.output.name for job in self.jobs.values() if not job.terminal or job.status == "completed"}

    async def remove_unlisted_export(self, name: str) -> None:
        """Delete a finished video that has no job."""
        async with self._job_mutation_lock:
            path = await self.unlisted_export_path(name)
            if path is None:
                message = "That export is no longer on the server."
                raise ValueError(message)
            await asyncio.to_thread(self._delete_export, path)
            self._changed()

    @staticmethod
    def _delete_export(path: Path) -> None:
        path.unlink(missing_ok=True)
        _keep_marker(path).unlink(missing_ok=True)

    async def keep_export(self, name: str, *, keep: bool) -> None:
        """Protect a finished video from retention, or stop protecting it."""
        async with self._job_mutation_lock:
            path = self.settings.output_dir / name
            if Path(name).name != name or await asyncio.to_thread(self._export_file, path) is None:
                message = "That export is no longer on the server."
                raise ValueError(message)
            marker = _keep_marker(path)
            if keep:
                await asyncio.to_thread(marker.touch)
            else:
                await asyncio.to_thread(marker.unlink, missing_ok=True)
            self._changed()

    async def prune_exports(self) -> None:
        """Delete exports past the configured retention age and forget their jobs."""
        if not self.settings.web_retention_days:
            return
        cutoff = self.settings.now() - timedelta(days=self.settings.web_retention_days)
        async with self._job_mutation_lock:
            active = {job.output.name for job in self.jobs.values() if not job.terminal}
            removed = await asyncio.to_thread(self._delete_exports_before, cutoff, active)
            if not removed:
                return
            _LOGGER.info("Retention removed %d export(s) older than %s", len(removed), cutoff.date())
            for job in [item for item in self.jobs.values() if item.terminal and item.output.name in removed]:
                del self.jobs[job.id]
            await self._persist_jobs()
            self._changed()

    async def retry_job(self, job_id: str) -> ExportJob:
        """Create a replacement for a failed or cancelled export."""
        job = self.jobs.get(job_id)
        if job is None or job.status not in {"failed", "cancelled"}:
            message = "Only failed or cancelled exports can be retried."
            raise ValueError(message)
        created = await self.create_jobs(
            [job.camera.id], job.start, job.end, job.speed, daily=job.daily, full_day=job.full_day
        )
        return created[0]

    async def create_automation(
        self, name: str, camera_ids: list[str], speed: str, *, window: tuple[str, str] | None = None
    ) -> DailyAutomation:
        """Persist and start a named Daily Automation."""
        selected = await self._selected_cameras(camera_ids)
        if speed not in SPEED_TO_FPS:
            message = "Choose a supported timelapse speed."
            raise ValueError(message)
        automation = self._automation_registry.add(
            name=name,
            cameras=tuple(AutomationCamera(camera.id, camera.name) for camera in selected),
            speed=speed,
            output_directory=self.settings.output_dir,
            timezone=self.settings.timezone_name,
            now=self.settings.now(),
            window=window,
        )
        self._start_automation_task(automation.id)
        self._changed()
        return automation

    async def editable_cameras(self, automation: DailyAutomation) -> list[AutomationCamera]:
        """List the automation's cameras, kept even when Protect no longer lists them, then the other cameras."""
        editable = {camera.id: camera for camera in automation.cameras}
        with suppress(ChronoclipError, ValueError):
            for camera in await self.cameras():
                editable.setdefault(camera.id, AutomationCamera(camera.id, camera.name))
        return list(editable.values())

    async def edit_automation(self, automation_id: str, name: str, camera_ids: list[str]) -> DailyAutomation:
        """Rename an automation or change its cameras, keeping its progress."""
        automation = self._automation_registry.resolve(automation_id)
        by_id = {camera.id: camera for camera in await self.editable_cameras(automation)}
        cameras = tuple(by_id[camera_id] for camera_id in dict.fromkeys(camera_ids) if camera_id in by_id)
        if not cameras:
            message = "Select at least one camera."
            raise ValueError(message)
        updated = self._automation_registry.edit(automation.id, name=name, cameras=cameras)
        self._wake_automation(automation.id)
        self._changed()
        return updated

    async def stop_automation(self, automation_id: str) -> DailyAutomation:
        """Stop future batches without removing the automation."""
        automation = self._automation_registry.stop(automation_id)
        self._wake_automation(automation_id)
        self._changed()
        return automation

    async def remove_automation(self, automation_id: str) -> None:
        """Remove an automation after its submitted batch drains."""
        # Announce "removing" first: the current export can take hours to drain.
        self._automation_registry.begin_remove(automation_id)
        self._changed()
        await self._automation_engine.remove(automation_id)
        task = self._automation_tasks.pop(automation_id, None)
        self._automation_wakes.pop(automation_id, None)
        if task is not None:
            task.cancel()
        self._changed()

    async def resume_automation(self, automation_id: str) -> DailyAutomation:
        """Resume a paused or stopped automation after operator intervention."""
        automation = self._automation_registry.resume(automation_id)
        self._start_automation_task(automation.id)
        self._changed()
        return automation

    async def skip_automation_days(self, automation_id: str, resume_day: date) -> DailyAutomation:
        """Skip a paused automation's pending days before resume_day without exporting them, then resume."""
        automation = self._automation_registry.skip_to(automation_id, resume_day, now=self.settings.now())
        self._start_automation_task(automation.id)
        self._changed()
        return automation

    async def _admit_jobs(self, claimed: tuple[CoordinatorJob, ...]) -> None:
        """Persist a claimed batch before exposing it or starting its workers."""
        async with self._job_mutation_lock:
            if claimed[0].spec.automation_id is None:
                await self._ensure_export_capacity(len(claimed))
            # A claimed path is free, so a completed job there lost its MP4; deleting it later would remove the new file
            claimed_names = {runtime.output.name for runtime in claimed}
            jobs = {
                job.id: job
                for job in self.jobs.values()
                if job.status != "completed" or job.output.name not in claimed_names
            }
            for runtime in claimed:
                spec = runtime.spec
                if spec.config is None or spec.camera is None:
                    message = "Web export jobs require a camera and export configuration"
                    raise ValueError(message)
                jobs[runtime.id] = ExportJob(
                    id=runtime.id,
                    camera=spec.camera,
                    start=spec.config.start,
                    end=spec.config.end,
                    speed=spec.config.speed,
                    output=runtime.output,
                    daily=spec.daily or spec.automation_id is not None,
                    full_day=spec.config.full_day,
                    created_at=runtime.created_at.astimezone(self.settings.timezone),
                )
            self._trim_jobs(jobs)
            await self._persist_jobs(jobs)
            self.jobs = jobs
            self._changed()

    def _report_progress(self, job: ExportJob, progress: DownloadProgress) -> None:
        job.downloaded_bytes = progress.downloaded_bytes
        job.total_bytes = progress.total_bytes
        job.bytes_per_second = progress.bytes_per_second
        self._changed(progress=True)

    async def _coordinator_transition(self, runtime: CoordinatorJob) -> None:
        """Project coordinator state into the retained Web job history."""
        async with self._job_mutation_lock:
            job = self.jobs[runtime.id]
            job.status = runtime.status
            job.started_at = runtime.started_at
            job.finished_at = runtime.finished_at
            job.error = runtime.error
            if runtime.status != "running":
                job.bytes_per_second = 0
            self._changed()
            if runtime.terminal:
                self._trim_jobs(self.jobs)
                await self._persist_jobs()

    async def _run_automation(self, automation_id: str, wake: asyncio.Event) -> None:
        """Run one automation, reporting each pass to connected browsers."""
        registry = self._automation_registry
        with suppress(asyncio.CancelledError):
            while registry.contains(automation_id):
                wake.clear()
                try:
                    progressed = await self._automation_engine.run_due_once(automation_id, wake=wake)
                except Exception as exc:
                    # Pause visibly instead of letting the task end while the automation still looks active.
                    _LOGGER.exception("Daily Automation %s failed unexpectedly", automation_id)
                    progressed = False
                    with suppress(Exception):
                        registry.pause(automation_id, f"Unexpected error: {exc}. Resume to try again.")
                self._changed()
                if progressed or not registry.contains(automation_id):
                    continue
                automation = registry.resolve(automation_id)
                if automation.status == "active":
                    delay = seconds_until_next_local_day(self.settings.now(), automation.timezone)
                    with suppress(TimeoutError):
                        await asyncio.wait_for(wake.wait(), timeout=delay)
                else:
                    await wake.wait()

    async def _resolve_web_automation(self, _automation: DailyAutomation) -> ResolvedAutomation:
        return ResolvedAutomation(self.settings.connection_settings(), tuple(await self.cameras(refresh=True)))

    async def _run_export(self, job_id: str, config: Config, camera: CameraInfo, output: Path) -> None:
        job = self.jobs[job_id]
        await self._exporter(config, camera, output, partial(self._report_progress, job))
        # Protect already compresses 1x recordings well; its timelapses store every frame as a full image.
        if self.settings.compress != UNCOMPRESSED and config.speed != "1x":
            await self._compress_export(job, output)

    async def _compress_export(self, job: ExportJob, output: Path) -> None:
        """Shrink a finished export, which stays valid and complete whatever happens here."""

        def report(percent: float) -> None:
            job.compress_percent = percent
            self._changed(progress=True)

        report(0.0)
        try:
            async with self._encode_slot:
                job.note = await compress_video(
                    output, self.settings.compress, gpu=self.settings.gpu, vmaf=self.settings.vmaf, on_progress=report
                )
        except asyncio.CancelledError:
            # The export itself is done, so cancelling now only skips the compression.
            job.note = "Compression was cancelled, so the original video was kept."
            if (task := asyncio.current_task()) is not None:
                task.uncancel()
        except (ChronoclipError, OSError) as exc:
            _LOGGER.warning("Could not compress %s", output, exc_info=True)
            job.note = f"Could not be compressed, so the original video was kept: {exc}"
        finally:
            job.compress_percent = None

    async def _load_recorded_frame(self, camera: CameraInfo, timestamp: datetime) -> bytes | None:
        return await fetch_recorded_frame(self._protect, self.settings.connection_settings(), camera, timestamp)

    async def create_long_term(self, name: str, camera_id: str, times: str, start: date) -> LongTermTimelapse:
        """Start saving frames from one camera every day."""
        camera = await self.camera(camera_id)
        return self.long_term.create(name, camera, times, start, self.settings.timezone_name)

    async def build_long_term(self, timelapse_id: str, first: date, last: date, fps: int) -> None:
        """Start building a video from saved frames, if there is room for it."""
        await self._ensure_storage_quota()
        codec = "h264" if self.settings.compress == UNCOMPRESSED else self.settings.compress
        self.long_term.build(timelapse_id, first, last, fps, codec=codec, gpu=self.settings.gpu, slot=self._encode_slot)

    def _alert(self, message: str) -> None:
        """Send a webhook alert in the background."""
        if self.settings.webhook_url:
            task = asyncio.create_task(self._send_alert(message))
            self._alert_tasks.add(task)
            task.add_done_callback(self._alert_tasks.discard)

    async def _send_alert(self, message: str) -> None:
        # The network problem that paused an automation can also block the first attempt.
        for delay in (*ALERT_RETRY_SECONDS, None):
            try:
                await send_alert(self.settings.webhook_url, message)
            except ChronoclipError as exc:
                _LOGGER.warning("%s", exc)
            else:
                return
            if delay is not None:
                await asyncio.sleep(delay)

    def _start_automation_task(self, automation_id: str) -> None:
        task = self._automation_tasks.get(automation_id)
        if task is None or task.done():
            wake = self._automation_wakes[automation_id] = asyncio.Event()
            self._automation_tasks[automation_id] = asyncio.create_task(
                self._run_automation(automation_id, wake),
                name=f"daily-automation-{automation_id}",
            )
        else:
            self._wake_automation(automation_id)

    def _wake_automation(self, automation_id: str) -> None:
        wake = self._automation_wakes.get(automation_id)
        if wake is not None:
            wake.set()

    async def _daily_storage_problem(self) -> str | None:
        """Explain why a daily export must wait; its unknown size only counts once on disk."""
        try:
            await self.prune_exports()
            quota = await self._full_storage_quota()
        except (OSError, WebCapacityError) as exc:
            return f"Could not check export storage: {exc}"
        if quota is None:
            return None
        return (
            f"Export storage is full ({quota}). "
            "Delete old exports, or raise TIMELAPSE_WEB_STORAGE_QUOTA_MIB or set TIMELAPSE_WEB_RETENTION_DAYS, "
            "then Resume this automation."
        )

    async def _ensure_export_capacity(self, requested_jobs: int) -> None:
        active_jobs = sum(not job.terminal for job in self.jobs.values())
        maximum_jobs = self.settings.web_max_active_exports + self.settings.web_max_queued_exports
        if active_jobs + requested_jobs > maximum_jobs:
            message = "The export queue is full. Wait for an active export to finish and try again."
            raise WebCapacityError(message)
        await self._ensure_storage_quota()

    async def _ensure_storage_quota(self) -> None:
        quota = await self._full_storage_quota()
        if quota is not None:
            message = f"The export storage quota is full ({quota}). Delete old exports and try again."
            raise WebCapacityError(message)

    async def _full_storage_quota(self) -> str | None:
        quota_bytes = self.settings.storage_quota_bytes
        usage_bytes = await asyncio.to_thread(self._output_storage_bytes)
        if usage_bytes >= quota_bytes:
            return f"{format_bytes(usage_bytes)} of {format_bytes(quota_bytes)}"
        return None

    def _output_storage_bytes(self) -> int:
        total = 0
        try:
            for path in self.settings.output_dir.rglob("*"):
                with suppress(FileNotFoundError):  # a finishing export renames its temporary file
                    if path.is_file():
                        total += path.stat().st_size
        except OSError as exc:
            message = f"Could not measure export storage usage: {exc}"
            raise WebCapacityError(message) from exc
        return total

    def _export_paths(self) -> list[Path]:
        """List finished videos, skipping dotfiles such as macOS ._ metadata."""
        return [path for path in self.settings.output_dir.glob("*.mp4") if not path.name.startswith(".")]

    def _read_export_files(self, listed: set[str]) -> list[ExportFile]:
        files: list[ExportFile] = []
        for path in self._export_paths():
            if path.name not in listed:
                file = self._export_file(path)
                if file is not None:
                    files.append(file)
        return sorted(files, key=lambda item: (item.modified, item.name), reverse=True)

    def _export_file(self, path: Path) -> ExportFile | None:
        if path.name.startswith(".") or not path.match("*.mp4"):
            return None
        try:
            info = path.lstat()
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        modified = datetime.fromtimestamp(info.st_mtime, self.settings.timezone)
        return ExportFile(path.name, info.st_size, modified, _keep_marker(path).exists())

    def _delete_exports_before(self, cutoff: datetime, active: set[str]) -> set[str]:
        removed: set[str] = set()
        for path in self._export_paths():
            if path.name in active or _keep_marker(path).exists():
                continue
            try:
                if path.stat().st_mtime < cutoff.timestamp():
                    path.unlink()
                    removed.add(path.name)
            except OSError:
                _LOGGER.warning("Could not apply retention to %s", path, exc_info=True)
        return removed

    @staticmethod
    def _trim_jobs(jobs: dict[str, ExportJob]) -> None:
        excess = len(jobs) - MAX_VISIBLE_JOBS
        if excess > 0:
            terminal = sorted((job for job in jobs.values() if job.terminal), key=lambda job: job.created_at)
            for job in terminal[:excess]:
                del jobs[job.id]

    def _changed(self, *, progress: bool = False) -> None:
        self.version += 1
        if not progress:
            self.list_version += 1

    def _stored_job(self, item: dict[str, object]) -> ExportJob:
        camera = cast("dict[str, str | None]", item["camera"])
        status = item["status"]
        speed = item["speed"]
        output_name = cast("str", item["output_name"])
        if status not in ALL_JOB_STATUSES or speed not in SPEED_TO_FPS:
            message = "stored job status or speed is invalid"
            raise ValueError(message)
        if not output_name or Path(output_name).name != output_name:
            message = "stored output filename is invalid"
            raise ValueError(message)
        start = _stored_datetime(item["start"])
        end = _stored_datetime(item["end"])
        if elapsed_time(start, end) <= timedelta():
            message = "stored export range is invalid"
            raise ValueError(message)
        started_at, finished_at = item.get("started_at"), item.get("finished_at")
        return ExportJob(
            id=cast("str", item["id"]),
            camera=CameraInfo(
                id=cast("str", camera["id"]),
                name=cast("str", camera["name"]),
                state=camera.get("state"),
                model=camera.get("model"),
            ),
            start=start,
            end=end,
            speed=cast("str", speed),
            output=self.settings.output_dir / output_name,
            daily=item.get("daily") is True,
            full_day=item.get("full_day", item.get("daily")) is True,
            status=cast("JobStatus", status),
            downloaded_bytes=cast("int", item.get("downloaded_bytes") or 0),
            total_bytes=cast("int | None", item.get("total_bytes")),
            bytes_per_second=cast("float", item.get("bytes_per_second") or 0.0),
            created_at=_stored_datetime(item["created_at"]),
            started_at=_stored_datetime(started_at) if started_at else None,
            finished_at=_stored_datetime(finished_at) if finished_at else None,
            error=cast("str | None", item.get("error")),
            note=cast("str | None", item.get("note")),
        )

    async def _load_jobs(self) -> None:
        try:
            raw = await asyncio.to_thread(self._job_state_file.read_text, encoding="utf-8")
            items = json.loads(raw)["jobs"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            return

        restored_jobs: dict[str, ExportJob] = {}
        changed = False
        for item in items:
            try:
                job = self._stored_job(item)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if not job.terminal:
                if validate_mp4(job.output):
                    # The artifact may have been finalized just before the server stopped.
                    job.status = "completed"
                    job.error = None
                else:
                    job.status = "cancelled"
                    job.error = "The server stopped before this export completed."
                job.bytes_per_second = 0
                job.finished_at = self.settings.now()
                changed = True
            elif job.status == "completed" and not job.output.is_file():
                job.status = "failed"
                job.error = "The exported video is no longer available on the server."
                changed = True
            restored_jobs[job.id] = job

        self.jobs = restored_jobs
        self._trim_jobs(self.jobs)
        if changed:
            await self._persist_jobs()

    async def _persist_jobs(self, jobs: dict[str, ExportJob] | None = None) -> None:
        retained = self.jobs if jobs is None else jobs
        payload = {
            "jobs": [
                {
                    "id": job.id,
                    "camera": {
                        "id": job.camera.id,
                        "name": job.camera.name,
                        "state": job.camera.state,
                        "model": job.camera.model,
                    },
                    "start": job.start.isoformat(),
                    "end": job.end.isoformat(),
                    "speed": job.speed,
                    "output_name": job.output.name,
                    "daily": job.daily,
                    "full_day": job.full_day,
                    "status": job.status,
                    "downloaded_bytes": job.downloaded_bytes,
                    "total_bytes": job.total_bytes,
                    "bytes_per_second": job.bytes_per_second,
                    "created_at": job.created_at.isoformat(),
                    "started_at": job.started_at.isoformat() if job.started_at else None,
                    "finished_at": job.finished_at.isoformat() if job.finished_at else None,
                    "error": job.error,
                    "note": job.note,
                }
                for job in retained.values()
            ]
        }
        try:
            write = asyncio.create_task(
                asyncio.to_thread(self._write_job_state, json.dumps(payload, indent=2, sort_keys=True))
            )
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                # Hold the caller's mutation lock until the writer has finished replacing the file.
                await write
                raise
        except Exception:
            _LOGGER.exception("Failed to persist web export state to %s", self._job_state_file)
            raise

    def _write_job_state(self, serialized: str) -> None:
        write_atomically(self._job_state_file, serialized.encode("utf-8"))

    @staticmethod
    def _prepare_storage_directory(directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f".timelapse-write-test-{secrets.token_hex(8)}.tmp"
        try:
            probe.touch(exist_ok=False)
        finally:
            with suppress(FileNotFoundError):
                probe.unlink()
        # A hard kill leaves hidden temporary downloads, encodes and sample folders, which still count toward the quota.
        for leftover in directory.glob(".*.part"):
            if leftover.is_dir():
                shutil.rmtree(leftover, ignore_errors=True)
                continue
            with suppress(OSError):
                leftover.unlink()

"""Daily Automation policy and calendar-day helpers."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

from chronoclip import ChronoclipError
from chronoclip.automation_registry import (
    AutomationCamera,
    AutomationRegistry,
    DailyAutomation,
    RegistryError,
    canonical_output_directory,
)
from chronoclip.config import Config, ConnectionSettings
from chronoclip.download import default_output_path, validate_mp4
from chronoclip.jobs import CoordinatorJob, ExportJobCoordinator, ExportJobSpec, OutputCollisionError
from chronoclip.protect import CameraInfo

BATCH_MAX_ATTEMPTS = 5
BATCH_BACKOFF_SECONDS = (60.0, 120.0, 240.0, 480.0)
BATCH_JITTER_RATIO = 0.2


@dataclass(frozen=True)
class ResolvedAutomation:
    """Credentials and current cameras resolved immediately before a batch."""

    connection: ConnectionSettings
    cameras: tuple[CameraInfo, ...]


ConnectionResolver = Callable[[DailyAutomation], Awaitable[ResolvedAutomation]]
Exporter = Callable[[str, Config, CameraInfo, Path], Awaitable[None]]
StorageCheck = Callable[[], Awaitable[str | None]]
Sleep = Callable[[float], Awaitable[None]]


def local_day_bounds(day: date, timezone: ZoneInfo | str) -> tuple[datetime, datetime]:
    """Return timezone-aware local midnights surrounding one calendar day."""
    zone = ZoneInfo(timezone) if isinstance(timezone, str) else timezone
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
    return start, end


def elapsed_time(start: datetime, end: datetime) -> timedelta:
    """Measure a range in instants, including any offset changes."""
    return end.astimezone(UTC) - start.astimezone(UTC)


def latest_complete_local_day(now: datetime, timezone: str) -> date:
    """Return the most recent calendar day that fully elapsed in one timezone."""
    return now.astimezone(ZoneInfo(timezone)).date() - timedelta(days=1)


def daily_output_path(config: Config, camera: CameraInfo, directory: Path) -> Path:
    """Build the canonical output path for one completed day's export."""
    return directory / default_output_path(config, camera).name


def seconds_until_next_local_day(now: datetime, timezone: str) -> float:
    """Return the delay until the next midnight in one timezone."""
    local_now = now.astimezone(ZoneInfo(timezone))
    next_midnight = local_day_bounds(local_now.date(), timezone)[1]
    return max(elapsed_time(local_now, next_midnight).total_seconds(), 1.0)


class DailyAutomationEngine:
    """Own catch-up, day retries, and Daily Automation lifecycle transitions."""

    def __init__(
        self,
        registry: AutomationRegistry,
        coordinator: ExportJobCoordinator,
        *,
        resolve_connection: ConnectionResolver,
        exporter: Exporter,
        check_storage: StorageCheck | None = None,
        now: Callable[[], datetime] | None = None,
        sleep: Sleep = asyncio.sleep,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        """Configure the registry, coordinator, and entry-point operations."""
        self.registry = registry
        self.coordinator = coordinator
        self._resolve_connection = resolve_connection
        self._exporter = exporter
        self._check_storage = check_storage
        self._now = now or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._jitter = jitter
        self._admission_lock = asyncio.Lock()

    async def run_due_once(self, selector: str, *, wake: asyncio.Event | None = None) -> bool:
        """Process the oldest due day and return whether every artifact was produced."""
        automation = self.registry.resolve(selector)
        if automation.status != "active":
            return False
        if automation.next_day > latest_complete_local_day(self._now(), automation.timezone):
            return False
        return await self._run_day(automation.id, automation.next_day, wake)

    async def remove(self, selector: str) -> None:
        """Forget an automation after its submitted work drains."""
        async with self._admission_lock:
            automation = self.registry.begin_remove(selector)
            active = [job for job in self.coordinator.jobs if job.spec.automation_id == automation.id]
        await self.coordinator.wait(active)
        self.registry.delete(automation.id)

    async def _run_day(self, automation_id: str, day: date, wake: asyncio.Event | None) -> bool:  # noqa: PLR0911
        first_attempt = min(self.registry.resolve(automation_id).consecutive_failures + 1, BATCH_MAX_ATTEMPTS)
        for attempt in range(first_attempt, BATCH_MAX_ATTEMPTS + 1):
            retry_at = self.registry.resolve(automation_id).next_retry_at
            if retry_at is not None and await self._retry_interrupted(retry_at, wake):
                return False
            automation = self.registry.get(automation_id)
            if automation is None or automation.status != "active":
                return False
            try:
                jobs = await self._submit_day(automation, day)
            except RegistryError:
                raise
            except ChronoclipError as exc:
                if not self._is_current(automation):
                    return False
                error = f"Could not reach UniFi Protect: {exc}"
            else:
                if jobs is None:
                    return False
                await self.coordinator.wait(jobs)

                if not self.registry.contains(automation_id):
                    return False
                failures = [job for job in jobs if job.status != "completed" or not validate_mp4(job.output)]
                if not failures:
                    self.registry.record_success(automation_id, day)
                    return True
                if any(job.status == "cancelled" for job in failures):
                    self.registry.pause(automation_id, "An export was cancelled. Resume to export this day again.")
                    return False
                error = "; ".join(
                    f"{job.spec.camera_name}: "
                    + (job.error or ("saved file is not a valid MP4" if job.status == "completed" else job.status))
                    for job in failures
                )
                error = f"{len(failures)} Export Job(s) failed: {error}"
            if attempt >= BATCH_MAX_ATTEMPTS:
                self.registry.pause(automation_id, f"{error} Paused after {BATCH_MAX_ATTEMPTS} attempts.")
                return False
            active = self.registry.resolve(automation_id).status == "active"
            delay = BATCH_BACKOFF_SECONDS[attempt - 1]
            delay += self._jitter(0, delay * BATCH_JITTER_RATIO)
            self.registry.record_failure(
                automation_id,
                attempt=attempt,
                error=error,
                retry_at=self._now().astimezone(UTC) + timedelta(seconds=delay) if active else None,
            )
        return False

    async def _retry_interrupted(self, retry_at: datetime, wake: asyncio.Event | None) -> bool:
        delay = max(elapsed_time(self._now(), retry_at).total_seconds(), 0.0)
        if wake is None:
            await self._sleep(delay)
            return False
        if wake.is_set():
            return True
        if delay:
            with suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), timeout=delay)
                return True
        return False

    async def _submit_day(  # noqa: PLR0911
        self, automation: DailyAutomation, day: date
    ) -> tuple[CoordinatorJob, ...] | None:
        """Submit every missing artifact, or pause and return None when review is needed."""
        resolved = await self._resolve_or_pause(automation)
        if resolved is None or not self._is_current(automation):
            return None
        try:
            canonical_output_directory(automation.output_path)
        except RegistryError as exc:
            self.registry.pause(automation.id, str(exc))
            return None
        by_id = {camera.id: camera for camera in resolved.cameras}
        config = self._batch_config(resolved.connection, automation, day)
        specs: list[ExportJobSpec] = []
        for selected in automation.cameras:
            camera = by_id.get(selected.id)
            if camera is None:
                self._pause_missing_camera(automation, selected)
                return None
            output = daily_output_path(config, camera, automation.output_path)
            # A manual export may already be making this file.
            await self.coordinator.wait(job for job in self.coordinator.jobs if job.output == output)
            if output.exists():
                if validate_mp4(output):
                    continue
                self.registry.pause(automation.id, f"Invalid artifact collision requires review: {output}")
                return None
            job_id = f"batch:{automation.id}:{day.isoformat()}:{selected.id}"
            specs.append(
                ExportJobSpec.create(
                    output=output,
                    operation=partial(self._exporter, job_id, config, camera),
                    automation_id=automation.id,
                    job_id=job_id,
                    config=config,
                    camera=camera,
                )
            )
        problem = await self._check_storage() if specs and self._check_storage is not None else None
        async with self._admission_lock:
            if not self._is_current(automation):
                return None
            if problem is not None:
                self.registry.pause(automation.id, problem)
                return None
            try:
                return await self.coordinator.submit(specs)
            except OutputCollisionError as exc:
                self.registry.pause(automation.id, f"Export Artifact collision requires review: {exc}")
                return None

    def _is_current(self, automation: DailyAutomation) -> bool:
        return self.registry.get(automation.id) is automation

    @staticmethod
    def _batch_config(connection: ConnectionSettings, automation: DailyAutomation, day: date) -> Config:
        start, end = local_day_bounds(day, automation.timezone)
        if automation.window:
            start, end = (
                datetime.combine(day, time.fromisoformat(value), tzinfo=start.tzinfo) for value in automation.window
            )
        return Config.from_connection(
            connection, speed=automation.speed, start=start, end=end, full_day=automation.window is None
        )

    async def _resolve_or_pause(self, automation: DailyAutomation) -> ResolvedAutomation | None:
        try:
            return await self._resolve_connection(automation)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._is_current(automation):
                return None
            if isinstance(exc, ChronoclipError) and not isinstance(exc, RegistryError):
                raise  # Protect is unreachable or busy: the caller retries it like a failed export
            self.registry.pause(
                automation.id,
                f"The Protect connection could not be resolved: {exc}",
            )
            return None

    def _pause_missing_camera(self, automation: DailyAutomation, camera: AutomationCamera) -> None:
        self.registry.pause(
            automation.id,
            f"Camera {camera.name!r} ({camera.id}) is unavailable. Edit the automation, then Resume it.",
        )

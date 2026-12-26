"""Durable definitions of Daily Automations.

An automation's only durable progress is ``next_day``. Which artifacts exist is
answered by the output directory, so an interrupted day is simply run again.
"""

from __future__ import annotations

import json
import os
import secrets
import unicodedata
import uuid
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from chronoclip import ChronoclipError
from chronoclip.config import SPEED_TO_FPS
from chronoclip.storage import write_atomically

if TYPE_CHECKING:
    from collections.abc import Callable

REGISTRY_VERSION = 3
READABLE_REGISTRY_VERSIONS = frozenset({2, REGISTRY_VERSION})
AUTOMATION_ID_PREFIX = "auto_"
AUTOMATION_ID_HEX_LENGTH = 32
AUTOMATION_STATUSES = frozenset({"active", "paused", "stopped", "removing"})

AutomationStatus = Literal["active", "paused", "stopped", "removing"]


class RegistryError(ChronoclipError, ValueError):
    """Raised when durable automation state is invalid or unavailable."""


@dataclass(frozen=True)
class AutomationCamera:
    """Stable camera identity captured by a Daily Automation."""

    id: str
    name: str

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.name.strip():
            message = "automation cameras require an ID and display name"
            raise RegistryError(message)


@dataclass(frozen=True)
class DailyAutomation:
    """Durable intent to export every completed calendar day."""

    id: str
    name: str
    cameras: tuple[AutomationCamera, ...]
    speed: str
    output_directory: str
    timezone: str
    created_at: datetime
    status: AutomationStatus
    next_day: date
    last_completed_day: date | None = None
    consecutive_failures: int = 0
    next_retry_at: datetime | None = None
    last_error: str | None = None
    window: tuple[str, str] | None = None  # local "HH:MM" start and end; None exports the full day

    @property
    def output_path(self) -> Path:
        """Return the stored canonical output directory."""
        return Path(self.output_directory)


def normalize_display_name(value: str) -> str:
    """Trim and normalize a user-visible automation name."""
    normalized = unicodedata.normalize("NFC", value.strip())
    if not normalized:
        message = "automation name cannot be empty"
        raise RegistryError(message)
    return normalized


def parse_automation_id(value: str) -> str | None:
    """Return a canonical automation ID when the selector has that syntax."""
    if not value.startswith(AUTOMATION_ID_PREFIX):
        return None
    suffix = value.removeprefix(AUTOMATION_ID_PREFIX)
    if len(suffix) != AUTOMATION_ID_HEX_LENGTH:
        return None
    try:
        uuid.UUID(hex=suffix)
    except ValueError:
        return None
    return f"{AUTOMATION_ID_PREFIX}{suffix.lower()}"


def validate_timezone(name: str) -> str:
    """Validate and return one IANA timezone name."""
    try:
        zone = ZoneInfo(name.strip())
    except (ValueError, ZoneInfoNotFoundError) as exc:
        message = f"timezone must be a valid IANA name; got {name!r}"
        raise RegistryError(message) from exc
    if zone.key is None:
        message = f"timezone must be a named IANA zone; got {name!r}"
        raise RegistryError(message)
    return zone.key


def validate_window(start: str, end: str) -> tuple[str, str]:
    """Return a daily window as two "HH:MM" times on the same day."""
    try:
        first, last = time.fromisoformat(start), time.fromisoformat(end)
    except ValueError as exc:
        message = "Daily start and end must be valid times, such as 07:00 and 19:00."
        raise RegistryError(message) from exc
    if first >= last:
        message = "The daily end time must be later than the start time on the same day."
        raise RegistryError(message)
    return f"{first:%H:%M}", f"{last:%H:%M}"


def canonical_output_directory(path: Path, *, must_exist: bool = True) -> Path:
    """Resolve and validate an automation output directory."""
    expanded = path.expanduser()
    if not expanded.is_absolute():
        message = "automation output directory must be absolute"
        raise RegistryError(message)
    try:
        canonical = expanded.resolve(strict=must_exist)
        if must_exist:
            if not canonical.is_dir():
                message = f"automation output directory is not a directory: {canonical}"
                raise RegistryError(message)
            with os.scandir(canonical):
                pass
    except OSError as exc:
        message = f"automation output directory is unavailable: {expanded}: {exc}"
        raise RegistryError(message) from exc
    return canonical


class AutomationRegistry:
    """Validate and atomically persist automation definitions."""

    def __init__(self, path: Path, *, on_pause: Callable[[DailyAutomation], None] | None = None) -> None:
        self.path = path.expanduser().resolve(strict=False)
        self._on_pause = on_pause
        self._automations: dict[str, DailyAutomation] = {}

    def load(self) -> None:
        """Load and validate the registry, quarantining an invalid file."""
        if self.path.parent.exists():
            for leftover in self.path.parent.glob(f".{self.path.name}.*.tmp"):
                with suppress(OSError):
                    leftover.unlink()
        if not self.path.exists():
            self._automations = {}
            return
        try:
            content = self.path.read_bytes()
        except OSError as exc:
            message = f"could not read automation registry {self.path}: {exc}"
            raise RegistryError(message) from exc
        try:
            self._automations = _decode_state(json.loads(content))
        except (KeyError, TypeError, ValueError, AttributeError, RegistryError) as exc:
            quarantined = self._quarantine_invalid()
            message = f"automation registry was invalid and moved to {quarantined}: {exc}"
            raise RegistryError(message) from exc

    def persist(self) -> None:
        """Replace the registry file atomically."""
        payload = {
            "version": REGISTRY_VERSION,
            "automations": [_encode_automation(item) for item in self._automations.values()],
        }
        try:
            content = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
            write_atomically(self.path, content, sync=True)
        except OSError as exc:
            message = f"could not persist automation registry {self.path}: {exc}"
            raise RegistryError(message) from exc

    def list(self) -> tuple[DailyAutomation, ...]:
        """Return automations ordered by display name and ID."""
        return tuple(sorted(self._automations.values(), key=lambda item: (item.name.casefold(), item.id)))

    def contains(self, automation_id: str) -> bool:
        """Return whether a Daily Automation definition is still retained."""
        return automation_id in self._automations

    def get(self, automation_id: str) -> DailyAutomation | None:
        """Return the automation if it still exists."""
        return self._automations.get(automation_id)

    def resolve(self, automation_id: str) -> DailyAutomation:
        """Return the automation with this ID."""
        match = self.get(automation_id)
        if match is None:
            message = f"automation does not exist: {automation_id}"
            raise RegistryError(message)
        return match

    def add(
        self,
        *,
        name: str,
        cameras: tuple[AutomationCamera, ...],
        speed: str,
        output_directory: Path,
        timezone: str,
        now: datetime | None = None,
        next_day: date | None = None,
        window: tuple[str, str] | None = None,
    ) -> DailyAutomation:
        """Validate and persist a new Daily Automation."""
        normalized_name = self._available_name(name)
        unique_cameras = _unique_cameras(cameras)
        if speed not in SPEED_TO_FPS:
            message = f"unsupported automation speed: {speed}"
            raise RegistryError(message)
        canonical = canonical_output_directory(output_directory)
        timezone_name = validate_timezone(timezone)
        window = validate_window(*window) if window else None
        self._reject_overlap(canonical, unique_cameras, speed, window)
        created_at = now or datetime.now(UTC)
        if created_at.tzinfo is None:
            message = "automation creation time must include a timezone"
            raise RegistryError(message)
        automation = DailyAutomation(
            id=f"{AUTOMATION_ID_PREFIX}{uuid.uuid4().hex}",
            name=normalized_name,
            cameras=unique_cameras,
            speed=speed,
            output_directory=str(canonical),
            timezone=timezone_name,
            created_at=created_at,
            status="active",
            next_day=next_day or created_at.astimezone(ZoneInfo(timezone_name)).date() - timedelta(days=1),
            window=window,
        )
        self._commit({**self._automations, automation.id: automation})
        return automation

    def edit(
        self,
        selector: str,
        *,
        name: str | None = None,
        cameras: tuple[AutomationCamera, ...] | None = None,
    ) -> DailyAutomation:
        """Edit the name and cameras."""
        automation = self.resolve(selector)
        updated_name = automation.name if name is None else self._available_name(name, excluding=automation.id)
        updated_cameras = automation.cameras if cameras is None else _unique_cameras(cameras)
        self._reject_overlap(
            automation.output_path, updated_cameras, automation.speed, automation.window, excluding=automation.id
        )
        return self._update(automation, name=updated_name, cameras=updated_cameras)

    def stop(self, selector: str) -> DailyAutomation:
        """Prevent future batches while allowing submitted work to drain."""
        automation = self.resolve(selector)
        if automation.status == "removing":
            message = "an automation being removed cannot be stopped"
            raise RegistryError(message)
        return self._update(automation, status="stopped", next_retry_at=None)

    def resume(self, selector: str) -> DailyAutomation:
        """Resume a paused or stopped automation and reset batch failures."""
        automation = self.resolve(selector)
        if automation.status not in {"paused", "stopped"}:
            message = "only paused or stopped automations can be resumed"
            raise RegistryError(message)
        return self._update(automation, status="active", consecutive_failures=0, next_retry_at=None, last_error=None)

    def skip_to(self, selector: str, resume_day: date, *, now: datetime) -> DailyAutomation:
        """Give up on a paused automation's pending days before resume_day, such as days Protect no longer has."""
        automation = self.resolve(selector)
        if automation.status != "paused":
            message = "only a paused automation can skip days"
            raise RegistryError(message)
        today = now.astimezone(ZoneInfo(automation.timezone)).date()
        if not automation.next_day < resume_day <= today:
            message = f"choose a day after {automation.next_day.isoformat()}, up to {today.isoformat()}"
            raise RegistryError(message)
        return self._update(
            automation,
            status="active",
            next_day=resume_day,
            consecutive_failures=0,
            next_retry_at=None,
            last_error=None,
        )

    def pause(self, selector: str, error: str) -> DailyAutomation:
        """Record a safety failure that requires explicit Resume."""
        automation = self.resolve(selector)
        if automation.status in {"stopped", "removing"}:
            return automation
        paused = self._update(automation, status="paused", next_retry_at=None, last_error=error)
        if automation.status == "active" and self._on_pause is not None:
            self._on_pause(paused)
        return paused

    def record_failure(self, selector: str, *, attempt: int, error: str, retry_at: datetime | None) -> DailyAutomation:
        """Record a failed day and the time its next attempt may start."""
        return self._update(
            self.resolve(selector),
            consecutive_failures=attempt,
            last_error=error,
            next_retry_at=retry_at,
        )

    def record_success(self, selector: str, day: date) -> DailyAutomation:
        """Record the oldest pending day as processed and clear failures."""
        automation = self.resolve(selector)
        if automation.next_day != day:
            message = "Processed Day must advance the oldest pending day exactly once"
            raise RegistryError(message)
        return self._update(
            automation,
            next_day=day + timedelta(days=1),
            last_completed_day=day,
            consecutive_failures=0,
            next_retry_at=None,
            last_error=None,
        )

    def begin_remove(self, selector: str) -> DailyAutomation:
        """Mark an automation for removal so no new work starts."""
        return self._update(self.resolve(selector), status="removing", next_retry_at=None)

    def delete(self, automation_id: str) -> None:
        """Forget a definition; existing artifacts are kept."""
        remaining = {key: value for key, value in self._automations.items() if key != automation_id}
        self._commit(remaining)

    def _update(self, automation: DailyAutomation, **changes: object) -> DailyAutomation:
        updated = replace(automation, **changes)  # pyright: ignore[reportArgumentType]
        self._commit({**self._automations, automation.id: updated})
        return updated

    def _commit(self, automations: dict[str, DailyAutomation]) -> None:
        previous = self._automations
        self._automations = automations
        try:
            self.persist()
        except Exception:
            self._automations = previous
            raise

    def _available_name(self, name: str, *, excluding: str | None = None) -> str:
        normalized = normalize_display_name(name)
        if any(
            item.id != excluding and item.name.casefold() == normalized.casefold()
            for item in self._automations.values()
        ):
            message = f"automation name is already in use: {normalized!r}"
            raise RegistryError(message)
        return normalized

    def _reject_overlap(
        self,
        output: Path,
        cameras: tuple[AutomationCamera, ...],
        speed: str,
        window: tuple[str, str] | None,
        *,
        excluding: str | None = None,
    ) -> None:
        directory = _directory_key(output)
        camera_ids = {camera.id for camera in cameras}
        for existing in self._automations.values():
            if existing.id == excluding or (existing.speed, existing.window) != (speed, window):
                continue
            if _directory_key(existing.output_path) != directory:
                continue
            overlap = camera_ids.intersection(camera.id for camera in existing.cameras)
            if overlap:
                message = (
                    f"automation overlaps retained automation {existing.name!r} for camera "
                    f"{sorted(overlap)[0]} in {output} at {speed}"
                )
                raise RegistryError(message)

    def _quarantine_invalid(self) -> Path:
        quarantined = self.path.with_name(f"{self.path.stem}.invalid-{secrets.token_hex(4)}{self.path.suffix}")
        try:
            self.path.replace(quarantined)
        except OSError as exc:
            message = f"could not quarantine invalid automation registry {self.path}: {exc}"
            raise RegistryError(message) from exc
        return quarantined


def _unique_cameras(cameras: tuple[AutomationCamera, ...]) -> tuple[AutomationCamera, ...]:
    unique = tuple({camera.id: camera for camera in cameras}.values())
    if not unique:
        message = "automation requires at least one camera"
        raise RegistryError(message)
    return unique


def _directory_key(path: Path) -> str:
    return str(path.resolve(strict=False)).casefold()


def _encode_automation(automation: DailyAutomation) -> dict[str, object]:
    return {
        "id": automation.id,
        "name": automation.name,
        "cameras": [asdict(camera) for camera in automation.cameras],
        "connection": {"kind": "web-environment", "value": "default"},  # lets a version 3 build still read this file
        "speed": automation.speed,
        "output_directory": automation.output_directory,
        "timezone": automation.timezone,
        "created_at": automation.created_at.isoformat(),
        "status": automation.status,
        "next_day": automation.next_day.isoformat(),
        "last_completed_day": automation.last_completed_day.isoformat() if automation.last_completed_day else None,
        "consecutive_failures": automation.consecutive_failures,
        "next_retry_at": automation.next_retry_at.isoformat() if automation.next_retry_at else None,
        "last_error": automation.last_error,
        "window": automation.window,
    }


def _decode_state(payload: dict[str, object]) -> dict[str, DailyAutomation]:
    version = payload.get("version")
    if version not in READABLE_REGISTRY_VERSIONS:
        message = f"unsupported automation registry version: {version}"
        raise RegistryError(message)
    automations: dict[str, DailyAutomation] = {}
    batch_owners = {batch["automation_id"] for batch in payload.get("batches", ())}  # type: ignore[union-attr]
    for item in payload["automations"]:  # type: ignore[union-attr]
        automation = _decode_automation(item)
        if automation.id in automations or any(
            existing.name.casefold() == automation.name.casefold() for existing in automations.values()
        ):
            message = f"duplicate automation: {automation.name}"
            raise RegistryError(message)
        if version == 2 and automation.id in batch_owners:  # noqa: PLR2004 - older files only imply this field
            automation = replace(automation, last_completed_day=automation.next_day - timedelta(days=1))
        # A crash during removal leaves nothing to finish: the intent was to forget it.
        if automation.status != "removing":
            automations[automation.id] = automation
    return automations


def _decode_automation(item: dict[str, object]) -> DailyAutomation:
    identifier = str(item["id"])
    if parse_automation_id(identifier) != identifier:
        message = f"invalid automation ID: {identifier}"
        raise RegistryError(message)
    status = item["status"]
    if status not in AUTOMATION_STATUSES:
        message = f"invalid automation status: {status}"
        raise RegistryError(message)
    speed = str(item["speed"])
    if speed not in SPEED_TO_FPS:
        message = f"unsupported automation speed: {speed}"
        raise RegistryError(message)
    retry_at = item.get("next_retry_at")
    completed_day = item.get("last_completed_day")
    window = item.get("window")
    return DailyAutomation(
        id=identifier,
        name=normalize_display_name(str(item["name"])),
        cameras=_unique_cameras(tuple(AutomationCamera(str(c["id"]), str(c["name"])) for c in item["cameras"])),  # type: ignore[union-attr]
        speed=speed,
        output_directory=str(canonical_output_directory(Path(str(item["output_directory"])), must_exist=False)),
        timezone=validate_timezone(str(item["timezone"])),
        created_at=_aware_datetime(item["created_at"]),
        status=status,  # type: ignore[arg-type]
        next_day=date.fromisoformat(str(item["next_day"])),
        last_completed_day=date.fromisoformat(str(completed_day)) if completed_day else None,
        consecutive_failures=int(item.get("consecutive_failures", 0)),  # type: ignore[arg-type]
        next_retry_at=_aware_datetime(retry_at) if retry_at else None,
        last_error=None if item.get("last_error") is None else str(item["last_error"]),
        window=validate_window(*window) if window else None,  # type: ignore[misc]
    )


def _aware_datetime(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    if parsed.utcoffset() is None:
        message = f"stored time must include a timezone: {value}"
        raise RegistryError(message)
    return parsed

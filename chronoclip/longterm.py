"""Long-Term Timelapses: a few Saved Frames a day, kept after Protect deletes the footage."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from chronoclip import ChronoclipError
from chronoclip.automation_registry import AutomationCamera, normalize_display_name, validate_timezone
from chronoclip.encode import concat_input, encode_video, probe_video, temporary_video
from chronoclip.protect import CameraInfo
from chronoclip.schedule import latest_complete_local_day
from chronoclip.storage import write_atomically

MAX_TIMES = 24
MIN_VIDEO_FRAMES = 2
VIDEO_FPS = (12, 24, 30)
RETRY_SECONDS = 60 * 60.0
FAILURES_BEFORE_ALERT = 5
_LOGGER = logging.getLogger(__name__)

# Returns None when Protect confirms it has no recording at that instant.
FrameLoader = Callable[[CameraInfo, datetime], Awaitable[bytes | None]]


@dataclass(frozen=True)
class LongTermTimelapse:
    """Durable intent to save one camera's frame at the same times every day."""

    id: str
    name: str
    camera: AutomationCamera
    times: tuple[str, ...]
    timezone: str
    next_day: date
    missing_frames: int = 0
    failures: int = 0
    last_error: str | None = None


@dataclass(frozen=True)
class LongTermSummary:
    """What the page shows for one timelapse."""

    timelapse: LongTermTimelapse
    frames: int
    size: int
    first_day: date | None
    last_day: date | None
    videos: tuple[tuple[str, int], ...]
    build_percent: float | None
    build_error: str | None


def parse_times(raw: str) -> tuple[str, ...]:
    """Parse comma-separated times of day into sorted, unique "HH:MM" values."""
    try:
        times = sorted({f"{time.fromisoformat(part.strip()):%H:%M}" for part in raw.split(",") if part.strip()})
    except ValueError as exc:
        message = "Enter times such as 12:00, separated by commas."
        raise ValueError(message) from exc
    if not 1 <= len(times) <= MAX_TIMES:
        message = f"Enter between 1 and {MAX_TIMES} times."
        raise ValueError(message)
    return tuple(times)


class LongTermTimelapses:
    """Save frames as days complete and build videos from them."""

    def __init__(
        self,
        data_dir: Path,
        output_dir: Path,
        *,
        load_frame: FrameLoader,
        on_change: Callable[[], None],
        alert: Callable[[str], None],
        now: Callable[[], datetime],
    ) -> None:
        """Configure storage and the operations supplied by the web app."""
        self._state_file = data_dir / "long-term.json"
        self._frames_dir = data_dir / "frames"
        self._output_dir = output_dir
        self._load_frame = load_frame
        self._on_change = on_change
        self._alert = alert
        self._now = now
        self._wake = asyncio.Event()
        self._builds: dict[str, asyncio.Task[None]] = {}
        self._build_percent: dict[str, float] = {}
        self._build_errors: dict[str, str] = {}
        self.items: dict[str, LongTermTimelapse] = {}

    def load(self) -> None:
        """Read the definitions, refusing to start with a damaged file rather than forgetting them."""
        try:
            stored = json.loads(self._state_file.read_text(encoding="utf-8"))["timelapses"]
            items = [
                LongTermTimelapse(
                    **{
                        **item,
                        "camera": AutomationCamera(**item["camera"]),
                        "times": parse_times(",".join(item["times"])),
                        "timezone": validate_timezone(item["timezone"]),
                        "next_day": date.fromisoformat(item["next_day"]),
                    }
                )
                for item in stored
            ]
        except FileNotFoundError:
            return
        except (KeyError, TypeError, ValueError) as exc:
            message = f"{self._state_file} is damaged. Repair it, or move it away to start without it: {exc}"
            raise ChronoclipError(message) from exc
        self.items = {item.id: item for item in items}

    def _commit(self, items: dict[str, LongTermTimelapse]) -> None:
        payload = {"timelapses": [{**asdict(item), "next_day": item.next_day.isoformat()} for item in items.values()]}
        write_atomically(self._state_file, json.dumps(payload, ensure_ascii=False, indent=2).encode(), sync=True)
        self.items = items
        self._on_change()

    def _update(self, item: LongTermTimelapse, **changes: Any) -> None:  # noqa: ANN401 - forwarded to replace
        # The timelapse may have been deleted while its frame was loading.
        if item.id in self.items:
            self._commit({**self.items, item.id: replace(self.items[item.id], **changes)})

    def get(self, timelapse_id: str) -> LongTermTimelapse:
        """Return one timelapse by ID."""
        item = self.items.get(timelapse_id)
        if item is None:
            message = "That long-term timelapse no longer exists."
            raise ValueError(message)
        return item

    def create(self, name: str, camera: CameraInfo, times: str, start: date, timezone: str) -> LongTermTimelapse:
        """Start saving frames, beginning with a day Protect may still have."""
        if start > self._now().date():
            message = "The first day cannot be in the future."
            raise ValueError(message)
        item = LongTermTimelapse(
            id=secrets.token_hex(4),
            name=normalize_display_name(name),
            camera=AutomationCamera(camera.id, camera.name),
            times=parse_times(times),
            timezone=timezone,
            next_day=start,
        )
        self._commit({**self.items, item.id: item})
        self._wake.set()
        return item

    async def remove(self, timelapse_id: str) -> None:
        """Forget a timelapse and delete its frames; videos already built are kept."""
        item = self.get(timelapse_id)
        build = self._builds.get(item.id)
        if build is not None:
            build.cancel()
            await asyncio.wait([build])
        self._commit({key: value for key, value in self.items.items() if key != item.id})
        self._build_errors.pop(item.id, None)
        directory = self._frames_dir / item.id
        if directory.exists():
            await asyncio.to_thread(shutil.rmtree, directory)

    def retry(self, timelapse_id: str, *, skip_day: bool) -> None:
        """Try a failing day again now, or give up on it and continue with the next one."""
        item = self.get(timelapse_id)
        if item.last_error is None:
            message = "This long-term timelapse has no failed day."
            raise ValueError(message)
        changes: dict[str, Any] = {"failures": 0, "last_error": None}
        if skip_day:
            changes |= {
                "next_day": item.next_day + timedelta(days=1),
                "missing_frames": item.missing_frames + len(self._unsaved_times(item)),
            }
        self._update(item, **changes)
        self._wake.set()

    async def run(self) -> None:
        """Save due frames until cancelled, retrying failed days every hour."""
        while True:
            self._wake.clear()
            for timelapse_id in list(self.items):
                try:
                    await self._catch_up(timelapse_id)
                except Exception as exc:
                    _LOGGER.exception("Long-Term Timelapse %s failed unexpectedly", timelapse_id)
                    with suppress(OSError):
                        self._record_failure(timelapse_id, f"Unexpected error: {exc}")
            with suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), RETRY_SECONDS)

    async def _catch_up(self, timelapse_id: str) -> None:
        while True:
            item = self.items.get(timelapse_id)
            if item is None or item.next_day > latest_complete_local_day(self._now(), item.timezone):
                return
            missing = 0
            for value in self._unsaved_times(item):
                instant = datetime.combine(item.next_day, time.fromisoformat(value), tzinfo=ZoneInfo(item.timezone))
                try:
                    image = await self._load_frame(CameraInfo(item.camera.id, item.camera.name, None, None), instant)
                    if self.items.get(timelapse_id) is not item:
                        break  # deleted, or skipped to another day, while loading
                    if image is None:
                        missing += 1
                    else:
                        write_atomically(self._frame_path(item, value), image)
                except (ChronoclipError, OSError) as exc:
                    self._record_failure(timelapse_id, str(exc) or type(exc).__name__)
                    return
            else:
                self._update(
                    item,
                    next_day=item.next_day + timedelta(days=1),
                    missing_frames=item.missing_frames + missing,
                    failures=0,
                    last_error=None,
                )

    def _record_failure(self, timelapse_id: str, error: str) -> None:
        item = self.items.get(timelapse_id)
        if item is None:
            return
        self._update(item, failures=item.failures + 1, last_error=error)
        if item.failures + 1 == FAILURES_BEFORE_ALERT:
            self._alert(
                f"The long-term timelapse {item.name!r} cannot save its frames for {item.next_day.isoformat()}. "
                f"It keeps trying every hour. {error}"
            )

    def _frame_path(self, item: LongTermTimelapse, value: str) -> Path:
        return self._frames_dir / item.id / f"{item.next_day.isoformat()}T{value.replace(':', '')}.jpg"

    def _unsaved_times(self, item: LongTermTimelapse) -> list[str]:
        return [value for value in item.times if not self._frame_path(item, value).exists()]

    def frames(self, timelapse_id: str) -> list[Path]:
        """Return saved frames, oldest first."""
        return sorted((self._frames_dir / timelapse_id).glob("[0-9]*.jpg"))

    def summaries(self) -> list[LongTermSummary]:
        """Read every timelapse's progress from disk."""
        return [self._summary(item) for item in sorted(self.items.values(), key=lambda item: item.name.casefold())]

    def _summary(self, item: LongTermTimelapse) -> LongTermSummary:
        frames = self.frames(item.id)
        size = 0
        videos: list[tuple[float, str, int]] = []
        for path in frames:
            with suppress(FileNotFoundError):
                size += path.stat().st_size
        for path in self._output_dir.glob(f"longterm_*_{item.id}_*.mp4"):
            with suppress(FileNotFoundError):
                info = path.stat()
                videos.append((info.st_mtime, path.name, info.st_size))
        return LongTermSummary(
            timelapse=item,
            frames=len(frames),
            size=size,
            first_day=_frame_day(frames[0]) if frames else None,
            last_day=_frame_day(frames[-1]) if frames else None,
            videos=tuple((name, video_size) for _modified, name, video_size in sorted(videos, reverse=True)),
            build_percent=self._build_percent.get(item.id),
            build_error=self._build_errors.get(item.id),
        )

    def build(
        self, timelapse_id: str, first: date, last: date, fps: int, *, codec: str, gpu: bool, slot: asyncio.Semaphore
    ) -> None:
        """Start building a video from the frames saved between two days."""
        item = self.get(timelapse_id)
        if item.id in self._builds:
            message = "A video is already being built for this long-term timelapse."
            raise ValueError(message)
        if fps not in VIDEO_FPS:
            message = "Choose a supported frame rate."
            raise ValueError(message)
        frames = [path for path in self.frames(item.id) if first <= _frame_day(path) <= last]
        if len(frames) < MIN_VIDEO_FRAMES:
            message = f"Choose days with at least {MIN_VIDEO_FRAMES} saved frames."
            raise ValueError(message)
        safe_name = re.sub(r"[^\w-]+", "_", item.name).strip("_-")[:48] or "timelapse"
        days = f"{_frame_day(frames[0]):%Y_%m_%d}_{_frame_day(frames[-1]):%Y_%m_%d}"
        output = self._output_dir / f"longterm_{safe_name}_{item.id}_{days}_{fps}fps.mp4"
        if output.exists():
            message = f"{output.name} already exists. Delete it under Exports to build it again."
            raise ValueError(message)
        self._build_errors.pop(item.id, None)
        self._build_percent[item.id] = 0.0
        self._builds[item.id] = asyncio.create_task(self._build(item, frames, output, fps, codec, gpu, slot))
        self._on_change()

    async def _build(
        self,
        item: LongTermTimelapse,
        frames: list[Path],
        output: Path,
        fps: int,
        codec: str,
        gpu: bool,  # noqa: FBT001
        slot: asyncio.Semaphore,
    ) -> None:
        def report(percent: float) -> None:
            self._build_percent[item.id] = percent
            self._on_change()

        temporary = None
        try:
            async with slot:
                info = await probe_video(frames[-1])
                # A replaced camera can change the frame size, but one video needs one even size.
                size = f"{info.width // 2 * 2}:{info.height // 2 * 2}"
                filters = (
                    f"scale={size}:force_original_aspect_ratio=decrease:out_range=tv",
                    f"pad={size}:(ow-iw)/2:(oh-ih)/2",
                    "setsar=1",
                )
                temporary = temporary_video(output)
                with tempfile.NamedTemporaryFile("w", suffix=".txt") as listing:
                    listing.writelines(f"file '{path}'\n" for path in frames)
                    listing.flush()
                    await encode_video(
                        ("-r", str(fps), *concat_input(Path(listing.name))),
                        temporary,
                        codec,
                        gpu=gpu,
                        frames=len(frames),
                        on_progress=report,
                        filters=filters,
                    )
                temporary.replace(output)
        except (ChronoclipError, OSError) as exc:
            _LOGGER.warning("Could not build %s", output.name, exc_info=True)
            self._build_errors[item.id] = f"Could not build the video: {exc}"
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            self._builds.pop(item.id, None)
            self._build_percent.pop(item.id, None)
            self._on_change()

    async def close(self) -> None:
        """Stop builds that are still running; they can be started again."""
        builds = list(self._builds.values())
        for build in builds:
            build.cancel()
        await asyncio.gather(*builds, return_exceptions=True)


def _frame_day(path: Path) -> date:
    return date.fromisoformat(path.stem[:10])

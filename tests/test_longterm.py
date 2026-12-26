from __future__ import annotations

import asyncio
import shutil
import subprocess
from datetime import date, datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest

from chronoclip import ChronoclipError, encode
from chronoclip.longterm import FAILURES_BEFORE_ALERT, LongTermTimelapses, parse_times
from chronoclip.protect import CameraInfo

if TYPE_CHECKING:
    from pathlib import Path

ZONE = ZoneInfo("America/New_York")
CAMERA = CameraInfo("camera-1", "Garden", None, None)
NOW = datetime(2026, 6, 4, 9, tzinfo=ZONE)


class _Loader:
    def __init__(self) -> None:
        self.asked: list[datetime] = []
        self.missing: set[date] = set()
        self.error: str | None = None

    async def __call__(self, _camera: CameraInfo, instant: datetime) -> bytes | None:
        self.asked.append(instant)
        if self.error:
            raise ChronoclipError(self.error)
        return None if instant.date() in self.missing else b"jpeg"


def _timelapses(tmp_path: Path, loader: _Loader, alerts: list[str] | None = None) -> LongTermTimelapses:
    output = tmp_path / "exports"
    output.mkdir(exist_ok=True)
    return LongTermTimelapses(
        tmp_path,
        output,
        load_frame=loader,
        on_change=lambda: None,
        alert=(alerts if alerts is not None else []).append,
        now=lambda: NOW,
    )


def _catch_up(timelapses: LongTermTimelapses, timelapse_id: str) -> None:
    asyncio.run(timelapses._catch_up(timelapse_id))


def test_times_are_sorted_unique_and_validated() -> None:
    assert parse_times("15:00, 9:00".replace("9:00", "09:00") + ",15:00,") == ("09:00", "15:00")
    for raw in ("", "noon", "25:00", ",".join(f"{hour:02}:{minute:02}" for hour in range(5) for minute in range(5))):
        with pytest.raises(ValueError, match="Enter"):
            parse_times(raw)


def test_catches_up_to_yesterday_and_counts_missing_recordings(tmp_path: Path) -> None:
    loader = _Loader()
    loader.missing = {date(2026, 6, 2)}
    timelapses = _timelapses(tmp_path, loader)
    item = timelapses.create("Garden", CAMERA, "09:00,15:00", date(2026, 6, 1), ZONE.key)
    _catch_up(timelapses, item.id)

    names = [path.name for path in timelapses.frames(item.id)]
    assert names == ["2026-06-01T0900.jpg", "2026-06-01T1500.jpg", "2026-06-03T0900.jpg", "2026-06-03T1500.jpg"]
    assert loader.asked[0] == datetime(2026, 6, 1, 9, tzinfo=ZONE)

    restarted = _timelapses(tmp_path, loader)
    restarted.load()
    stored = restarted.get(item.id)
    assert (stored.next_day, stored.missing_frames, stored.times) == (date(2026, 6, 4), 2, ("09:00", "15:00"))


def test_a_failing_day_is_kept_alerts_once_and_can_be_skipped(tmp_path: Path) -> None:
    loader, alerts = _Loader(), []
    timelapses = _timelapses(tmp_path, loader, alerts)
    item = timelapses.create("Garden", CAMERA, "12:00", date(2026, 6, 2), ZONE.key)
    loader.error = "Protect is offline"
    for _ in range(FAILURES_BEFORE_ALERT + 2):
        _catch_up(timelapses, item.id)
    assert timelapses.get(item.id).next_day == date(2026, 6, 2)
    assert len(alerts) == 1
    assert "Protect is offline" in alerts[0]

    loader.error = None
    timelapses.retry(item.id, skip_day=True)
    _catch_up(timelapses, item.id)
    assert [path.name for path in timelapses.frames(item.id)] == ["2026-06-03T1200.jpg"]
    assert timelapses.get(item.id).missing_frames == 1


def test_deleting_removes_frames_but_not_videos(tmp_path: Path) -> None:
    timelapses = _timelapses(tmp_path, _Loader())
    item = timelapses.create("Garden", CAMERA, "12:00", date(2026, 6, 1), ZONE.key)
    _catch_up(timelapses, item.id)
    video = tmp_path / "exports" / f"longterm_Garden_{item.id}_2026_06_01_2026_06_03_24fps.mp4"
    video.write_bytes(b"video")
    assert timelapses.summaries()[0].videos == ((video.name, 5),)
    asyncio.run(timelapses.remove(item.id))
    assert not (tmp_path / "frames" / item.id).exists()
    assert video.exists()
    assert not timelapses.items


def test_deleting_while_a_frame_loads_does_not_bring_it_back(tmp_path: Path) -> None:
    timelapses = _timelapses(tmp_path, _Loader())
    item = timelapses.create("Garden", CAMERA, "12:00", date(2026, 6, 1), ZONE.key)

    async def load(_camera: CameraInfo, _instant: datetime) -> bytes:
        await timelapses.remove(item.id)
        return b"jpeg"

    timelapses._load_frame = load
    _catch_up(timelapses, item.id)
    assert not timelapses.items
    assert not (tmp_path / "frames" / item.id).exists()


def test_a_damaged_state_file_is_reported_and_kept(tmp_path: Path) -> None:
    (tmp_path / "long-term.json").write_text('{"timelapses": [{"id": 1}]}')
    with pytest.raises(ChronoclipError, match="is damaged"):
        _timelapses(tmp_path, _Loader()).load()
    assert (tmp_path / "long-term.json").exists()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_builds_one_video_from_frames_of_different_sizes(tmp_path: Path) -> None:
    timelapses = _timelapses(tmp_path, _Loader())
    item = timelapses.create("Garden's year", CAMERA, "12:00", date(2026, 6, 4), ZONE.key)
    frames = tmp_path / "frames" / item.id
    frames.mkdir(parents=True)
    for day, size in ((1, "320x240"), (2, "641x361"), (3, "641x361")):
        command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}", "-frames:v", "1"]
        subprocess.run([*command, str(frames / f"2026-06-0{day}T1200.jpg")], check=True)  # noqa: S603 - fixed test command

    async def scenario() -> None:
        first, last, slot = date(2026, 6, 1), date(2026, 6, 3), asyncio.Semaphore(1)
        timelapses.build(item.id, first, last, 24, codec="h264", gpu=False, slot=slot)
        with pytest.raises(ValueError, match="already being built"):
            timelapses.build(item.id, first, last, 24, codec="h264", gpu=False, slot=slot)
        await asyncio.gather(*timelapses._builds.values())
        with pytest.raises(ValueError, match="already exists"):
            timelapses.build(item.id, first, last, 24, codec="h264", gpu=False, slot=slot)
        summary = timelapses.summaries()[0]
        assert summary.build_error is None
        info = await encode.probe_video(tmp_path / "exports" / summary.videos[0][0])
        assert (info.width, info.height, info.frames) == (640, 360, 3)

    asyncio.run(scenario())

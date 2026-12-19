from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from chronoclip.config import Config
from chronoclip.protect import CameraInfo
from chronoclip.schedule import (
    daily_output_path,
    latest_complete_local_day,
    local_day_bounds,
    seconds_until_next_local_day,
)

if TYPE_CHECKING:
    from pathlib import Path


def _config(start: datetime, end: datetime) -> Config:
    return Config(
        instance_url="https://protect.local",
        token="token",  # noqa: S106
        username="user",
        password="password",  # noqa: S106
        verify_ssl=True,
        speed="600x",
        start=start,
        end=end,
        full_day=True,
    )


def test_local_day_helpers_create_calendar_day_and_daily_output(tmp_path: Path) -> None:
    start, end = local_day_bounds(date(2026, 7, 11), "UTC")
    config = _config(start, end)
    camera = CameraInfo(id="camera-1", name="Front Door", state=None, model=None)

    assert (end - start).days == 1
    assert daily_output_path(config, camera, tmp_path) == (
        tmp_path / "timelapse_Front_Door_2026_07_11_2026_07_12_600x_6bf6f341d9a3.mp4"
    )


def test_latest_complete_local_day_uses_previous_calendar_date() -> None:
    now = datetime(2026, 7, 13, 15, tzinfo=UTC)

    assert latest_complete_local_day(now, "UTC") == date(2026, 7, 12)


def test_scheduler_waits_until_midnight_across_offset_changes() -> None:
    spring = datetime(2026, 3, 8, 5, tzinfo=UTC)
    fall = datetime(2026, 11, 1, 4, tzinfo=UTC)

    assert seconds_until_next_local_day(spring, "America/New_York") == 23 * 3600
    assert seconds_until_next_local_day(fall, "America/New_York") == 25 * 3600

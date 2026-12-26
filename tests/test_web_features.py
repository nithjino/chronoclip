"""Web tests for alerts, Keep, daytime automations, compression and long-term timelapses."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from contextlib import suppress
from dataclasses import replace
from datetime import date, datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest

from chronoclip import ChronoclipError, web_state
from chronoclip.alerts import send_alert
from chronoclip.automation_registry import AutomationCamera, AutomationRegistry, RegistryError
from chronoclip.schedule import DailyAutomationEngine
from chronoclip.web import create_app
from chronoclip.web_state import ExportJob, WebSettings, WebState
from tests.test_web import _app, _cameras, _client, _export, _settings, _thumbnail, _wait_for_completed_jobs

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

DAY = {"camera_ids": "camera-1", "range_mode": "full-day", "day": "2026-01-02"}
MP4 = b"\x00\x00\x00\x18ftypmp42"


def _state(settings: WebSettings, **options: object) -> WebState:
    defaults = {"camera_loader": _cameras, "thumbnail_loader": _thumbnail, "exporter": _export}
    return WebState(settings, **{**defaults, **options})  # type: ignore[arg-type]


def _wait_for(condition: Callable[[], object]) -> None:
    deadline = time.monotonic() + 3
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


# ---------- Alerts ----------
async def _post_to_local_webhook(status: str) -> dict[str, str]:
    received: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        length = int(re.search(rb"content-length: (\d+)", head.lower())[1])  # type: ignore[index]
        received.append(await reader.readexactly(length))
        writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        await send_alert(f"http://127.0.0.1:{port}/secret", "x" * 5000)
    return json.loads(received[0])


def test_alert_uses_the_field_names_common_services_read() -> None:
    payload = asyncio.run(_post_to_local_webhook("204 No Content"))
    assert set(payload) == {"title", "message", "text", "content"}
    assert len(payload["content"]) == 1500


def test_alert_errors_never_reveal_the_webhook_url() -> None:
    with pytest.raises(ChronoclipError, match="answered HTTP 404") as rejected:
        asyncio.run(_post_to_local_webhook("404 Not Found"))
    with pytest.raises(ChronoclipError, match="Could not reach") as unreachable:
        asyncio.run(send_alert("http://127.0.0.1:1/secret", "hello"))
    with pytest.raises(ChronoclipError, match="Could not reach") as invalid:
        asyncio.run(send_alert("not-a-url-secret", "hello"))
    for error in (rejected, unreachable, invalid):
        assert "secret" not in str(error.value)


def test_pausing_an_automation_sends_one_alert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    async def capture(_url: str, message: str) -> None:
        sent.append(message)
        if len(sent) == 1:
            error = "network is down"
            raise ChronoclipError(error)

    monkeypatch.setattr(web_state, "send_alert", capture)
    monkeypatch.setattr(web_state, "ALERT_RETRY_SECONDS", (0.0,))
    settings = replace(_settings(tmp_path), webhook_url="https://hooks.example/secret", web_storage_quota_mib=0)
    assert "secret" not in repr(settings)
    state = _state(settings)
    with _client(create_app(settings, state=state)) as client:
        client.post("/actions/automations", data={"automation_name": "Garden", "camera_ids": "camera-1"})
        _wait_for(lambda: len(sent) == 2)
        automation = next(iter(state.automations.values()))
        state._automation_registry.pause(automation.id, "again")
        assert client.post("/actions/alerts/test").status_code in {200, 502}
    assert sent[0] == sent[1]
    assert "'Garden' is paused. Export storage is full" in sent[0]
    assert len(sent) == 2


# ---------- Keep ----------
def test_kept_exports_survive_retention_until_released(tmp_path: Path) -> None:
    settings = replace(_settings(tmp_path), web_retention_days=30)
    settings.output_dir.mkdir(parents=True)
    for name in ("kept.mp4", "old.mp4"):
        (settings.output_dir / name).write_bytes(MP4)
        os.utime(settings.output_dir / name, (0, 0))
    (settings.output_dir / ".kept.mp4.keep").touch()
    state = _state(settings)
    with _client(create_app(settings, state=state)) as client:
        assert (settings.output_dir / "kept.mp4").exists()
        assert not (settings.output_dir / "old.mp4").exists()
        assert 'aria-pressed="true"' in client.get("/partials/older-exports").text
        assert client.delete("/actions/files/kept.mp4/keep").status_code == 200
        assert 'aria-pressed="false"' in client.get("/partials/older-exports").text
        assert client.post("/actions/files/missing.mp4/keep").status_code == 404
        assert client.post("/actions/files/..%2Fweb-jobs.json/keep").status_code == 404
        asyncio.run(state.prune_exports())
    assert not (settings.output_dir / "kept.mp4").exists()


def test_deleting_a_kept_export_forgets_the_mark(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    with _client(app) as client:
        client.post("/actions/export", data=DAY)
        _wait_for_completed_jobs(client, state)
        job = next(iter(state.jobs.values()))
        assert client.post(f"/actions/files/{job.output.name}/keep").status_code == 200
        assert job.kept
        assert client.delete(f"/actions/jobs/{job.id}").status_code == 200
        assert not job.kept
    assert list(state.settings.output_dir.iterdir()) == []


# ---------- Daytime automations ----------
def _daytime(window: tuple[str, str] | None) -> dict[str, str]:
    data = {"automation_name": f"Garden {window}", "camera_ids": "camera-1"}
    if window:
        data |= {"window_mode": "daytime", "window_start": window[0], "window_end": window[1]}
    return data


def test_daytime_automation_exports_only_its_hours(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    with _client(app) as client:
        for window in (("19:00", "07:00"), ("07:00", "07:00"), ("early", "late")):
            assert client.post("/actions/automations", data=_daytime(window)).status_code == 400
        assert client.post("/actions/automations", data=_daytime(("07:00", "19:00"))).status_code == 200
        assert client.post("/actions/automations", data=_daytime(("07:00", "19:00"))).status_code == 400
        # A full day has another filename, so both can run for one camera and speed.
        assert client.post("/actions/automations", data=_daytime(None)).status_code == 200
        _wait_for(lambda: len(state.jobs) == 2)
        assert "07:00\u201319:00" in client.get("/partials/automations").text
    daytime = next(job for job in state.jobs.values() if not job.full_day)
    assert (daytime.start.hour, daytime.end.hour, daytime.start.date()) == (7, 19, daytime.end.date())
    assert "_07_00_00_" in daytime.output.name

    registry = AutomationRegistry(state.settings.data_dir / "web-automations.json")
    registry.load()
    assert {item.window for item in registry.list()} == {None, ("07:00", "19:00")}


def test_daytime_hours_follow_the_clock_across_dst(tmp_path: Path) -> None:
    registry = AutomationRegistry(tmp_path / "automations.json")
    automation = registry.add(
        name="Garden",
        cameras=(AutomationCamera("camera-1", "Garden"),),
        speed="600x",
        output_directory=tmp_path,
        timezone="America/New_York",
        window=("01:00", "04:00"),
    )
    config = DailyAutomationEngine._batch_config(
        _settings(tmp_path).connection_settings(), automation, date(2026, 3, 8)
    )
    assert (config.end.timestamp() - config.start.timestamp()) / 3600 == 2
    with pytest.raises(RegistryError, match="overlaps"):
        registry.add(
            name="Same hours",
            cameras=automation.cameras,
            speed="600x",
            output_directory=tmp_path,
            timezone="America/New_York",
            window=("01:00", "04:00"),
        )


def test_retrying_a_daytime_export_keeps_its_hours(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    zone = state.settings.timezone
    with _client(app) as client:
        camera = asyncio.run(_cameras(state.settings.connection_settings()))[0]
        start, end = datetime(2026, 1, 2, 7, tzinfo=zone), datetime(2026, 1, 2, 19, tzinfo=zone)
        output = state.settings.output_dir / "failed.mp4"
        state.jobs["failed-job"] = ExportJob(
            "failed-job", camera, start, end, "600x", output, daily=True, status="failed"
        )
        assert client.post("/actions/jobs/failed-job/retry").status_code == 200
        _wait_for(lambda: any(job.status == "completed" for job in state.jobs.values()))
    retried = next(job for job in state.jobs.values() if job.status == "completed")
    assert "_07_00_00_" in retried.output.name
    assert retried.daily


# ---------- Compression ----------
def _compressing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compress: object, speed: str = "600x") -> WebState:
    monkeypatch.setattr(web_state, "compress_video", compress)
    settings = replace(_settings(tmp_path), compress="av1")
    state = _state(settings)
    with _client(create_app(settings, state=state)) as client:
        client.post("/actions/export", data={**DAY, "speed": speed})
        _wait_for(lambda: any(job.terminal or job.compress_percent == 40 for job in state.jobs.values()))
        job = next(iter(state.jobs.values()))
        if not job.terminal:
            assert "Compressing" in client.get("/partials/activity").text
            response = client.post(f"/actions/jobs/{job.id}/cancel")
            assert "Its MP4 was kept" in response.text
        assert job.note is None or job.note[:20] in client.get("/partials/jobs").text
    return state


def test_exports_are_compressed_and_say_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def compress(*_args: object, **_options: object) -> str:
        return "Compressed from 600.0 MiB on the GPU."

    state = _compressing(tmp_path, monkeypatch, compress)
    restored = _state(state.settings)
    asyncio.run(restored._load_jobs())
    assert next(iter(restored.jobs.values())).note == "Compressed from 600.0 MiB on the GPU."


def test_realtime_exports_are_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def compress(*_args: object, **_options: object) -> str:
        pytest.fail("1x exports are already compressed")

    assert next(iter(_compressing(tmp_path, monkeypatch, compress, "1x").jobs.values())).note is None


def test_failed_compression_keeps_the_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def compress(*_args: object, **_options: object) -> str:
        message = "ffmpeg is not installed on the server"
        raise ChronoclipError(message)

    job = next(iter(_compressing(tmp_path, monkeypatch, compress).jobs.values()))
    assert (job.status, job.output.read_bytes()) == ("completed", b"video")
    assert "ffmpeg is not installed" in (job.note or "")


def test_cancelling_compression_keeps_the_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def compress(*_args: object, on_progress: Callable[[float], None], **_options: object) -> str:
        on_progress(40)
        await asyncio.sleep(60)
        return ""

    job = next(iter(_compressing(tmp_path, monkeypatch, compress).jobs.values()))
    assert (job.status, job.output.read_bytes(), job.compress_percent) == ("completed", b"video", None)


def test_unknown_codec_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TIMELAPSE_COMPRESS", "hevc")
    with pytest.raises(ValueError, match="must be off, h264 or av1"):
        WebSettings.from_environment()


# ---------- Long-term timelapses ----------
def test_long_term_timelapse_from_the_page(tmp_path: Path) -> None:
    async def frame(_camera: object, _instant: datetime) -> bytes:
        return b"jpeg"

    settings = _settings(tmp_path)
    state = _state(settings, frame_loader=frame)
    today = datetime.now(ZoneInfo("UTC")).date()
    form = {"name": "Garden", "camera_id": "camera-1", "times": "12:00", "start_day": str(today.replace(day=1))}
    with _client(create_app(settings, state=state)) as client:
        for bad in ({"times": "noon"}, {"start_day": "soon"}, {"camera_id": "gone"}, {"name": " "}):
            assert client.post("/actions/long-term", data={**form, **bad}).status_code == 400
        assert client.post("/actions/long-term", data=form).status_code == 200
        item = next(iter(state.long_term.items.values()))
        _wait_for(lambda: state.long_term.get(item.id).next_day == today)
        assert "Garden" in client.get("/partials/long-term").text
        frames = client.get(f"/long-term/{item.id}/frame")
        assert frames.status_code == (200 if today.day > 1 else 404)
        assert client.get("/long-term/..%2Fexports/frame").status_code == 404
        build = {"first_day": "2020-01-01", "last_day": "2020-01-02"}
        assert client.post(f"/actions/long-term/{item.id}/build", data=build).status_code == 400
        assert client.post(f"/actions/long-term/{item.id}/skip").status_code == 400
        assert client.delete(f"/actions/long-term/{item.id}").status_code == 200
        assert "No long-term timelapses yet" in client.get("/partials/long-term").text
    with suppress(FileNotFoundError):
        assert not list((settings.data_dir / "frames").iterdir())

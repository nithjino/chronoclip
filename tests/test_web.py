from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from uiprotect.exceptions import NvrError

from chronoclip import ChronoclipError, OperationTimeoutError, __version__, protect, service
from chronoclip.automation_registry import AutomationCamera
from chronoclip.download import DownloadProgress
from chronoclip.protect import CameraInfo, ProtectClients, RecordingSnapshotNotFound
from chronoclip.service import CameraThumbnail
from chronoclip.web import APP_CSS_VERSION, create_app, main
from chronoclip.web_state import ExportJob, JobStatus, WebCapacityError, WebSettings, WebState

if TYPE_CHECKING:
    from pathlib import Path

    import uvicorn
    from fastapi import FastAPI

    from chronoclip.config import Config, ConnectionSettings


def _settings(tmp_path: Path, *, web_password: str | None = None, configured: bool = True) -> WebSettings:
    return WebSettings(
        instance_url="https://protect.local/proxy/protect/integration/v1" if configured else "",
        token="integration-token" if configured else "",
        username="local-user" if configured else "",
        password="protect-password" if configured else "",
        verify_ssl=True,
        request_timeout_seconds=0,
        max_download_mib=10240,
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "data" / "exports",
        web_username="viewer",
        web_password=web_password,
    )


async def _cameras(_config: Config | ConnectionSettings) -> list[CameraInfo]:
    return [
        CameraInfo(id="camera-1", name="Front Door", state="CONNECTED", model="G5 Pro"),
        CameraInfo(id="camera-2", name="Back Yard", state="CONNECTED", model="G4 Bullet"),
    ]


async def _thumbnail(
    _config: ConnectionSettings, _camera: CameraInfo, _timestamp: datetime, **_options: bool
) -> CameraThumbnail:
    return CameraThumbnail(b"jpeg-data", "exact")


async def _export(
    _config: Config,
    _camera: CameraInfo,
    output: Path,
    progress_callback: object,
) -> None:
    assert callable(progress_callback)
    progress_callback(DownloadProgress(5, 10, 5.0))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"video")  # noqa: ASYNC240 - synchronous test double


def _app(tmp_path: Path, *, web_password: str | None = None, configured: bool = True) -> tuple[FastAPI, WebState]:
    settings = _settings(tmp_path, web_password=web_password, configured=configured)
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)
    return create_app(settings, state=state), state


async def state_finished(state: WebState) -> None:
    await state._coordinator.wait(job for job in state._coordinator.jobs if not job.terminal)


def _client(app: FastAPI, *, host: str = "127.0.0.1") -> TestClient:
    return TestClient(app, base_url="http://localhost", client=(host, 50000))


def _wait_for_completed_jobs(client: TestClient, state: WebState) -> str:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if state.jobs and all(job.status == "completed" for job in state.jobs.values()):
            return client.get("/partials/jobs").text
        time.sleep(0.01)
    pytest.fail("exports did not complete after polling the jobs endpoint")


def test_dashboard_and_local_assets_render(tmp_path: Path) -> None:
    app, _state = _app(tmp_path)

    with _client(app) as client:
        response = client.get("/")
        application_css = client.get("/static/app.css")
        javascript = client.get("/static/htmx.min.js")
        application_javascript = client.get("/static/app.js")
        favicon = client.get("/static/favicon.ico")
        server_status = client.get("/partials/status")

    expected_css_version = hashlib.sha256(application_css.content).hexdigest()[:12]

    assert response.status_code == 200
    assert response.headers["x-request-id"]
    assert "htmx.min.js" in response.text
    assert "cdn.jsdelivr.net" not in response.text
    assert expected_css_version == APP_CSS_VERSION
    assert f'href="http://localhost/static/app.css?v={APP_CSS_VERSION}"' in response.text
    assert f"<code>{__version__}</code>" in server_status.text
    assert javascript.status_code == 200
    assert application_javascript.status_code == 200
    assert application_css.status_code == 200
    assert favicon.status_code == 200


@pytest.mark.parametrize(("environment", "expected"), [("America/New_York", "America/New_York"), (None, "UTC")])
def test_web_settings_load_timezone_from_environment(
    monkeypatch: pytest.MonkeyPatch,
    environment: str | None,
    expected: str,
) -> None:
    if environment is None:
        monkeypatch.delenv("TZ", raising=False)
    else:
        monkeypatch.setenv("TZ", environment)

    settings = WebSettings.from_environment()

    assert settings.timezone == ZoneInfo(expected)
    assert settings.timezone_name == expected


def test_web_settings_reject_invalid_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "not/a-timezone")

    with pytest.raises(ValueError, match="valid IANA timezone"):
        WebSettings.from_environment()


def test_login_session_protects_ui_but_not_health(tmp_path: Path) -> None:
    app, _state = _app(tmp_path, web_password="web-secret")  # noqa: S106 - test credential

    with _client(app) as client:
        health = client.get("/healthz")
        denied = client.get("/", follow_redirects=False)
        login_page = client.get(denied.headers["location"])
        rejected = client.post(
            "/login",
            data={"username": "viewer", "password": "wrong", "next": "/"},
            follow_redirects=False,
        )
        signed_in = client.post(
            "/login",
            headers={"Origin": "http://localhost:8000"},
            data={"username": "viewer", "password": "web-secret", "next": "/"},
            follow_redirects=False,
        )
        allowed = client.get("/")
        signed_out = client.post("/logout", follow_redirects=False)
        denied_again = client.get("/", follow_redirects=False)

    assert health.status_code == 200
    assert health.json()["status"] == "healthy"
    assert denied.status_code == 303
    assert denied.headers["location"] == "/login?next=%2F"
    assert login_page.status_code == 200
    assert rejected.status_code == 401
    assert "username or password is incorrect" in rejected.text
    assert signed_in.status_code == 303
    assert signed_in.headers["location"] == "/"
    assert "HttpOnly" in signed_in.headers["set-cookie"]
    assert "SameSite=strict" in signed_in.headers["set-cookie"]
    assert "web-secret" not in signed_in.headers["set-cookie"]
    assert allowed.status_code == 200
    assert "Log out" in allowed.text
    assert allowed.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in allowed.headers["content-security-policy"]
    assert signed_out.status_code == 303
    assert denied_again.status_code == 303


def test_reauthentication_from_partial_returns_to_dashboard(tmp_path: Path) -> None:
    app, _state = _app(tmp_path, web_password="web-secret")  # noqa: S106 - test credential

    with _client(app) as client:
        prompt = client.get(
            "/partials/jobs",
            headers={"HX-Request": "true"},
            follow_redirects=False,
        )
        login_page = client.get(prompt.headers["hx-redirect"])
        signed_in = client.post(
            "/login",
            data={"username": "viewer", "password": "web-secret", "next": "/"},
            follow_redirects=False,
        )

    assert prompt.status_code == 401
    assert prompt.headers["hx-redirect"] == "/login?next=%2F"
    assert 'name="next" value="/"' in login_page.text
    assert signed_in.status_code == 303
    assert signed_in.headers["location"] == "/"


def test_login_rejects_external_return_path_and_throttles_failures(tmp_path: Path) -> None:
    app, _state = _app(tmp_path, web_password="web-secret")  # noqa: S106 - test credential

    with _client(app) as client:
        for _attempt in range(5):
            response = client.post(
                "/login",
                data={"username": "viewer", "password": "wrong", "next": "https://malicious.example"},
                follow_redirects=False,
            )
            assert response.status_code == 401
        throttled = client.post(
            "/login",
            data={"username": "viewer", "password": "web-secret", "next": "https://malicious.example"},
            follow_redirects=False,
        )

    assert throttled.status_code == 429
    assert throttled.headers["retry-after"]
    assert 'name="next" value="/"' in throttled.text


def test_authenticated_mutation_rejects_untrusted_forwarded_public_origin(tmp_path: Path) -> None:
    app, _state = _app(tmp_path, web_password="web-secret")  # noqa: S106 - test credential

    with _client(app) as client:
        client.post(
            "/login",
            data={"username": "viewer", "password": "web-secret", "next": "/"},
            follow_redirects=False,
        )
        response = client.post(
            "/logout",
            headers={
                "Origin": "https://timelapse.local",
                "X-Forwarded-Host": "timelapse.local",
                "X-Forwarded-Proto": "https",
            },
            follow_redirects=False,
        )

    assert response.status_code == 403


def test_cross_origin_mutation_is_rejected(tmp_path: Path) -> None:
    app, state = _app(tmp_path)

    with _client(app) as client:
        response = client.post(
            "/actions/export",
            headers={"Origin": "https://malicious.example"},
            data={"range_mode": "full-day", "day": "2026-07-20", "speed": "600x"},
        )

    assert response.status_code == 403
    assert not state.jobs


def test_camera_export_thumbnail_and_download_flow(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    start = datetime(2026, 7, 20, 8, tzinfo=UTC)
    end = start + timedelta(hours=2)

    with _client(app) as client:
        camera_response = client.get("/partials/cameras")
        created = client.post(
            "/actions/export",
            data={
                "camera_ids": ["camera-1", "camera-2"],
                "range_mode": "exact",
                "start": start.isoformat(),
                "end": end.isoformat(),
                "speed": "120x",
            },
        )
        jobs_html = _wait_for_completed_jobs(client, state)
        job = next(iter(state.jobs.values()))
        preview = client.get(f"/api/thumbnails/{job.camera.id}", params={"timestamp": start.isoformat()})
        export_thumbnail = client.get(f"/exports/{job.id}/thumbnail")
        thumbnail_file = tmp_path / "data" / "thumbnails" / f"{job.id}.jpg"
        cached = thumbnail_file.read_bytes()
        download = client.get(f"/exports/{job.id}")
        playback = client.get(f"/exports/{job.id}/play", headers={"Range": "bytes=0-2"})
        client.delete(f"/actions/jobs/{job.id}")

    assert camera_response.status_code == 200
    assert "Front Door" in camera_response.text
    assert created.status_code == 200
    assert "Started 2 exports" in created.text
    assert len(state.jobs) == 1  # one of the two was deleted above
    assert "Ready" in jobs_html
    assert "Older exports" not in jobs_html
    assert preview.content == b"jpeg-data"
    assert preview.headers["x-chronoclip-thumbnail-source"] == "exact"
    assert export_thumbnail.content == cached == b"jpeg-data"
    assert f'src="/exports/{job.id}/thumbnail"' in jobs_html
    assert not thumbnail_file.exists()
    assert download.status_code == 200
    assert download.content == b"video"
    assert f'data-video-url="/exports/{job.id}/play"' in jobs_html
    assert jobs_html.count('class="icon-button play-button"') == 2
    assert playback.status_code == 206
    assert playback.content == b"vid"
    assert playback.headers["content-type"] == "video/mp4"
    assert playback.headers["accept-ranges"] == "bytes"
    assert job.full_day is False
    assert job.output.name.endswith("_120x__6bf6f341d9a3.mp4")


@pytest.mark.parametrize(
    ("status", "file_bytes", "file_size", "play_status"),
    [
        ("running", None, "2.0 KiB", 404),
        ("completed", 1536, "1.5 KiB", 200),
        ("cancelled", 1024, None, 404),
    ],
)
def test_job_list_shows_size_and_playback_for_each_status(
    tmp_path: Path,
    status: JobStatus,
    file_bytes: int | None,
    file_size: str | None,
    play_status: int,
) -> None:
    app, state = _app(tmp_path)
    start = datetime(2026, 7, 20, 8, tzinfo=UTC)
    output = tmp_path / "data" / "exports" / "export.mp4"
    if file_bytes is not None:
        output.parent.mkdir(parents=True)
        output.write_bytes(b"x" * file_bytes)
    job = ExportJob(
        id="export01",
        camera=CameraInfo(id="camera-1", name="Front Door", state="CONNECTED", model="G5 Pro"),
        start=start,
        end=start + timedelta(hours=2),
        speed="120x",
        output=output,
        status=status,
        total_bytes=2048,
    )
    state.jobs[job.id] = job

    with _client(app) as client:
        job_card = client.get("/partials/jobs").text.split("Older exports")[0]
        activity = client.get("/partials/activity").text
        playback = client.get(f"/exports/{job.id}/play")

    assert playback.status_code == play_status
    if status == "running":
        # Active jobs live in the activity strip and queue, not in the filtered history.
        assert "Jul 20, 2026 · 08:00\u201310:00 · 120\u00d7" in activity
        assert f"/ {file_size}" in activity
        assert "No exports yet" not in job_card
        assert "data-video-url" not in job_card
        return
    assert "Jul 20, 2026 · 08:00\u201310:00 · 120\u00d7" in job_card
    assert ("data-video-url" in job_card) is (status == "completed")
    if file_size is None:
        assert "job-file-size" not in job_card
    else:
        assert f'<small class="job-file-size">{file_size}</small>' in job_card


def test_full_day_web_export_uses_date_only_filename(tmp_path: Path) -> None:
    timezone = ZoneInfo("America/New_York")
    settings = replace(_settings(tmp_path), timezone=timezone)
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)
    app = create_app(settings, state=state)

    with _client(app) as client:
        created = client.post(
            "/actions/export",
            data={
                "camera_ids": ["camera-1"],
                "range_mode": "full-day",
                "day": "2026-07-20",
                "speed": "600x",
            },
        )
        jobs_html = _wait_for_completed_jobs(client, state)

    job = next(iter(state.jobs.values()))
    assert "Jul 20, 2026 · Full day · 600\u00d7" in jobs_html
    assert created.status_code == 200
    assert job.full_day is True
    assert job.start == datetime(2026, 7, 20, tzinfo=timezone)
    assert job.end == datetime(2026, 7, 21, tzinfo=timezone)
    assert job.start.astimezone(UTC) == datetime(2026, 7, 20, 4, tzinfo=UTC)
    assert job.end.astimezone(UTC) == datetime(2026, 7, 21, 4, tzinfo=UTC)
    assert job.output.name == "timelapse_Front_Door_2026_07_20_2026_07_21_600x_6bf6f341d9a3.mp4"


def test_dashboard_range_and_preview_use_configured_timezone(tmp_path: Path) -> None:
    timezone = ZoneInfo("America/New_York")
    settings = replace(_settings(tmp_path), timezone=timezone)
    preview_times: list[datetime] = []

    async def capture_thumbnail(
        _config: ConnectionSettings,
        _camera: CameraInfo,
        timestamp: datetime,
        **_options: bool,
    ) -> CameraThumbnail:
        preview_times.append(timestamp)
        return CameraThumbnail(b"jpeg-data", "exact")

    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=capture_thumbnail, exporter=_export)
    app = create_app(settings, state=state)

    with _client(app) as client:
        dashboard = client.get("/")
        created = client.post(
            "/actions/export",
            data={
                "camera_ids": ["camera-1"],
                "range_mode": "exact",
                "start": "2026-07-20T00:00",
                "end": "2026-07-20T01:00",
                "speed": "600x",
            },
        )
        preview = client.get("/api/thumbnails/camera-1", params={"timestamp": "2026-07-20T00:00:00"})

    job = next(iter(state.jobs.values()))
    assert "Server time · America/New_York" in dashboard.text
    assert created.status_code == 200
    assert preview.status_code == 200
    assert job.start == datetime(2026, 7, 20, tzinfo=timezone)
    assert job.end == datetime(2026, 7, 20, 1, tzinfo=timezone)
    assert preview_times == [datetime(2026, 7, 20, tzinfo=timezone)]


def test_configured_timezone_preserves_dst_calendar_day_boundaries(tmp_path: Path) -> None:
    timezone = ZoneInfo("America/New_York")
    settings = replace(_settings(tmp_path), timezone=timezone)

    start, end = settings.day_bounds(date(2026, 11, 1))

    assert start.utcoffset() == timedelta(hours=-4)
    assert end.utcoffset() == timedelta(hours=-5)
    assert end.astimezone(UTC) - start.astimezone(UTC) == timedelta(hours=25)


def test_invalid_export_returns_actionable_message(tmp_path: Path) -> None:
    app, state = _app(tmp_path)

    with _client(app) as client:
        response = client.post(
            "/actions/export",
            data={"range_mode": "full-day", "day": "2026-07-20", "speed": "600x"},
        )

    assert response.status_code == 400
    assert "Select at least one available camera" in response.text
    assert not state.jobs


@pytest.mark.parametrize(
    ("error", "status_code"),
    [
        (ChronoclipError("Protect unavailable"), 502),
        (OperationTimeoutError("Protect timed out"), 504),
    ],
)
def test_camera_service_failures_return_non_success_status(
    tmp_path: Path,
    error: ChronoclipError,
    status_code: int,
) -> None:
    async def failed_cameras(_config: Config | ConnectionSettings) -> list[CameraInfo]:
        raise error

    settings = _settings(tmp_path)
    state = WebState(settings, camera_loader=failed_cameras, thumbnail_loader=_thumbnail, exporter=_export)
    app = create_app(settings, state=state)

    with _client(app) as client:
        response = client.get("/partials/cameras")

    assert response.status_code == status_code
    assert str(error) in response.text


def test_unexpected_camera_failure_returns_correlated_server_error(tmp_path: Path) -> None:
    async def failed_cameras(_config: Config | ConnectionSettings) -> list[CameraInfo]:
        message = "database failure"
        raise OSError(message)

    settings = _settings(tmp_path)
    state = WebState(settings, camera_loader=failed_cameras, thumbnail_loader=_thumbnail, exporter=_export)
    app = create_app(settings, state=state)

    with _client(app) as client:
        response = client.get("/partials/cameras")

    assert response.status_code == 500
    assert response.headers["x-request-id"]
    assert response.headers["x-request-id"] in response.text
    assert "database failure" not in response.text


@pytest.mark.parametrize("job_id", ["missing01", "batch:auto_81d31296ae0844fa8156c962c2111efd:2026-09-01:0:missing"])
def test_missing_job_action_returns_not_found(tmp_path: Path, job_id: str) -> None:
    app, _state = _app(tmp_path)

    with _client(app) as client:
        response = client.delete(f"/actions/jobs/{job_id}")

    assert response.status_code == 404


def test_failed_daily_export_can_be_retried(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    start = datetime(2026, 9, 1, tzinfo=UTC)
    job = ExportJob(
        id="batch:auto_81d31296ae0844fa8156c962c2111efd:2026-09-01:0:camera-1",
        camera=CameraInfo(id="camera-1", name="Front Door", state="CONNECTED", model="G5 Pro"),
        start=start,
        end=start + timedelta(days=1),
        speed="600x",
        output=state.settings.output_dir / "failed.mp4",
        daily=True,
        full_day=True,
        status="failed",
    )
    state.jobs[job.id] = job

    with _client(app) as client:
        retried = client.post(f"/actions/jobs/{job.id}/retry")
        assert retried.status_code == 200
        assert "Export queued again." in retried.text
        removed = client.delete(f"/actions/jobs/{job.id}")
        assert removed.status_code == 200
        _wait_for_completed_jobs(client, state)
        replacement = next(iter(state.jobs.values()))
        assert replacement.id != job.id
        assert replacement.start == job.start
        assert replacement.end == job.end
        assert replacement.daily is True
        assert replacement.output.read_bytes() == b"video"


def test_deleting_failed_job_keeps_successful_retry_artifact(tmp_path: Path) -> None:
    calls = 0

    async def export(config: Config, camera: CameraInfo, output: Path, progress: object) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            message = "A transient Protect error"
            raise ChronoclipError(message)
        await _export(config, camera, output, progress)

    async def exercise() -> None:
        state = WebState(_settings(tmp_path), camera_loader=_cameras, exporter=export)
        await state.start()
        start = datetime(2026, 7, 20, 8, tzinfo=UTC)
        (original,) = await state.create_jobs(["camera-1"], start, start + timedelta(hours=1), "120x")
        await state_finished(state)
        assert original.status == "failed"
        retry = await state.retry_job(original.id)
        await state_finished(state)
        assert retry.output == original.output

        await state.remove_job(original.id)

        assert retry.output.read_bytes() == b"video"
        await state.close()

    asyncio.run(exercise())


def test_create_and_retry_return_the_same_output_conflict(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    start = datetime(2026, 7, 20, 8, tzinfo=UTC)
    end = start + timedelta(hours=1)
    form = {
        "camera_ids": "camera-1",
        "range_mode": "exact",
        "start": start.isoformat(),
        "end": end.isoformat(),
        "speed": "120x",
    }

    with _client(app) as client:
        assert client.post("/actions/export", data=form).status_code == 200
        _wait_for_completed_jobs(client, state)
        failed = _stored_job(state, "failed01", "failed", start=start, end=end, speed="120x")
        create = client.post("/actions/export", data=form)
        retry = client.post(f"/actions/jobs/{failed.id}/retry")

    assert create.status_code == retry.status_code == 409
    assert "already exists or is claimed" in create.text
    assert "already exists or is claimed" in retry.text


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_delete_job_removes_export_file_and_activity(tmp_path: Path, status: JobStatus) -> None:
    app, state = _app(tmp_path)
    start = datetime(2026, 7, 20, 8, tzinfo=UTC)
    output = state.settings.output_dir / "export.mp4"
    if status == "completed":
        output.parent.mkdir(parents=True)
        output.write_bytes(b"video")
    job = ExportJob(
        id="export01",
        camera=CameraInfo(id="camera-1", name="Front Door", state="CONNECTED", model="G5 Pro"),
        start=start,
        end=start + timedelta(hours=2),
        speed="120x",
        output=output,
        status=status,
    )
    state.jobs[job.id] = job

    with _client(app) as client:
        response = client.delete(f"/actions/jobs/{job.id}")

    assert response.status_code == 200
    assert not output.exists()
    assert job.id not in state.jobs


def test_incomplete_connection_does_not_render_secrets(tmp_path: Path) -> None:
    settings = replace(
        _settings(tmp_path, configured=False),
        token="sensitive-integration-token",  # noqa: S106 - verifies that configured secrets are not rendered
    )
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)
    app = create_app(settings, state=state)

    with _client(app) as client:
        status = client.get("/partials/status")
        cameras = client.get("/partials/cameras")

    assert status.status_code == 200
    assert "Server healthy" in status.text
    assert "Configuration needed" in status.text
    assert "UNIFI_PROTECT_URL" in status.text
    assert "Server configuration is incomplete" in cameras.text
    assert "sensitive-integration-token" not in status.text + cameras.text


@pytest.mark.parametrize(
    ("free_bytes", "expected_percent", "storage_low"),
    [
        (200, "20.0", "false"),
        (199, "19.9", "true"),
    ],
)
def test_server_status_reports_host_storage_and_low_capacity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    free_bytes: int,
    expected_percent: str,
    storage_low: str,
) -> None:
    app, _state = _app(tmp_path)
    monkeypatch.setattr(
        "chronoclip.web.shutil.disk_usage",
        lambda _path: SimpleNamespace(total=1000, used=1000 - free_bytes, free=free_bytes),
    )

    with _client(app) as client:
        status = client.get("/partials/status")

    assert status.status_code == 200
    assert "<strong>Host storage</strong>" in status.text
    assert f'data-storage-low="{storage_low}"' in status.text
    assert f"{free_bytes} bytes free of 1000 bytes ({expected_percent}% available)" in " ".join(status.text.split())


def test_daily_automation_is_persisted_without_credentials(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    async def exercise() -> None:
        await state.start()
        automation = await state.create_automation("Front Door", ["camera-1"], "600x")
        assert automation.id in state.automations
        await state.close()

    asyncio.run(exercise())

    registry_path = settings.data_dir / "web-automations.json"
    payload = json.loads(registry_path.read_text(encoding="utf-8"))
    assert payload["version"] == 3
    assert payload["automations"][0]["cameras"][0]["id"] == "camera-1"
    assert payload["automations"][0]["connection"] == {"kind": "web-environment", "value": "default"}
    assert settings.token not in registry_path.read_text(encoding="utf-8")


def test_export_list_is_restored_after_restart(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    first_state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    async def create_export() -> str:
        await first_state.start()
        start = datetime(2026, 7, 20, 8, tzinfo=UTC)
        jobs = await first_state.create_jobs(["camera-1"], start, start + timedelta(hours=2), "120x")
        job = jobs[0]
        await state_finished(first_state)
        assert job.status == "completed"
        await first_state.close()
        return job.id

    job_id = asyncio.run(create_export())
    legacy_payload = json.loads((settings.data_dir / "web-jobs.json").read_text(encoding="utf-8"))
    legacy_payload["jobs"][0].pop("total_bytes")
    (settings.data_dir / "web-jobs.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
    second_state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    async def restore_export() -> None:
        await second_state.start()
        restored = second_state.jobs[job_id]
        assert restored.status == "completed"
        assert restored.camera.name == "Front Door"
        assert restored.output.read_bytes() == b"video"
        assert restored.total_bytes is None
        assert restored.display_file_size == len(b"video")
        await second_state.close()

    asyncio.run(restore_export())

    payload = json.loads((settings.data_dir / "web-jobs.json").read_text(encoding="utf-8"))
    assert payload["jobs"][0]["id"] == job_id
    assert payload["jobs"][0]["status"] == "completed"


@pytest.mark.parametrize("artifact_finalized", [False, True])
def test_interrupted_export_is_restored_from_its_artifact(tmp_path: Path, *, artifact_finalized: bool) -> None:
    settings = _settings(tmp_path)
    settings.data_dir.mkdir(parents=True)
    started_at = datetime(2026, 7, 20, 8, tzinfo=UTC)
    payload = {
        "jobs": [
            {
                "id": "interrupted-job",
                "camera": {"id": "camera-1", "name": "Front Door", "state": "CONNECTED", "model": "G5 Pro"},
                "start": started_at.isoformat(),
                "end": (started_at + timedelta(hours=2)).isoformat(),
                "speed": "120x",
                "output_name": "interrupted.mp4",
                "daily": False,
                "status": "running",
                "downloaded_bytes": 1024,
                "total_bytes": 2048,
                "bytes_per_second": 512.0,
                "elapsed_seconds": 2.0,
                "created_at": started_at.isoformat(),
                "started_at": started_at.isoformat(),
                "finished_at": None,
                "error": None,
            }
        ]
    }
    (settings.data_dir / "web-jobs.json").write_text(json.dumps(payload), encoding="utf-8")
    if artifact_finalized:
        settings.output_dir.mkdir()
        (settings.output_dir / "interrupted.mp4").write_bytes(b"\0\0\0\x18ftypisom")
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)
    expected_status = "completed" if artifact_finalized else "cancelled"

    async def restore_export() -> None:
        await state.start()
        restored = state.jobs["interrupted-job"]
        assert restored.status == expected_status
        assert restored.finished_at is not None
        expected_error = None if artifact_finalized else "The server stopped before this export completed."
        assert restored.error == expected_error
        await state.close()

    asyncio.run(restore_export())

    stored = json.loads((settings.data_dir / "web-jobs.json").read_text(encoding="utf-8"))
    assert stored["jobs"][0]["status"] == expected_status


def test_network_binding_requires_web_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TIMELAPSE_WEB_HOST", "0.0.0.0")  # noqa: S104 - verifies public-binding guard
    monkeypatch.delenv("TIMELAPSE_WEB_PASSWORD", raising=False)

    with pytest.raises(SystemExit, match="TIMELAPSE_WEB_PASSWORD is required"):
        main()


def test_web_server_bounds_graceful_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    launched: list[uvicorn.Server] = []

    def run_server(server: uvicorn.Server) -> None:
        launched.append(server)

    monkeypatch.setenv("TIMELAPSE_WEB_HOST", "127.0.0.1")
    monkeypatch.setenv("TIMELAPSE_WEB_PORT", "8765")
    monkeypatch.delenv("TIMELAPSE_WEB_PASSWORD", raising=False)
    monkeypatch.setattr("chronoclip.web._ShutdownAwareServer.run", run_server)

    main()

    assert len(launched) == 1
    config = launched[0].config
    assert config.app == "chronoclip.web:app"
    assert config.host == "127.0.0.1"
    assert config.port == 8765
    assert config.timeout_graceful_shutdown == 1


def test_passwordless_app_rejects_remote_clients_and_host_rebinding(tmp_path: Path) -> None:
    app, _state = _app(tmp_path)

    with _client(app, host="192.0.2.10") as remote_client:
        remote = remote_client.get("/")
    with _client(app) as local_client:
        rebound = local_client.get("/", headers={"Host": "attacker.example"})

    assert remote.status_code == 403
    assert rebound.status_code == 400


def test_web_export_queue_bounds_concurrency_duration_and_capacity(tmp_path: Path) -> None:
    settings = replace(
        _settings(tmp_path),
        max_download_mib=1,
        web_max_active_exports=1,
        web_max_queued_exports=1,
        web_max_export_hours=2,
        web_storage_quota_mib=10,
    )
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocking_export(
        _config: Config,
        _camera: CameraInfo,
        output: Path,
        _progress_callback: object,
    ) -> None:
        started.set()
        await release.wait()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"video")  # noqa: ASYNC240 - synchronous test double

    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=blocking_export)

    async def exercise() -> None:
        await state.start()
        start = datetime(2026, 7, 20, 8, tzinfo=UTC)
        with pytest.raises(WebCapacityError, match="limited to 2 hours"):
            await state.create_jobs(["camera-1"], start, start + timedelta(hours=3), "120x")
        jobs = await state.create_jobs(["camera-1", "camera-2"], start, start + timedelta(hours=1), "120x")
        await started.wait()
        await asyncio.sleep(0)
        assert sorted(job.status for job in jobs) == ["queued", "running"]
        with pytest.raises(WebCapacityError, match="queue is full"):
            await state.create_jobs(["camera-1"], start + timedelta(days=1), start + timedelta(days=1, hours=1), "120x")
        release.set()
        await state_finished(state)
        await state.close()

    asyncio.run(exercise())


def test_web_storage_quota_refuses_export_with_http_429(tmp_path: Path) -> None:
    settings = replace(_settings(tmp_path), max_download_mib=0, web_storage_quota_mib=1)
    settings.output_dir.mkdir(parents=True)
    (settings.output_dir / "existing.mp4").write_bytes(b"x" * 1024 * 1024)
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)
    app = create_app(settings, state=state)

    with _client(app) as client:
        response = client.post(
            "/actions/export",
            data={
                "camera_ids": ["camera-1"],
                "range_mode": "full-day",
                "day": "2026-07-20",
                "speed": "600x",
            },
        )

    assert response.status_code == 429
    assert "storage quota" in response.text
    assert not state.jobs


def test_startup_removes_partial_downloads_left_by_a_hard_kill(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.output_dir.mkdir(parents=True)
    partial_download = settings.output_dir / ".video.mp4.abc123.part"
    sample = settings.output_dir / ".sample.abc123.part"
    sample.mkdir()
    (sample / "sample.mp4").write_bytes(b"1")
    partial_download.write_bytes(b"x")
    finished = settings.output_dir / "video.mp4"
    finished.write_bytes(b"x")
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    async def exercise() -> None:
        await state.start()
        await state.close()

    asyncio.run(exercise())

    assert not partial_download.exists()
    assert not sample.exists()
    assert finished.exists()


def test_unlimited_download_size_still_allows_exports_under_the_quota(tmp_path: Path) -> None:
    settings = replace(_settings(tmp_path), max_download_mib=0, web_storage_quota_mib=1)
    settings.output_dir.mkdir(parents=True)
    (settings.output_dir / "existing.mp4").write_bytes(b"x")
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    async def exercise() -> None:
        start = datetime(2026, 7, 20, 8, tzinfo=UTC)
        await state.create_jobs(["camera-1"], start, start + timedelta(hours=1), "600x")
        await state.close()

    asyncio.run(exercise())


def test_job_persistence_failure_rolls_back_without_starting_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = WebState(_settings(tmp_path), camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)
    persist = AsyncMock(side_effect=OSError("disk full"))
    monkeypatch.setattr(state, "_persist_jobs", persist)

    async def exercise() -> None:
        await state.start()
        start = datetime(2026, 7, 20, 8, tzinfo=UTC)
        with pytest.raises(OSError, match="disk full"):
            await state.create_jobs(["camera-1"], start, start + timedelta(hours=1), "120x")

    asyncio.run(exercise())

    assert not state.jobs
    assert not state._coordinator.jobs
    assert not list(state.settings.output_dir.glob("*.mp4"))


def test_web_state_fails_fast_when_storage_is_not_writable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = WebState(_settings(tmp_path), camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    def reject_storage(_directory: Path) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(state, "_prepare_storage_directory", reject_storage)

    with pytest.raises(RuntimeError, match="TIMELAPSE_UID and TIMELAPSE_GID"):
        asyncio.run(state.start())


def test_automation_persistence_failure_rolls_back_without_starting_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = WebState(_settings(tmp_path), camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    async def exercise() -> None:
        await state.start()
        monkeypatch.setattr(state._automation_registry, "persist", lambda: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            await state.create_automation("Front Door", ["camera-1"], "600x")
        await state.close()

    asyncio.run(exercise())

    assert not state.automations
    assert not state._automation_tasks


def test_unexpected_automation_error_pauses_it_visibly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = WebState(_settings(tmp_path), camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    def disk_full(_serialized: str) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    async def exercise() -> None:
        await state.start()
        monkeypatch.setattr(state, "_write_job_state", disk_full)
        automation = await state.create_automation("Front Door", ["camera-1"], "600x")
        for _ in range(200):
            if state.automations[automation.id].status == "paused":
                break
            await asyncio.sleep(0.01)
        assert not state._automation_tasks[automation.id].done()
        monkeypatch.undo()
        await state.close()

    asyncio.run(exercise())

    (automation,) = state.automations.values()
    assert automation.status == "paused"
    assert automation.last_error is not None
    assert "No space left on device" in automation.last_error


def test_web_automation_can_be_stopped_resumed_and_removed(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    state.settings.data_dir.mkdir(parents=True)
    state.settings.output_dir.mkdir(parents=True)
    state._automation_registry.load()
    automation = state._automation_registry.add(
        name="Front Door",
        cameras=(AutomationCamera("camera-1", "Front Door"),),
        speed="600x",
        output_directory=state.settings.output_dir,
        timezone="UTC",
        next_day=state.settings.now().date(),
    )

    with _client(app) as client:
        stopped = client.post(f"/actions/automations/{automation.id}/stop")
        assert stopped.status_code == 200
        assert state.automations[automation.id].status == "stopped"
        listing = client.get("/partials/automations").text
        assert ">Start</button>" in listing
        assert ">Stop</button>" not in listing
        assert "#message-region" not in listing
        resumed = client.post(f"/actions/automations/{automation.id}/resume")
        assert resumed.status_code == 200
        assert state.automations[automation.id].status == "active"
        assert state.automations[automation.id].consecutive_failures == 0
        assert ">Stop</button>" in client.get("/partials/automations").text

        stored = json.loads((state.settings.data_dir / "web-automations.json").read_text(encoding="utf-8"))
        assert stored["automations"][0]["status"] == "active"

        removed = client.delete(f"/actions/automations/{automation.id}")
        assert removed.status_code == 200
        assert automation.id not in state.automations


def test_resuming_a_sleeping_automation_starts_due_work_immediately(tmp_path: Path) -> None:
    async def exercise() -> None:
        exported = asyncio.Event()

        async def export(_config: Config, _camera: CameraInfo, output: Path, _progress: object) -> None:
            output.write_bytes(b"\0\0\0\x18ftypisom")  # noqa: ASYNC240 - test exporter
            exported.set()

        state = WebState(_settings(tmp_path), camera_loader=_cameras, exporter=export)
        await state.start()
        try:
            automation = await state.create_automation("Front Door", ["camera-1"], "600x")
            await state.stop_automation(automation.id)
            await asyncio.sleep(0)
            assert not exported.is_set()

            await state.resume_automation(automation.id)

            await asyncio.wait_for(exported.wait(), 2)
        finally:
            await state.close()

    asyncio.run(exercise())


def test_paused_web_automation_can_skip_missing_days_in_one_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, state = _app(tmp_path)
    monkeypatch.setattr(state, "_run_automation", AsyncMock())
    state.settings.data_dir.mkdir(parents=True)
    state.settings.output_dir.mkdir(parents=True)
    state._automation_registry.load()
    automation = state._automation_registry.add(
        name="Front Door",
        cameras=(AutomationCamera("camera-1", "Front Door"),),
        speed="600x",
        output_directory=state.settings.output_dir,
        timezone="UTC",
        next_day=date(2026, 7, 1),
    )
    url = f"/actions/automations/{automation.id}/skip"
    tomorrow = (datetime.now(UTC).date() + timedelta(days=1)).isoformat()

    with _client(app) as client:
        assert client.post(url, data={"resume_day": "2026-07-10"}).status_code == 400  # not paused
        state._automation_registry.pause(automation.id, "Protect no longer has this footage.")
        listing = client.get("/partials/automations").text
        assert 'name="resume_day"' in listing
        assert 'min="2026-07-02"' in listing
        assert client.post(url, data={"resume_day": "2026-07-01"}).status_code == 400
        assert client.post(url, data={"resume_day": tomorrow}).status_code == 400
        skipped = client.post(url, data={"resume_day": "2026-07-10"})

    assert skipped.status_code == 200
    assert "resumed from Jul 10, 2026" in skipped.text
    resumed = state.automations[automation.id]
    assert resumed.status == "active"
    assert resumed.next_day == date(2026, 7, 10)
    assert resumed.last_completed_day is None
    assert resumed.last_error is None


def test_web_automation_edit_keeps_progress_and_offline_cameras(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    state.settings.data_dir.mkdir(parents=True)
    state.settings.output_dir.mkdir(parents=True)
    state._automation_registry.load()
    add = partial(
        state._automation_registry.add,
        output_directory=state.settings.output_dir,
        timezone="UTC",
        next_day=state.settings.now().date(),
    )
    automation = add(
        name="Front Door",
        cameras=(AutomationCamera("camera-1", "Front Door"), AutomationCamera("camera-gone", "Old Porch")),
        speed="600x",
    )
    add(name="Garage", cameras=(AutomationCamera("camera-2", "Back Yard"),), speed="120x")

    with _client(app) as client:
        form = client.get(f"/partials/automations/{automation.id}/edit").text
        assert 'value="Front Door"' in form
        assert 'value="camera-1" checked' in form
        assert 'value="camera-gone" checked' in form
        assert 'value="camera-2">' in form
        assert f'hx-get="/partials/automations/{automation.id}/edit"' in client.get("/partials/automations").text

        edit_url = f"/actions/automations/{automation.id}/edit"
        no_cameras = client.post(edit_url, data={"automation_name": "Front Door"})
        assert no_cameras.status_code == 400
        assert client.post(edit_url, data={"automation_name": "Garage", "camera_ids": ["camera-1"]}).status_code == 400
        unknown = client.get("/partials/automations/unknown-automation/edit")
        assert unknown.status_code == 404
        assert unknown.headers["HX-Retarget"] == "#notifications"

        edited = client.post(
            edit_url,
            data={"automation_name": "Porch and yard", "camera_ids": ["camera-gone", "camera-2", "camera-unknown"]},
        )
        assert edited.status_code == 200
        updated = state.automations[automation.id]
        assert updated.name == "Porch and yard"
        assert [camera.id for camera in updated.cameras] == ["camera-gone", "camera-2"]
        assert updated.cameras[0].name == "Old Porch"
        assert (updated.next_day, updated.last_completed_day) == (automation.next_day, automation.last_completed_day)
        stored = json.loads((state.settings.data_dir / "web-automations.json").read_text(encoding="utf-8"))
        assert "Porch and yard" in {item["name"] for item in stored["automations"]}


def test_daily_artifact_can_be_downloaded_played_and_deleted_after_restart(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    async def export_daily(_config: Config, _camera: CameraInfo, output: Path, _progress: object) -> None:
        assert _config.speed == "120x"
        assert "120x" in output.name
        output.write_bytes(b"\0\0\0\x18ftypisom")  # noqa: ASYNC240 - synchronous test double

    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=export_daily)
    app = create_app(settings, state=state)

    with _client(app) as client:
        created = client.post(
            "/actions/automations",
            data={"automation_name": "Front Door", "camera_ids": ["camera-1"], "speed": "120x"},
        )
        assert created.status_code == 200
        _wait_for_completed_jobs(client, state)
        automation = next(iter(state.automations.values()))
        job = next(iter(state.jobs.values()))
        assert job.id.startswith(f"batch:{automation.id}:")
        assert job.status == "completed"
        assert job.output.exists()

    restored_state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=export_daily)
    with _client(create_app(settings, state=restored_state)) as client:
        processed_day = restored_state.automations[automation.id].last_completed_day
        assert processed_day is not None
        jobs_html = client.get("/partials/jobs").text
        assert f'data-download-url="/exports/{job.id}"' in jobs_html
        assert f'data-video-url="/exports/{job.id}/play"' in jobs_html
        download = client.get(f"/exports/{job.id}")
        assert download.status_code == 200
        assert download.content == job.output.read_bytes()
        assert download.headers["content-type"] == "video/mp4"
        assert download.headers["content-disposition"].startswith("attachment;")
        playback = client.get(f"/exports/{job.id}/play", headers={"Range": "bytes=4-7"})
        assert playback.status_code == 206
        assert playback.content == b"ftyp"
        assert playback.headers["content-type"] == "video/mp4"
        assert playback.headers["accept-ranges"] == "bytes"
        assert playback.headers["content-range"] == "bytes 4-7/12"
        removed = client.delete(f"/actions/jobs/{job.id}")
        assert removed.status_code == 200
        assert not job.output.exists()
        assert restored_state.automations[automation.id].last_completed_day == processed_day
        assert client.get(f"/exports/{job.id}").status_code == 404
        assert client.get(f"/exports/{job.id}/play").status_code == 404


def test_paused_automation_is_visible_as_needing_attention(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    state.settings.data_dir.mkdir(parents=True)
    state.settings.output_dir.mkdir(parents=True)
    state._automation_registry.load()
    automation = state._automation_registry.add(
        name="Front Door",
        cameras=(AutomationCamera("camera-1", "Front Door"),),
        speed="600x",
        output_directory=state.settings.output_dir,
        timezone="UTC",
    )
    state._automation_registry.pause(automation.id, "Protect unavailable. Paused after 5 failed attempts.")

    with _client(app) as client:
        response = client.get("/partials/automations")

    assert response.status_code == 200
    assert "Paused" in response.text
    assert ">Resume</button>" in response.text
    assert "Paused after 5 failed attempts" in response.text
    assert "<dt>Last processed day</dt><dd>None yet</dd>" in response.text


def test_web_claimed_path_is_durable_before_export_and_rejects_existing_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    exported = []

    async def export(_config: Config, _camera: CameraInfo, output: Path, _progress: object) -> None:
        payload = json.loads((settings.data_dir / "web-jobs.json").read_text(encoding="utf-8"))
        assert any(job["output_name"] == output.name for job in payload["jobs"])
        output.write_bytes(b"video")  # noqa: ASYNC240 - test exporter
        exported.append(output)

    state = WebState(settings, camera_loader=_cameras, exporter=export)
    write = state._write_job_state
    saved_statuses: list[str] = []

    def capture_write(serialized: str) -> None:
        saved_statuses.extend(job["status"] for job in json.loads(serialized)["jobs"])
        write(serialized)

    monkeypatch.setattr(state, "_write_job_state", capture_write)

    async def exercise() -> None:
        await state.start()
        start = datetime(2026, 7, 20, 8, tzinfo=UTC)
        jobs = await state.create_jobs(["camera-1"], start, start + timedelta(hours=1), "120x")
        await state_finished(state)
        assert exported == [jobs[0].output]
        assert saved_statuses == ["queued", "completed"]
        with pytest.raises(ValueError, match="already exists"):
            await state.create_jobs(["camera-1"], start, start + timedelta(hours=1), "120x")
        assert len(exported) == 1
        await state.close()

    asyncio.run(exercise())


def test_web_cancellation_before_waiter_starts_prevents_execution(tmp_path: Path) -> None:
    state = WebState(_settings(tmp_path), camera_loader=_cameras, exporter=_export)

    async def exercise() -> None:
        await state.start()
        start = datetime(2026, 7, 20, 8, tzinfo=UTC)
        jobs = await state.create_jobs(["camera-1"], start, start + timedelta(hours=1), "120x")
        await state.cancel_job(jobs[0].id)
        assert jobs[0].status == "cancelled"
        assert not jobs[0].output.exists()
        replacement = await state.create_jobs(["camera-1"], start, start + timedelta(hours=1), "120x")
        await state.cancel_job(replacement[0].id)
        await state.close()

    asyncio.run(exercise())


def test_daily_export_reports_progress_to_the_job_list(tmp_path: Path) -> None:
    seen: list[int | None] = []

    async def export(_config: Config, _camera: CameraInfo, output: Path, progress: object) -> None:
        assert callable(progress)
        progress(DownloadProgress(downloaded_bytes=6, total_bytes=12, bytes_per_second=1.0))
        seen.append(next(iter(state.jobs.values())).total_bytes)
        output.write_bytes(b"\0\0\0\x18ftypisom")  # noqa: ASYNC240 - test exporter

    state = WebState(_settings(tmp_path), camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=export)

    async def exercise() -> None:
        await state.start()
        await state.create_automation("Front Door", ["camera-1"], "600x")
        for _ in range(100):
            if seen and not state._coordinator.jobs:
                break
            await asyncio.sleep(0.01)
        await state.close()

    asyncio.run(exercise())
    assert seen == [12]


def _write_export(settings: WebSettings, name: str, *, age_days: float = 0) -> Path:
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    path = settings.output_dir / name
    path.write_bytes(b"video")
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))
    return path


def test_older_exports_can_be_listed_played_and_deleted(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    video = _write_export(state.settings, "timelapse_old_day.mp4")
    metadata = _write_export(state.settings, "._timelapse_old_day.mp4")

    with _client(app) as client:
        listing = client.get("/partials/older-exports").text
        recent = client.get("/partials/jobs").text
        download = client.get("/files/timelapse_old_day.mp4")
        playback = client.get("/files/timelapse_old_day.mp4/play")
        hidden = client.get("/files/._timelapse_old_day.mp4")
        outside = client.get("/files/..%2Fweb-jobs.json")
        deleted = client.delete("/actions/files/timelapse_old_day.mp4")
        repeated = client.delete("/actions/files/timelapse_old_day.mp4")
        emptied = client.get("/partials/older-exports").text

    assert "timelapse_old_day.mp4" in listing
    assert "timelapse_old_day.mp4" not in recent
    assert "._timelapse" not in listing
    assert download.status_code == 200
    assert "attachment" in download.headers["content-disposition"]
    assert playback.status_code == 200
    assert "content-disposition" not in playback.headers
    assert hidden.status_code == 404
    assert outside.status_code == 404
    assert deleted.status_code == 200
    assert not video.exists()
    assert metadata.exists()
    assert repeated.status_code == 404
    assert "No older exports" in emptied


def test_archive_pages_only_load_on_request_and_playback_uses_direct_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, state = _app(tmp_path)
    for index in range(51):
        _write_export(state.settings, f"clip-{index:02d}.mp4", age_days=index)
    listing = AsyncMock(wraps=state.unlisted_exports)
    monkeypatch.setattr(state, "unlisted_exports", listing)

    with _client(app) as client:
        assert client.get("/partials/jobs").status_code == 200
        for offset in range(3):
            response = client.get("/files/clip-00.mp4/play", headers={"Range": f"bytes={offset}-{offset}"})
            assert response.status_code == 206
        listing.assert_not_awaited()

        first = client.get("/partials/older-exports").text
        last = client.get("/partials/older-exports?page=2").text

    assert 'data-play-id="file:clip-00.mp4"' in first
    assert 'data-play-id="file:clip-50.mp4"' not in first
    assert 'data-play-id="file:clip-50.mp4"' in last
    assert "Page 2 of 2" in last


def test_older_export_routes_require_a_web_session(tmp_path: Path) -> None:
    app, state = _app(tmp_path, web_password="web-secret")  # noqa: S106 - test credential
    video = _write_export(state.settings, "timelapse_old_day.mp4")

    with _client(app) as client:
        download = client.get("/files/timelapse_old_day.mp4", follow_redirects=False)
        deleted = client.delete("/actions/files/timelapse_old_day.mp4", follow_redirects=False)

    assert download.status_code == 303
    assert deleted.status_code != 200
    assert video.exists()


def test_retention_is_off_unless_configured(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    old = _write_export(settings, "old.mp4", age_days=3650)
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    async def exercise() -> None:
        await state.start()
        await state.close()

    asyncio.run(exercise())

    assert old.exists()


def test_retention_deletes_only_expired_finished_videos(tmp_path: Path) -> None:
    settings = replace(_settings(tmp_path), web_retention_days=30)
    expired = _write_export(settings, "expired.mp4", age_days=31)
    recent = _write_export(settings, "recent.mp4", age_days=29)
    running = _write_export(settings, "running.mp4", age_days=31)
    partial = _write_export(settings, "download.part", age_days=31)
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)
    camera = CameraInfo("camera-1", "Front", None, None)
    start = datetime(2026, 7, 20, 8, tzinfo=UTC)

    def job(job_id: str, output: Path, status: JobStatus) -> ExportJob:
        return ExportJob(job_id, camera, start, start + timedelta(hours=1), "120x", output, status=status)

    async def exercise() -> None:
        state.jobs = {"done": job("done", expired, "completed"), "live": job("live", running, "running")}
        await state.prune_exports()

    asyncio.run(exercise())

    assert not expired.exists()
    assert recent.exists()
    assert running.exists()
    assert partial.exists()
    assert list(state.jobs) == ["live"]
    assert "live" in {item["id"] for item in json.loads(state._job_state_file.read_text())["jobs"]}


def test_retention_runs_before_the_quota_is_checked(tmp_path: Path) -> None:
    settings = replace(_settings(tmp_path), max_download_mib=1, web_storage_quota_mib=2, web_retention_days=7)
    expired = _write_export(settings, "expired.mp4", age_days=8)
    expired.write_bytes(b"x" * (2 * 1024 * 1024))
    os.utime(expired, (time.time() - 8 * 86400, time.time() - 8 * 86400))
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    async def exercise() -> None:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        assert await state._daily_storage_problem() is None
        assert not expired.exists()

    asyncio.run(exercise())


def test_full_storage_explains_how_to_resume_a_daily_automation(tmp_path: Path) -> None:
    settings = replace(_settings(tmp_path), web_storage_quota_mib=1)
    full = _write_export(settings, "full.mp4")
    full.write_bytes(b"x" * (1024 * 1024))
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    problem = asyncio.run(state._daily_storage_problem())

    assert problem is not None
    assert "1.0 MiB of 1.0 MiB" in problem
    assert "TIMELAPSE_WEB_RETENTION_DAYS" in problem
    assert "Resume" in problem


def test_unreachable_console_gives_an_error_message_on_every_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unreachable(_client: object) -> list[CameraInfo]:
        raise NvrError("Cannot connect to host protect.local:443")  # noqa: EM101, TRY003

    monkeypatch.setattr(service, "load_cameras", unreachable)
    monkeypatch.setattr(protect, "create_client", lambda _config, _connection: object())
    settings = _settings(tmp_path)
    state = WebState(
        settings,
        camera_loader=partial(service.list_available_cameras, ProtectClients()),
        thumbnail_loader=_thumbnail,
        exporter=_export,
    )
    app = create_app(settings, state=state)
    export_form = {"camera_ids": ["camera-1"], "range_mode": "full-day", "day": "2026-07-20", "speed": "600x"}
    automation_form = {"automation_name": "Home", "camera_ids": ["camera-1"], "speed": "600x"}

    with _client(app) as client:
        responses = (
            client.get("/api/thumbnails/camera-1", params={"timestamp": "2026-07-20T08:00"}),
            client.get("/partials/cameras"),
            client.post("/actions/export", data=export_form),
            client.post("/actions/automations", data=automation_form),
        )

    for response in responses:
        assert response.status_code == 502
        assert "Could not load cameras" in response.text
        assert "Cannot connect to host" in response.text


def test_dashboard_renders_three_views_and_local_brand_assets(tmp_path: Path) -> None:
    app, _state = _app(tmp_path)

    with _client(app) as client:
        page = client.get("/").text
        assets = [
            client.get(f"/static/{name}")
            for name in (
                "favicon.svg",
                "ibm-plex-mono-latin-400-normal.woff2",
                "ibm-plex-mono-latin-500-normal.woff2",
                "IBM-PLEX-MONO-LICENSE.txt",
            )
        ]

    for view in ("create", "exports", "automations"):
        assert f'id="view-{view}"' in page
        assert f'href="#{view}" data-view-link="{view}"' in page
    assert 'id="activity"' in page
    assert "not affiliated with or endorsed by Ubiquiti" in page
    assert all(asset.status_code == 200 for asset in assets)


@pytest.mark.parametrize(
    ("params", "elapsed", "error"),
    [
        ({"range_mode": "exact", "start": "2026-07-20T07:00", "end": "2026-07-20T19:00"}, 43200, None),
        ({"range_mode": "exact", "start": "2026-07-20T22:00", "end": "2026-07-21T06:00"}, 28800, None),
        ({"range_mode": "full-day", "day": "2026-11-01"}, 25 * 3600, None),
        ({"range_mode": "full-day", "day": "2026-03-08"}, 23 * 3600, None),
        (
            {"range_mode": "exact", "start": "2026-07-20T19:00", "end": "2026-07-20T07:00"},
            None,
            "End time must be after start time.",
        ),
        (
            {"range_mode": "exact", "start": "2026-07-01T00:00", "end": "2026-07-20T00:00"},
            None,
            "Exports are limited to 168 hours.",
        ),
        ({"range_mode": "full-day", "day": "not-a-day"}, None, "Export date must be a valid calendar date."),
    ],
)
def test_range_summary_uses_server_parsed_boundaries(
    tmp_path: Path, params: dict[str, str], elapsed: int | None, error: str | None
) -> None:
    settings = replace(_settings(tmp_path), timezone=ZoneInfo("America/New_York"))
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=_export)

    with _client(create_app(settings, state=state)) as client:
        summary = client.get("/api/range", params=params).json()

    assert summary == {"elapsed_seconds": elapsed, "error": error}


def test_range_preview_and_submission_share_the_dst_limit(tmp_path: Path) -> None:
    settings = replace(_settings(tmp_path), timezone=ZoneInfo("America/New_York"), web_max_export_hours=24)
    app = create_app(settings, state=WebState(settings, camera_loader=_cameras, exporter=_export))

    with _client(app) as client:
        params = {"range_mode": "full-day", "day": "2026-11-01"}
        summary = client.get("/api/range", params=params).json()
        rejected = client.post("/actions/export", data={**params, "camera_ids": "camera-1"})
        allowed = client.post("/actions/export", data={**params, "day": "2026-03-08", "camera_ids": "camera-1"})

    assert summary["error"] in rejected.text
    assert rejected.status_code == 429
    assert allowed.status_code == 200


def _stored_job(state: WebState, job_id: str, status: JobStatus, **changes: object) -> ExportJob:
    start = datetime(2026, 7, 20, 8, tzinfo=UTC)
    job = ExportJob(
        id=job_id,
        camera=CameraInfo(id="camera-1", name="Front Door", state="CONNECTED", model="G5 Pro"),
        start=start,
        end=start + timedelta(hours=2),
        speed="600x",
        output=state.settings.output_dir / f"{job_id}.mp4",
        status=status,
    )
    for name, value in changes.items():
        setattr(job, name, value)
    if status == "completed":
        job.output.parent.mkdir(parents=True, exist_ok=True)
        job.output.write_bytes(b"video")
    state.jobs[job.id] = job
    return job


def test_cancel_after_completion_keeps_the_artifact_and_history(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    job = _stored_job(state, "finished01", "completed")

    with _client(app) as client:
        response = client.post(f"/actions/jobs/{job.id}/cancel")
        missing = client.post("/actions/jobs/missing01/cancel")

    assert response.status_code == 200
    assert "Its MP4 was kept" in response.text
    assert job.output.is_file()
    assert state.jobs[job.id].status == "completed"
    assert missing.status_code == 404


def test_delete_refuses_an_active_export(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    job = _stored_job(state, "running01", "running")

    with _client(app) as client:
        response = client.delete(f"/actions/jobs/{job.id}")

    assert response.status_code == 409
    assert "Cancel this export before deleting it" in response.text
    assert job.id in state.jobs


def test_activity_shows_active_jobs_count_and_recent_results(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    _stored_job(state, "running01", "running", downloaded_bytes=80, total_bytes=125, bytes_per_second=4.0)
    _stored_job(state, "queued001", "queued", error="Protect is rate limiting requests.")
    _stored_job(state, "done00001", "completed", finished_at=state.settings.now())
    _stored_job(state, "old000001", "failed", finished_at=state.settings.now() - timedelta(hours=1))
    _stored_job(state, "stopped01", "cancelled", finished_at=state.settings.now())

    with _client(app) as client:
        activity = client.get("/partials/activity").text

    assert 'id="exports-count" class="count" hx-swap-oob="true" >2' in activity
    assert "+1 more" in activity
    assert 'max="100" value="64.0"' in activity
    assert "Queued — rate limited" in activity
    assert 'data-finished-id="done00001"' in activity
    assert 'data-finished-id="old000001"' not in activity
    assert 'data-finished-id="stopped01"' not in activity
    assert "/actions/jobs/running01/cancel" in activity


def test_removing_an_automation_is_announced_before_its_export_drains(tmp_path: Path) -> None:
    async def scenario() -> None:
        started, release = asyncio.Event(), asyncio.Event()

        async def export(_config: Config, _camera: CameraInfo, output: Path, _progress: object) -> None:
            started.set()
            await release.wait()
            output.write_bytes(b"video")  # noqa: ASYNC240 - synchronous test double

        settings = _settings(tmp_path)
        state = WebState(settings, camera_loader=_cameras, thumbnail_loader=_thumbnail, exporter=export)
        await state.start()
        automation = await state.create_automation("Front", ["camera-1"], "600x")
        await asyncio.wait_for(started.wait(), 5)
        version = state.list_version
        removal = asyncio.create_task(state.remove_automation(automation.id))
        await asyncio.sleep(0)
        assert state.automations[automation.id].status == "removing"
        assert state.list_version > version
        release.set()
        await asyncio.wait_for(removal, 5)
        assert automation.id not in state.automations
        await state.close()

    asyncio.run(scenario())


def test_idle_activity_hides_the_strip_and_count(tmp_path: Path) -> None:
    app, _state = _app(tmp_path)

    with _client(app) as client:
        activity = client.get("/partials/activity").text

    assert 'class="strip"' not in activity
    assert 'id="exports-count" class="count" hx-swap-oob="true" hidden' in activity


def test_history_filters_by_camera_overlapping_day_and_status(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    _stored_job(state, "front001", "completed")
    _stored_job(
        state,
        "overnight",
        "failed",
        camera=CameraInfo(id="camera-2", name="Back Yard", state="CONNECTED", model="G4 Bullet"),
        start=datetime(2026, 7, 19, 22, tzinfo=UTC),
        end=datetime(2026, 7, 20, 2, tzinfo=UTC),
    )
    _stored_job(state, "active01", "running")

    def listed(client: TestClient, **params: str) -> set[str]:
        html = client.get("/partials/jobs", params=params).text
        return {job_id for job_id in ("front001", "overnight", "active01") if f'data-play-id="{job_id}"' in html}

    with _client(app) as client:
        assert listed(client) == {"front001", "overnight"}
        assert listed(client, camera="camera-2") == {"overnight"}
        assert listed(client, day="2026-07-20") == {"front001", "overnight"}
        assert listed(client, day="2026-07-19") == {"overnight"}
        assert listed(client, status="completed") == {"front001"}
        # A camera whose last export was deleted drops out of the dropdown and the filter.
        assert listed(client, camera="camera-9") == {"front001", "overnight"}
        no_match = client.get("/partials/jobs", params={"day": "2026-01-01"}).text
        filters = client.get("/partials/jobs", params={"camera": "camera-2"}).text
        stale_camera = client.get("/partials/jobs", params={"camera": "camera-9"}).text
        everything = client.get("/partials/jobs").text

    assert "No exports match these filters" in no_match
    assert 'data-camera="camera-2"' in filters
    assert 'aria-label="Play Front Door export"' in everything
    assert 'data-camera=""' in stale_camera
    assert "No exports match these filters" not in stale_camera


def test_export_storage_reports_usage_against_quota(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, state = _app(tmp_path)

    with _client(app) as client:
        (state.settings.output_dir / "clip.mp4").write_bytes(b"x" * 5)
        measured = client.get("/partials/storage").text

        def unreadable() -> int:
            message = "permission denied"
            raise WebCapacityError(message)

        monkeypatch.setattr(state, "_output_storage_bytes", unreadable)
        failed = client.get("/partials/storage").text

    assert "5 bytes of 100.0 GiB used" in measured
    assert "Usage could not be measured" in failed


def test_next_run_uses_the_automation_timezone(tmp_path: Path) -> None:
    app, state = _app(tmp_path)
    state.settings.output_dir.mkdir(parents=True)
    state._automation_registry.load()
    state._automation_registry.add(
        name="Tokyo",
        cameras=(AutomationCamera("camera-1", "Front Door"),),
        speed="600x",
        output_directory=state.settings.output_dir,
        timezone="Asia/Tokyo",
    )

    with _client(app) as client:
        listing = client.get("/partials/automations").text

    assert "at 00:00 JST" in listing
    assert "Asia/Tokyo" in listing


def test_progress_changes_do_not_mark_lists_changed(tmp_path: Path) -> None:
    state = WebState(_settings(tmp_path), camera_loader=_cameras)
    job = _stored_job(state, "running01", "running")
    version, list_version = state.version, state.list_version

    state._report_progress(job, DownloadProgress(5, 10, 5.0))

    assert state.version == version + 1
    assert state.list_version == list_version


@pytest.mark.parametrize(
    ("error", "status_code", "fetches"),
    [(RecordingSnapshotNotFound(), 404, 1), (ChronoclipError("Livestream permission missing"), 502, 2)],
)
def test_export_thumbnail_only_remembers_a_confirmed_missing_recording(
    tmp_path: Path, error: Exception, status_code: int, fetches: int
) -> None:
    calls: list[bool] = []

    async def exact_fails(
        _config: ConnectionSettings, _camera: CameraInfo, _timestamp: datetime, *, live_fallback: bool = True
    ) -> CameraThumbnail:
        calls.append(live_fallback)
        raise error

    settings = _settings(tmp_path)
    state = WebState(settings, camera_loader=_cameras, thumbnail_loader=exact_fails, exporter=_export)
    app = create_app(settings, state=state)
    start = datetime(2026, 7, 20, 8, tzinfo=UTC)

    with _client(app) as client:
        client.post(
            "/actions/export",
            data={
                "camera_ids": ["camera-1"],
                "range_mode": "exact",
                "start": start.isoformat(),
                "end": (start + timedelta(hours=1)).isoformat(),
                "speed": "120x",
            },
        )
        _wait_for_completed_jobs(client, state)
        job_id = next(iter(state.jobs))
        first = client.get(f"/exports/{job_id}/thumbnail")
        second = client.get(f"/exports/{job_id}/thumbnail")

    assert first.status_code == second.status_code == status_code
    assert calls == [False] * fetches


def test_concurrent_requests_share_one_export_thumbnail_fetch(tmp_path: Path) -> None:
    async def exercise() -> None:
        calls = 0
        entered, release = asyncio.Event(), asyncio.Event()

        async def fetch(
            _config: ConnectionSettings, _camera: CameraInfo, _timestamp: datetime, **_options: bool
        ) -> CameraThumbnail:
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()
            return CameraThumbnail(b"jpeg-data", "exact")

        state = WebState(_settings(tmp_path), thumbnail_loader=fetch)
        await state.start()
        job = _stored_job(state, "complete01", "completed")
        first = asyncio.create_task(state.job_thumbnail(job.id))
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(state.job_thumbnail(job.id))
        await asyncio.sleep(0.02)
        release.set()

        assert await asyncio.gather(first, second) == [b"jpeg-data", b"jpeg-data"]
        assert calls == 1
        await state.close()

    asyncio.run(exercise())


def test_full_day_export_of_today_stops_now_and_leaves_the_daily_filename_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 7, 20, 14, 35, 10, 500, tzinfo=UTC)
    monkeypatch.setattr(WebSettings, "now", lambda _self: now)
    app, state = _app(tmp_path)
    form = {"range_mode": "full-day", "speed": "600x", "camera_ids": "camera-1"}

    with _client(app) as client:
        assert client.post("/actions/export", data={**form, "day": "2026-07-20"}).status_code == 200
        assert client.post("/actions/export", data={**form, "day": "2026-07-19"}).status_code == 200
        today, yesterday = state.jobs.values()

    assert (today.end, today.full_day) == (now.replace(microsecond=0), False)
    assert "_14_35_10_" in today.output.name
    assert (yesterday.end, yesterday.full_day) == (datetime(2026, 7, 20, tzinfo=UTC), True)


def test_login_accepts_a_password_with_non_ascii_characters(tmp_path: Path) -> None:
    app, _state = _app(tmp_path, web_password="pässword")  # noqa: S106 - test credential

    with _client(app) as client:
        rejected = client.post("/login", data={"username": "viewer", "password": "passwörd"})
        accepted = client.post("/login", data={"username": "viewer", "password": "pässword"}, follow_redirects=False)

    assert rejected.status_code == 401
    assert accepted.status_code == 303


def test_exporting_again_after_the_video_was_moved_replaces_the_old_job(tmp_path: Path) -> None:
    async def exercise() -> None:
        state = WebState(_settings(tmp_path), camera_loader=_cameras, exporter=_export)
        await state.start()
        start, end = state.settings.day_bounds(date(2026, 7, 20))
        old = (await state.create_jobs(["camera-1"], start, end, "600x"))[0]
        await state_finished(state)
        old.output.unlink()
        new = (await state.create_jobs(["camera-1"], start, end, "600x"))[0]
        await state_finished(state)

        assert list(state.jobs) == [new.id]
        assert new.output == old.output
        assert new.output.is_file()
        await state.close()

    asyncio.run(exercise())


def test_storage_check_ignores_a_file_that_disappears(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = WebState(_settings(tmp_path), camera_loader=_cameras)
    output = state.settings.output_dir
    output.mkdir(parents=True)
    (output / "kept.mp4").write_bytes(b"12345")
    (output / ".export.part").write_bytes(b"1")
    is_file = type(output).is_file

    def vanish(path: Path) -> bool:
        found = is_file(path)
        if path.suffix == ".part":
            path.unlink()
        return found

    monkeypatch.setattr(type(output), "is_file", vanish)
    assert state._output_storage_bytes() == 5

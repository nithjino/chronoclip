from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from aiohttp import ClientPayloadError
from uiprotect.exceptions import NotAuthorized

from chronoclip import ChronoclipError, OperationTimeoutError, service
from chronoclip.config import Config
from chronoclip.protect import CameraInfo, ProtectClients, RecordingSnapshotNotFound


class _FakeClient:
    def __init__(self, result: bytes | None = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.request_url = ""
        self.request_params: dict[str, object] = {}

    async def ensure_authenticated(self) -> None:
        pass

    async def api_request_raw(self, url: str, **kwargs: object) -> bytes | None:
        self.request_url = url
        params = kwargs.get("params")
        assert isinstance(params, dict)
        self.request_params = params
        assert kwargs.get("raise_exception") is True
        if self.error is not None:
            raise self.error
        return self.result


class _LiveFallbackClient(_FakeClient):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error
        self.calls = 0

    async def api_request_raw(self, url: str, **kwargs: object) -> bytes | None:
        self.calls += 1
        if self.calls == 1:
            assert self.error is not None
            raise self.error
        assert kwargs.get("public_api") is True
        assert url == "/v1/cameras/camera-1/snapshot"
        return b"live-jpeg"


def _config() -> Config:
    start = datetime(2026, 7, 18, 15, 35, tzinfo=UTC)
    return Config(
        instance_url="https://protect.local/proxy/protect/integration/v1",
        token="test-token",  # noqa: S106
        username="timelapse-user",
        password="test-password",  # noqa: S106
        verify_ssl=True,
        speed="600x",
        start=start,
        end=start + timedelta(seconds=1),
        request_timeout_seconds=0,
        max_download_mib=10240,
    )


class _FakeClients:
    def __init__(self, client: _FakeClient) -> None:
        self.client = client
        self.thumbnail_slots = asyncio.Semaphore(2)

    def get(self, _config: Config, _connection: object) -> _FakeClient:
        return self.client


def _clients(client: _FakeClient) -> ProtectClients:
    return cast("ProtectClients", _FakeClients(client))


def test_thumbnail_requests_historical_snapshot_with_timestamp() -> None:
    client = _FakeClient(result=b"jpeg")
    config = _config()
    camera = CameraInfo(id="camera-1", name="Garage Door", state=None, model=None)
    timestamp = config.start
    clients = _clients(client)

    result = asyncio.run(service.fetch_camera_thumbnail(clients, config, camera, timestamp))

    assert result.image == b"jpeg"
    assert result.source == "exact"
    assert client.request_url == "cameras/camera-1/recording-snapshot"
    assert client.request_params == {"ts": int(timestamp.timestamp() * 1000), "w": 384, "h": 216}


def test_thumbnail_permission_error_is_actionable() -> None:
    client = _FakeClient(error=NotAuthorized("Unauthorized request"))
    config = _config()
    camera = CameraInfo(id="camera-1", name="Garage Door", state=None, model=None)
    clients = _clients(client)

    with pytest.raises(ChronoclipError, match="readmedia/livestream"):
        asyncio.run(service.fetch_camera_thumbnail(clients, config, camera, config.start))


@pytest.mark.parametrize("error", [NotAuthorized(), RecordingSnapshotNotFound()])
def test_thumbnail_falls_back_to_api_token_live_snapshot(error: Exception) -> None:
    client = _LiveFallbackClient(error)
    config = _config()
    camera = CameraInfo(id="camera-1", name="Garage Door", state=None, model=None)
    clients = _clients(client)

    result = asyncio.run(service.fetch_camera_thumbnail(clients, config, camera, config.start))

    assert result.image == b"live-jpeg"
    assert result.source == "live"
    assert client.calls == 2


@pytest.mark.parametrize(
    ("error", "raised"), [(NotAuthorized(), ChronoclipError), (RecordingSnapshotNotFound(), RecordingSnapshotNotFound)]
)
def test_exact_only_thumbnail_never_fetches_the_live_snapshot(error: Exception, raised: type[Exception]) -> None:
    client = _LiveFallbackClient(error)
    config = _config()
    camera = CameraInfo(id="camera-1", name="Garage Door", state=None, model=None)

    with pytest.raises(raised):
        asyncio.run(service.fetch_camera_thumbnail(_clients(client), config, camera, config.start, live_fallback=False))

    assert client.calls == 1


def test_camera_discovery_timeout_covers_the_complete_operation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient()
    config = replace(_config(), request_timeout_seconds=1)

    async def blocked_load(_client: object) -> list[CameraInfo]:
        await asyncio.Event().wait()
        return []

    clients = _clients(client)
    monkeypatch.setattr(service, "load_cameras", blocked_load)

    with pytest.raises(OperationTimeoutError, match="configured 1-second operation timeout"):
        asyncio.run(service.list_available_cameras(clients, config))


@pytest.mark.parametrize("error", [ClientPayloadError("connection cut"), TimeoutError()])
def test_camera_list_cut_off_mid_response_is_a_protect_failure(error: Exception) -> None:
    class CutOffClient(_FakeClient):
        async def get_cameras_public(self) -> None:
            raise error

    clients = cast("ProtectClients", _FakeClients(CutOffClient()))
    with pytest.raises(ChronoclipError, match="Could not load cameras"):
        asyncio.run(service.list_available_cameras(clients, _config()))

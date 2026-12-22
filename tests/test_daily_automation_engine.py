from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest

from chronoclip import ChronoclipError
from chronoclip.automation_registry import AutomationCamera, AutomationRegistry
from chronoclip.config import ConnectionSettings
from chronoclip.jobs import ExportJobCoordinator, ExportJobSpec
from chronoclip.protect import CameraInfo
from chronoclip.schedule import BATCH_MAX_ATTEMPTS, DailyAutomationEngine, ResolvedAutomation, daily_output_path


def _valid_mp4() -> bytes:
    return b"\0\0\0\x18ftypisom"


def _connection() -> ConnectionSettings:
    return ConnectionSettings(
        instance_url="https://protect.local",
        token="token",
        username="user",
        password="password",
        verify_ssl=False,
        request_timeout_seconds=37,
        max_download_mib=321,
    )


def test_engine_retries_only_missing_camera_and_advances_after_all_artifacts_validate(tmp_path) -> None:
    async def exercise() -> None:
        output = tmp_path / "exports"
        output.mkdir()
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        cameras = (
            CameraInfo("camera-1", "Front", None, None),
            CameraInfo("camera-2", "Back", None, None),
        )
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=tuple(AutomationCamera(item.id, item.name) for item in cameras),
            speed="600x",
            output_directory=output,
            timezone="UTC",
            now=now,
            next_day=date(2026, 8, 22),
        )
        attempts: dict[str, int] = {camera.id: 0 for camera in cameras}
        sleeps: list[float] = []

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), cameras)

        async def export(_job_id: str, _config, camera, path) -> None:
            attempts[camera.id] += 1
            if camera.id == "camera-2" and attempts[camera.id] == 1:
                raise OSError("temporary failure")
            path.write_bytes(_valid_mp4())

        async def sleep(delay: float) -> None:
            sleeps.append(delay)

        coordinator = ExportJobCoordinator()
        engine = DailyAutomationEngine(
            registry,
            coordinator,
            resolve_connection=resolve,
            exporter=export,
            now=lambda: now,
            sleep=sleep,
            jitter=lambda _start, _end: 0,
        )
        assert await engine.run_due_once(automation.id)
        assert attempts == {"camera-1": 1, "camera-2": 2}
        assert sleeps == [60]
        assert registry.resolve(automation.id).next_day == date(2026, 8, 23)

    asyncio.run(exercise())


def test_unreachable_console_is_retried_like_a_failed_export(tmp_path) -> None:
    async def exercise() -> None:
        output = tmp_path / "exports"
        output.mkdir()
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        camera = CameraInfo("camera-1", "Front", None, None)
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=(AutomationCamera(camera.id, camera.name),),
            speed="600x",
            output_directory=output,
            timezone="UTC",
            now=now,
            next_day=date(2026, 8, 22),
        )
        lookups = 0
        sleeps: list[float] = []

        async def resolve(_automation):
            nonlocal lookups
            lookups += 1
            if lookups == 1:
                raise ChronoclipError("console is rebooting")
            return ResolvedAutomation(_connection(), (camera,))

        async def export(_job_id: str, _config, _camera, path) -> None:
            path.write_bytes(_valid_mp4())

        async def sleep(delay: float) -> None:
            sleeps.append(delay)

        engine = DailyAutomationEngine(
            registry,
            ExportJobCoordinator(),
            resolve_connection=resolve,
            exporter=export,
            now=lambda: now,
            sleep=sleep,
            jitter=lambda _start, _end: 0,
        )
        assert await engine.run_due_once(automation.id)
        assert lookups == 2
        assert sleeps == [60]
        assert registry.resolve(automation.id).status == "active"
        assert registry.resolve(automation.id).next_day == date(2026, 8, 23)

    asyncio.run(exercise())


def test_invalid_mp4_failure_names_the_cause_not_the_job_status(tmp_path) -> None:
    async def exercise() -> None:
        output = tmp_path / "exports"
        output.mkdir()
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        camera = CameraInfo("camera-1", "Front", None, None)
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=(AutomationCamera(camera.id, camera.name),),
            speed="600x",
            output_directory=output,
            timezone="UTC",
            now=now,
            next_day=date(2026, 8, 22),
        )
        exports = 0
        errors: list[str | None] = []

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), (camera,))

        async def export(_job_id: str, _config, _camera, path) -> None:
            nonlocal exports
            exports += 1
            path.write_bytes(b"not an mp4" if exports == 1 else _valid_mp4())

        async def sleep(_delay: float) -> None:
            errors.append(registry.resolve(automation.id).last_error)
            path = next(output.rglob("*.mp4"), None)
            if path is not None:
                path.unlink()

        engine = DailyAutomationEngine(
            registry,
            ExportJobCoordinator(),
            resolve_connection=resolve,
            exporter=export,
            now=lambda: now,
            sleep=sleep,
            jitter=lambda _start, _end: 0,
        )
        assert await engine.run_due_once(automation.id)
        assert errors == ["1 Export Job(s) failed: Front: saved file is not a valid MP4"]

    asyncio.run(exercise())


def test_missing_camera_pauses_without_consuming_an_attempt(tmp_path) -> None:
    async def exercise() -> None:
        output = tmp_path / "exports"
        output.mkdir()
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=(AutomationCamera("missing", "Missing Camera"),),
            speed="600x",
            output_directory=output,
            timezone="UTC",
            now=now,
        )

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), ())

        async def export(_job_id: str, _config, _camera, _path) -> None:
            raise AssertionError("missing cameras must pause before export")

        coordinator = ExportJobCoordinator()
        engine = DailyAutomationEngine(
            registry,
            coordinator,
            resolve_connection=resolve,
            exporter=export,
            now=lambda: now,
        )
        assert not await engine.run_due_once(automation.id)
        paused = registry.resolve(automation.id)
        assert paused.status == "paused"
        assert paused.consecutive_failures == 0

    asyncio.run(exercise())


def test_stop_before_batch_submission_starts_no_work(tmp_path) -> None:
    async def exercise() -> None:
        output = tmp_path / "exports"
        output.mkdir()
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        camera = CameraInfo("camera-1", "Front", None, None)
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=(AutomationCamera(camera.id, camera.name),),
            speed="600x",
            output_directory=output,
            timezone="UTC",
            now=now,
        )
        registry.stop(automation.id)
        exports = 0

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), (camera,))

        async def export(_job_id: str, _config, _camera, _path) -> None:
            nonlocal exports
            exports += 1

        engine = DailyAutomationEngine(
            registry,
            ExportJobCoordinator(),
            resolve_connection=resolve,
            exporter=export,
            now=lambda: now,
        )

        assert not await engine.run_due_once(automation.id)
        assert exports == 0

    asyncio.run(exercise())


@pytest.mark.parametrize("blocked_check", ["cameras", "storage"])
def test_stop_during_batch_preparation_starts_no_work(tmp_path, blocked_check: str) -> None:
    async def exercise() -> None:
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        camera = CameraInfo("camera-1", "Front", None, None)
        registry = AutomationRegistry(tmp_path / "automations.json")
        automation = registry.add(
            name="Home",
            cameras=(AutomationCamera(camera.id, camera.name),),
            speed="600x",
            output_directory=tmp_path,
            timezone="UTC",
            now=now,
        )
        checking = asyncio.Event()
        release = asyncio.Event()

        async def resolve(_automation):
            if blocked_check == "cameras":
                checking.set()
                await release.wait()
            return ResolvedAutomation(_connection(), (camera,))

        async def check_storage() -> None:
            if blocked_check == "storage":
                checking.set()
                await release.wait()

        async def export(_job_id: str, _config, _camera, path) -> None:
            path.write_bytes(_valid_mp4())

        engine = DailyAutomationEngine(
            registry,
            ExportJobCoordinator(),
            resolve_connection=resolve,
            exporter=export,
            check_storage=check_storage,
            now=lambda: now,
        )
        batch = asyncio.create_task(engine.run_due_once(automation.id))
        await asyncio.wait_for(checking.wait(), 2)
        registry.stop(automation.id)
        release.set()

        assert not await batch
        assert registry.resolve(automation.id).last_completed_day is None
        assert not list(tmp_path.glob("*.mp4"))

    asyncio.run(exercise())


def test_interrupted_day_reruns_only_the_missing_artifact(tmp_path) -> None:
    async def exercise() -> None:
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        day = date(2026, 8, 22)
        cameras = (CameraInfo("camera-1", "Front", None, None), CameraInfo("camera-2", "Back", None, None))
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=tuple(AutomationCamera(item.id, item.name) for item in cameras),
            speed="600x",
            output_directory=tmp_path,
            timezone="UTC",
            now=now,
            next_day=day,
        )
        config = DailyAutomationEngine._batch_config(_connection(), automation, day)
        daily_output_path(config, cameras[0], tmp_path).write_bytes(_valid_mp4())
        exported = []

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), cameras)

        async def export(_job_id: str, _config, camera, path) -> None:
            exported.append(camera.id)
            path.write_bytes(_valid_mp4())

        engine = DailyAutomationEngine(
            registry, ExportJobCoordinator(), resolve_connection=resolve, exporter=export, now=lambda: now
        )

        assert await engine.run_due_once(automation.id)
        assert exported == ["camera-2"]
        restored = registry.resolve(automation.id)
        assert restored.next_day == date(2026, 8, 23)
        assert restored.last_completed_day == day

    asyncio.run(exercise())


def test_restart_honours_the_saved_retry_time_and_attempt_count(tmp_path) -> None:
    async def exercise() -> None:
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        camera = CameraInfo("camera-1", "Front", None, None)
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=(AutomationCamera(camera.id, camera.name),),
            speed="600x",
            output_directory=tmp_path,
            timezone="UTC",
            now=now,
        )
        registry.record_failure(
            automation.id, attempt=BATCH_MAX_ATTEMPTS - 1, error="down", retry_at=now + timedelta(seconds=90)
        )
        sleeps: list[float] = []

        async def sleep(delay: float) -> None:
            sleeps.append(delay)

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), (camera,))

        async def export(_job_id: str, _config, _camera, _path) -> None:
            raise OSError("still down")

        restarted = AutomationRegistry(registry.path)
        restarted.load()
        engine = DailyAutomationEngine(
            restarted, ExportJobCoordinator(), resolve_connection=resolve, exporter=export, now=lambda: now, sleep=sleep
        )

        assert not await engine.run_due_once(automation.id)
        assert sleeps == [90]
        assert restarted.resolve(automation.id).status == "paused"

    asyncio.run(exercise())


def test_stored_policy_controls_speed_and_dst_day_length(tmp_path) -> None:
    async def exercise() -> None:
        now = datetime(2026, 3, 9, 12, tzinfo=UTC)
        camera = CameraInfo("camera-1", "Front", None, None)
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="DST",
            cameras=(AutomationCamera(camera.id, camera.name),),
            speed="120x",
            output_directory=tmp_path,
            timezone="America/New_York",
            now=now,
            next_day=date(2026, 3, 8),
        )
        exports = []

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), (camera,))

        async def export(_job_id: str, config, _camera, path) -> None:
            exports.append((config, path))
            assert config.speed == "120x"
            assert "120x" in path.name
            assert config.start.isoformat() == "2026-03-08T00:00:00-05:00"
            assert config.end.isoformat() == "2026-03-09T00:00:00-04:00"
            assert config.end.astimezone(UTC) - config.start.astimezone(UTC) == timedelta(hours=23)
            assert config.full_day
            for field in (
                "instance_url",
                "token",
                "username",
                "password",
                "verify_ssl",
                "request_timeout_seconds",
                "max_download_mib",
            ):
                assert getattr(config, field) == getattr(_connection(), field)
            path.write_bytes(_valid_mp4())

        engine = DailyAutomationEngine(
            registry,
            ExportJobCoordinator(),
            resolve_connection=resolve,
            exporter=export,
            now=lambda: now,
        )
        assert await engine.run_due_once(automation.id)
        assert len(exports) == 1
        assert registry.resolve(automation.id).next_day == date(2026, 3, 9)

    asyncio.run(exercise())


def test_manual_claim_safety_pauses_daily_batch_without_running_it(tmp_path) -> None:
    async def exercise() -> None:
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        camera = CameraInfo("camera-1", "Front", None, None)
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=(AutomationCamera(camera.id, camera.name),),
            speed="600x",
            output_directory=tmp_path,
            timezone="UTC",
            now=now,
        )
        config = DailyAutomationEngine._batch_config(_connection(), automation, automation.next_day)
        path = daily_output_path(config, camera, tmp_path)
        coordinator = ExportJobCoordinator()

        async def manual(_output) -> None:
            await asyncio.Event().wait()

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), (camera,))

        async def export(_job_id: str, _config, _camera, _output) -> None:
            raise AssertionError("a collided Daily Automation must not launch")

        async def claim_during_check() -> None:
            await coordinator.submit([ExportJobSpec.create(output=path, operation=manual)])

        engine = DailyAutomationEngine(
            registry,
            coordinator,
            resolve_connection=resolve,
            exporter=export,
            check_storage=claim_during_check,
            now=lambda: now,
        )
        assert not await engine.run_due_once(automation.id)
        paused = registry.resolve(automation.id)
        assert paused.status == "paused"
        assert paused.next_day == automation.next_day
        assert [job.spec.automation_id for job in coordinator.jobs] == [None]
        await coordinator.close()

    asyncio.run(exercise())


def test_engine_pauses_before_exporting_when_storage_is_full(tmp_path) -> None:
    async def exercise() -> None:
        output = tmp_path / "exports"
        output.mkdir()
        camera = CameraInfo("camera-1", "Front", None, None)
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=(AutomationCamera(camera.id, camera.name),),
            speed="600x",
            output_directory=output,
            timezone="UTC",
            now=datetime(2026, 8, 23, 12, tzinfo=UTC),
            next_day=date(2026, 8, 22),
        )
        problem: str | None = "Export storage is full."

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), (camera,))

        async def export(_job_id: str, _config, _camera, path) -> None:
            path.write_bytes(_valid_mp4())

        async def check_storage() -> str | None:
            return problem

        engine = DailyAutomationEngine(
            registry,
            ExportJobCoordinator(),
            resolve_connection=resolve,
            exporter=export,
            check_storage=check_storage,
            now=lambda: datetime(2026, 8, 23, 12, tzinfo=UTC),
        )

        assert await engine.run_due_once(automation.id) is False
        paused = registry.resolve(automation.id)
        assert paused.status == "paused"
        assert paused.last_error == "Export storage is full."
        assert paused.next_day == date(2026, 8, 22)
        assert not list(output.iterdir())

        problem = None
        registry.resume(automation.id)
        assert await engine.run_due_once(automation.id) is True
        assert registry.resolve(automation.id).next_day == date(2026, 8, 23)

    asyncio.run(exercise())


def test_cancelled_export_pauses_instead_of_retrying(tmp_path) -> None:
    async def exercise() -> None:
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        camera = CameraInfo("camera-1", "Front", None, None)
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=(AutomationCamera(camera.id, camera.name),),
            speed="600x",
            output_directory=tmp_path,
            timezone="UTC",
            now=now,
            next_day=date(2026, 8, 22),
        )
        calls = 0
        started = asyncio.Event()

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), (camera,))

        async def export(_job_id: str, _config, _camera, _path) -> None:
            nonlocal calls
            calls += 1
            started.set()
            await asyncio.Event().wait()

        coordinator = ExportJobCoordinator()
        engine = DailyAutomationEngine(
            registry, coordinator, resolve_connection=resolve, exporter=export, now=lambda: now
        )
        run = asyncio.create_task(engine.run_due_once(automation.id))
        await started.wait()
        assert await coordinator.cancel(coordinator.jobs[0].id)

        assert await run is False
        paused = registry.resolve(automation.id)
        assert paused.status == "paused"
        assert "cancelled" in (paused.last_error or "")
        assert paused.next_day == date(2026, 8, 22)
        assert calls == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("manual_succeeds", [True, False])
def test_running_manual_export_of_the_same_day_is_waited_for(tmp_path, manual_succeeds: bool) -> None:  # noqa: FBT001
    async def exercise() -> None:
        output = tmp_path / "exports"
        output.mkdir()
        now = datetime(2026, 8, 23, 12, tzinfo=UTC)
        camera = CameraInfo("camera-1", "Front", None, None)
        registry = AutomationRegistry(tmp_path / "automations.json")
        registry.load()
        automation = registry.add(
            name="Home",
            cameras=(AutomationCamera(camera.id, camera.name),),
            speed="600x",
            output_directory=output,
            timezone="UTC",
            now=now,
            next_day=date(2026, 8, 22),
        )
        release = asyncio.Event()
        exports = 0

        async def manual(path) -> None:
            await release.wait()
            if not manual_succeeds:
                raise ChronoclipError("manual export failed")
            path.write_bytes(_valid_mp4())

        async def resolve(_automation):
            return ResolvedAutomation(_connection(), (camera,))

        async def export(_job_id: str, _config, _camera, path) -> None:
            nonlocal exports
            exports += 1
            path.write_bytes(_valid_mp4())

        coordinator = ExportJobCoordinator()
        engine = DailyAutomationEngine(registry, coordinator, resolve_connection=resolve, exporter=export)
        config = engine._batch_config(_connection(), automation, automation.next_day)
        path = daily_output_path(config, camera, automation.output_path)
        await coordinator.submit([ExportJobSpec.create(output=path, operation=manual)])
        run = asyncio.create_task(engine.run_due_once(automation.id))
        await asyncio.sleep(0.01)
        assert not run.done()
        assert exports == 0
        release.set()

        assert await run
        assert exports == (0 if manual_succeeds else 1)
        assert registry.resolve(automation.id).status == "active"

    asyncio.run(exercise())

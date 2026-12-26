from __future__ import annotations

import asyncio
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from chronoclip import ChronoclipError, encode

if TYPE_CHECKING:
    from pathlib import Path

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
FRAMES = 24


@pytest.fixture
def video(tmp_path: Path) -> Path:
    """Write a noisy all-keyframe video, like a Protect timelapse."""
    path = tmp_path / "source.mp4"
    source = f"testsrc2=size=320x180:rate=12,noise=alls=20,trim=end_frame={FRAMES}"
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, "-c:v", "libx264", "-g", "1", "-qp", "10"]
    subprocess.run([*command, str(path)], check=True)  # noqa: S603 - fixed test command
    return path


def _fake_encoders(monkeypatch: pytest.MonkeyPatch, working: str) -> list[str]:
    tried: list[str] = []

    async def fake(encoder, _quality, _source, _output, _frames, _progress, _filters) -> None:  # noqa: ANN001
        tried.append(encoder.output[1])
        if encoder.output[1] != working:
            message = "no such device"
            raise ChronoclipError(message)

    monkeypatch.setattr(encode, "_encode", fake)
    return tried


@pytest.mark.parametrize(
    ("gpu", "working", "label", "expected"),
    [
        (True, "h264_nvenc", "GPU", ["h264_nvenc"]),
        (True, "h264_vaapi", "GPU", ["h264_nvenc", "h264_vaapi"]),
        (True, "libx264", "CPU", ["h264_nvenc", "h264_vaapi", "h264_vaapi", "libx264"]),
        (False, "libx264", "CPU", ["libx264"]),
    ],
)
def test_gpu_encoders_fall_back_to_the_cpu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, gpu: bool, working: str, label: str, expected: list[str]
) -> None:
    tried = _fake_encoders(monkeypatch, working)
    result = asyncio.run(
        encode.encode_video((), tmp_path / "out.mp4", "h264", gpu=gpu, frames=1, on_progress=lambda _percent: None)
    )
    assert (result, tried) == ((label, None), expected)


def test_missing_ffmpeg_is_explained_and_leaves_the_video(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    source = tmp_path / "source.mp4"
    source.write_bytes(b"original")
    with pytest.raises(ChronoclipError, match="ffmpeg is not installed"):
        asyncio.run(encode.compress_video(source, "h264", gpu=False, vmaf=95, on_progress=lambda _percent: None))
    assert [path.name for path in tmp_path.iterdir()] == ["source.mp4"]
    assert source.read_bytes() == b"original"


@needs_ffmpeg
@pytest.mark.parametrize("codec", ["h264", "av1"])
def test_compressing_without_a_target_keeps_every_frame(video: Path, codec: str) -> None:
    original = video.stat().st_size
    before = asyncio.run(encode.probe_video(video))
    progress: list[float] = []
    note = asyncio.run(encode.compress_video(video, codec, gpu=True, vmaf=0, on_progress=progress.append))
    assert note.startswith("Compressed from")
    assert video.stat().st_size < original
    after = asyncio.run(encode.probe_video(video))
    assert (after.width, after.height, after.frames) == (before.width, before.height, FRAMES)
    assert after.duration == pytest.approx(before.duration, abs=0.1)
    assert progress[-1] == 100
    assert [path.name for path in video.parent.iterdir()] == [video.name]


@needs_ffmpeg
def test_a_truncated_video_is_left_alone(video: Path) -> None:
    faststart = video.with_name("faststart.mp4")
    command = ["ffmpeg", "-v", "error", "-i", str(video), "-c", "copy", "-movflags", "+faststart", str(faststart)]
    subprocess.run(command, check=True)  # noqa: S603 - fixed test command
    damaged = faststart.read_bytes()[: faststart.stat().st_size // 2]
    faststart.write_bytes(damaged)
    with pytest.raises(ChronoclipError):
        asyncio.run(encode.compress_video(faststart, "h264", gpu=False, vmaf=0, on_progress=lambda _percent: None))
    assert faststart.read_bytes() == damaged


@needs_ffmpeg
def test_cancelling_stops_ffmpeg_and_keeps_the_original(video: Path) -> None:
    original = video.read_bytes()

    async def scenario() -> None:
        started = asyncio.Event()
        task = asyncio.create_task(
            encode.compress_video(video, "av1", gpu=False, vmaf=0, on_progress=lambda _percent: started.set())
        )
        await asyncio.wait_for(started.wait(), 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert video.read_bytes() == original
    assert [path.name for path in video.parent.iterdir()] == [video.name]


def _fake_scores(monkeypatch: pytest.MonkeyPatch, first_score: float) -> list[int]:
    """Lose one VMAF point per quality step, starting from the best quality."""
    tried: list[int] = []

    async def fake_encode(_encoder, quality, *_rest) -> None:  # noqa: ANN001, ANN002
        tried.append(quality)

    async def fake_score(_encoded: Path, _reference: Path) -> float:
        return first_score - (tried[-1] - encode.CPU_ENCODERS["h264"].qualities[0])

    async def probe(_path: Path) -> encode.VideoInfo:
        return encode.VideoInfo(1920, 1080, 1000, 80.0)

    async def run(*_args: object, **_options: object) -> None:
        return

    monkeypatch.setattr(encode, "_encode", fake_encode)
    monkeypatch.setattr(encode, "_score", fake_score)
    monkeypatch.setattr(encode, "probe_video", probe)
    monkeypatch.setattr(encode, "_run", run)
    return tried


@pytest.mark.parametrize(("first_score", "steps"), [(95.0, 0), (99.5, 4), (150.0, 21)])
def test_quality_search_finds_the_smallest_passing_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, first_score: float, steps: int
) -> None:
    tried = _fake_scores(monkeypatch, first_score)
    encoder = encode.CPU_ENCODERS["h264"]
    quality, score = asyncio.run(encode._find_quality(encoder, tmp_path / "video.mp4", 95))
    assert (quality, score) == (encoder.qualities[steps], first_score - steps)
    assert len(tried) <= 5


def test_an_unreachable_vmaf_target_is_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _fake_scores(monkeypatch, 90.0)
    with pytest.raises(ChronoclipError, match="reached VMAF 95"):
        asyncio.run(encode._find_quality(encode.CPU_ENCODERS["h264"], tmp_path / "video.mp4", 95))


@needs_ffmpeg
def test_compressing_meets_the_vmaf_target(monkeypatch: pytest.MonkeyPatch, video: Path) -> None:
    if not asyncio.run(encode._has_vmaf()):
        pytest.skip("this ffmpeg has no libvmaf")
    monkeypatch.setattr(encode, "SAMPLE_PIECE_FRAMES", 2)  # scoring is slow, and this noisy clip cannot reach 95
    original = video.with_name("it's the original.mp4")
    shutil.copy(video, original)
    note = asyncio.run(encode.compress_video(video, "h264", gpu=False, vmaf=80, on_progress=lambda _percent: None))
    assert "at about VMAF 8" in note
    assert asyncio.run(encode._score(video, original)) >= 75
    # A quote in the name must survive ffmpeg's file list.
    asyncio.run(encode._cut_sample(original, video.with_name("sample.mp4")))

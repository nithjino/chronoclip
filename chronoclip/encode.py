"""Video encoding with ffmpeg: on a GPU when one is allowed and works, otherwise on the CPU."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from asyncio.subprocess import DEVNULL, PIPE
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from chronoclip import ChronoclipError
from chronoclip.download import ensure_storage, format_bytes, validate_mp4

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

VAAPI_DEVICE = "/dev/dri/renderD128"
KEYFRAME_INTERVAL = 60  # frames, so the player can still seek in small steps
ERROR_DETAIL_CHARACTERS = 300
SAMPLE_PIECES = 4
SAMPLE_PIECE_FRAMES = 10
_FFMPEG = ("ffmpeg", "-loglevel", "error", "-nostdin", "-y")
# Encoding uses every core for minutes, so let the web server and other services go first.
_NICE = ("nice", "-n", "10")
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Encoder:
    label: str
    pixel_format: str
    output: tuple[str, ...]
    quality_option: str
    qualities: range  # best quality first
    default_quality: int
    setup: tuple[str, ...] = ()


def _nvenc(name: str, qualities: range, default_quality: int) -> _Encoder:
    output = ("-c:v", name, "-preset", "p5", "-rc", "vbr", "-b:v", "0")
    return _Encoder("GPU", "format=yuv420p", output, "-cq", qualities, default_quality)


def _vaapi(name: str, option: str, qualities: range, default_quality: int, *extra: str) -> _Encoder:
    # Fixed quality, because bitrate control needs extra firmware on some Intel chips.
    output = ("-c:v", name, "-rc_mode", "CQP", *extra)
    setup = ("-vaapi_device", VAAPI_DEVICE)
    return _Encoder("GPU", "format=nv12,hwupload", output, option, qualities, default_quality, setup)


# Tried in order. VAAPI covers Intel and AMD; newer Intel chips only offer its low-power mode.
GPU_ENCODERS = {
    "h264": (
        _nvenc("h264_nvenc", range(14, 36), 23),
        _vaapi("h264_vaapi", "-qp", range(14, 36), 23),
        _vaapi("h264_vaapi", "-qp", range(14, 36), 23, "-low_power", "1"),
    ),
    "av1": (
        _nvenc("av1_nvenc", range(16, 52), 30),
        _vaapi("av1_vaapi", "-global_quality", range(48, 208, 5), 118),
        _vaapi("av1_vaapi", "-global_quality", range(48, 208, 5), 118, "-low_power", "1"),
    ),
}
# The CPU defaults score close to VMAF 95 on a 2688x1512 garden camera, day and night.
CPU_ENCODERS = {
    "h264": _Encoder("CPU", "format=yuv420p", ("-c:v", "libx264", "-preset", "veryfast"), "-crf", range(14, 36), 21),
    "av1": _Encoder("CPU", "format=yuv420p", ("-c:v", "libsvtav1", "-preset", "8"), "-crf", range(16, 52), 31),
}


async def compress_video(video: Path, codec: str, *, gpu: bool, vmaf: int, on_progress: Callable[[float], None]) -> str:
    """Replace a video with a smaller encode and describe the result; on any error the video is untouched."""
    original = video.stat().st_size  # noqa: ASYNC240 - local metadata check
    ensure_storage(video.parent, original)
    if vmaf and not await _has_vmaf():
        _LOGGER.warning("This ffmpeg has no libvmaf filter, so compression uses a fixed quality instead")
        vmaf = 0
    temporary = temporary_video(video)
    try:
        label, score = await encode_video(
            ("-i", str(video)),
            temporary,
            codec,
            gpu=gpu,
            frames=(await probe_video(video)).frames,
            on_progress=on_progress,
            target=(video, vmaf) if vmaf else None,
        )
        if temporary.stat().st_size >= original:
            return "Kept the original because compressing did not make it smaller."
        temporary.replace(video)
    finally:
        temporary.unlink(missing_ok=True)
    quality = "" if score is None else f" at about VMAF {score:.0f}"
    return f"Compressed from {format_bytes(original)} on the {label}{quality}."


async def encode_video(
    source: Sequence[str],
    output: Path,
    codec: str,
    *,
    gpu: bool,
    frames: int,
    on_progress: Callable[[float], None],
    filters: tuple[str, ...] = (),
    target: tuple[Path, int] | None = None,
) -> tuple[str, float | None]:
    """Encode every source frame to an MP4 and return whether the GPU or CPU did it, and its VMAF score.

    A target names the source video and the lowest VMAF score to accept. Without one, quality is fixed.
    """
    encoders = (*(GPU_ENCODERS[codec] if gpu else ()), CPU_ENCODERS[codec])
    for encoder in encoders:
        try:
            quality, score = await _find_quality(encoder, *target) if target else (encoder.default_quality, None)
            await _encode(encoder, quality, source, output, frames, on_progress, filters)
        except ChronoclipError as exc:
            if encoder is encoders[-1]:
                raise
            _LOGGER.info("GPU encoder %s is not usable: %s", encoder.output[1], exc)
        else:
            if gpu and encoder is encoders[-1]:
                _LOGGER.warning("No GPU encoder worked for %s, so the CPU encoded %s", codec, output.name)
            return encoder.label, score
    message = "unreachable encoder state"
    raise AssertionError(message)


async def _has_vmaf() -> bool:
    filters: list[str] = []
    await _run(("ffmpeg", "-hide_banner", "-filters"), filters.append)
    return any("libvmaf " in line for line in filters)


async def _find_quality(encoder: _Encoder, video: Path, target: int) -> tuple[int, float]:
    """Return the smallest-file quality whose sample still reaches the VMAF target, and its score."""
    with tempfile.TemporaryDirectory(dir=video.parent, prefix=".sample.", suffix=".part") as directory:
        sample, encoded = Path(directory, "sample.mp4"), Path(directory, "encoded.mp4")
        await _cut_sample(video, sample)
        frames = (await probe_video(sample)).frames
        best: tuple[int, float] | None = None
        low, high = 0, len(encoder.qualities) - 1
        while low <= high:
            middle = (low + high) // 2
            quality = encoder.qualities[middle]
            await _encode(encoder, quality, ("-i", str(sample)), encoded, frames, lambda _percent: None, ())
            score = await _score(encoded, sample)
            _LOGGER.info("%s at quality %d scores VMAF %.1f", encoder.output[1], quality, score)
            if score >= target:
                best, low = (quality, score), middle + 1
            else:
                high = middle - 1
    if best is None:
        message = f"no {encoder.output[1]} quality reached VMAF {target}"
        raise ChronoclipError(message)
    return best


async def _cut_sample(video: Path, sample: Path) -> None:
    """Copy short pieces from across the video, so day and night both count."""
    info = await probe_video(video)
    piece = min(info.duration / SAMPLE_PIECES, info.duration * SAMPLE_PIECE_FRAMES / info.frames)
    listing = sample.with_suffix(".txt")
    listing.write_text(
        "".join(
            f"file {_quoted(video)}\ninpoint {start:.3f}\noutpoint {start + piece:.3f}\n"
            for start in ((index + 0.5) * info.duration / SAMPLE_PIECES - piece / 2 for index in range(SAMPLE_PIECES))
        ),
        encoding="utf-8",
    )
    # Protect's timelapses are all keyframes, so these cuts are exact.
    await _run([*_FFMPEG, *concat_input(listing), "-map", "0:v:0", "-c", "copy", str(sample)])


async def _score(encoded: Path, reference: Path) -> float:
    """Return the mean VMAF score, comparing at 1080p because that is what its standard model expects."""
    log = encoded.with_suffix(".json")
    prepare = "settb=1/1000,setpts=N,scale=-2:1080:flags=bicubic,format=yuv420p"
    compare = f"libvmaf=n_threads={os.cpu_count() or 1}:log_fmt=json:log_path={log.name}"
    graph = f"[0:v]{prepare}[encoded];[1:v]{prepare}[reference];[encoded][reference]{compare}"
    await _run(
        [*_NICE, *_FFMPEG, "-i", str(encoded), "-i", str(reference), "-lavfi", graph, "-f", "null", "-"],
        directory=log.parent,
    )
    return float(json.loads(log.read_bytes())["pooled_metrics"]["vmaf"]["mean"])


def _quoted(path: Path) -> str:
    escaped = str(path).replace("'", r"'\''")
    return f"'{escaped}'"


def concat_input(listing: Path) -> tuple[str, ...]:
    """Return the options that read a list of files as one video."""
    return ("-f", "concat", "-safe", "0", "-i", str(listing))


async def _encode(
    encoder: _Encoder,
    quality: int,
    source: Sequence[str],
    output: Path,
    frames: int,
    on_progress: Callable[[float], None],
    filters: tuple[str, ...],
) -> None:
    encoded = 0

    def read_progress(line: str) -> None:
        nonlocal encoded
        key, _, value = line.partition("=")
        if key == "frame" and value.strip().isdigit():
            encoded = int(value)
            on_progress(min(encoded / frames * 100, 100.0))

    await _run(
        [
            *(*_NICE, *_FFMPEG, *encoder.setup, *source),
            *("-map", "0:v:0", "-vf", ",".join((*filters, encoder.pixel_format)), "-fps_mode", "passthrough"),
            *(
                *encoder.output,
                encoder.quality_option,
                str(quality),
                "-g",
                str(KEYFRAME_INTERVAL),
                "-movflags",
                "+faststart",
            ),
            *("-progress", "pipe:1", "-nostats", "-f", "mp4", str(output)),
        ],
        read_progress,
    )
    # ffmpeg exits cleanly even when it skipped frames it could not decode.
    if encoded < frames or not validate_mp4(output):
        message = f"only {encoded} of {frames} frames were encoded"
        raise ChronoclipError(message)


@dataclass(frozen=True)
class VideoInfo:
    """Size and length of the first video stream."""

    width: int
    height: int
    frames: int
    duration: float


async def probe_video(path: Path) -> VideoInfo:
    """Read a video's or image's dimensions and frame count."""
    lines: list[str] = []
    entries = "stream=width,height,nb_frames,duration"
    await _run(
        ("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", entries, "-of", "json", str(path)),
        lines.append,
    )
    try:
        stream = json.loads("".join(lines))["streams"][0]
        # Images report no frame count or duration.
        return VideoInfo(
            stream["width"], stream["height"], int(stream.get("nb_frames", 1)), float(stream.get("duration", 0))
        )
    except (ValueError, KeyError, IndexError) as exc:
        message = f"could not read the video stream in {path.name}"
        raise ChronoclipError(message) from exc


async def save_first_frame(video: Path, image: Path) -> None:
    """Write a video's first frame as a high-quality JPEG."""
    await _run(
        [
            *(*_FFMPEG, "-i", str(video)),
            *("-map", "0:v:0", "-frames:v", "1", "-q:v", "2", "-f", "mjpeg", str(image)),
        ]
    )


def temporary_video(output: Path) -> Path:
    """Create a private temporary file beside an output; startup removes any left by a crash."""
    handle, name = tempfile.mkstemp(dir=output.parent, prefix=f".{output.name}.", suffix=".part")
    os.close(handle)
    return Path(name)


async def _run(
    command: Sequence[str], on_line: Callable[[str], None] | None = None, *, directory: Path | None = None
) -> None:
    """Run a tool to completion, killing it if the caller is cancelled."""
    try:
        process = await asyncio.create_subprocess_exec(
            *command, cwd=directory, stdin=DEVNULL, stdout=PIPE, stderr=PIPE, env={**os.environ, "SVT_LOG": "1"}
        )
    except FileNotFoundError as exc:
        message = "ffmpeg is not installed on the server"
        raise ChronoclipError(message) from exc
    assert process.stdout is not None  # noqa: S101 - both pipes were requested above
    assert process.stderr is not None  # noqa: S101
    errors = asyncio.create_task(process.stderr.read())
    try:
        async for line in process.stdout:
            if on_line is not None:
                on_line(line.decode(errors="replace"))
        detail = (await errors).decode(errors="replace").strip()
        if await process.wait():
            message = f"ffmpeg failed: {detail[-ERROR_DETAIL_CHARACTERS:] or process.returncode}"
            raise ChronoclipError(message)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        errors.cancel()

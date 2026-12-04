"""FFmpeg-backed, timestamp-based video splitting helpers."""

from __future__ import annotations

import math
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

DEFAULT_DURATION_SECONDS = 5.0
DEFAULT_H264_CRF = 18


class VideoSplitterError(Exception):
    """Base exception for expected video splitter errors."""


class ValidationError(VideoSplitterError):
    """Raised when a user-provided setting is invalid."""


class ExecutableNotFoundError(VideoSplitterError):
    """Raised when FFmpeg or an explicitly configured FFprobe is unavailable."""


class DurationProbeError(VideoSplitterError):
    """Raised when the input video's duration cannot be determined."""


class OutputConflictError(VideoSplitterError):
    """Raised when planned output files already exist."""


class FFmpegProcessError(VideoSplitterError):
    """Raised when FFmpeg cannot create a clip."""


@dataclass(frozen=True)
class Segment:
    """A single clip's zero-based position and time range in seconds."""

    index: int
    start_seconds: float
    duration_seconds: float


def parse_duration(value: str | float | int) -> float:
    """Return a finite, positive segment duration in seconds."""
    try:
        duration = float(value)
    except (TypeError, ValueError) as error:
        raise ValidationError("Segment duration must be a positive number of seconds.") from error

    if not math.isfinite(duration) or duration <= 0:
        raise ValidationError("Segment duration must be a positive number of seconds.")
    return duration


def validate_input_file(value: str | Path) -> Path:
    """Validate and return an existing input file path."""
    path = Path(value).expanduser()
    if not path.exists():
        raise ValidationError(f"Input video does not exist: {path}")
    if not path.is_file():
        raise ValidationError(f"Input path is not a file: {path}")
    return path


def default_output_directory(input_path: Path) -> Path:
    """Place generated clips beside the source, without including its extension."""
    return input_path.parent / f"{input_path.stem}_segments"


def validate_output_directory(value: str | Path) -> Path:
    """Return an output directory path, rejecting an existing non-directory."""
    path = Path(value).expanduser()
    if path.exists() and not path.is_dir():
        raise ValidationError(f"Output path exists but is not a directory: {path}")
    return path


def calculate_segments(total_seconds: float, segment_seconds: float) -> list[Segment]:
    """Calculate timestamp ranges, including a shorter final clip when needed."""
    total = parse_duration(total_seconds)
    duration = parse_duration(segment_seconds)
    count = math.ceil(total / duration)
    return [
        Segment(
            index=index,
            start_seconds=index * duration,
            duration_seconds=min(duration, total - (index * duration)),
        )
        for index in range(count)
    ]


def output_path(output_directory: Path, segment: Segment) -> Path:
    """Return the stable MP4 filename for a generated clip."""
    return output_directory / f"clip_{segment.index + 1:03d}.mp4"


def find_executable(name: str, configured_path: str | None = None) -> str | None:
    """Find an executable from an optional explicit path or the system PATH."""
    candidate = configured_path or name
    return shutil.which(candidate)


def _require_ffmpeg(configured_path: str | None) -> str:
    executable = find_executable("ffmpeg", configured_path)
    if executable is None:
        raise ExecutableNotFoundError(
            "FFmpeg was not found. Install FFmpeg and add it to PATH, or pass "
            "--ffmpeg with its executable path."
        )
    return executable


def _format_timestamp(seconds: float) -> str:
    """Format a timestamp for FFmpeg without needless trailing zeroes."""
    return f"{seconds:.6f}".rstrip("0").rstrip(".") or "0"


def _duration_from_ffprobe(ffprobe: str, input_path: Path) -> float:
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(input_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise DurationProbeError(result.stderr.strip() or "FFprobe could not read the video.")
    try:
        return parse_duration(result.stdout.strip())
    except ValidationError as error:
        raise DurationProbeError("FFprobe did not return a valid video duration.") from error


def _duration_from_ffmpeg(ffmpeg: str, input_path: Path) -> float:
    """Fallback duration probe for systems where FFprobe is not installed."""
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(input_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not match:
        raise DurationProbeError(
            "Could not determine the video duration with FFmpeg. Ensure the file is a readable video."
        )
    hours, minutes, seconds = match.groups()
    return parse_duration(int(hours) * 3600 + int(minutes) * 60 + float(seconds))


def get_video_duration(
    input_path: Path,
    ffmpeg: str,
    ffprobe: str | None,
) -> float:
    """Determine duration with FFprobe when available, otherwise FFmpeg."""
    if ffprobe:
        return _duration_from_ffprobe(ffprobe, input_path)
    return _duration_from_ffmpeg(ffmpeg, input_path)


def _assert_no_output_conflicts(paths: Iterable[Path]) -> None:
    conflicts = [path for path in paths if path.exists()]
    if conflicts:
        preview = ", ".join(str(path) for path in conflicts[:3])
        if len(conflicts) > 3:
            preview += ", ..."
        raise OutputConflictError(
            "Refusing to overwrite existing clip file(s): " + preview + ". Choose another output directory."
        )


def _build_ffmpeg_command(ffmpeg: str, input_path: Path, segment: Segment, destination: Path) -> list[str]:
    """Build one accurate extraction command for one timestamp range.

    Seeking occurs after the input so FFmpeg decodes to an accurate boundary. Each
    clip is independently encoded instead of using the segment muxer, avoiding
    keyframe-related boundary problems associated with stream-copy segmentation.
    """
    return [
        ffmpeg,
        "-hide_banner",
        "-n",
        "-i",
        str(input_path),
        "-ss",
        _format_timestamp(segment.start_seconds),
        "-t",
        _format_timestamp(segment.duration_seconds),
        "-map",
        "0:v?",
        "-map",
        "0:a?",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        str(DEFAULT_H264_CRF),
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        str(destination),
    ]


def split_video(
    input_value: str | Path,
    output_value: str | Path | None = None,
    duration_seconds: float = DEFAULT_DURATION_SECONDS,
    *,
    ffmpeg_path: str | None = None,
    ffprobe_path: str | None = None,
    progress=print,
) -> list[Path]:
    """Split one video into timestamp-based MP4 clips and return their paths."""
    input_path = validate_input_file(input_value)
    output_directory = validate_output_directory(output_value or default_output_directory(input_path))
    duration = parse_duration(duration_seconds)
    ffmpeg = _require_ffmpeg(ffmpeg_path)

    if ffprobe_path is not None:
        ffprobe = find_executable("ffprobe", ffprobe_path)
        if ffprobe is None:
            raise ExecutableNotFoundError(f"FFprobe was not found at: {ffprobe_path}")
    else:
        ffprobe = find_executable("ffprobe")

    total_duration = get_video_duration(input_path, ffmpeg, ffprobe)
    segments = calculate_segments(total_duration, duration)
    destinations = [output_path(output_directory, segment) for segment in segments]
    _assert_no_output_conflicts(destinations)

    output_directory.mkdir(parents=True, exist_ok=True)
    for position, (segment, destination) in enumerate(zip(segments, destinations), start=1):
        progress(f"Creating clip {position}/{len(segments)}: {destination.name}")
        result = subprocess.run(
            _build_ffmpeg_command(ffmpeg, input_path, segment, destination),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or "FFmpeg exited without an error message."
            raise FFmpegProcessError(f"Failed to create {destination.name}: {detail}")

    return destinations

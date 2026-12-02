"""Preparation and validation for a folder of videos and its metadata."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .metadata import MetadataError, VideoMetadata, load_metadata, match_metadata_to_videos
from .uploader import UploadResult, VideoUploadError, upload_video


class BatchError(ValueError):
    """Base exception for batch preparation errors."""


class InputDirectoryError(BatchError):
    """Raised when the input directory is missing or is not a directory."""


class NoVideoFilesError(BatchError):
    """Raised when no MP4 files exist directly inside the input directory."""


class UploadConfirmationRequiredError(BatchError):
    """Raised when real uploads are requested without explicit confirmation."""


class BatchValidationError(BatchError):
    """Raised when metadata or filename matching makes the batch unsafe."""

    def __init__(
        self,
        message: str,
        *,
        videos_without_metadata: tuple[str, ...] = (),
        metadata_without_video: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.videos_without_metadata = videos_without_metadata
        self.metadata_without_video = metadata_without_video


@dataclass(frozen=True)
class PreparedBatch:
    """Validated video paths and corresponding metadata in upload order."""

    video_paths: tuple[Path, ...]
    metadata: tuple[VideoMetadata, ...]

    @property
    def total_videos(self) -> int:
        """Number of videos prepared for a future upload step."""
        return len(self.video_paths)


@dataclass(frozen=True)
class SuccessfulUpload:
    """One video uploaded successfully."""

    filename: str
    result: UploadResult


@dataclass(frozen=True)
class FailedUpload:
    """One video whose upload failed, retaining the original exception."""

    filename: str
    error: Exception


@dataclass(frozen=True)
class BatchUploadResult:
    """Outcome of a dry run or sequential batch upload."""

    total_videos: int
    dry_run: bool
    simulated_count: int = 0
    successes: tuple[SuccessfulUpload, ...] = ()
    failures: tuple[FailedUpload, ...] = ()

    @property
    def success_count(self) -> int:
        return len(self.successes)

    @property
    def failure_count(self) -> int:
        return len(self.failures)

    @property
    def simulated_video_count(self) -> int:
        """Number of videos included in a dry-run simulation."""
        return self.simulated_count


ProgressCallback = Callable[[int, int, Path], None]


def preview_batch(prepared_batch: PreparedBatch) -> str:
    """Create a readable preview without contacting YouTube."""
    lines = [f"Batch preview: {prepared_batch.total_videos} video(s)"]
    for path, metadata in zip(prepared_batch.video_paths, prepared_batch.metadata):
        lines.extend(
            (
                f"- Filename: {path.name}",
                f"  Title: {metadata.title}",
                f"  Privacy: {metadata.privacy_status}",
                f"  Category ID: {metadata.category_id}",
            )
        )
    return "\n".join(lines)


def upload_batch(
    prepared_batch: PreparedBatch,
    *,
    dry_run: bool = True,
    confirm: bool = False,
    progress_callback: ProgressCallback | None = None,
) -> BatchUploadResult:
    """Simulate by default, or upload each prepared video sequentially.

    A real upload requires both ``dry_run=False`` and ``confirm=True``. The
    callback is invoked after each video's attempt with its 1-based position,
    total count, and path. Callback errors are isolated so they do not stop the
    remaining uploads.
    """
    total = prepared_batch.total_videos
    if dry_run:
        return BatchUploadResult(total_videos=total, dry_run=True, simulated_count=total)
    if not confirm:
        raise UploadConfirmationRequiredError(
            "Real batch uploads require explicit confirmation (confirm=True)."
        )

    successes: list[SuccessfulUpload] = []
    failures: list[FailedUpload] = []
    for index, (video_path, metadata) in enumerate(
        zip(prepared_batch.video_paths, prepared_batch.metadata), start=1
    ):
        try:
            result = upload_video(video_path, metadata)
        except VideoUploadError as error:
            failures.append(FailedUpload(video_path.name, error))
        else:
            successes.append(SuccessfulUpload(video_path.name, result))
        if progress_callback is not None:
            try:
                progress_callback(index, total, video_path)
            except Exception:
                # UI/reporting callback errors must not interrupt uploads.
                pass
    return BatchUploadResult(
        total_videos=total,
        dry_run=False,
        successes=tuple(successes),
        failures=tuple(failures),
    )


def discover_videos(input_directory: str | Path) -> tuple[Path, ...]:
    """Find direct-child MP4 files, sorted by filename case-insensitively."""
    directory = Path(input_directory)
    if not directory.exists():
        raise InputDirectoryError(f"Input directory does not exist: {directory}")
    if not directory.is_dir():
        raise InputDirectoryError(f"Input path is not a directory: {directory}")
    videos = tuple(
        sorted(
            (path for path in directory.iterdir() if path.is_file() and path.suffix.casefold() == ".mp4"),
            key=lambda path: (path.name.casefold(), path.name),
        )
    )
    if not videos:
        raise NoVideoFilesError(f"No .mp4 video files found in input directory: {directory}")
    return videos


def prepare_batch(input_directory: str | Path, metadata_path: str | Path) -> PreparedBatch:
    """Validate all direct-child videos and metadata before any upload begins."""
    video_paths = discover_videos(input_directory)
    try:
        metadata_by_filename = load_metadata(metadata_path)
    except MetadataError as error:
        raise BatchValidationError(f"Batch metadata is invalid: {error}") from error

    video_filenames = {path.name for path in video_paths}
    metadata_filenames = set(metadata_by_filename)
    videos_without_metadata = tuple(sorted(video_filenames - metadata_filenames))
    metadata_without_video = tuple(sorted(metadata_filenames - video_filenames))

    if videos_without_metadata or metadata_without_video:
        problems = []
        if videos_without_metadata:
            problems.append(f"videos without metadata: {', '.join(videos_without_metadata)}")
        if metadata_without_video:
            problems.append(f"metadata rows without videos: {', '.join(metadata_without_video)}")
        raise BatchValidationError(
            "Batch validation failed (" + "; ".join(problems) + ").",
            videos_without_metadata=videos_without_metadata,
            metadata_without_video=metadata_without_video,
        )
    matched_metadata = tuple(match_metadata_to_videos(video_paths, metadata_by_filename))
    return PreparedBatch(video_paths, matched_metadata)

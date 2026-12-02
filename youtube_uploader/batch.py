"""Preparation and validation for a folder of videos and its metadata."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .metadata import MetadataError, VideoMetadata, load_metadata, match_metadata_to_videos


class BatchError(ValueError):
    """Base exception for batch preparation errors."""


class InputDirectoryError(BatchError):
    """Raised when the input directory is missing or is not a directory."""


class NoVideoFilesError(BatchError):
    """Raised when no MP4 files exist directly inside the input directory."""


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

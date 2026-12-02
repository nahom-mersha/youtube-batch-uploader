"""Preparation and validation for a folder of videos and its metadata."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .history import (
    DuplicateHistoryRecordError,
    UploadHistory,
    UploadHistoryRecord,
    calculate_video_hash,
)
from .metadata import MetadataError, VideoMetadata, load_metadata, match_metadata_to_videos
from .uploader import (
    UploadResult,
    ResumableUploadInterruptedError,
    UploadRecoveryRequiredError,
    UploadSessionState,
    RetryPolicy,
    VideoUploadError,
    VideoUploadFailedError,
    upload_video,
)


class BatchError(ValueError):
    """Base exception for batch preparation errors."""


class InputDirectoryError(BatchError):
    """Raised when the input directory is missing or is not a directory."""


class NoVideoFilesError(BatchError):
    """Raised when no MP4 files exist directly inside the input directory."""


class UploadConfirmationRequiredError(BatchError):
    """Raised when real uploads are requested without explicit confirmation."""


class UploadHistoryUpdateError(BatchError):
    """Raised when history cannot safely record an upload state transition."""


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
class SkippedUpload:
    """One video deliberately not uploaded because of its history state."""

    filename: str
    status: str
    reason: str
    youtube_video_id: str | None = None


@dataclass(frozen=True)
class BatchUploadResult:
    """Outcome of a dry run or sequential batch upload."""

    total_videos: int
    dry_run: bool
    simulated_count: int = 0
    successes: tuple[SuccessfulUpload, ...] = ()
    failures: tuple[FailedUpload, ...] = ()
    skipped: tuple[SkippedUpload, ...] = ()

    @property
    def success_count(self) -> int:
        return len(self.successes)

    @property
    def failure_count(self) -> int:
        return len(self.failures)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)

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
    history_repository: UploadHistory | None = None,
    retry_policy: RetryPolicy | None = None,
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

    video_hashes = tuple(calculate_video_hash(path) for path in prepared_batch.video_paths)
    repository = history_repository or UploadHistory()
    successes: list[SuccessfulUpload] = []
    failures: list[FailedUpload] = []
    skipped: list[SkippedUpload] = []
    for index, (video_path, metadata) in enumerate(
        zip(prepared_batch.video_paths, prepared_batch.metadata), start=1
    ):
        video_hash = video_hashes[index - 1]
        record = repository.get(video_hash)
        if record is None:
            try:
                record = repository.add_pending(video_hash, video_path.name, metadata.title)
            except DuplicateHistoryRecordError:
                record = repository.get(video_hash)
                if record is None:
                    raise UploadHistoryUpdateError(
                        f"Upload history record for {video_path.name} disappeared after a duplicate insert."
                    )
        if record.status in {"uploaded", "uploading", "failed"}:
            skipped.append(_skipped_upload(video_path, record))
            _report_progress(progress_callback, index, total, video_path)
            continue
        claim = repository.claim_upload(video_hash)
        if not claim.claimed:
            if claim.record.status in {"uploaded", "uploading", "failed"}:
                skipped.append(_skipped_upload(video_path, claim.record))
                _report_progress(progress_callback, index, total, video_path)
                continue
            raise UploadHistoryUpdateError(
                f"Could not claim upload history for {video_path.name}; upload was not started."
            )

        def persist_session(state: UploadSessionState) -> None:
            repository.save_upload_session(
                video_hash,
                session_uri=state.session_uri,
                video_path=state.video_path,
                file_size=state.file_size,
                request_json=state.request_json,
                resumable_progress=state.resumable_progress,
            )

        try:
            result = upload_video(
                video_path,
                metadata,
                session_callback=persist_session,
                retry_policy=retry_policy,
            )
        except (ResumableUploadInterruptedError, UploadRecoveryRequiredError):
            raise
        except VideoUploadError as error:
            try:
                repository.mark_failed(video_hash)
            except Exception as history_error:
                raise UploadHistoryUpdateError(
                    f"Upload failed for {video_path.name}, and its failed state could not be saved."
                ) from history_error
            failures.append(FailedUpload(video_path.name, error))
        else:
            video_id = result.get("video_id")
            if not isinstance(video_id, str) or not video_id.strip():
                error = VideoUploadFailedError("Upload returned no usable YouTube video ID.")
                repository.mark_failed(video_hash)
                failures.append(FailedUpload(video_path.name, error))
                _report_progress(progress_callback, index, total, video_path)
                continue
            try:
                repository.mark_uploaded(video_hash, video_id)
            except Exception as history_error:
                raise UploadHistoryUpdateError(
                    f"YouTube returned a video ID for {video_path.name}, but its uploaded state could not be saved; the outcome is uncertain."
                ) from history_error
            successes.append(SuccessfulUpload(video_path.name, result))
        _report_progress(progress_callback, index, total, video_path)
    return BatchUploadResult(
        total_videos=total,
        dry_run=False,
        successes=tuple(successes),
        failures=tuple(failures),
        skipped=tuple(skipped),
    )


def _skipped_upload(video_path: Path, record: UploadHistoryRecord) -> SkippedUpload:
    reasons = {
        "uploaded": "already uploaded",
        "uploading": "upload outcome is uncertain; automatic retry is disabled",
        "failed": "previous upload failed; automatic retry is disabled",
    }
    return SkippedUpload(video_path.name, record.status, reasons[record.status], record.youtube_video_id)


def _report_progress(
    progress_callback: ProgressCallback | None, index: int, total: int, video_path: Path
) -> None:
    if progress_callback is not None:
        try:
            progress_callback(index, total, video_path)
        except Exception:
            # Progress is observational only; a UI/terminal callback failure
            # must not interrupt an upload already in progress.
            pass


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

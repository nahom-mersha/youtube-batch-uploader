"""Command-line interface for preparing and uploading YouTube videos."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable, Sequence

from .batch import BatchError, BatchUploadResult, PreparedBatch, prepare_batch, preview_batch, upload_batch
from .auth import OAuthAuthenticationError
from .uploader import UploadRetryExhaustedError, VideoUploadError, VideoUploadFailedError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare and upload videos to YouTube.")
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("preview", help="Validate and preview a video batch.")
    upload = commands.add_parser("upload", help="Simulate or upload a prepared video batch.")
    for command in (preview, upload):
        command.add_argument("--input", required=True, help="Directory containing MP4 videos.")
        command.add_argument("--metadata", required=True, help="CSV metadata file for the videos.")
    upload.add_argument("--execute", action="store_true", help="Request real uploads after interactive confirmation.")
    return parser


def _show_preview(prepared: PreparedBatch, output_func: Callable[[str], None]) -> None:
    output_func(preview_batch(prepared))
    output_func(f"Videos: {prepared.total_videos}")


def _show_upload_result(result: BatchUploadResult, output_func: Callable[[str], None]) -> int:
    if result.dry_run:
        output_func(f"Dry run complete: {result.simulated_count} video(s) would be simulated. No uploads were made.")
        return 0
    output_func(f"Successful uploads: {result.success_count}")
    output_func(f"Failed uploads: {result.failure_count}")
    output_func(f"Skipped uploads: {result.skipped_count}")
    for success in result.successes:
        output_func(f"Uploaded {success.filename}: YouTube video ID {success.result['video_id']}")
    for failure in result.failures:
        # Exception messages may contain remote request details (including a
        # resumable session URI). Keep the CLI summary safe; the original
        # exception remains available on FailedUpload for trusted diagnostics.
        error_type = type(failure.error).__name__
        diagnostics = failure.error
        if isinstance(diagnostics, (VideoUploadFailedError, UploadRetryExhaustedError)):
            fields = []
            if diagnostics.http_status is not None:
                fields.append(f"HTTP {diagnostics.http_status}")
            if diagnostics.api_reason:
                fields.append(f"reason {diagnostics.api_reason}")
            if diagnostics.api_message:
                fields.append(diagnostics.api_message)
            suffix = ": " + "; ".join(fields) if fields else ""
        else:
            suffix = ""
        output_func(f"Failed {failure.filename}: upload failed ({error_type}){suffix}.")
    for skipped in result.skipped:
        detail = f" ({skipped.youtube_video_id})" if skipped.youtube_video_id else ""
        output_func(f"Skipped {skipped.filename}: {skipped.reason}{detail}")
    return 1 if result.failure_count else 0


def main(
    argv: Sequence[str] | None = None,
    *,
    input_func: Callable[[str], str] = input,
    output_func: Callable[[str], None] = print,
) -> int:
    """Run the CLI and return a process-style exit code."""
    args = build_parser().parse_args(argv)
    try:
        prepared = prepare_batch(Path(args.input), Path(args.metadata))
    except BatchError as error:
        output_func(f"Error: {error}")
        return 2

    _show_preview(prepared, output_func)
    if args.command == "preview":
        return 0

    if not args.execute:
        result = upload_batch(prepared)
        return _show_upload_result(result, output_func)

    output_func("Real YouTube uploads will begin. Type exactly UPLOAD to confirm.")
    if input_func("Confirmation: ") != "UPLOAD":
        output_func("Cancelled. No videos were uploaded.")
        return 0

    def report_progress(current: int, total: int, path: Path) -> None:
        output_func(f"[{current}/{total}] Attempted {path.name}")

    try:
        result = upload_batch(
            prepared,
            dry_run=False,
            confirm=True,
            progress_callback=report_progress,
        )
    except OAuthAuthenticationError:
        output_func("Error: Google authorization is unavailable. Check OAuth setup and authorize again if needed.")
        return 2
    except VideoUploadError as error:
        output = f"Upload could not be completed safely: {error}"
        if isinstance(error, UploadRetryExhaustedError):
            fields = []
            if error.http_status is not None:
                fields.append(f"HTTP {error.http_status}")
            if error.api_reason:
                fields.append(f"reason {error.api_reason}")
            if error.api_message:
                fields.append(error.api_message)
            if fields:
                output += " (" + "; ".join(fields) + ")"
        output_func(output)
        return 1
    return _show_upload_result(result, output_func)

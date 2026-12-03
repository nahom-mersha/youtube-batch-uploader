from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from youtube_uploader import batch, cli
from youtube_uploader.auth import AuthorizationError, ClientSecretNotFoundError, TokenRefreshError
from youtube_uploader.metadata import VideoMetadata
from youtube_uploader.uploader import VideoUploadFailedError


def prepared() -> batch.PreparedBatch:
    paths = (Path("one.mp4"), Path("two.mp4"))
    metadata = (
        VideoMetadata("one.mp4", "One title", "Description"),
        VideoMetadata("two.mp4", "Two title", "Description", "private"),
    )
    return batch.PreparedBatch(paths, metadata)


def patch_prepare(monkeypatch: pytest.MonkeyPatch, value: batch.PreparedBatch | Exception | None = None) -> Mock:
    if value is None:
        value = prepared()
    prepare = Mock(return_value=value)
    if isinstance(value, Exception):
        prepare.side_effect = value
    monkeypatch.setattr(cli, "prepare_batch", prepare)
    return prepare


def test_top_level_help() -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(["--help"])
    assert result.value.code == 0


def test_preview_command_shows_prepared_details(monkeypatch: pytest.MonkeyPatch) -> None:
    prepare = patch_prepare(monkeypatch)
    output: list[str] = []
    assert cli.main(["preview", "--input", "videos", "--metadata", "metadata.csv"], output_func=output.append) == 0
    assert prepare.called
    rendered = "\n".join(output)
    assert "2 video(s)" in rendered and "one.mp4" in rendered and "One title" in rendered
    assert "Videos: 2" in rendered


def test_preview_never_uploads_or_authenticates(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_prepare(monkeypatch)
    monkeypatch.setattr(cli, "upload_batch", Mock(side_effect=AssertionError("upload batch called")))
    monkeypatch.setattr("youtube_uploader.uploader.get_youtube_service", Mock(side_effect=AssertionError("auth called")))
    assert cli.main(["preview", "--input", "videos", "--metadata", "metadata.csv"], output_func=lambda _: None) == 0


def test_upload_defaults_to_dry_run_and_does_not_authenticate(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_prepare(monkeypatch)
    upload = Mock(return_value=batch.BatchUploadResult(total_videos=2, dry_run=True, simulated_count=2))
    monkeypatch.setattr(cli, "upload_batch", upload)
    monkeypatch.setattr("youtube_uploader.uploader.get_youtube_service", Mock(side_effect=AssertionError("auth called")))
    output: list[str] = []
    assert cli.main(["upload", "--input", "videos", "--metadata", "metadata.csv"], output_func=output.append) == 0
    upload.assert_called_once_with(prepared())
    assert any("2 video(s) would be simulated" in line for line in output)


def test_execute_requires_exact_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_prepare(monkeypatch)
    upload = Mock()
    monkeypatch.setattr(cli, "upload_batch", upload)
    output: list[str] = []
    code = cli.main(
        ["upload", "--input", "videos", "--metadata", "metadata.csv", "--execute"],
        input_func=lambda _: "upload",
        output_func=output.append,
    )
    assert code == 0
    upload.assert_not_called()
    assert any("Cancelled" in line for line in output)


def test_exact_upload_confirmation_executes_with_progress_and_success_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_prepare(monkeypatch)
    result = batch.BatchUploadResult(
        total_videos=2,
        dry_run=False,
        successes=(
            batch.SuccessfulUpload("one.mp4", {"video_id": "id-one", "response": {}}),
            batch.SuccessfulUpload("two.mp4", {"video_id": "id-two", "response": {}}),
        ),
    )
    upload = Mock(return_value=result)
    monkeypatch.setattr(cli, "upload_batch", upload)
    output: list[str] = []
    code = cli.main(
        ["upload", "--input", "videos", "--metadata", "metadata.csv", "--execute"],
        input_func=lambda _: "UPLOAD",
        output_func=output.append,
    )
    assert code == 0
    call = upload.call_args
    assert call.args == (prepared(),)
    assert call.kwargs["dry_run"] is False and call.kwargs["confirm"] is True
    call.kwargs["progress_callback"](1, 2, Path("one.mp4"))
    assert "[1/2] Attempted one.mp4" in output
    assert "Successful uploads: 2" in output and "Failed uploads: 0" in output
    assert any("id-one" in line for line in output) and any("id-two" in line for line in output)


def test_failed_upload_summary_returns_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_prepare(monkeypatch)
    result = batch.BatchUploadResult(
        total_videos=2,
        dry_run=False,
        successes=(batch.SuccessfulUpload("one.mp4", {"video_id": "id-one", "response": {}}),),
        failures=(batch.FailedUpload("two.mp4", RuntimeError("upload rejected")),),
    )
    monkeypatch.setattr(cli, "upload_batch", Mock(return_value=result))
    output: list[str] = []
    code = cli.main(
        ["upload", "--input", "videos", "--metadata", "metadata.csv", "--execute"],
        input_func=lambda _: "UPLOAD",
        output_func=output.append,
    )
    assert code == 1
    assert "Successful uploads: 1" in output and "Failed uploads: 1" in output
    assert any("two.mp4" in line and "RuntimeError" in line for line in output)
    assert all("upload rejected" not in line for line in output)


@pytest.mark.parametrize(
    "secret",
    [
        "https://upload.example/session-secret",
        "access_token=secret-value",
        "refresh token: private-value",
        "OAuth response included client_secret",
    ],
)
def test_failure_summary_never_prints_exception_details(
    monkeypatch: pytest.MonkeyPatch, secret: str
) -> None:
    patch_prepare(monkeypatch)
    result = batch.BatchUploadResult(
        total_videos=1,
        dry_run=False,
        failures=(batch.FailedUpload("one.mp4", RuntimeError(secret)),),
    )
    monkeypatch.setattr(cli, "upload_batch", Mock(return_value=result))
    output: list[str] = []

    code = cli.main(
        ["upload", "--input", "videos", "--metadata", "metadata.csv", "--execute"],
        input_func=lambda _: "UPLOAD",
        output_func=output.append,
    )

    assert code == 1
    assert "Failed one.mp4: upload failed (RuntimeError)." in output
    assert secret not in "\n".join(output)


def test_failure_summary_displays_only_safe_structured_api_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_prepare(monkeypatch)
    error = VideoUploadFailedError(
        "wrapped", http_status=403, api_reason="quotaExceeded",
        api_message="YouTube API quota was exceeded.",
    )
    result = batch.BatchUploadResult(
        total_videos=1, dry_run=False,
        failures=(batch.FailedUpload("one.mp4", error),),
    )
    monkeypatch.setattr(cli, "upload_batch", Mock(return_value=result))
    output: list[str] = []
    cli.main(["upload", "--input", "videos", "--metadata", "metadata.csv", "--execute"],
             input_func=lambda _: "UPLOAD", output_func=output.append)
    rendered = "\n".join(output)
    assert "HTTP 403" in rendered and "quotaExceeded" in rendered
    assert "YouTube API quota was exceeded." in rendered


def test_retry_exhaustion_top_level_message_includes_safe_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    from youtube_uploader.uploader import UploadRetryExhaustedError

    patch_prepare(monkeypatch)
    error = UploadRetryExhaustedError(
        "Temporary upload failures persisted.", http_status=503,
        api_reason="backendError", api_message="The YouTube API rejected the upload request.",
    )
    monkeypatch.setattr(cli, "upload_batch", Mock(side_effect=error))
    output: list[str] = []
    code = cli.main(
        ["upload", "--input", "videos", "--metadata", "metadata.csv", "--execute"],
        input_func=lambda _: "UPLOAD", output_func=output.append,
    )
    assert code == 1
    assert any("HTTP 503" in line and "backendError" in line for line in output)


def test_skipped_uploads_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_prepare(monkeypatch)
    result = batch.BatchUploadResult(
        total_videos=2,
        dry_run=False,
        skipped=(batch.SkippedUpload("one.mp4", "uploaded", "already uploaded", "existing-id"),),
    )
    monkeypatch.setattr(cli, "upload_batch", Mock(return_value=result))
    output: list[str] = []
    assert cli.main(
        ["upload", "--input", "videos", "--metadata", "metadata.csv", "--execute"],
        input_func=lambda _: "UPLOAD",
        output_func=output.append,
    ) == 0
    assert "Skipped uploads: 1" in output
    assert any("one.mp4" in line and "already uploaded" in line for line in output)


@pytest.mark.parametrize("error", [batch.InputDirectoryError("bad input"), batch.BatchValidationError("bad metadata")])
def test_expected_input_errors_return_nonzero_and_message(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    patch_prepare(monkeypatch, error)
    output: list[str] = []
    code = cli.main(["preview", "--input", "videos", "--metadata", "metadata.csv"], output_func=output.append)
    assert code == 2
    assert any(str(error) in line for line in output)


def test_unexpected_prepare_error_is_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_prepare(monkeypatch, TypeError("bug"))
    with pytest.raises(TypeError, match="bug"):
        cli.main(["preview", "--input", "videos", "--metadata", "metadata.csv"], output_func=lambda _: None)


@pytest.mark.parametrize("error", [AuthorizationError("private token detail"), ClientSecretNotFoundError("secret path") , TokenRefreshError("refresh response secret")])
def test_oauth_errors_are_sanitized_and_nonzero(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    patch_prepare(monkeypatch)
    monkeypatch.setattr(cli, "upload_batch", Mock(side_effect=error))
    output: list[str] = []
    code = cli.main(
        ["upload", "--input", "videos", "--metadata", "metadata.csv", "--execute"],
        input_func=lambda _: "UPLOAD",
        output_func=output.append,
    )
    rendered = "\n".join(output)
    assert code == 2
    assert "Google authorization is unavailable" in rendered
    assert "private token detail" not in rendered
    assert "secret path" not in rendered
    assert "refresh response secret" not in rendered


def test_expected_upload_error_is_clean_and_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_prepare(monkeypatch)
    monkeypatch.setattr(cli, "upload_batch", Mock(side_effect=VideoUploadFailedError("request rejected safely")))
    output: list[str] = []
    code = cli.main(
        ["upload", "--input", "videos", "--metadata", "metadata.csv", "--execute"],
        input_func=lambda _: "UPLOAD",
        output_func=output.append,
    )
    assert code == 1
    assert any("request rejected safely" in line for line in output)


def test_unexpected_upload_programming_error_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_prepare(monkeypatch)
    monkeypatch.setattr(cli, "upload_batch", Mock(side_effect=TypeError("programming bug")))
    with pytest.raises(TypeError, match="programming bug"):
        cli.main(
            ["upload", "--input", "videos", "--metadata", "metadata.csv", "--execute"],
            input_func=lambda _: "UPLOAD",
            output_func=lambda _: None,
        )

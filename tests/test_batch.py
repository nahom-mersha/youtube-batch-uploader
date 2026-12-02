from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from youtube_uploader import batch
from youtube_uploader.history import UploadHistory, VideoHashError
from youtube_uploader.metadata import VideoMetadata
from youtube_uploader.uploader import UploadRecoveryRequiredError, VideoUploadFailedError


def make_csv(directory: Path, rows: list[str]) -> Path:
    path = directory / "metadata.csv"
    path.write_text("filename,title,description\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_prepares_multiple_videos_in_sorted_order(tmp_path: Path) -> None:
    videos = tmp_path / "videos"
    videos.mkdir()
    (videos / "b.MP4").touch()
    (videos / "A.mp4").touch()
    csv_path = make_csv(tmp_path, ["b.MP4,Second,Description", "A.mp4,First,Description"])

    result = batch.prepare_batch(videos, csv_path)

    assert [path.name for path in result.video_paths] == ["A.mp4", "b.MP4"]
    assert [item.filename for item in result.metadata] == ["A.mp4", "b.MP4"]
    assert result.total_videos == 2


def test_discovery_ignores_nested_files_and_non_mp4(tmp_path: Path) -> None:
    (tmp_path / "clip.Mp4").touch()
    (tmp_path / "notes.mov").touch()
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "hidden.mp4").touch()
    assert [path.name for path in batch.discover_videos(tmp_path)] == ["clip.Mp4"]


def test_missing_input_directory_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(batch.InputDirectoryError, match="does not exist"):
        batch.discover_videos(tmp_path / "missing")


def test_file_input_path_is_rejected(tmp_path: Path) -> None:
    file_path = tmp_path / "file.txt"
    file_path.touch()
    with pytest.raises(batch.InputDirectoryError, match="not a directory"):
        batch.discover_videos(file_path)


def test_empty_directory_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(batch.NoVideoFilesError, match="No .mp4"):
        batch.discover_videos(tmp_path)


def test_missing_metadata_csv_is_batch_validation_error(tmp_path: Path) -> None:
    (tmp_path / "video.mp4").touch()
    with pytest.raises(batch.BatchValidationError, match="metadata.*does not exist"):
        batch.prepare_batch(tmp_path, tmp_path / "missing.csv")


def test_video_without_metadata_is_reported(tmp_path: Path) -> None:
    (tmp_path / "video.mp4").touch()
    csv_path = make_csv(tmp_path, ["other.mp4,Title,Description"])
    with pytest.raises(batch.BatchValidationError) as error:
        batch.prepare_batch(tmp_path, csv_path)
    assert error.value.videos_without_metadata == ("video.mp4",)
    assert error.value.metadata_without_video == ("other.mp4",)


def test_unmatched_names_are_reported_before_matcher_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "video.mp4").touch()
    csv_path = make_csv(tmp_path, ["other.mp4,Title,Description"])
    monkeypatch.setattr(
        batch, "match_metadata_to_videos", lambda *args: pytest.fail("matcher should not run")
    )
    with pytest.raises(batch.BatchValidationError) as error:
        batch.prepare_batch(tmp_path, csv_path)
    assert error.value.videos_without_metadata == ("video.mp4",)
    assert error.value.metadata_without_video == ("other.mp4",)


def test_metadata_without_video_is_reported(tmp_path: Path) -> None:
    (tmp_path / "video.mp4").touch()
    csv_path = make_csv(tmp_path, ["video.mp4,Title,Description", "unused.mp4,Other,Description"])
    with pytest.raises(batch.BatchValidationError) as error:
        batch.prepare_batch(tmp_path, csv_path)
    assert error.value.metadata_without_video == ("unused.mp4",)


def test_invalid_metadata_row_is_reported(tmp_path: Path) -> None:
    (tmp_path / "video.mp4").touch()
    csv_path = make_csv(tmp_path, ["video.mp4,,Description"])
    with pytest.raises(batch.BatchValidationError, match="title cannot be empty"):
        batch.prepare_batch(tmp_path, csv_path)


def test_preparation_does_not_call_upload_video(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "video.mp4").touch()
    csv_path = make_csv(tmp_path, ["video.mp4,Title,Description"])
    monkeypatch.setattr("youtube_uploader.uploader.upload_video", lambda *args: pytest.fail("upload called"))
    prepared = batch.prepare_batch(tmp_path, csv_path)
    assert prepared.total_videos == 1


def sample_prepared_batch(tmp_path: Path | None = None) -> batch.PreparedBatch:
    paths = (Path("first.mp4"), Path("second.mp4"), Path("third.mp4"))
    if tmp_path is not None:
        paths = tuple(tmp_path / path.name for path in paths)
        for index, path in enumerate(paths):
            path.write_bytes(f"video-{index}".encode())
    items = tuple(VideoMetadata(path.name, f"Title {index}", "Description") for index, path in enumerate(paths))
    return batch.PreparedBatch(paths, items)


def test_preview_contains_video_details_without_uploading(monkeypatch: pytest.MonkeyPatch) -> None:
    prepared = sample_prepared_batch()
    monkeypatch.setattr(batch, "upload_video", lambda *args: pytest.fail("preview uploaded"))
    preview = batch.preview_batch(prepared)
    assert "3 video(s)" in preview
    assert "first.mp4" in preview and "Title 0" in preview
    assert "Privacy: unlisted" in preview and "Category ID: 27" in preview


def test_dry_run_is_default_and_never_uploads(monkeypatch: pytest.MonkeyPatch) -> None:
    upload = Mock()
    monkeypatch.setattr(batch, "upload_video", upload)
    outcome = batch.upload_batch(sample_prepared_batch())
    assert outcome.dry_run is True
    assert outcome.total_videos == 3
    assert outcome.simulated_count == 3
    assert outcome.simulated_video_count == 3
    assert outcome.success_count == 0
    assert outcome.failure_count == 0
    upload.assert_not_called()


def test_dry_run_does_not_hash_or_open_history(monkeypatch: pytest.MonkeyPatch) -> None:
    prepared = sample_prepared_batch()
    monkeypatch.setattr(batch, "calculate_video_hash", lambda path: pytest.fail("hashing occurred"))
    monkeypatch.setattr(batch, "UploadHistory", lambda: pytest.fail("history was opened"))

    outcome = batch.upload_batch(prepared)

    assert outcome.simulated_video_count == prepared.total_videos
    assert outcome.success_count == 0
    assert outcome.failure_count == 0


def test_hash_failure_stops_before_history_changes_or_uploads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared = sample_prepared_batch(tmp_path)
    repository = UploadHistory(tmp_path / "history.db")
    hashes = iter(("a" * 64,))

    def hash_video(path: Path) -> str:
        try:
            return next(hashes)
        except StopIteration as error:
            raise VideoHashError("Could not read video file for hashing") from error

    upload = Mock()
    monkeypatch.setattr(batch, "calculate_video_hash", hash_video)
    monkeypatch.setattr(batch, "upload_video", upload)

    with pytest.raises(VideoHashError, match="Could not read video"):
        batch.upload_batch(
            prepared, dry_run=False, confirm=True, history_repository=repository
        )

    assert repository.list_records() == []
    upload.assert_not_called()


def test_competing_batch_claims_allow_only_one_upload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared = sample_prepared_batch(tmp_path)
    database_path = tmp_path / "history.db"
    first_repository = UploadHistory(database_path)
    second_repository = UploadHistory(database_path)
    video_hash = batch.calculate_video_hash(prepared.video_paths[0])
    first_repository.add_pending(video_hash, prepared.metadata[0].filename, prepared.metadata[0].title)
    second_result: list[batch.BatchUploadResult] = []

    def upload_once(path: Path, metadata: VideoMetadata, **kwargs: object) -> dict[str, object]:
        second_result.append(
            batch.upload_batch(
                batch.PreparedBatch(prepared.video_paths[:1], prepared.metadata[:1]),
                dry_run=False,
                confirm=True,
                history_repository=second_repository,
            )
        )
        return {"video_id": "uploaded-once", "response": {}}

    upload = Mock(side_effect=upload_once)
    monkeypatch.setattr(batch, "upload_video", upload)

    first_result = batch.upload_batch(
        batch.PreparedBatch(prepared.video_paths[:1], prepared.metadata[:1]),
        dry_run=False,
        confirm=True,
        history_repository=first_repository,
    )

    assert first_result.success_count == 1
    assert len(second_result) == 1
    assert second_result[0].skipped_count == 1
    assert second_result[0].skipped[0].status == "uploading"
    assert upload.call_count == 1
    record = first_repository.get(video_hash)
    assert record is not None
    assert record.status == "uploaded"


def test_real_upload_requires_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    upload = Mock()
    monkeypatch.setattr(batch, "upload_video", upload)
    with pytest.raises(batch.UploadConfirmationRequiredError, match="confirm=True"):
        batch.upload_batch(sample_prepared_batch(), dry_run=False)
    upload.assert_not_called()


def test_confirmed_uploads_are_sequential_and_pair_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared = sample_prepared_batch(tmp_path)
    calls: list[tuple[Path, VideoMetadata]] = []

    def fake_upload(path: Path, item: VideoMetadata, **kwargs: object) -> dict[str, object]:
        calls.append((path, item))
        return {"video_id": item.filename, "response": {"id": item.filename}}

    monkeypatch.setattr(batch, "upload_video", fake_upload)
    progress: list[tuple[int, int, Path]] = []
    outcome = batch.upload_batch(
        prepared,
        dry_run=False,
        confirm=True,
        history_repository=UploadHistory(tmp_path / "history.db"),
        progress_callback=lambda current, total, path: progress.append((current, total, path)),
    )
    assert calls == list(zip(prepared.video_paths, prepared.metadata))
    assert [item.filename for _, item in calls] == ["first.mp4", "second.mp4", "third.mp4"]
    assert progress == [(i, 3, path) for i, path in enumerate(prepared.video_paths, start=1)]
    assert outcome.success_count == 3 and outcome.failure_count == 0
    assert [result.result["video_id"] for result in outcome.successes] == ["first.mp4", "second.mp4", "third.mp4"]


def test_upload_failure_is_recorded_and_later_video_continues(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared = sample_prepared_batch(tmp_path)
    attempted: list[str] = []
    original_error = VideoUploadFailedError("network failure")

    def fake_upload(path: Path, item: VideoMetadata, **kwargs: object) -> dict[str, object]:
        attempted.append(path.name)
        if path.name == "second.mp4":
            raise original_error
        return {"video_id": path.name, "response": {"id": path.name}}

    monkeypatch.setattr(batch, "upload_video", fake_upload)
    outcome = batch.upload_batch(
        prepared, dry_run=False, confirm=True, history_repository=UploadHistory(tmp_path / "history.db")
    )
    assert attempted == ["first.mp4", "second.mp4", "third.mp4"]
    assert outcome.success_count == 2 and outcome.failure_count == 1
    assert outcome.failures[0].filename == "second.mp4"
    assert outcome.failures[0].error is original_error
    records = UploadHistory(tmp_path / "history.db").list_records()
    assert [record.status for record in records] == ["uploaded", "failed", "uploaded"]


def test_unexpected_programming_error_propagates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared = sample_prepared_batch(tmp_path)

    def broken_upload(path: Path, item: VideoMetadata, **kwargs: object) -> dict[str, object]:
        raise TypeError("programming bug")

    repository = UploadHistory(tmp_path / "history.db")
    monkeypatch.setattr(batch, "upload_video", broken_upload)
    with pytest.raises(TypeError, match="programming bug"):
        batch.upload_batch(
            prepared, dry_run=False, confirm=True, history_repository=repository
        )
    records = repository.list_records()
    assert records[0].status == "uploading"
    assert len(records) == 1


def test_recovery_required_error_leaves_history_uploading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared = sample_prepared_batch(tmp_path)
    repository = UploadHistory(tmp_path / "history.db")
    monkeypatch.setattr(
        batch,
        "upload_video",
        Mock(side_effect=UploadRecoveryRequiredError("manual recovery required")),
    )

    with pytest.raises(UploadRecoveryRequiredError):
        batch.upload_batch(
            batch.PreparedBatch(prepared.video_paths[:1], prepared.metadata[:1]),
            dry_run=False,
            confirm=True,
            history_repository=repository,
        )

    records = repository.list_records()
    assert len(records) == 1
    assert records[0].status == "uploading"


def test_existing_pending_record_proceeds_with_upload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared = sample_prepared_batch(tmp_path)
    repository = UploadHistory(tmp_path / "history.db")
    video_hash = batch.calculate_video_hash(prepared.video_paths[0])
    repository.add_pending(video_hash, prepared.metadata[0].filename, prepared.metadata[0].title)
    monkeypatch.setattr(
        batch,
        "upload_video",
        Mock(side_effect=lambda path, metadata, **kwargs: {"video_id": path.name, "response": {}}),
    )

    result = batch.upload_batch(prepared, dry_run=False, confirm=True, history_repository=repository)

    assert result.success_count == 3
    record = repository.get(video_hash)
    assert record is not None
    assert record.status == "uploaded"


@pytest.mark.parametrize("status", ["uploaded", "uploading", "failed"])
def test_existing_non_pending_records_are_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: str
) -> None:
    prepared = sample_prepared_batch(tmp_path)
    repository = UploadHistory(tmp_path / "history.db")
    video_hash = batch.calculate_video_hash(prepared.video_paths[0])
    repository.add_pending(video_hash, prepared.metadata[0].filename, prepared.metadata[0].title)
    if status in {"uploaded", "uploading"}:
        repository.mark_uploading(video_hash)
    if status == "uploaded":
        repository.mark_uploaded(video_hash, "existing-id")
    elif status == "failed":
        repository.mark_uploading(video_hash)
        repository.mark_failed(video_hash)
    upload = Mock()
    monkeypatch.setattr(batch, "upload_video", upload)
    result = batch.upload_batch(prepared, dry_run=False, confirm=True, history_repository=repository)
    assert result.skipped[0].status == status
    assert result.skipped[0].youtube_video_id == ("existing-id" if status == "uploaded" else None)
    assert upload.call_count == 2


def test_history_save_failure_after_upload_surfaces_uncertainty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared = sample_prepared_batch(tmp_path)
    repository = Mock(spec=UploadHistory)
    repository.get.return_value = None
    repository.add_pending.return_value = Mock(status="pending")
    repository.mark_uploading.return_value = Mock(status="uploading")
    repository.mark_uploaded.side_effect = OSError("database unavailable")
    monkeypatch.setattr(batch, "upload_video", Mock(return_value={"video_id": "new-id", "response": {}}))
    with pytest.raises(batch.UploadHistoryUpdateError, match="outcome is uncertain"):
        batch.upload_batch(prepared, dry_run=False, confirm=True, history_repository=repository)
    repository.mark_uploaded.assert_called_once()


def test_missing_video_id_is_failed_before_history_marks_uploaded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepared = sample_prepared_batch(tmp_path)
    repository = UploadHistory(tmp_path / "history.db")
    monkeypatch.setattr(batch, "upload_video", Mock(return_value={"video_id": "", "response": {}}))
    result = batch.upload_batch(prepared, dry_run=False, confirm=True, history_repository=repository)
    assert result.failure_count == 3
    assert result.success_count == 0
    assert all(record.status == "failed" for record in repository.list_records())

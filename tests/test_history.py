from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from youtube_uploader import history

HASH_A = "a" * 64
HASH_B = "b" * 64


def test_database_initialization_and_default_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert history.default_database_path() == tmp_path / "YouTubeBatchUploader" / "upload_history.db"
    database_path = tmp_path / "nested" / "history.db"
    repository = history.UploadHistory(database_path)
    assert database_path.is_file()
    assert repository.list_records() == []


def test_missing_localappdata_requires_explicit_database_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    with pytest.raises(history.HistoryDatabasePathError, match="LOCALAPPDATA"):
        history.default_database_path()


def test_hash_calculation_is_stable_and_chunked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video_path = tmp_path / "video.mp4"
    contents = b"video-data" * 100
    video_path.write_bytes(contents)
    monkeypatch.setattr(history, "HASH_CHUNK_SIZE", 17)
    assert history.calculate_video_hash(video_path) == hashlib.sha256(contents).hexdigest()


def test_hashing_missing_file_raises_clear_error(tmp_path: Path) -> None:
    with pytest.raises(history.VideoHashError, match="Could not read video file"):
        history.calculate_video_hash(tmp_path / "missing.mp4")


def test_add_retrieve_and_prevent_duplicate_hash(tmp_path: Path) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    record = repository.add_pending(HASH_A, "clip.mp4", "A title")
    assert record.status == "pending"
    assert record.youtube_video_id is None
    assert repository.get(HASH_A) == record
    with pytest.raises(history.DuplicateHistoryRecordError):
        repository.add_pending(HASH_A, "renamed.mp4", "Different title")
    assert len(repository.list_records()) == 1


def test_uppercase_and_lowercase_hashes_are_duplicate(tmp_path: Path) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    repository.add_pending(HASH_A, "clip.mp4", "Title")
    with pytest.raises(history.DuplicateHistoryRecordError):
        repository.add_pending(HASH_A.upper(), "renamed.mp4", "Different title")


def test_hash_lookup_and_transitions_accept_either_casing(tmp_path: Path) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    repository.add_pending(HASH_A.upper(), "clip.mp4", "Title")
    retrieved = repository.get(HASH_A.upper())
    assert retrieved is not None
    assert retrieved.video_hash == HASH_A
    repository.mark_uploading(HASH_A.upper())
    uploaded = repository.mark_uploaded(HASH_A, "youtube-id")
    assert uploaded.status == "uploaded"
    assert uploaded.video_hash == HASH_A


def test_list_all_and_filter_by_status(tmp_path: Path) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    repository.add_pending(HASH_A, "a.mp4", "A")
    repository.add_pending(HASH_B, "b.mp4", "B")
    repository.mark_uploading(HASH_B)
    assert len(repository.list_records()) == 2
    assert [record.video_hash for record in repository.list_records("uploading")] == [HASH_B]


def test_valid_status_transitions_and_video_id_retention(tmp_path: Path) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    record = repository.add_pending(HASH_A, "clip.mp4", "Title")
    uploading = repository.mark_uploading(record.video_hash)
    assert uploading.status == "uploading"
    uploaded = repository.mark_uploaded(record.video_hash, "youtube-id")
    assert uploaded.status == "uploaded"
    assert uploaded.youtube_video_id == "youtube-id"
    with pytest.raises(history.InvalidStatusTransitionError):
        repository.mark_failed(record.video_hash)
    retrieved = repository.get(record.video_hash)
    assert retrieved is not None
    assert retrieved.youtube_video_id == "youtube-id"

def test_invalid_transitions_and_missing_records_are_rejected(tmp_path: Path) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    repository.add_pending(HASH_A, "clip.mp4", "Title")
    with pytest.raises(history.InvalidStatusTransitionError):
        repository.mark_uploaded(HASH_A, "id")
    repository.mark_uploading(HASH_A)
    with pytest.raises(history.InvalidStatusTransitionError):
        repository.mark_uploading(HASH_A)
    with pytest.raises(history.HistoryRecordNotFoundError):
        repository.mark_failed(HASH_B)


def test_uploading_state_survives_reopening_database(tmp_path: Path) -> None:
    database_path = tmp_path / "history.db"
    repository = history.UploadHistory(database_path)
    repository.add_pending(HASH_A, "clip.mp4", "Title")
    repository.mark_uploading(HASH_A)
    reopened = history.UploadHistory(database_path)
    reopened_record = reopened.get(HASH_A)
    assert reopened_record is not None
    assert reopened_record.status == "uploading"
    


def test_failed_transition_keeps_null_video_id(tmp_path: Path) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    repository.add_pending(HASH_A, "clip.mp4", "Title")
    repository.mark_uploading(HASH_A)
    failed = repository.mark_failed(HASH_A)
    assert failed.status == "failed"
    assert failed.youtube_video_id is None


def test_competing_transition_cannot_both_succeed(tmp_path: Path) -> None:
    database_path = tmp_path / "history.db"
    first = history.UploadHistory(database_path)
    second = history.UploadHistory(database_path)
    first.add_pending(HASH_A, "clip.mp4", "Title")
    first.mark_uploading(HASH_A)
    with pytest.raises(history.InvalidStatusTransitionError):
        second.mark_uploading(HASH_A)
    first_record = first.get(HASH_A)
    assert first_record is not None
    assert first_record.status == "uploading"


def test_claim_upload_returns_ownership_result(tmp_path: Path) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    repository.add_pending(HASH_A, "clip.mp4", "Title")

    first_claim = repository.claim_upload(HASH_A)
    second_claim = repository.claim_upload(HASH_A)

    assert first_claim.claimed is True
    assert first_claim.record.status == "uploading"
    assert second_claim.claimed is False
    assert second_claim.record.status == "uploading"

@pytest.mark.parametrize("video_hash", ["", "abc", "g" * 64, "a" * 63])
def test_invalid_video_hash_is_rejected(tmp_path: Path, video_hash: str) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    with pytest.raises(history.InvalidHistoryValueError, match="64-character hexadecimal"):
        repository.add_pending(video_hash, "clip.mp4", "Title")


@pytest.mark.parametrize("filename,title", [("", "Title"), ("  ", "Title"), ("clip.mp4", ""), ("clip.mp4", "  ")])
def test_blank_filename_or_title_is_rejected(tmp_path: Path, filename: str, title: str) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    with pytest.raises(history.InvalidHistoryValueError):
        repository.add_pending(HASH_A, filename, title)


def test_blank_youtube_video_id_is_rejected(tmp_path: Path) -> None:
    repository = history.UploadHistory(tmp_path / "history.db")
    repository.add_pending(HASH_A, "clip.mp4", "Title")
    repository.mark_uploading(HASH_A)
    with pytest.raises(history.InvalidHistoryValueError, match="YouTube video ID"):
        repository.mark_uploaded(HASH_A, "  ")

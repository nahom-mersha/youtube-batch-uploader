from __future__ import annotations

from pathlib import Path

import pytest

from youtube_uploader import batch
from youtube_uploader.metadata import VideoMetadata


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

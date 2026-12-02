from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from youtube_uploader import uploader
from youtube_uploader.metadata import VideoMetadata


def test_upload_constructs_request_and_returns_result(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = tmp_path / "clip.mp4"
    video.touch()
    metadata = VideoMetadata("clip.mp4", "Title", "Description", "unlisted", "27")
    status = Mock()
    status.progress.return_value = 1.0
    request = Mock()
    request.next_chunk.side_effect = [(status, None), (None, {"id": "video123", "snippet": {"title": "Title"}})]
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    media = Mock()
    media_factory = Mock(return_value=media)
    monkeypatch.setattr(uploader, "MediaFileUpload", media_factory)
    progress: list[float] = []

    result = uploader.upload_video(video, metadata, progress.append)

    media_factory.assert_called_once_with(str(video), mimetype="video/*", resumable=True)
    service.videos.return_value.insert.assert_called_once_with(
        part="snippet,status",
        body={
            "snippet": {"title": "Title", "description": "Description", "categoryId": "27"},
            "status": {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False},
        },
        media_body=media,
    )
    assert progress == [1.0]
    assert result == {"video_id": "video123", "response": {"id": "video123", "snippet": {"title": "Title"}}}


def test_tags_and_made_for_kids_are_included(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = tmp_path / "clip.mp4"
    video.touch()
    metadata = VideoMetadata("clip.mp4", "T", "D", tags=["one", "two"], made_for_kids=True)
    request = Mock()
    request.next_chunk.return_value = (None, {"id": "x"})
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())
    uploader.upload_video(video, metadata)
    body = service.videos.return_value.insert.call_args.kwargs["body"]
    assert body["snippet"]["tags"] == ["one", "two"]
    assert body["status"]["selfDeclaredMadeForKids"] is True


@pytest.mark.parametrize("target_kind", ["missing", "directory"])
def test_invalid_video_path_is_rejected(tmp_path: Path, target_kind: str) -> None:
    target = tmp_path / "missing.mp4"
    if target_kind == "directory":
        target.mkdir()
    with pytest.raises(uploader.VideoFileError):
        uploader.upload_video(target, VideoMetadata("missing.mp4", "T", "D"))


def test_upload_api_failure_is_wrapped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    video = tmp_path / "clip.mp4"
    video.touch()
    request = Mock()
    request.next_chunk.side_effect = OSError("network unavailable")
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())
    with pytest.raises(uploader.VideoUploadFailedError, match="upload failed"):
        uploader.upload_video(video, VideoMetadata("clip.mp4", "T", "D"))

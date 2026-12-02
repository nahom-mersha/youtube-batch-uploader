"""Core single-video upload operation for YouTube Data API v3."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, TypedDict

from googleapiclient.http import MediaFileUpload

from .auth import get_youtube_service
from .metadata import VideoMetadata


class UploadResult(TypedDict):
    """Useful identifiers returned after a successful upload."""

    video_id: str
    response: dict[str, object]


class VideoUploadError(RuntimeError):
    """Base class for video upload failures."""


class VideoFileError(VideoUploadError):
    """Raised when the requested video file is missing or not a file."""


class VideoUploadFailedError(VideoUploadError):
    """Raised when the YouTube API upload fails or returns no video ID."""


ProgressCallback = Callable[[float], None]


def _build_video_resource(metadata: VideoMetadata) -> dict[str, dict[str, object]]:
    snippet: dict[str, object] = {
        "title": metadata.title,
        "description": metadata.description,
        "categoryId": metadata.category_id,
    }
    if metadata.tags:
        snippet["tags"] = list(metadata.tags)
    status: dict[str, object] = {
        "privacyStatus": metadata.privacy_status,
        "selfDeclaredMadeForKids": metadata.made_for_kids,
    }
    return {"snippet": snippet, "status": status}


def upload_video(
    video_path: str | Path,
    metadata: VideoMetadata,
    progress_callback: ProgressCallback | None = None,
) -> UploadResult:
    """Upload one video and return its YouTube ID and API response.

    The callback receives a fraction from 0.0 through 1.0 as upload chunks
    complete. Authentication is obtained lazily from ``auth.get_youtube_service``.
    """
    path = Path(video_path)
    if not path.exists():
        raise VideoFileError(f"Video file does not exist: {path}")
    if not path.is_file():
        raise VideoFileError(f"Video path is not a file: {path}")

    try:
        media = MediaFileUpload(str(path), mimetype="video/*", resumable=True)
        request = get_youtube_service().videos().insert(
            part="snippet,status",
            body=_build_video_resource(metadata),
            media_body=media,
        )
        response: dict[str, object] | None = None
        while response is None:
            status, response = request.next_chunk()
            if status is not None and progress_callback is not None:
                progress_callback(float(status.progress()))
    except VideoUploadError:
        raise
    except Exception as error:
        raise VideoUploadFailedError("YouTube video upload failed.") from error

    video_id = response.get("id")
    if not isinstance(video_id, str) or not video_id:
        raise VideoUploadFailedError("YouTube upload completed without returning a video ID.")
    return {"video_id": video_id, "response": response}

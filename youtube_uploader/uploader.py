"""Core single-video upload operation for YouTube Data API v3."""

from __future__ import annotations

import json
import errno
import socket
import ssl
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, TypedDict

from googleapiclient.errors import HttpError
from googleapiclient.http import HttpRequest, MediaFileUpload
import httplib2

from .auth import get_youtube_service
from .history import UploadHistory, UploadHistoryRecord, calculate_video_hash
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

    def __init__(self, message: str, *, http_status: int | None = None,
                 api_reason: str | None = None, api_message: str | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.api_reason = api_reason
        self.api_message = api_message


class ResumableUploadInterruptedError(VideoUploadError):
    """Raised when an established resumable session is interrupted."""


class UploadRecoveryRequiredError(VideoUploadError):
    """Raised when a saved session cannot be reused automatically."""


class UploadSessionPersistenceError(RuntimeError):
    """Raised when resumable state cannot be persisted safely."""


class UploadRetryExhaustedError(ResumableUploadInterruptedError):
    """Raised when temporary failures persist for all bounded attempts."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        api_reason: str | None = None,
        api_message: str | None = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.api_reason = api_reason
        self.api_message = api_message


@dataclass(frozen=True)
class UploadSessionState:
    """Serializable state needed to continue one resumable upload."""

    session_uri: str
    video_path: str
    file_size: int
    request_json: str
    resumable_progress: int


ProgressCallback = Callable[[float], None]
SessionCallback = Callable[[UploadSessionState], None]


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential retry settings for an existing upload session."""

    max_attempts: int = 3
    initial_delay: float = 1.0
    max_delay: float = 30.0
    sleep: Callable[[float], None] = time.sleep

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1.")
        if self.initial_delay < 0 or self.max_delay < 0:
            raise ValueError("Retry delays cannot be negative.")
        if self.max_delay < self.initial_delay:
            raise ValueError("max_delay cannot be less than initial_delay.")

    def delay_for(self, attempt: int) -> float:
        return min(self.max_delay, self.initial_delay * (2 ** max(0, attempt - 1)))


def _http_error_reasons(error: HttpError) -> list[str]:
    """Extract structured reason codes without retaining response messages."""
    try:
        payload = json.loads(error.content.decode("utf-8"))
        details = payload.get("error", {}) if isinstance(payload, dict) else {}
        if not isinstance(details, dict):
            return []
        entries = []
        for key in ("errors", "details"):
            values = details.get(key)
            if isinstance(values, list):
                entries.extend(item for item in values if isinstance(item, dict))
        reasons = [item["reason"] for item in entries if isinstance(item.get("reason"), str)]
        return reasons[:8]
    except (UnicodeDecodeError, ValueError, AttributeError):
        return []


def _http_error_reason(error: HttpError) -> str | None:
    reasons = _http_error_reasons(error)
    return reasons[0] if reasons else None


_SAFE_API_ERRORS = {
    "quotaExceeded": "YouTube API quota was exceeded.",
    "dailyLimitExceeded": "YouTube API daily quota was exceeded.",
    "rateLimitExceeded": "YouTube API rate limit was reached.",
    "userRateLimitExceeded": "YouTube API rate limit was reached.",
    "forbidden": "The YouTube API denied this request.",
    "youtubeSignupRequired": "The authenticated account does not have a YouTube channel.",
    "invalidVideoMetadata": "The video metadata was rejected.",
    "invalidParameter": "The YouTube API rejected a request parameter.",
    "incompatibleParameters": "The YouTube API request contains incompatible parameters.",
    "unexpectedPart": "The YouTube API request contains an unexpected part value.",
    "unknownPart": "The YouTube API request contains an unknown part value.",
    "defaultLanguageNotSet": "Localized video details require a default language.",
    "invalidCategoryId": "The selected YouTube category is invalid.",
    "invalidDescription": "The video description was rejected.",
    "invalidFilename": "The video filename was rejected by the upload endpoint.",
    "invalidPublishAt": "The scheduled publication time was rejected.",
    "invalidRecordingDetails": "The video recording details were rejected.",
    "invalidTags": "One or more video tags were rejected.",
    "invalidTitle": "The video title was rejected.",
    "invalidVideoGameRating": "The video game rating was rejected.",
    "mediaBodyRequired": "The upload request did not include video media.",
    "uploadLimitExceeded": "The channel's YouTube upload limit was reached.",
}


def _safe_http_diagnostics(error: HttpError) -> tuple[int | None, str | None, str]:
    status = getattr(error.resp, "status", None)
    if not isinstance(status, int):
        status = None
    reasons = _http_error_reasons(error)
    recognized_reason = next((reason for reason in reasons if reason in _SAFE_API_ERRORS), None)
    reason = recognized_reason or ("unrecognized_api_reason" if reasons else None)
    message = _SAFE_API_ERRORS.get(reason, "The YouTube API rejected the upload request.")
    return status, reason, message[:160]


def _is_retryable_error(error: Exception) -> bool:
    if isinstance(error, HttpError):
        status = getattr(error.resp, "status", None)
        if status in {429, 500, 502, 503, 504}:
            return True
        return status == 403 and any(reason in {
            "userRateLimitExceeded",
            "rateLimitExceeded",
        } for reason in _http_error_reasons(error))
    if isinstance(error, (ConnectionError, TimeoutError, socket.timeout, ssl.SSLError, httplib2.HttpLib2Error)):
        return True
    if isinstance(error, OSError):
        return errno.errorcode.get(error.errno) in {
            "WSAETIMEDOUT",
            "ETIMEDOUT",
            "EPIPE",
            "ECONNABORTED",
            "ECONNREFUSED",
            "ECONNRESET",
        }
    return False


def _next_chunk_with_retries(
    request: HttpRequest, retry_policy: RetryPolicy
) -> tuple[Any, dict[str, object] | None]:
    """Advance one resumable operation, retrying only a known session."""
    for attempt in range(1, retry_policy.max_attempts + 1):
        try:
            result = request.next_chunk(num_retries=0)
            # A successful query-and-send cycle has synchronized the client
            # with the server; do not make the next ordinary chunk query again.
            request._in_error_state = False
            return result
        except UploadSessionPersistenceError:
            raise
        except HttpError as error:
            if getattr(error.resp, "status", None) == 404:
                if not isinstance(request.resumable_uri, str) or not request.resumable_uri:
                    raise VideoUploadFailedError("YouTube upload session could not be established.") from None
                raise UploadRecoveryRequiredError(
                    "Saved resumable upload session is expired or invalid; manual recovery is required."
                ) from None
            retryable = _is_retryable_error(error)
            if not retryable:
                status, reason, message = _safe_http_diagnostics(error)
                raise VideoUploadFailedError(
                    "YouTube upload request was rejected.", http_status=status,
                    api_reason=reason, api_message=message,
                ) from None
            if not isinstance(request.resumable_uri, str) or not request.resumable_uri:
                raise VideoUploadFailedError("YouTube upload failed.") from None
            # HttpRequest marks transport failures itself, but HTTP responses
            # such as 429/5xx are raised by _process_response without setting
            # this flag.  Mark them explicitly so the next attempt asks the
            # existing session for its acknowledged range before sending data.
            request._in_error_state = True
            if attempt == retry_policy.max_attempts:
                status, reason, message = _safe_http_diagnostics(error)
                raise UploadRetryExhaustedError(
                    "Temporary YouTube upload failures persisted; the saved session remains recoverable.",
                    http_status=status,
                    api_reason=reason,
                    api_message=message,
                ) from None
            retry_policy.sleep(retry_policy.delay_for(attempt))
        except Exception as error:
            if not _is_retryable_error(error):
                raise
            if not isinstance(request.resumable_uri, str) or not request.resumable_uri:
                raise VideoUploadFailedError("YouTube upload failed.") from None
            if attempt == retry_policy.max_attempts:
                raise UploadRetryExhaustedError(
                    "Temporary YouTube upload failures persisted; the saved session remains recoverable."
                ) from None
            retry_policy.sleep(retry_policy.delay_for(attempt))
    raise AssertionError("retry loop did not return or raise")


def _session_state(path: Path, request: HttpRequest) -> UploadSessionState:
    session_uri = getattr(request, "resumable_uri", None)
    if not isinstance(session_uri, str) or not session_uri:
        raise UploadSessionPersistenceError(
            "Resumable upload session was not available for persistence."
        )
    return UploadSessionState(
        session_uri=session_uri,
        video_path=str(path),
        file_size=path.stat().st_size,
        request_json=_request_json_without_runtime_state(request),
        resumable_progress=int(getattr(request, "resumable_progress", 0)),
    )


def _request_json_without_runtime_state(request: HttpRequest) -> str:
    """Serialize request configuration without URI or live upload state."""
    request_data = json.loads(request.to_json())
    request_data.pop("resumable_uri", None)
    request_data.pop("resumable_progress", None)
    request_data.pop("_in_error_state", None)
    return json.dumps(request_data)


class _SessionInitializingTransport:
    """Persist a session URI between initiation and the first data request."""

    def __init__(self, transport: Any, request: HttpRequest, path: Path, callback: SessionCallback):
        self._transport = transport
        self._request = request
        self._path = path
        self._callback = callback
        self._persisted = False

    def request(self, uri: str, *args: object, **kwargs: object) -> tuple[Any, Any]:
        response, content = self._transport.request(uri, *args, **kwargs)
        method = kwargs.get("method")
        if method is None and args:
            method = args[0]
        if (
            not self._persisted
            and self._request.resumable_uri is None
            and uri == self._request.uri
            and method == self._request.method
            and getattr(response, "status", None) == 200
            and "location" in response
        ):
            self._request.resumable_uri = response["location"]
            try:
                self._callback(_session_state(self._path, self._request))
            except UploadSessionPersistenceError:
                raise
            except Exception:
                raise UploadSessionPersistenceError(
                    "Could not persist resumable upload state."
                ) from None
            self._persisted = True
        return response, content

    def __getattr__(self, name: str) -> object:
        return getattr(self._transport, name)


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
    *,
    session_callback: SessionCallback | None = None,
    retry_policy: RetryPolicy | None = None,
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

    request: HttpRequest | None = None
    original_http: object | None = None
    policy = retry_policy or RetryPolicy()
    try:
        media = MediaFileUpload(str(path), mimetype="video/*", resumable=True)
        request = get_youtube_service().videos().insert(
            part="snippet,status",
            body=_build_video_resource(metadata),
            media_body=media,
        )
        if session_callback is not None:
            original_http = request.http
            request.http = _SessionInitializingTransport(
                original_http, request, path, session_callback
            )
        response: dict[str, object] | None = None
        while response is None:
            status, response = _next_chunk_with_retries(request, policy)
            if session_callback is not None:
                try:
                    session_callback(_session_state(path, request))
                except UploadSessionPersistenceError:
                    raise
                except Exception as error:
                    raise UploadSessionPersistenceError(
                        "Could not persist resumable upload state."
                    ) from None
            if status is not None and progress_callback is not None:
                progress_callback(float(status.progress()))
    except UploadSessionPersistenceError:
        raise
    except VideoUploadError:
        raise
    except Exception:
        session_uri = getattr(request, "resumable_uri", None) if request is not None else None
        if isinstance(session_uri, str) and session_uri:
            raise ResumableUploadInterruptedError(
                "Resumable YouTube upload was interrupted; the saved session may be recoverable."
            ) from None
        raise VideoUploadFailedError("YouTube video upload failed.") from None
    finally:
        if request is not None and original_http is not None:
            request.http = original_http

    video_id = response.get("id")
    if not isinstance(video_id, str) or not video_id:
        raise VideoUploadFailedError("YouTube upload completed without returning a video ID.")
    return {"video_id": video_id, "response": response}


def resume_upload(
    record: "UploadHistoryRecord",
    progress_callback: ProgressCallback | None = None,
    session_callback: SessionCallback | None = None,
    history_repository: UploadHistory | None = None,
    retry_policy: RetryPolicy | None = None,
) -> UploadResult:
    """Resume a saved resumable session without starting a new upload."""
    if record.status != "uploading":
        raise VideoUploadFailedError("Only an uploading history record can be resumed.")
    if not record.session_uri or not record.video_path or not record.request_json:
        raise VideoUploadFailedError("Upload has no resumable session state; manual recovery is required.")
    path = Path(record.video_path)
    if not path.is_file():
        raise VideoFileError(f"Video file does not exist: {path}")
    if record.file_size is None or path.stat().st_size != record.file_size:
        raise VideoUploadFailedError("Video file size does not match the saved upload session.")
    if calculate_video_hash(path) != record.video_hash:
        raise VideoUploadFailedError("Video file content does not match the saved upload session.")

    service = get_youtube_service()
    http = getattr(service, "_http", None)
    model = getattr(service, "_model", None)
    postproc = getattr(model, "response", None)
    if http is None or postproc is None:
        raise VideoUploadFailedError("The authenticated YouTube service cannot reconstruct the upload request.")
    try:
        request = HttpRequest.from_json(record.request_json, http, postproc)
        request.resumable_uri = record.session_uri
        request.resumable_progress = record.resumable_progress
        request._in_error_state = True
        response: dict[str, object] | None = None
        first_status_check = True
        policy = retry_policy or RetryPolicy()
        while response is None:
            status, response = _next_chunk_with_retries(request, policy)
            if first_status_check:
                request._in_error_state = False
                first_status_check = False
            if session_callback is not None:
                session_callback(
                    UploadSessionState(
                        session_uri=record.session_uri,
                        video_path=str(path),
                        file_size=path.stat().st_size,
                        request_json=_request_json_without_runtime_state(request),
                        resumable_progress=int(getattr(request, "resumable_progress", 0)),
                    )
                )
            if status is not None and progress_callback is not None:
                progress_callback(float(status.progress()))
    except (VideoUploadError, UploadSessionPersistenceError):
        raise
    except Exception:
        # Reconstruction, transport, and callback errors do not prove that the
        # remote upload failed. Keep the saved history status uncertain.
        raise ResumableUploadInterruptedError(
            "Resumable upload recovery was interrupted; the outcome remains uncertain."
        ) from None
    video_id = response.get("id")
    if not isinstance(video_id, str) or not video_id:
        raise VideoUploadFailedError("Recovered upload completed without returning a video ID.")
    if history_repository is not None:
        try:
            history_repository.mark_uploaded(record.video_hash, video_id)
        except Exception:
            raise UploadSessionPersistenceError(
                "Recovered upload completed, but its uploaded state could not be saved; the outcome is uncertain."
            ) from None
    return {"video_id": video_id, "response": response}

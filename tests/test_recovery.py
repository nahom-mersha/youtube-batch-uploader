from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from googleapiclient.errors import HttpError, ResumableUploadError
from googleapiclient.http import HttpRequest, MediaFileUpload

from youtube_uploader import uploader
from youtube_uploader.history import UploadHistory, calculate_video_hash
from youtube_uploader.metadata import VideoMetadata


def _uploading_record(tmp_path: Path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")
    repository = UploadHistory(tmp_path / "history.db")
    video_hash = calculate_video_hash(video)
    repository.add_pending(video_hash, video.name, "Title")
    repository.mark_uploading(video_hash)
    return video, repository.get(video_hash), repository


def test_upload_persists_session_state_after_each_chunk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")
    request = Mock()
    request.resumable_uri = "https://upload.example/session"
    request.resumable_progress = 11
    request.to_json.return_value = '{"request": true}'
    request.next_chunk.side_effect = [(Mock(), None), (None, {"id": "video-id"})]
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())
    states: list[uploader.UploadSessionState] = []

    result = uploader.upload_video(
        video,
        VideoMetadata("clip.mp4", "Title", "Description"),
        session_callback=states.append,
    )

    assert result["video_id"] == "video-id"
    assert len(states) == 2
    assert states[0].session_uri == "https://upload.example/session"
    assert states[0].file_size == video.stat().st_size
    assert states[0].request_json == '{"request": true}'


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_upload_retries_retryable_http_errors_on_same_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")
    request = Mock(resumable_uri="https://upload.example/session")
    request._in_error_state = False
    error_states: list[bool] = []

    def next_chunk(*, num_retries: int = 0):
        error_states.append(request._in_error_state)
        if len(error_states) == 1:
            raise HttpError(Mock(status=status), b"temporary")
        request._in_error_state = False
        return (None, {"id": "id"})

    request.next_chunk.side_effect = next_chunk
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())
    sleeps: list[float] = []

    result = uploader.upload_video(
        video,
        VideoMetadata("clip.mp4", "Title", "Description"),
        retry_policy=uploader.RetryPolicy(max_attempts=3, initial_delay=2, max_delay=3, sleep=sleeps.append),
    )

    assert result["video_id"] == "id"
    assert request.next_chunk.call_count == 2
    assert all(call.kwargs == {"num_retries": 0} for call in request.next_chunk.call_args_list)
    assert error_states == [False, True]
    assert sleeps == [2]


def test_upload_retries_rate_limit_403_but_not_other_403(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")
    service = Mock()
    request = Mock(resumable_uri="https://upload.example/session")
    request.next_chunk.side_effect = [
        HttpError(Mock(status=403), b'{"error":{"errors":[{"reason":"rateLimitExceeded"}]}}'),
        (None, {"id": "id"}),
    ]
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())
    sleeps: list[float] = []

    result = uploader.upload_video(
        video,
        VideoMetadata("clip.mp4", "Title", "Description"),
        retry_policy=uploader.RetryPolicy(max_attempts=2, initial_delay=1, sleep=sleeps.append),
    )
    assert result["video_id"] == "id"
    assert sleeps == [1]

    request.next_chunk.reset_mock()
    request.next_chunk.side_effect = [
        HttpError(Mock(status=403), b'{"error":{"errors":[{"reason":"forbidden"}]}}'),
    ]
    with pytest.raises(uploader.VideoUploadFailedError):
        uploader.upload_video(
            video,
            VideoMetadata("clip.mp4", "Title", "Description"),
            retry_policy=uploader.RetryPolicy(max_attempts=3, sleep=sleeps.append),
        )
    assert request.next_chunk.call_count == 1
    assert sleeps == [1]


def test_permanent_http_error_has_safe_structured_diagnostics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "clip.mp4"
    video.touch()
    private_uri = "https://upload.example/private-session"
    error_body = (
        '{"error":{"code":403,"message":"Bearer super-secret ' + private_uri
        + '","errors":[{"reason":"quotaExceeded"}]}}'
    ).encode()
    request = Mock(resumable_uri=private_uri)
    request.next_chunk.side_effect = HttpError(Mock(status=403), error_body)
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())

    with pytest.raises(uploader.VideoUploadFailedError) as raised:
        uploader.upload_video(video, VideoMetadata("clip.mp4", "T", "D"))

    assert raised.value.http_status == 403
    assert raised.value.api_reason == "quotaExceeded"
    assert raised.value.api_message == "YouTube API quota was exceeded."
    assert private_uri not in str(raised.value)
    assert "super-secret" not in str(raised.value)


@pytest.mark.parametrize(
    ("status", "reason"),
    [(429, "rateLimitExceeded"), (503, "backendError")],
)
def test_retry_exhaustion_preserves_safe_http_diagnostics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int, reason: str
) -> None:
    video = tmp_path / "clip.mp4"
    video.touch()
    session_uri = "https://upload.example/private-session"
    body = (
        '{"error":{"message":"sensitive token ' + session_uri
        + '","errors":[{"reason":"' + reason + '"}]}}'
    ).encode()
    request = Mock(resumable_uri=session_uri)
    request.next_chunk.side_effect = [HttpError(Mock(status=status), body)] * 2
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())
    waits: list[float] = []

    with pytest.raises(uploader.UploadRetryExhaustedError) as raised:
        uploader.upload_video(
            video,
            VideoMetadata("clip.mp4", "T", "D"),
            retry_policy=uploader.RetryPolicy(max_attempts=2, initial_delay=0, sleep=waits.append),
        )

    assert request.next_chunk.call_count == 2
    assert raised.value.http_status == status
    expected_reason = reason if reason in uploader._SAFE_API_ERRORS else "unrecognized_api_reason"
    assert raised.value.api_reason == expected_reason
    assert raised.value.api_message == uploader._SAFE_API_ERRORS.get(
        reason, "The YouTube API rejected the upload request."
    )
    assert session_uri not in str(raised.value)
    assert "sensitive token" not in str(raised.value)
    assert waits == [0]


@pytest.mark.parametrize(
    ("payload", "expected_reason", "expected_message"),
    [
        (
            {"error": {"code": 400, "errors": [{"reason": "invalidCategoryId"}]}},
            "invalidCategoryId",
            "The selected YouTube category is invalid.",
        ),
        (
            {"error": {"details": [{"reason": "invalidTags"}]}},
            "invalidTags",
            "One or more video tags were rejected.",
        ),
        (
            {"error": {"errors": [{"reason": "unexpectedPart"}]}},
            "unexpectedPart",
            "The YouTube API request contains an unexpected part value.",
        ),
        (
            {"error": {"errors": [{"reason": "unknownPart"}]}},
            "unknownPart",
            "The YouTube API request contains an unknown part value.",
        ),
        (
            {"error": {"errors": [{"reason": "private_unknown_code"}]}},
            "unrecognized_api_reason",
            "The YouTube API rejected the upload request.",
        ),
        (
            {"error": {"message": "sensitive response text"}},
            None,
            "The YouTube API rejected the upload request.",
        ),
    ],
)
def test_safe_http_diagnostics_support_structured_formats_without_leaking_payload(
    payload: dict[str, object], expected_reason: str | None, expected_message: str
) -> None:
    payload["error"]["message"] = "Bearer private-token https://upload.example/private-session"  # type: ignore[index]
    error = HttpError(Mock(status=400), json.dumps(payload).encode())

    status, reason, message = uploader._safe_http_diagnostics(error)

    assert status == 400
    assert reason == expected_reason
    assert message == expected_message
    assert "private-token" not in message
    assert "upload.example" not in message
    assert "sensitive response text" not in message


def test_upload_retries_network_interruption_on_existing_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")
    request = Mock(resumable_uri="https://upload.example/session")
    request.next_chunk.side_effect = [ConnectionError("connection reset"), (None, {"id": "id"})]
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())
    sleeps: list[float] = []

    result = uploader.upload_video(
        video,
        VideoMetadata("clip.mp4", "Title", "Description"),
        retry_policy=uploader.RetryPolicy(max_attempts=2, initial_delay=1, sleep=sleeps.append),
    )

    assert result["video_id"] == "id"
    assert request.next_chunk.call_count == 2
    assert sleeps == [1]


def test_non_network_os_error_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")
    request = Mock(resumable_uri="https://upload.example/session")
    request.next_chunk.side_effect = PermissionError("local file access failed")
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())
    sleeps: list[float] = []

    with pytest.raises(uploader.ResumableUploadInterruptedError):
        uploader.upload_video(
            video,
            VideoMetadata("clip.mp4", "Title", "Description"),
            retry_policy=uploader.RetryPolicy(max_attempts=3, sleep=sleeps.append),
        )

    assert request.next_chunk.call_count == 1
    assert sleeps == []


def test_retry_exhaustion_preserves_uploading_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video, record, repository = _uploading_record(tmp_path)
    assert record is not None
    record = repository.save_upload_session(
        record.video_hash,
        session_uri="https://upload.example/session",
        video_path=str(video),
        file_size=video.stat().st_size,
        request_json='{"request": true}',
        resumable_progress=0,
    )
    request = Mock(resumable_uri=record.session_uri)
    request.next_chunk.side_effect = ConnectionError("temporary network failure")
    service = Mock(_http=Mock(), _model=Mock(response=Mock()))
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader.HttpRequest, "from_json", Mock(return_value=request))
    sleeps: list[float] = []

    with pytest.raises(uploader.UploadRetryExhaustedError):
        uploader.resume_upload(
            record,
            history_repository=repository,
            retry_policy=uploader.RetryPolicy(max_attempts=2, initial_delay=1, sleep=sleeps.append),
        )

    assert request.next_chunk.call_count == 2
    assert sleeps == [1]
    persisted = repository.get(record.video_hash)
    assert persisted is not None
    assert persisted.status == "uploading"


def test_real_request_retries_resumable_error_after_server_offset_sync(
    tmp_path: Path,
) -> None:
    """The installed request must query the same session before sending again."""
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"abcdefgh")

    class Response(dict[str, str]):
        def __init__(self, status: int, **headers: str) -> None:
            super().__init__(headers)
            self.status = status
            self.reason = "temporary failure"

    session_uri = "https://upload.example/private-session"
    requests: list[tuple[str, str, dict[str, str], bytes | None]] = []

    class Transport:
        attempts = 0

        def request(self, uri: str, method: str = "GET", body: bytes | None = None, headers=None):
            headers = dict(headers or {})
            requests.append((uri, method, headers, body))
            if uri == "https://upload.example/init":
                return Response(200, location=session_uri), b""
            if method == "PUT" and headers.get("Content-Range", "").startswith("bytes */"):
                return Response(308, range="bytes=0-3"), b""
            self.attempts += 1
            if self.attempts == 1:
                raise ResumableUploadError(Response(503), b"temporary failure", uri=uri)
            return Response(200), b'{"id":"resumed-id"}'

    transport = Transport()
    request = HttpRequest(
        transport,
        lambda response, content: json.loads(content.decode("utf-8")),
        uri="https://upload.example/init",
        method="POST",
        body="{}",
        headers={},
        methodId="youtube.videos.insert",
        resumable=MediaFileUpload(str(video), mimetype="video/*", chunksize=4, resumable=True),
    )
    sleep_calls: list[float] = []
    policy = uploader.RetryPolicy(max_attempts=2, initial_delay=0, sleep=sleep_calls.append)

    status, response = uploader._next_chunk_with_retries(request, policy)

    assert status is None
    assert response == {"id": "resumed-id"}
    assert request.resumable_uri == session_uri
    assert request.resumable_progress == 4
    assert requests[0][0] == "https://upload.example/init"
    assert [entry[0] for entry in requests[1:]] == [session_uri] * 3
    assert requests[2][2]["Content-Range"] == "bytes */8"
    assert requests[3][2]["Content-Range"] == "bytes 4-7/8"
    assert sleep_calls == [0]
    assert session_uri not in str(response)


def test_session_uri_is_persisted_before_first_data_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")

    class Response(dict[str, str]):
        def __init__(self, status: int, **headers: str) -> None:
            super().__init__(headers)
            self.status = status

    events: list[str] = []

    class Transport:
        def request(self, uri: str, *args: object, **kwargs: object):
            if uri.endswith("/init"):
                events.append("init")
                return Response(200, location="https://upload.example/session"), b""
            events.append("chunk")
            return Response(200), b'{"id":"created-id"}'

    transport = Transport()
    media = MediaFileUpload(str(video), mimetype="video/*", resumable=True)
    request = HttpRequest(
        transport,
        lambda response, content: {"id": "created-id"},
        uri="https://upload.example/init",
        method="POST",
        body='{"snippet":{"title":"Title"}}',
        headers={},
        methodId="youtube.videos.insert",
        resumable=media,
    )
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    states: list[uploader.UploadSessionState] = []

    result = uploader.upload_video(
        video,
        VideoMetadata("clip.mp4", "Title", "Description"),
        session_callback=lambda state: (states.append(state), events.append("persist")),
    )

    assert result["video_id"] == "created-id"
    assert events[:3] == ["init", "persist", "chunk"]
    assert states[0].session_uri == "https://upload.example/session"
    assert "https://upload.example/session" not in states[0].request_json
    assert request.http is transport


def test_initial_session_persistence_failure_blocks_first_chunk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")

    class Response(dict[str, str]):
        def __init__(self, status: int, **headers: str) -> None:
            super().__init__(headers)
            self.status = status

    events: list[str] = []

    class Transport:
        def request(self, uri: str, *args: object, **kwargs: object):
            events.append("init" if uri.endswith("/init") else "chunk")
            if uri.endswith("/init"):
                return Response(200, location="https://upload.example/session"), b""
            return Response(200), b'{"id":"created-id"}'

    transport = Transport()
    request = HttpRequest(
        transport,
        lambda response, content: {"id": "created-id"},
        uri="https://upload.example/init",
        method="POST",
        body='{"snippet":{"title":"Title"}}',
        headers={},
        methodId="youtube.videos.insert",
        resumable=MediaFileUpload(str(video), mimetype="video/*", resumable=True),
    )
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    callback = Mock(side_effect=RuntimeError("database unavailable"))

    with pytest.raises(uploader.UploadSessionPersistenceError):
        uploader.upload_video(
            video,
            VideoMetadata("clip.mp4", "Title", "Description"),
            session_callback=callback,
        )

    assert events == ["init"]
    assert request.http is transport


def test_session_state_can_be_saved_and_retrieved(tmp_path: Path) -> None:
    video, record, repository = _uploading_record(tmp_path)
    assert record is not None

    saved = repository.save_upload_session(
        record.video_hash,
        session_uri="https://upload.example/session",
        video_path=str(video),
        file_size=video.stat().st_size,
        request_json='{"request": true}',
        resumable_progress=128,
    )

    assert saved.session_uri == "https://upload.example/session"
    assert saved.video_path == str(video)
    assert saved.resumable_progress == 128
    assert repository.get(record.video_hash) == saved


def test_installed_client_request_round_trip_and_mocked_resume(tmp_path: Path) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"abcdefgh")

    class Response(dict[str, str]):
        def __init__(self, status: int, **headers: str) -> None:
            super().__init__(headers)
            self.status = status

    transport = Mock()
    transport.request.side_effect = [
        (Response(308, range="bytes=0-3"), b""),
        (Response(200), b'{"id":"recovered-id"}'),
    ]
    postproc = lambda response, content: json.loads(content.decode("utf-8"))
    media = MediaFileUpload(str(video), mimetype="video/*", chunksize=4, resumable=True)
    original = HttpRequest(
        transport,
        postproc,
        uri="https://upload.example/init",
        method="POST",
        body='{"snippet":{"title":"Title"}}',
        headers={},
        methodId="youtube.videos.insert",
        resumable=media,
    )
    original.resumable_uri = "https://upload.example/session"
    original.resumable_progress = 0
    serialized = original.to_json()
    serialized_data = json.loads(serialized)

    assert serialized_data["uri"] == "https://upload.example/init"
    assert serialized_data["body"] == original.body
    media_data = json.loads(serialized_data["resumable"])
    assert media_data["_filename"] == str(video)
    assert media_data["_chunksize"] == 4

    restored = HttpRequest.from_json(serialized, transport, postproc)
    restored.resumable_uri = original.resumable_uri
    restored.resumable_progress = original.resumable_progress
    restored._in_error_state = True
    restored_stream = restored.resumable.stream()
    restored_stream.seek(0)
    assert restored_stream.read() == b"abcdefgh"

    status, response = restored.next_chunk()
    assert status is None
    assert response == {"id": "recovered-id"}
    assert restored.resumable_progress == 4
    assert transport.request.call_count == 2
    assert transport.request.call_args_list[0].args[0] == "https://upload.example/session"


def test_resume_queries_session_then_uses_server_offset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video, record, repository = _uploading_record(tmp_path)
    assert record is not None
    repository.save_upload_session(
        record.video_hash,
        session_uri="https://upload.example/session",
        video_path=str(video),
        file_size=video.stat().st_size,
        request_json='{"request": true}',
        resumable_progress=2,
    )
    record = repository.get(record.video_hash)
    assert record is not None
    request = Mock()
    request.resumable_progress = 2
    calls: list[bool] = []

    def next_chunk(*, num_retries: int = 0):
        calls.append(request._in_error_state)
        if len(calls) == 1:
            request.resumable_progress = 7
            return Mock(), None
        return None, {"id": "recovered-id"}

    request.next_chunk.side_effect = next_chunk
    service = Mock(_http=Mock(), _model=Mock(response=Mock()))
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader.HttpRequest, "from_json", Mock(return_value=request))

    result = uploader.resume_upload(record, history_repository=repository)

    assert result["video_id"] == "recovered-id"
    assert calls == [True, False]
    assert request.resumable_uri == "https://upload.example/session"
    uploader.HttpRequest.from_json.assert_called_once()
    persisted = repository.get(record.video_hash)
    assert persisted is not None
    assert persisted.status == "uploaded"


@pytest.mark.parametrize(
    "mutator, message",
    [
        (lambda record, video: record.__class__(**{**record.__dict__, "session_uri": None}), "manual recovery"),
        (lambda record, video: record.__class__(**{**record.__dict__, "file_size": 999}), "size"),
        (lambda record, video: record.__class__(**{**record.__dict__, "video_hash": "b" * 64}), "content"),
    ],
)
def test_resume_refuses_missing_or_mismatched_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mutator,
    message: str,
) -> None:
    video, record, repository = _uploading_record(tmp_path)
    assert record is not None
    record = repository.save_upload_session(
        record.video_hash,
        session_uri="https://upload.example/session",
        video_path=str(video),
        file_size=video.stat().st_size,
        request_json='{"request": true}',
        resumable_progress=0,
    )
    record = mutator(record, video)
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(side_effect=AssertionError("service called")))

    with pytest.raises(uploader.VideoUploadFailedError, match=message):
        uploader.resume_upload(record)


def test_expired_session_is_reported_without_new_upload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video, record, repository = _uploading_record(tmp_path)
    assert record is not None
    repository.save_upload_session(
        record.video_hash,
        session_uri="https://upload.example/session",
        video_path=str(video),
        file_size=video.stat().st_size,
        request_json='{"request": true}',
        resumable_progress=0,
    )
    record = repository.get(record.video_hash)
    assert record is not None
    request = Mock()
    request.next_chunk.side_effect = HttpError(Mock(status=404), b"session expired")
    service = Mock(_http=Mock(), _model=Mock(response=Mock()))
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader.HttpRequest, "from_json", Mock(return_value=request))
    new_upload = Mock()

    with pytest.raises(uploader.UploadRecoveryRequiredError, match="manual recovery"):
        uploader.resume_upload(record)
    new_upload.assert_not_called()
    persisted = repository.get(record.video_hash)
    assert persisted is not None
    assert persisted.status == "uploading"


def test_recovery_authentication_failure_does_not_start_new_upload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video, record, repository = _uploading_record(tmp_path)
    assert record is not None
    record = repository.save_upload_session(
        record.video_hash,
        session_uri="https://upload.example/session",
        video_path=str(video),
        file_size=video.stat().st_size,
        request_json='{"request": true}',
        resumable_progress=0,
    )
    monkeypatch.setattr(
        uploader,
        "get_youtube_service",
        Mock(side_effect=RuntimeError("authentication unavailable")),
    )

    with pytest.raises(RuntimeError, match="authentication unavailable"):
        uploader.resume_upload(record)

    persisted = repository.get(record.video_hash)
    assert persisted is not None
    assert persisted.status == "uploading"


def test_crash_before_session_uri_persistence_does_not_invent_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")
    request = Mock()
    request.resumable_uri = None
    request.next_chunk.side_effect = ConnectionError("connection lost")
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())
    callback = Mock()

    with pytest.raises(uploader.VideoUploadFailedError):
        uploader.upload_video(video, VideoMetadata("clip.mp4", "Title", "Description"), session_callback=callback)
    callback.assert_not_called()


def test_interruption_after_session_creation_is_distinguished(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")
    request = Mock(resumable_uri="https://upload.example/session")
    request.next_chunk.side_effect = ConnectionError("connection lost")
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())

    with pytest.raises(uploader.UploadRetryExhaustedError, match="saved session remains recoverable"):
        uploader.upload_video(video, VideoMetadata("clip.mp4", "Title", "Description"))


def test_state_persistence_failure_after_completion_stays_explicit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video contents")
    request = Mock(resumable_uri="https://upload.example/session", resumable_progress=10)
    request.to_json.return_value = '{"request": true}'
    request.next_chunk.return_value = (None, {"id": "created-id"})
    service = Mock()
    service.videos.return_value.insert.return_value = request
    monkeypatch.setattr(uploader, "get_youtube_service", Mock(return_value=service))
    monkeypatch.setattr(uploader, "MediaFileUpload", Mock())
    callback = Mock(side_effect=uploader.UploadSessionPersistenceError("database unavailable"))

    with pytest.raises(uploader.UploadSessionPersistenceError, match="database unavailable"):
        uploader.upload_video(
            video,
            VideoMetadata("clip.mp4", "Title", "Description"),
            session_callback=callback,
        )

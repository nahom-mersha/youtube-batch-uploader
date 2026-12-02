from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest
from google.auth.exceptions import RefreshError, TransportError

from youtube_uploader import auth


def setup_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    directory = tmp_path / "YouTubeBatchUploader"
    directory.mkdir()
    return directory


def test_missing_localappdata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    with pytest.raises(auth.CredentialDirectoryError):
        auth.get_credential_directory()


def test_reuses_valid_token_without_client_secret(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    directory = setup_dir(monkeypatch, tmp_path)
    (directory / auth.TOKEN_FILENAME).touch()
    credentials = Mock(valid=True)
    monkeypatch.setattr(auth.Credentials, "from_authorized_user_file", Mock(return_value=credentials))
    assert auth.get_credentials() is credentials


def test_refresh_rejection_requires_reauthorization(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    directory = setup_dir(monkeypatch, tmp_path)
    (directory / auth.TOKEN_FILENAME).touch()
    credentials = Mock(valid=False, expired=True, refresh_token="fake")
    credentials.refresh.side_effect = auth.RefreshError("invalid_grant")
    monkeypatch.setattr(auth.Credentials, "from_authorized_user_file", Mock(return_value=credentials))
    with pytest.raises(auth.TokenRefreshError, match="reauthorization is required"):
        auth.get_credentials()
    assert not (directory / auth.TOKEN_FILENAME).exists()


def test_rejected_refresh_token_is_not_retried_and_authorizes_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    directory = setup_dir(monkeypatch, tmp_path)
    (directory / auth.TOKEN_FILENAME).touch()
    (directory / auth.CLIENT_SECRET_FILENAME).touch()
    credentials = Mock(valid=False, expired=True, refresh_token="fake")
    credentials.refresh.side_effect = auth.RefreshError("invalid_grant")
    monkeypatch.setattr(auth.Credentials, "from_authorized_user_file", Mock(return_value=credentials))
    authorized_credentials = Mock()
    authorized_credentials.to_json.return_value = "{}"
    flow = Mock()
    flow.run_local_server.return_value = authorized_credentials
    monkeypatch.setattr(auth.InstalledAppFlow, "from_client_secrets_file", Mock(return_value=flow))
    with pytest.raises(auth.TokenRefreshError):
        auth.get_credentials()
    assert auth.get_credentials() is authorized_credentials
    credentials.refresh.assert_called_once()
    flow.run_local_server.assert_called_once_with(port=0)


def test_temporary_refresh_failure_preserves_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    directory = setup_dir(monkeypatch, tmp_path)
    token_path = directory / auth.TOKEN_FILENAME
    token_path.write_text("placeholder", encoding="utf-8")
    credentials = Mock(valid=False, expired=True, refresh_token="fake")
    credentials.refresh.side_effect = auth.RefreshError("temporarily unavailable")
    monkeypatch.setattr(auth.Credentials, "from_authorized_user_file", Mock(return_value=credentials))
    with pytest.raises(auth.TokenRefreshError, match="preserved"):
        auth.get_credentials()
    assert token_path.read_text(encoding="utf-8") == "placeholder"


@pytest.mark.parametrize(
    "details",
    [
        {"error": "invalid_grant", "error_description": "Refresh token expired or revoked"},
        {"error": "invalid_grant", "error_description": "Token is no longer valid"},
    ],
)
def test_structured_rejected_refresh_error_invalidates_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, details: dict[str, str]
) -> None:
    directory = setup_dir(monkeypatch, tmp_path)
    token_path = directory / auth.TOKEN_FILENAME
    token_path.write_text("placeholder", encoding="utf-8")
    credentials = Mock(valid=False, expired=True, refresh_token="fake")
    error = RefreshError("OAuth refresh rejected", details, retryable=False)
    credentials.refresh.side_effect = error
    monkeypatch.setattr(auth.Credentials, "from_authorized_user_file", Mock(return_value=credentials))

    with pytest.raises(auth.TokenRefreshError, match="reauthorization is required") as raised:
        auth.get_credentials()

    assert not token_path.exists()
    assert "placeholder" not in str(raised.value)


@pytest.mark.parametrize(
    "failure",
    [
        RefreshError("temporarily unavailable", {"error": "server_error"}, retryable=True),
        TransportError("connection reset"),
    ],
)
def test_transient_refresh_errors_preserve_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: Exception
) -> None:
    directory = setup_dir(monkeypatch, tmp_path)
    token_path = directory / auth.TOKEN_FILENAME
    token_path.write_text("placeholder", encoding="utf-8")
    credentials = Mock(valid=False, expired=True, refresh_token="fake")
    credentials.refresh.side_effect = failure
    monkeypatch.setattr(auth.Credentials, "from_authorized_user_file", Mock(return_value=credentials))

    with pytest.raises(auth.TokenRefreshError):
        auth.get_credentials()

    assert token_path.read_text(encoding="utf-8") == "placeholder"


def test_new_authorization_and_atomic_save(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    directory = setup_dir(monkeypatch, tmp_path)
    (directory / auth.CLIENT_SECRET_FILENAME).touch()
    credentials = Mock()
    credentials.to_json.return_value = '{"fake": true}'
    flow = Mock()
    flow.run_local_server.return_value = credentials
    monkeypatch.setattr(auth.InstalledAppFlow, "from_client_secrets_file", Mock(return_value=flow))
    assert auth.get_credentials() is credentials
    assert (directory / auth.TOKEN_FILENAME).read_text(encoding="utf-8") == '{"fake": true}'
    assert list(directory.glob("*.tmp")) == []


def test_token_save_uses_atomic_replace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    directory = setup_dir(monkeypatch, tmp_path)
    token_path = directory / auth.TOKEN_FILENAME
    credentials = Mock(to_json=Mock(return_value="{}"))
    replace = Mock(wraps=auth.os.replace)
    monkeypatch.setattr(auth.os, "replace", replace)
    auth._save_credentials(credentials, token_path)
    replace.assert_called_once()
    assert replace.call_args.args[1] == token_path


def test_failed_token_save_cleans_up_temporary_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    directory = setup_dir(monkeypatch, tmp_path)
    token_path = directory / auth.TOKEN_FILENAME
    credentials = Mock(to_json=Mock(return_value="{}"))
    monkeypatch.setattr(auth.os, "replace", Mock(side_effect=OSError("replace failed")))
    with pytest.raises(OSError, match="replace failed"):
        auth._save_credentials(credentials, token_path)
    assert list(directory.glob(f".{token_path.name}.*.tmp")) == []


def test_get_youtube_service_builds_authenticated_service(monkeypatch: pytest.MonkeyPatch) -> None:
    credentials = Mock()
    service = Mock()
    monkeypatch.setattr(auth, "get_credentials", Mock(return_value=credentials))
    build = Mock(return_value=service)
    monkeypatch.setattr(auth, "build", build)
    assert auth.get_youtube_service() is service
    build.assert_called_once_with("youtube", "v3", credentials=credentials)


def test_missing_secret_errors_only_when_authorization_needed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    setup_dir(monkeypatch, tmp_path)
    with pytest.raises(auth.ClientSecretNotFoundError):
        auth.get_credentials()

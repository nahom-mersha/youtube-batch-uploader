"""Google OAuth helpers for the YouTube Data API."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import TypeAlias

from google.auth.external_account_authorized_user import Credentials as ExternalAccountCredentials
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

APPLICATION_DIRECTORY_NAME = "YouTubeBatchUploader"
CLIENT_SECRET_FILENAME = "client_secret.json"
TOKEN_FILENAME = "token.json"
SCOPES = ("https://www.googleapis.com/auth/youtube.upload",)
Credential: TypeAlias = Credentials | ExternalAccountCredentials


class OAuthAuthenticationError(RuntimeError):
    """Base error for authentication setup and authorization failures."""


class CredentialDirectoryError(OAuthAuthenticationError):
    """LOCALAPPDATA is unavailable or cannot be used."""


class ClientSecretNotFoundError(OAuthAuthenticationError):
    """OAuth client configuration is missing when authorization is needed."""


class TokenRefreshError(OAuthAuthenticationError):
    """Saved OAuth credentials could not be refreshed."""


class AuthorizationError(OAuthAuthenticationError):
    """Interactive authorization failed."""


def _is_rejected_refresh_token(error: RefreshError) -> bool:
    """Return whether Google explicitly rejected the refresh token."""
    details = str(error).lower()
    return any(
        marker in details
        for marker in ("invalid_grant", "invalid grant", "revoked", "expired or revoked")
    )


def get_credential_directory() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise CredentialDirectoryError("LOCALAPPDATA is not set; cannot locate OAuth credentials.")
    return Path(local_app_data) / APPLICATION_DIRECTORY_NAME


def _save_credentials(credentials: Credential, token_path: Path) -> None:
    token_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=token_path.parent,
            prefix=f".{token_path.name}.", suffix=".tmp", delete=False,
        ) as temporary_file:
            temporary_path = temporary_file.name
            temporary_file.write(credentials.to_json())
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, token_path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def get_credentials() -> Credential:
    directory = get_credential_directory()
    token_path = directory / TOKEN_FILENAME
    credentials = None
    if token_path.is_file():
        try:
            credentials = Credentials.from_authorized_user_file(str(token_path), SCOPES)
        except Exception:
            credentials = None
    if credentials and credentials.valid:
        return credentials
    if credentials and credentials.expired and credentials.refresh_token:
        try:
            credentials.refresh(Request())
        except RefreshError as error:
            if _is_rejected_refresh_token(error):
                try:
                    token_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as unlink_error:
                    raise TokenRefreshError(
                        "Saved Google authorization was rejected, but the stale token could not be invalidated; reauthorization is required."
                    ) from unlink_error
                raise TokenRefreshError(
                    "Saved Google authorization was rejected; the stale token was invalidated and reauthorization is required."
                ) from error
            raise TokenRefreshError("Could not refresh saved Google authorization; the saved token was preserved.") from error
        except Exception as error:
            raise TokenRefreshError("Could not refresh saved Google authorization.") from error
        _save_credentials(credentials, token_path)
        return credentials
    secret_path = directory / CLIENT_SECRET_FILENAME
    if not secret_path.is_file():
        raise ClientSecretNotFoundError(f"OAuth client file is missing: {secret_path}")
    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(secret_path), SCOPES)
        credentials = flow.run_local_server(port=0)
        _save_credentials(credentials, token_path)
        return credentials
    except OAuthAuthenticationError:
        raise
    except Exception as error:
        raise AuthorizationError("Google browser authorization failed.") from error


def get_youtube_service():
    """Return an authenticated YouTube Data API v3 service."""
    return build("youtube", "v3", credentials=get_credentials())

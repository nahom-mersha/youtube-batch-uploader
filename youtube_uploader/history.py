"""Persistent local upload history backed by SQLite."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

DEFAULT_DIRECTORY_NAME: Final = "YouTubeBatchUploader"
DATABASE_FILENAME: Final = "upload_history.db"
HASH_CHUNK_SIZE: Final = 1024 * 1024
UPLOAD_STATUSES: Final = frozenset({"pending", "uploading", "uploaded", "failed"})
SHA256_PATTERN: Final = re.compile(r"^[0-9a-fA-F]{64}$")


class UploadHistoryError(RuntimeError):
    """Base exception for upload-history operations."""


class HistoryDatabasePathError(UploadHistoryError):
    """Raised when the default history database location is unavailable."""


class VideoHashError(UploadHistoryError):
    """Raised when a video cannot be read to calculate its SHA-256 hash."""


class DuplicateHistoryRecordError(UploadHistoryError):
    """Raised when a video hash already has a history record."""


class HistoryRecordNotFoundError(UploadHistoryError):
    """Raised when a requested history record does not exist."""


class InvalidStatusTransitionError(UploadHistoryError):
    """Raised when a history record cannot move to the requested status."""


class InvalidHistoryValueError(UploadHistoryError):
    """Raised when a history record value is malformed or blank."""


@dataclass(frozen=True)
class UploadHistoryRecord:
    """Persistent state for one video content hash."""

    video_hash: str
    filename: str
    title: str
    status: str
    youtube_video_id: str | None
    created_at: str
    updated_at: str
    session_uri: str | None = None
    video_path: str | None = None
    file_size: int | None = None
    request_json: str | None = None
    resumable_progress: int = 0


@dataclass(frozen=True)
class UploadClaim:
    """Result of attempting to claim a pending upload record."""

    claimed: bool
    record: UploadHistoryRecord


def default_database_path() -> Path:
    """Return the per-user Windows application database path."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise HistoryDatabasePathError("LOCALAPPDATA is not set; provide an explicit history database path.")
    return Path(local_app_data) / DEFAULT_DIRECTORY_NAME / DATABASE_FILENAME


def calculate_video_hash(video_path: str | Path) -> str:
    """Calculate a stable SHA-256 hash by reading the video in chunks."""
    path = Path(video_path)
    digest = hashlib.sha256()
    try:
        with path.open("rb") as video_file:
            while chunk := video_file.read(HASH_CHUNK_SIZE):
                digest.update(chunk)
    except OSError as error:
        raise VideoHashError(f"Could not read video file for hashing: {path}") from error
    return digest.hexdigest()


class UploadHistory:
    """SQLite repository for upload status records."""

    def __init__(self, database_path: str | Path | None = None) -> None:
        self.database_path = Path(database_path) if database_path is not None else default_database_path()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self) -> None:
        """Create the history table and indexes when they do not exist."""
        with self._connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS upload_history (
                    video_hash TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('pending', 'uploading', 'uploaded', 'failed')),
                    youtube_video_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_upload_history_status ON upload_history(status)"
            )
            existing_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(upload_history)").fetchall()
            }
            for name, definition in (
                ("session_uri", "TEXT"),
                ("video_path", "TEXT"),
                ("file_size", "INTEGER"),
                ("request_json", "TEXT"),
                ("resumable_progress", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in existing_columns:
                    connection.execute(f"ALTER TABLE upload_history ADD COLUMN {name} {definition}")

    @staticmethod
    def _record(row: sqlite3.Row) -> UploadHistoryRecord:
        return UploadHistoryRecord(
            video_hash=row["video_hash"],
            filename=row["filename"],
            title=row["title"],
            status=row["status"],
            youtube_video_id=row["youtube_video_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            session_uri=row["session_uri"],
            video_path=row["video_path"],
            file_size=row["file_size"],
            request_json=row["request_json"],
            resumable_progress=row["resumable_progress"],
        )

    def add_pending(self, video_hash: str, filename: str, title: str) -> UploadHistoryRecord:
        """Add a new content hash in pending state; duplicates are rejected."""
        video_hash = _validate_video_hash(video_hash)
        _validate_text_value(filename, "filename")
        _validate_text_value(title, "title")
        timestamp = _timestamp()
        try:
            with self._connect() as connection:
                connection.execute(
                    """INSERT INTO upload_history
                    (video_hash, filename, title, status, youtube_video_id, created_at, updated_at)
                    VALUES (?, ?, ?, 'pending', NULL, ?, ?)""",
                    (video_hash, filename, title, timestamp, timestamp),
                )
        except sqlite3.IntegrityError as error:
            raise DuplicateHistoryRecordError(
                f"Upload history already contains video hash {video_hash}."
            ) from error
        record = self.get(video_hash)
        assert record is not None
        return record

    def get(self, video_hash: str) -> UploadHistoryRecord | None:
        """Retrieve a record by its content hash, or return None."""
        video_hash = _validate_video_hash(video_hash)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM upload_history WHERE video_hash = ?", (video_hash,)
            ).fetchone()
        return self._record(row) if row is not None else None

    def list_records(self, status: str | None = None) -> list[UploadHistoryRecord]:
        """List records in creation order, optionally filtered by status."""
        if status is not None and status not in UPLOAD_STATUSES:
            raise ValueError(f"Unsupported upload status: {status}")
        query = "SELECT * FROM upload_history"
        parameters: tuple[str, ...] = ()
        if status is not None:
            query += " WHERE status = ?"
            parameters = (status,)
        query += " ORDER BY created_at, video_hash"
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._record(row) for row in rows]

    def mark_uploading(self, video_hash: str) -> UploadHistoryRecord:
        return self._transition(video_hash, "uploading")

    def claim_upload(self, video_hash: str) -> UploadClaim:
        """Atomically claim a pending record for this upload attempt.

        The conditional update is the ownership check.  A caller that loses
        the race receives the current record with ``claimed=False``.
        """
        video_hash = _validate_video_hash(video_hash)
        timestamp = _timestamp()
        with self._connect() as connection:
            update = connection.execute(
                "UPDATE upload_history SET status = 'uploading', updated_at = ? "
                "WHERE video_hash = ? AND status = 'pending'",
                (timestamp, video_hash),
            )
            row = connection.execute(
                "SELECT * FROM upload_history WHERE video_hash = ?", (video_hash,)
            ).fetchone()
            if row is None:
                raise HistoryRecordNotFoundError(f"No upload history record for video hash {video_hash}.")
        return UploadClaim(update.rowcount == 1, self._record(row))

    def mark_uploaded(self, video_hash: str, youtube_video_id: str) -> UploadHistoryRecord:
        if not youtube_video_id or not youtube_video_id.strip():
            raise InvalidHistoryValueError("YouTube video ID cannot be empty.")
        return self._transition(video_hash, "uploaded", youtube_video_id.strip())

    def save_upload_session(
        self,
        video_hash: str,
        *,
        session_uri: str,
        video_path: str,
        file_size: int,
        request_json: str,
        resumable_progress: int,
    ) -> UploadHistoryRecord:
        """Persist resumable state for an upload already claimed by this record."""
        video_hash = _validate_video_hash(video_hash)
        _validate_text_value(session_uri, "session URI")
        _validate_text_value(video_path, "video path")
        if file_size < 0 or resumable_progress < 0:
            raise InvalidHistoryValueError("Upload file size and progress cannot be negative.")
        timestamp = _timestamp()
        with self._connect() as connection:
            update = connection.execute(
                "UPDATE upload_history SET session_uri = ?, video_path = ?, file_size = ?, "
                "request_json = ?, resumable_progress = ?, updated_at = ? "
                "WHERE video_hash = ? AND status = 'uploading'",
                (
                    session_uri,
                    video_path,
                    file_size,
                    request_json,
                    resumable_progress,
                    timestamp,
                    video_hash,
                ),
            )
            if update.rowcount != 1:
                raise InvalidStatusTransitionError(
                    "Cannot save resumable state unless the record is uploading."
                )
        record = self.get(video_hash)
        if record is None:
            raise HistoryRecordNotFoundError(f"No upload history record for video hash {video_hash}.")
        return record

    def mark_failed(self, video_hash: str) -> UploadHistoryRecord:
        return self._transition(video_hash, "failed")

    def _transition(
        self, video_hash: str, new_status: str, youtube_video_id: str | None = None
    ) -> UploadHistoryRecord:
        video_hash = _validate_video_hash(video_hash)
        allowed = {"pending": {"uploading"}, "uploading": {"uploaded", "failed"}}
        timestamp = _timestamp()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT status FROM upload_history WHERE video_hash = ?", (video_hash,)
            ).fetchone()
            if row is None:
                raise HistoryRecordNotFoundError(f"No upload history record for video hash {video_hash}.")
            current_status = row["status"]
            expected_statuses = [
                status for status, transitions in allowed.items() if new_status in transitions
            ]
            if not expected_statuses:
                raise InvalidStatusTransitionError(
                    f"Cannot change upload history status from {current_status!r} to {new_status!r}."
                )
            # The prior status is part of the UPDATE predicate, so a stale caller
            # cannot overwrite a transition made by another repository instance.
            if new_status == "uploaded":
                update = connection.execute(
                    "UPDATE upload_history SET status = ?, youtube_video_id = ?, "
                    "session_uri = NULL, video_path = NULL, file_size = NULL, "
                    "request_json = NULL, resumable_progress = 0, updated_at = ? "
                    "WHERE video_hash = ? AND status = ?",
                    (new_status, youtube_video_id, timestamp, video_hash, expected_statuses[0]),
                )
            elif new_status == "failed":
                update = connection.execute(
                    "UPDATE upload_history SET status = ?, session_uri = NULL, video_path = NULL, "
                    "file_size = NULL, request_json = NULL, resumable_progress = 0, updated_at = ? "
                    "WHERE video_hash = ? AND status = ?",
                    (new_status, timestamp, video_hash, expected_statuses[0]),
                )
            else:
                update = connection.execute(
                    "UPDATE upload_history SET status = ?, updated_at = ? WHERE video_hash = ? AND status = ?",
                    (new_status, timestamp, video_hash, expected_statuses[0]),
                )
            if update.rowcount != 1:
                current = connection.execute(
                    "SELECT status FROM upload_history WHERE video_hash = ?", (video_hash,)
                ).fetchone()
                current_status = current["status"] if current is not None else "unknown"
                raise InvalidStatusTransitionError(
                    f"Cannot change upload history status from {current_status!r} to {new_status!r}."
                )
            updated = connection.execute(
                "SELECT * FROM upload_history WHERE video_hash = ?", (video_hash,)
            ).fetchone()
            if updated is None:
                raise HistoryRecordNotFoundError(
                    f"No upload history record for video hash {video_hash}."
                )
        return self._record(updated)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _validate_video_hash(video_hash: str) -> str:
    if not SHA256_PATTERN.fullmatch(video_hash):
        raise InvalidHistoryValueError("Video hash must be a 64-character hexadecimal SHA-256 value.")
    return video_hash.lower()


def _validate_text_value(value: str, field_name: str) -> None:
    if not value or not value.strip():
        raise InvalidHistoryValueError(f"{field_name} cannot be empty.")

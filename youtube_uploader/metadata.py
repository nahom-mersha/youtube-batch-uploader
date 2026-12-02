"""CSV metadata loading and validation for prepared YouTube videos."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

SUPPORTED_PRIVACY_STATUSES = frozenset({"public", "private", "unlisted"})
DEFAULT_PRIVACY_STATUS = "unlisted"
DEFAULT_CATEGORY = "Education"
DEFAULT_CATEGORY_ID = "27"
YOUTUBE_CATEGORY_IDS = {
    "Film & Animation": "1",
    "Autos & Vehicles": "2",
    "Music": "10",
    "Pets & Animals": "15",
    "Sports": "17",
    "Short Movies": "18",
    "Travel & Events": "19",
    "Gaming": "20",
    "Videoblogging": "21",
    "People & Blogs": "22",
    "Comedy": "23",
    "Entertainment": "24",
    "News & Politics": "25",
    "Howto & Style": "26",
    "Education": "27",
    "Science & Technology": "28",
    "Nonprofits & Activism": "29",
    "Movies": "30",
    "Anime/Animation": "31",
    "Action/Adventure": "32",
    "Classics": "33",
    "Comedy (Movies)": "34",
    "Documentary": "35",
    "Drama": "36",
    "Family": "37",
    "Foreign": "38",
    "Horror": "39",
    "Sci-Fi/Fantasy": "40",
    "Thriller": "41",
    "Shorts": "42",
    "Shows": "43",
    "Trailers": "44",
}
REQUIRED_COLUMNS = frozenset({"filename", "title", "description"})


class MetadataError(ValueError):
    """Base class for metadata loading and validation errors."""


class MetadataFileError(MetadataError):
    """Raised when a metadata CSV cannot be opened or read."""


class MissingColumnsError(MetadataError):
    """Raised when the metadata CSV lacks required columns."""


class EmptyMetadataValueError(MetadataError):
    """Raised when a required metadata value is empty."""


class DuplicateFilenameError(MetadataError):
    """Raised when more than one row uses the same filename."""


class InvalidPrivacyStatusError(MetadataError):
    """Raised when a privacy status is not supported."""


class InvalidFilenameError(MetadataError):
    """Raised when a filename is not a valid MP4 filename."""


class InvalidCategoryError(MetadataError):
    """Raised when a category name is not supported."""


class InvalidMadeForKidsValueError(MetadataError):
    """Raised when made_for_kids is not a recognizable Boolean value."""


@dataclass(frozen=True)
class VideoMetadata:
    """Metadata associated with one prepared video file."""

    filename: str
    title: str
    description: str
    privacy_status: str = DEFAULT_PRIVACY_STATUS
    category_id: str = DEFAULT_CATEGORY_ID
    made_for_kids: bool = False
    tags: list[str] = field(default_factory=list)


def _validate_filename(filename: str, row_number: int) -> None:
    if not filename.lower().endswith(".mp4"):
        raise InvalidFilenameError(
            f"Row {row_number}: filename must refer to an .mp4 video: {filename!r}."
        )
    if "/" in filename or "\\" in filename:
        raise InvalidFilenameError(
            f"Row {row_number}: filename must be a filename, not a path: {filename!r}."
        )


def _read_rows(csv_path: Path) -> tuple[list[str], list[dict[str, str | None]]]:
    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as csv_file:
            reader = csv.DictReader(csv_file)
            if reader.fieldnames is None:
                raise MissingColumnsError("Metadata CSV has no header row.")
            fieldnames = [field.strip() for field in reader.fieldnames if field is not None]
            missing_columns = REQUIRED_COLUMNS.difference(fieldnames)
            if missing_columns:
                missing = ", ".join(sorted(missing_columns))
                raise MissingColumnsError(f"Metadata CSV is missing required columns: {missing}.")
            return fieldnames, list(reader)
    except MetadataError:
        raise
    except (OSError, UnicodeError, csv.Error) as error:
        raise MetadataFileError(f"Could not read metadata CSV: {csv_path}") from error


def load_metadata(csv_path: str | Path) -> dict[str, VideoMetadata]:
    """Load and validate CSV metadata, keyed by its exact filenames.

    The CSV must contain ``filename``, ``title``, and ``description`` columns.
    ``privacy_status`` may be omitted or left blank; both cases default to
    ``unlisted``.
    """
    path = Path(csv_path)
    if not path.is_file():
        raise MetadataFileError(f"Metadata CSV does not exist: {path}")

    _, rows = _read_rows(path)
    metadata: dict[str, VideoMetadata] = {}
    for row_number, row in enumerate(rows, start=2):
        values = {key: (value.strip() if value is not None else "") for key, value in row.items()}
        filename = values.get("filename", "")
        title = values.get("title", "")
        description = values.get("description", "")
        for column, value in (("filename", filename), ("title", title), ("description", description)):
            if not value:
                raise EmptyMetadataValueError(f"Row {row_number}: {column} cannot be empty.")
        if filename in metadata:
            raise DuplicateFilenameError(f"Row {row_number}: duplicate filename {filename!r}.")
        _validate_filename(filename, row_number)

        privacy_status = values.get("privacy_status", "") or DEFAULT_PRIVACY_STATUS
        privacy_status = privacy_status.lower()
        if privacy_status not in SUPPORTED_PRIVACY_STATUSES:
            supported = ", ".join(sorted(SUPPORTED_PRIVACY_STATUSES))
            raise InvalidPrivacyStatusError(
                f"Row {row_number}: unsupported privacy_status {privacy_status!r}; use {supported}."
            )
        category = values.get("category", "") or DEFAULT_CATEGORY
        category_id = next(
            (value for name, value in YOUTUBE_CATEGORY_IDS.items() if name.casefold() == category.casefold()),
            None,
        )
        if category_id is None:
            raise InvalidCategoryError(
                f"Row {row_number}: unsupported category {category!r}. Consult the official YouTube category list."
            )
        made_for_kids_value = values.get("made_for_kids", "").casefold()
        if made_for_kids_value in {"", "false", "no", "0"}:
            made_for_kids = False
        elif made_for_kids_value in {"true", "yes", "1"}:
            made_for_kids = True
        else:
            raise InvalidMadeForKidsValueError(
                f"Row {row_number}: made_for_kids must be true or false."
            )
        tags = [tag.strip() for tag in values.get("tags", "").split(",") if tag.strip()]
        metadata[filename] = VideoMetadata(
            filename, title, description, privacy_status, category_id, made_for_kids, tags
        )
    return metadata


def match_metadata_to_videos(
    video_files: Iterable[str | Path], metadata: Mapping[str, VideoMetadata]
) -> list[VideoMetadata]:
    """Return metadata in video order using exact filename lookups."""
    matched: list[VideoMetadata] = []
    for video_file in video_files:
        filename = Path(video_file).name
        try:
            matched.append(metadata[filename])
        except KeyError as error:
            raise MetadataError(f"No metadata row matches video filename {filename!r}.") from error
    return matched

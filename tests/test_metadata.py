from __future__ import annotations

from pathlib import Path

import pytest

from youtube_uploader import metadata


def write_csv(tmp_path: Path, contents: str) -> Path:
    csv_path = tmp_path / "metadata.csv"
    csv_path.write_text(contents, encoding="utf-8", newline="")
    return csv_path


def test_loads_valid_csv_and_matches_exact_filenames(tmp_path: Path) -> None:
    csv_path = write_csv(
        tmp_path,
        "filename,title,description,privacy_status\nclip_01.mp4,Title,Description,private\n",
    )
    loaded = metadata.load_metadata(csv_path)
    assert loaded["clip_01.mp4"] == metadata.VideoMetadata(
        "clip_01.mp4", "Title", "Description", "private"
    )
    assert metadata.match_metadata_to_videos(["clip_01.mp4"], loaded) == [loaded["clip_01.mp4"]]
    assert loaded["clip_01.mp4"].made_for_kids is False
    assert loaded["clip_01.mp4"].tags == []


def test_parses_made_for_kids_and_tags(tmp_path: Path) -> None:
    csv_path = write_csv(
        tmp_path,
        'filename,title,description,made_for_kids,tags\nclip.mp4,T,D,true,"one, two, three"\n',
    )
    item = metadata.load_metadata(csv_path)["clip.mp4"]
    assert item.made_for_kids is True
    assert item.tags == ["one", "two", "three"]


def test_invalid_made_for_kids_value_is_rejected(tmp_path: Path) -> None:
    csv_path = write_csv(tmp_path, "filename,title,description,made_for_kids\nclip.mp4,T,D,sometimes\n")
    with pytest.raises(metadata.InvalidMadeForKidsValueError, match="true or false"):
        metadata.load_metadata(csv_path)


def test_missing_required_column_is_rejected(tmp_path: Path) -> None:
    csv_path = write_csv(tmp_path, "filename,title\nclip.mp4,Title\n")
    with pytest.raises(metadata.MissingColumnsError, match="description"):
        metadata.load_metadata(csv_path)


def test_empty_required_value_is_rejected(tmp_path: Path) -> None:
    csv_path = write_csv(tmp_path, "filename,title,description\nclip.mp4,,Description\n")
    with pytest.raises(metadata.EmptyMetadataValueError, match="title"):
        metadata.load_metadata(csv_path)


def test_duplicate_filename_is_rejected(tmp_path: Path) -> None:
    csv_path = write_csv(
        tmp_path,
        "filename,title,description\nclip.mp4,One,First\nclip.mp4,Two,Second\n",
    )
    with pytest.raises(metadata.DuplicateFilenameError, match="duplicate"):
        metadata.load_metadata(csv_path)


def test_invalid_privacy_status_is_rejected(tmp_path: Path) -> None:
    csv_path = write_csv(tmp_path, "filename,title,description,privacy_status\nclip.mp4,T,D,friends\n")
    with pytest.raises(metadata.InvalidPrivacyStatusError, match="unsupported"):
        metadata.load_metadata(csv_path)


def test_missing_csv_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(metadata.MetadataFileError, match="does not exist"):
        metadata.load_metadata(tmp_path / "missing.csv")


def test_missing_privacy_status_defaults_to_unlisted(tmp_path: Path) -> None:
    csv_path = write_csv(tmp_path, "filename,title,description\nclip.mp4,T,D\n")
    assert metadata.load_metadata(csv_path)["clip.mp4"].privacy_status == "unlisted"


def test_blank_privacy_status_defaults_to_unlisted(tmp_path: Path) -> None:
    csv_path = write_csv(tmp_path, "filename,title,description,privacy_status\nclip.mp4,T,D, \n")
    assert metadata.load_metadata(csv_path)["clip.mp4"].privacy_status == "unlisted"


def test_non_mp4_filename_is_rejected(tmp_path: Path) -> None:
    csv_path = write_csv(tmp_path, "filename,title,description\nclip.mov,T,D\n")
    with pytest.raises(metadata.InvalidFilenameError, match=".mp4"):
        metadata.load_metadata(csv_path)


@pytest.mark.parametrize("header", ["filename,title,description", "filename,title,description,category"])
def test_missing_or_blank_category_defaults_to_education_27(tmp_path: Path, header: str) -> None:
    row = "clip.mp4,T,D" if header.count(",") == 2 else "clip.mp4,T,D,"
    csv_path = write_csv(tmp_path, f"{header}\n{row}\n")
    assert metadata.load_metadata(csv_path)["clip.mp4"].category_id == "27"


@pytest.mark.parametrize(("category", "category_id"), [("Education", "27"), ("Music", "10")])
def test_explicit_category_resolves_to_id(tmp_path: Path, category: str, category_id: str) -> None:
    csv_path = write_csv(
        tmp_path,
        f"filename,title,description,category\nclip.mp4,T,D,{category}\n",
    )
    assert metadata.load_metadata(csv_path)["clip.mp4"].category_id == category_id


def test_unsupported_category_is_rejected_clearly(tmp_path: Path) -> None:
    csv_path = write_csv(tmp_path, "filename,title,description,category\nclip.mp4,T,D,Made Up\n")
    with pytest.raises(metadata.InvalidCategoryError, match="unsupported category.*official YouTube category list"):
        metadata.load_metadata(csv_path)

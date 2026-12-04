from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from video_splitter import splitter
from video_splitter.cli import build_parser, main


def test_parse_duration_accepts_positive_numbers() -> None:
    assert splitter.parse_duration("2.5") == 2.5
    assert splitter.parse_duration(1) == 1.0


@pytest.mark.parametrize("value", ["0", "-1", "nan", "infinity", "not-a-number"])
def test_parse_duration_rejects_invalid_values(value: str) -> None:
    with pytest.raises(splitter.ValidationError, match="positive"):
        splitter.parse_duration(value)


def test_default_output_directory_is_next_to_input() -> None:
    input_path = Path("C:/Videos/presentation.mp4")
    assert splitter.default_output_directory(input_path) == Path("C:/Videos/presentation_segments")


def test_calculate_segments_includes_short_final_segment() -> None:
    segments = splitter.calculate_segments(12, 5)
    assert [(item.index, item.start_seconds, item.duration_seconds) for item in segments] == [
        (0, 0, 5),
        (1, 5, 5),
        (2, 10, 2),
    ]


def test_output_path_uses_padded_sequence_number(tmp_path: Path) -> None:
    assert splitter.output_path(tmp_path, splitter.Segment(4, 20, 5)).name == "clip_005.mp4"


def test_validate_input_file_rejects_missing_path(tmp_path: Path) -> None:
    with pytest.raises(splitter.ValidationError, match="does not exist"):
        splitter.validate_input_file(tmp_path / "missing.mp4")


def test_validate_input_file_rejects_directory(tmp_path: Path) -> None:
    with pytest.raises(splitter.ValidationError, match="not a file"):
        splitter.validate_input_file(tmp_path)


def test_existing_destination_is_reported_as_conflict(tmp_path: Path) -> None:
    existing = tmp_path / "clip_001.mp4"
    existing.touch()
    with pytest.raises(splitter.OutputConflictError, match="Refusing to overwrite"):
        splitter._assert_no_output_conflicts([existing])


def test_ffprobe_duration_is_parsed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        splitter.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, "12.75\n", ""),
    )
    assert splitter._duration_from_ffprobe("ffprobe", tmp_path / "video.mp4") == 12.75


def test_ffmpeg_duration_fallback_is_parsed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        splitter.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 1, "", "Duration: 00:01:02.500, start: 0.000000"
        ),
    )
    assert splitter._duration_from_ffmpeg("ffmpeg", tmp_path / "video.mp4") == 62.5


def test_ffmpeg_command_preserves_source_resolution_and_uses_quality_default(tmp_path: Path) -> None:
    command = splitter._build_ffmpeg_command(
        "ffmpeg", tmp_path / "input.mp4", splitter.Segment(1, 5, 5), tmp_path / "clip_002.mp4"
    )
    assert "-n" in command
    assert command[command.index("-ss") + 1] == "5"
    assert command[command.index("-t") + 1] == "5"
    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-crf") + 1] == "18"
    assert "-vf" not in command
    assert "-filter:v" not in command
    assert "-f" not in command  # The segment muxer is deliberately not used.


def test_split_video_reports_ffmpeg_subprocess_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    input_path = tmp_path / "input.mp4"
    input_path.touch()
    calls = []

    monkeypatch.setattr(splitter, "_require_ffmpeg", lambda value: "ffmpeg")
    monkeypatch.setattr(splitter, "find_executable", lambda *args: "ffprobe")
    monkeypatch.setattr(splitter, "get_video_duration", lambda *args: 5.0)

    def failed_run(*args, **kwargs):
        calls.append(args[0])
        return subprocess.CompletedProcess(args[0], 1, "", "encoder failed")

    monkeypatch.setattr(splitter.subprocess, "run", failed_run)
    with pytest.raises(splitter.FFmpegProcessError, match="encoder failed"):
        splitter.split_video(input_path, tmp_path / "out", 5, progress=lambda _: None)
    assert calls


def test_cli_argument_mode_uses_defaults_without_prompts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    input_path = tmp_path / "input.mp4"
    input_path.touch()
    captured = {}

    def fake_split(input_value, output_value, duration, **kwargs):
        captured.update(input=input_value, output=output_value, duration=duration)
        return [Path(output_value) / "clip_001.mp4"]

    monkeypatch.setattr("video_splitter.cli.split_video", fake_split)
    result = main(["--input", str(input_path)], input_func=lambda _: pytest.fail("prompted"), output_func=lambda _: None)
    assert result == 0
    assert captured["output"] == tmp_path / "input_segments"
    assert captured["duration"] == 5.0


def test_interactive_mode_can_cancel_without_processing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    input_path = tmp_path / "input.mp4"
    input_path.touch()
    monkeypatch.setattr("video_splitter.cli.split_video", lambda *args, **kwargs: pytest.fail("processed"))
    answers = iter([str(input_path), "", "", "n"])
    messages: list[str] = []
    assert main([], input_func=lambda _: next(answers), output_func=messages.append) == 0
    assert "Cancelled. No clips were created." in messages


def test_parser_documents_arguments() -> None:
    help_text = build_parser().format_help()
    assert "--input" in help_text
    assert "--output" in help_text
    assert "--duration" in help_text


def test_parser_rejects_invalid_duration_with_a_cli_error() -> None:
    with pytest.raises(SystemExit) as error:
        build_parser().parse_args(["--input", "video.mp4", "--duration", "0"])
    assert error.value.code == 2


def test_cli_rejects_options_without_an_input() -> None:
    with pytest.raises(SystemExit) as error:
        main(["--duration", "5"], output_func=lambda _: None)
    assert error.value.code == 2

"""Command-line interface for the video splitter."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable, Sequence

from .splitter import (
    DEFAULT_DURATION_SECONDS,
    VideoSplitterError,
    default_output_directory,
    parse_duration,
    split_video,
    validate_input_file,
    validate_output_directory,
)


def _argparse_duration(value: str) -> float:
    """Adapt domain validation to argparse's user-facing error format."""
    try:
        return parse_duration(value)
    except VideoSplitterError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Split a video into timestamp-based MP4 clips using FFmpeg.",
        epilog="With no arguments, start an interactive workflow.",
    )
    parser.add_argument("--input", help="Path to the input video file.")
    parser.add_argument("--output", help="Directory for generated clips (default: <input-stem>_segments).")
    parser.add_argument(
        "--duration",
        default=None,
        type=_argparse_duration,
        help=f"Length of each clip in seconds (default: {int(DEFAULT_DURATION_SECONDS)}).",
    )
    parser.add_argument("--ffmpeg", help="Optional path to the FFmpeg executable.")
    parser.add_argument("--ffprobe", help="Optional path to the FFprobe executable.")
    return parser


def _ask_until_valid(
    prompt: str,
    validator: Callable[[str], object],
    input_func: Callable[[str], str],
    output_func: Callable[[str], None],
) -> object:
    while True:
        value = input_func(prompt).strip()
        try:
            return validator(value)
        except VideoSplitterError as error:
            output_func(f"Error: {error}")


def _interactive_settings(
    input_func: Callable[[str], str], output_func: Callable[[str], None]
) -> tuple[Path, Path, float] | None:
    input_path = _ask_until_valid("Input video path: ", validate_input_file, input_func, output_func)
    assert isinstance(input_path, Path)

    default_output = default_output_directory(input_path)
    output_value = input_func(f"Output directory [{default_output}]: ").strip()
    try:
        output_directory = validate_output_directory(output_value or default_output)
    except VideoSplitterError as error:
        output_func(f"Error: {error}")
        return None

    duration_value = input_func(f"Segment duration in seconds [{int(DEFAULT_DURATION_SECONDS)}]: ").strip()
    try:
        duration = parse_duration(duration_value or DEFAULT_DURATION_SECONDS)
    except VideoSplitterError as error:
        output_func(f"Error: {error}")
        return None

    output_func("\nSelected settings:")
    output_func(f"  Input: {input_path}")
    output_func(f"  Output: {output_directory}")
    output_func(f"  Segment duration: {duration:g} seconds")
    confirmation = input_func("Create clips with these settings? [y/N]: ").strip().lower()
    if confirmation not in {"y", "yes"}:
        output_func("Cancelled. No clips were created.")
        return None
    return input_path, output_directory, duration


def main(
    argv: Sequence[str] | None = None,
    *,
    input_func: Callable[[str], str] = input,
    output_func: Callable[[str], None] = print,
) -> int:
    """Run the command-line tool and return a process-style status code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.input is None:
        if args.output or args.duration is not None or args.ffmpeg or args.ffprobe:
            parser.error("--output, --duration, --ffmpeg, and --ffprobe require --input.")
        settings = _interactive_settings(input_func, output_func)
        if settings is None:
            return 0
        input_path, output_directory, duration = settings
    else:
        try:
            input_path = validate_input_file(args.input)
            output_directory = validate_output_directory(args.output or default_output_directory(input_path))
        except VideoSplitterError as error:
            output_func(f"Error: {error}")
            return 2
        duration = args.duration if args.duration is not None else DEFAULT_DURATION_SECONDS

    try:
        created = split_video(
            input_path,
            output_directory,
            duration,
            ffmpeg_path=args.ffmpeg,
            ffprobe_path=args.ffprobe,
            progress=output_func,
        )
    except VideoSplitterError as error:
        output_func(f"Error: {error}")
        return 1

    output_func(f"Created {len(created)} clip(s) in {output_directory}.")
    return 0

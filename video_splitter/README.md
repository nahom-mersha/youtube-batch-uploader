# Video Splitter

`video_splitter` is a reusable command-line tool that splits one video into individual MP4 clips of a fixed duration. It uses FFmpeg to extract each clip by its own timestamps rather than the FFmpeg segment muxer. This avoids boundary issues that can occur when segmenting around source keyframes.

## Prerequisites

- Python 3.10 or later.
- [FFmpeg](https://ffmpeg.org/) installed and available on your system `PATH`.
- FFprobe is recommended and normally installed alongside FFmpeg. The tool falls back to FFmpeg's duration output if FFprobe is unavailable.

On Windows, install an FFmpeg build, add its `bin` directory to `PATH`, and open a new terminal. Alternatively, use `--ffmpeg` and `--ffprobe` with executable paths.

## Interactive usage

Run without arguments:

```powershell
python -m video_splitter
```

The tool asks for the input file, output directory, and clip duration. Press Enter at the output prompt to use the default directory, and press Enter at the duration prompt to use five seconds. It displays the selected settings and requires confirmation before creating clips.

## Command-line usage

Pass an input path to use command-line mode without interactive prompts:

```powershell
python -m video_splitter --input "C:\Videos\presentation.mp4" --output "C:\Videos\clips" --duration 5
```

Available arguments:

```text
--input PATH       Input video file (required for command-line mode)
--output PATH      Output directory
--duration SECONDS Clip duration; defaults to 5
--ffmpeg PATH      Optional FFmpeg executable path
--ffprobe PATH     Optional FFprobe executable path
```

For complete command help, run `python -m video_splitter --help`.

## Output behavior

If `--output` is omitted, clips are placed in a directory next to the input file named `<input-stem>_segments`. For example, `presentation.mp4` produces `presentation_segments`.

Clips are named `clip_001.mp4`, `clip_002.mp4`, and so on. Existing clip filenames are detected before processing and are never overwritten. Each requested clip is encoded independently with H.264 video and AAC audio when those streams are available. The final clip is shortened to the remaining video duration when it is not an exact multiple of the requested duration.

## Examples

```powershell
# Use the default output directory and five-second clips.
python -m video_splitter --input "C:\Videos\presentation.mp4"

# Create 30-second clips in a chosen directory.
python -m video_splitter --input "C:\Videos\presentation.mp4" --output "C:\Videos\clips" --duration 30

# Use local FFmpeg executables that are not on PATH.
python -m video_splitter --input "C:\Videos\presentation.mp4" --ffmpeg "C:\Tools\ffmpeg\bin\ffmpeg.exe" --ffprobe "C:\Tools\ffmpeg\bin\ffprobe.exe"
```

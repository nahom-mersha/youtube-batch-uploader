# YouTube Batch Uploader

![YouTube Batch Uploader Workflow](docs/YouTube%20Batch%20Uploader%20Workflow.png)

A Windows-oriented Python application for splitting video files and preparing, previewing, and uploading matched MP4 batches to YouTube Data API v3.

## Features

- `video_splitter` creates fixed-duration MP4 clips using FFmpeg.
- `youtube_uploader` validates CSV metadata, previews batches, and simulates uploads by default.
- Actual uploads are sequential and require `--execute` plus typing exactly `UPLOAD`.
- SQLite history uses SHA-256 hashes to identify previously processed video files and tracks their upload status. Uploaded, failed, and uncertain records are skipped to reduce the risk of duplicate uploads or unsafe retries.
- Resumable sessions can be recovered with `resume_upload()` when session state is available. Existing sessions use bounded retries (three total attempts by default); failed sessions are not replaced automatically.
- Progress callbacks are informational. Callback exceptions are suppressed so reporting problems do not interrupt uploads; progress output may therefore be incomplete.

## Project Motivation and Design Approach


### Why this project exists

This project started from a practical workflow problem: preparing and uploading a large number of individual videos to YouTube involved several repetitive manual steps.

Rather than creating a one-time script for a single upload task, the goal was to develop a reusable application that brings video preparation, metadata management, batch uploading, and upload tracking into one workflow.

The application combines existing technologies and services, each with a specific responsibility:

- **FFmpeg** handles video preparation by splitting an original video into individual clips of a specified duration.
- **CSV metadata** provides a structured way to define the title, description, privacy setting, category, and other information for each video.
- **Python** coordinates the workflow, validates the inputs, prepares batches, and controls the upload process.
- **YouTube Data API v3** provides the interface for uploading videos and assigning their metadata.
- **OAuth 2.0** handles authorization, allowing the application to access an authorized YouTube channel without storing the user's Google password.
- **SQLite** maintains persistent upload history, including file hashes, upload statuses, and YouTube video IDs.

### Bringing the components together

The value of the application lies not in any single technology, but in how these components work together.

The workflow starts with an original video, which can be split into smaller clips using FFmpeg. Each resulting clip is matched to its own metadata entry in a CSV file. The application validates the files and metadata before presenting a batch preview.

When the user explicitly confirms an actual upload, Python coordinates the sequential upload process through the YouTube Data API. OAuth 2.0 provides the required authorization, while SQLite maintains a record of the upload history.

Additional safeguards make the workflow more controlled and reliable:

- **Preview and dry-run:** Users can inspect the prepared batch before any upload takes place.
- **Explicit confirmation:** Real uploads require an additional execution flag and a typed confirmation.
- **Duplicate detection:** SHA-256 hashes help identify files that have already been processed, reducing the risk of uploading the same content again.
- **Persistent history:** Upload statuses and YouTube video IDs are stored locally so previous operations can be tracked.
- **Retries and recovery:** Certain temporary failures can be retried, and established resumable upload sessions can be recovered when the necessary session information is available.
- **Conservative handling of uncertain outcomes:** The application avoids automatically starting a replacement upload when the outcome of an earlier attempt is uncertain.

Together, these design decisions turn several separate operations into a single, reusable batch-upload workflow. The aim is to reduce repetitive manual work while maintaining visibility, control, and a record of what has happened.

### Engineering approach

The application builds on established tools, libraries, and platform capabilities rather than attempting to reinvent them. Its engineering contribution is the integration of these components into a cohesive workflow, with particular attention to validation, upload safety, persistent state, error handling, and recovery limitations.

The result is a reusable, Windows-oriented Python application designed to solve a practical video preparation and batch-uploading problem.

## Windows setup

Python 3.10 or later is required (the splitter uses Python 3.10 language features). Install FFmpeg and make `ffmpeg` available on `PATH`; FFprobe is recommended and normally included.

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pytest -q
```

## OAuth setup

Create an OAuth Desktop application configuration in Google Cloud and place its downloaded client JSON at `%LOCALAPPDATA%\YouTubeBatchUploader\client_secret.json`. The application never stores credentials in the repository. On the first confirmed real upload, a browser authorization flow starts; the resulting token is stored at `%LOCALAPPDATA%\YouTubeBatchUploader\token.json`. Keep both files private and never share them.

The default SQLite history database is `%LOCALAPPDATA%\YouTubeBatchUploader\upload_history.db`.

## Metadata and uploader commands

See [`youtube_uploader/README.md`](youtube_uploader/README.md) for the CSV schema and detailed upload/recovery behavior.

```powershell
python -m youtube_uploader preview --input videos --metadata metadata.csv
python -m youtube_uploader upload --input videos --metadata metadata.csv
python -m youtube_uploader upload --input videos --metadata metadata.csv --execute
```

The last command shows a preview and prompts for the exact text `UPLOAD`. Anything else cancels without uploading. The default privacy status is Unlisted.

## Limitations

Batch preparation scans only direct-child `.mp4` files. Failed and uncertain history records are not automatically retried. Recovery requires the saved session and unchanged source file. If the process stops after YouTube creates a session but before its URI is persisted, recovery may be impossible; missing or expired sessions require manual intervention. Retry exhaustion leaves the history record `uploading` because the remote outcome may be uncertain.

## Security

Never commit OAuth client credentials, tokens, or resumable session information. See [`.gitignore`](.gitignore) for ignored local secret patterns.

## Attribution

If you use, modify, or build upon this project, I would appreciate it if you acknowledged the original project and its author.

Please include a reference to:

- **Author:** Nahom Mersha Alehegne
- **Original repository:** [youtube-batch-uploader](https://github.com/nahom-mersha/youtube-batch-uploader)

Attribution is appreciated and helps others discover the original project.

## License

This project is licensed under the MIT License. See the [LICENSE](LICENSE) file for details.
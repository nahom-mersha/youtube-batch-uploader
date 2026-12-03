# YouTube Batch Uploader

A Windows-oriented Python application for splitting video files and preparing, previewing, and uploading matched MP4 batches to YouTube Data API v3.

## Features

- `video_splitter` creates fixed-duration MP4 clips using FFmpeg.
- `youtube_uploader` validates CSV metadata, previews batches, and simulates uploads by default.
- Actual uploads are sequential and require `--execute` plus typing exactly `UPLOAD`.
- SQLite history outside the repository tracks video content by SHA-256 and skips uploaded, failed, or uncertain records to reduce duplicate uploads.
- Resumable sessions can be recovered with `resume_upload()` when session state is available. Existing sessions use bounded retries (three total attempts by default); failed sessions are not replaced automatically.
- Progress callbacks are informational. Callback exceptions are suppressed so reporting problems do not interrupt uploads; progress output may therefore be incomplete.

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
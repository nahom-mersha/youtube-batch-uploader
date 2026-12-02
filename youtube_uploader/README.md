# YouTube Uploader

## Metadata CSV

Each row matches a video by exact filename. Required fields are `filename`, `title`, and `description`; optional fields include `category`, `privacy_status`, `made_for_kids`, and `tags`.

```csv
filename,title,description,category,privacy_status,made_for_kids,tags
lesson.mp4,Lesson,An introductory lesson,,unlisted,false,"education,lesson"
review.mp4,Review,A product review,Howto & Style,public,false,"review,products"
```

Blank or omitted category defaults to Education (YouTube category ID 27). Category values are names, not IDs. Blank privacy defaults to `unlisted`. Supported privacy values are public, private, and unlisted.

## Preview and upload safety

Preparation checks the directory, metadata, and exact filename matches before any upload. It scans direct-child `.mp4` files only. Preview and dry-run do not authenticate, hash videos, open history, or upload. Real uploads require `--execute` and interactive confirmation by typing exactly `UPLOAD`; there is no confirmation bypass. Uploads are sequential.

```powershell
python -m youtube_uploader preview --input videos --metadata metadata.csv
python -m youtube_uploader upload --input videos --metadata metadata.csv
python -m youtube_uploader upload --input videos --metadata metadata.csv --execute
```

The optional progress callback is informational. Callback exceptions are suppressed so reporting problems cannot interrupt uploads; progress display may be incomplete.

## History, retries, and recovery

History is stored by default at `%LOCALAPPDATA%\YouTubeBatchUploader\upload_history.db`, using a SHA-256 content hash. Existing uploaded, failed, and uploading records are skipped. The uploading state means the outcome is uncertain; failed and uncertain records are not automatically retried.

An established resumable session has bounded exponential retries (three total attempts by default). Recovery queries the existing session and follows the server-acknowledged offset. It requires the saved session URI and an unchanged source file. Retry exhaustion leaves the record uploading. Missing or expired session state requires manual intervention; the tool never starts a replacement upload for an uncertain record. A crash after session creation but before the URI is persisted may prevent recovery.

## OAuth setup

Place the Google OAuth Desktop client configuration at `%LOCALAPPDATA%\YouTubeBatchUploader\client_secret.json`. The first confirmed upload opens a browser for authorization. The token is saved at `%LOCALAPPDATA%\YouTubeBatchUploader\token.json`. Do not share either file or copy them into the repository.

For Python setup, dependencies, tests, and video splitting instructions, see the [project README](../README.md) and [`video_splitter/README.md`](../video_splitter/README.md).

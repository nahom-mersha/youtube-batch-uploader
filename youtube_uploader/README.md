# YouTube Uploader

Placeholder for future YouTube Data API v3 batch-upload functionality.

## Metadata CSV

Default YouTube category: Education (27). If you want a different category, consult the official YouTube category list:
[https://developers.google.com/youtube/v3/docs/videoCategories/list](https://developers.google.com/youtube/v3/docs/videoCategories/list)

You can specify another category in the optional `category` CSV column. Use a category name; the uploader resolves it to the YouTube category ID.

```csv
filename,title,description,category,privacy_status,made_for_kids,tags
lesson.mp4,Lesson,An introductory lesson,,unlisted,false,"education,lesson"
review.mp4,Review,A product review,Howto & Style,public,false,"review,products"
```

Leave `category` blank to use Education (27), or provide a supported category name to override it.

## Batch preparation

Batch preparation scans only the selected directory (not its subdirectories) for `.mp4` files, sorts them by filename, and matches each filename to one CSV row. It validates metadata and reports both videos without metadata and metadata rows without a video. Preparation does not upload anything; it produces an ordered `PreparedBatch` for a later preview and confirmation step.

`preview_batch()` formats the prepared videos for review. `upload_batch()` defaults to a dry run and never uploads in that mode. Real uploads require both `dry_run=False` and `confirm=True`; videos are then sent sequentially, with per-video successes and failures collected in the result. A failed video does not stop later videos. Temporary failures on an established resumable session receive a bounded retry policy (three total attempts by default); uncertain sessions are never replaced with a new upload.

## Command line

Show a validated preview:

```powershell
python -m youtube_uploader preview --input videos --metadata metadata.csv
```

Simulate the upload workflow (the default):

```powershell
python -m youtube_uploader upload --input videos --metadata metadata.csv
```

To request real uploads, add `--execute`. The CLI displays the preview and requires you to type exactly `UPLOAD` before it starts:

```powershell
python -m youtube_uploader upload --input videos --metadata metadata.csv --execute
```

Confirmed uploads use the external SQLite history database to identify video content by SHA-256. Videos already marked `uploaded`, `failed`, or `uploading` are skipped; an `uploading` record is treated as uncertain and is never retried automatically.

## Interrupted resumable uploads

During a confirmed upload, the resumable session URI and request state are stored in the external SQLite history database after YouTube creates the session. `resume_upload()` verifies the original file hash and size, queries the saved session, and continues an incomplete session without starting a new upload. A completed session returns its original video ID. Missing or expired session information remains uncertain and requires manual intervention. If the process crashes before YouTube returns the session URI, automatic recovery may be impossible.

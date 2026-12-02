# YouTube Batch Uploader

YouTube Batch Uploader is an in-development Python project for preparing and publishing video content efficiently. It is intended to split a source video into individual clips with FFmpeg, then eventually upload videos in batches to YouTube using the official YouTube Data API v3.

The project is under development. The FFmpeg-based video splitter is available; YouTube batch uploading has not yet been implemented.

## Planned capabilities

- Split videos into individual clips using FFmpeg (available in `video_splitter/`).
- Prepare batches of videos and their metadata for review.
- Upload approved batches through the official YouTube Data API v3.
- Provide safe defaults, including dry-run support and unlisted uploads.

## Status

Under development. Contributions and implementation details will be added as the project takes shape.

## Security

Never commit API keys, OAuth client credentials, refresh tokens, or other sensitive data. Keep local credentials in ignored files such as `.env`.

## License

This project is licensed under the [MIT License](LICENSE).

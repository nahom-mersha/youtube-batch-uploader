# Development Instructions

## General approach

- Use Python for project code.
- Prefer clean, modular, and readable code.
- Keep dependencies minimal; add one only when it is justified by the implementation.
- Include tests for all new functionality.
- Explain important design decisions in code comments, documentation, or pull-request descriptions as appropriate.

## Security and privacy

- Never expose API secrets, OAuth credentials, access tokens, refresh tokens, or personal data.
- Never commit credentials or tokens.
- Store local secrets only in ignored configuration such as `.env` files.
- Ensure logs do not contain sensitive data.

## Upload safety

- When upload functionality is implemented, use dry-run behavior and safe defaults.
- Default YouTube uploads to **Unlisted**.
- Ask for confirmation before destructive actions or actual uploads.

## Scope

- Do not add video-splitting or YouTube-uploading implementation until the relevant work is explicitly requested.

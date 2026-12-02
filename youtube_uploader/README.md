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

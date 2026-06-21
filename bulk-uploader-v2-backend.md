# Bulk Uploader v2 — Backend API Patch

## Overview

The backend now supports creating videos with minimal metadata (only storage server required).
All other fields are optional. A placeholder title is auto-generated if none is provided.

---

## Changes to `POST /api/v1/admin/videos/`

### New optional fields

| Field | Default | Notes |
|---|---|---|
| `external_id` | auto UUID | If empty/omitted, UUID4 is generated automatically |
| `is_publish` | `false` | If `true`, video will auto-publish after `complete-upload` succeeds |
| `translations` | `[]` | If empty, placeholder `"Video {id}"` is created in DEFAULT_LANGUAGE (ru) |
| `tags` | `[]` | Optional |
| `categories` | `[]` | Optional |
| `actors` | `[]` | Optional |
| `duration` | `0` | Optional |
| `estimated_video_size_bytes` | `0` | Optional |
| `estimated_images_size_bytes` | `0` | Optional |

**Only required field: `video_storage_id`.**

### Minimal create example (fastest path)

```json
POST /api/v1/admin/videos/
{
  "video_storage_id": 1
}
```

Response `201`:
```json
{
  "id": 1234,
  "external_id": "7f3e9a12-...",
  "status": "uploading",
  "storage_path": "video/1234/",
  "video_storage": { ... },
  "image_storage": null,
  "expected_files": { "video_storage": [...] }
}
```
Video `1234` is auto-named `"Video 1234"` (ru translation).

### With auto-publish intent

```json
{
  "video_storage_id": 1,
  "image_storage_id": 2,
  "is_publish": true
}
```

When `complete-upload` is called for this video later, it will automatically publish
(no need to pass `is_publish=true` again in the complete-upload body).

---

## New: `GET /api/v1/admin/videos/`

Browse all videos. Supports filters:

| Param | Example | Description |
|---|---|---|
| `q` | `?q=Video` | Search in titles |
| `status` | `?status=ready` | Filter by status |
| `missing_language` | `?missing_language=en` | Videos without EN translation |
| `actor` | `?actor=42` | Filter by actor pk |

Paginated (limit/offset). Response:
```json
{
  "count": 100,
  "next": "...",
  "previous": null,
  "results": [
    { "id": 1234, "uuid": "...", "external_id": "...", "status": "uploading",
      "is_publish": false, "duration": 0, "published_at": null,
      "created_at": "...", "title": "Video 1234" }
  ]
}
```

---

## New: `GET /api/v1/admin/videos/{id}/`

Full video detail for editor or MCP context:
```json
{
  "id": 1234, "uuid": "...", "external_id": "...", "status": "ready",
  "is_publish": false, "duration": 3600, "storage_path": "video/1234/",
  "video_storage_id": 1, "image_storage_id": 2,
  "translations": [
    { "language": "ru", "title": "Video 1234", "slug": "video-1234",
      "description": "", "seo_title": "", "seo_description": "", "seo_h1": "" }
  ],
  "renditions": [ { "quality": "720", "format": "hls", ... } ],
  "assets": [ { "kind": "poster", "filename": "poster.webp", ... } ],
  "tags": [ { "id": 5, "is_category": false, "name": "Драма" } ],
  "actors": [ { "id": 12, "name": "Анна Мюллер" } ]
}
```

---

## New: `PATCH /api/v1/admin/videos/{id}/`

Update metadata after upload. All fields optional (partial update):

```json
{
  "translations": [
    {
      "language": "ru",
      "title": "Настоящее название",
      "slug": "nastoiashchee-nazvanie",
      "description": "Описание видео...",
      "seo_title": "SEO заголовок",
      "seo_description": "SEO описание",
      "seo_h1": "H1 заголовок"
    },
    {
      "language": "en",
      "title": "Real Title",
      "slug": "real-title",
      "description": "Video description...",
      "seo_title": "SEO Title",
      "seo_description": "SEO Description",
      "seo_h1": "H1 Heading"
    }
  ],
  "tags": [5, 8, 12],
  "categories": [3],
  "actors": [12],
  "image_storage_id": 2
}
```

- `translations`: upserted by `language` — creates if missing, updates if exists
- `tags` / `categories` / `actors`: replace all existing if provided; omit to leave unchanged
- `image_storage_id`: update storage server reference for images

Returns full `VideoAdminDetailSerializer` (same as GET `/{id}/`).

---

## Poster upload workflow

1. Upload `poster.webp` to storage server via SFTP/S3 to path `video/{id}/poster.webp`
2. Call `POST /api/v1/admin/videos/{id}/complete-upload/` with the asset registered:
   ```json
   {
     "renditions": [...],
     "assets": [
       { "kind": "poster", "filename": "poster.webp",
         "relative_path": "poster.webp", "width": 1280, "height": 720, "sort_order": 0 }
     ]
   }
   ```
   OR update image storage via PATCH if poster is re-uploaded separately after initial upload.

---

## Missing-language filter on tags and actors

```
GET /api/v1/admin/tags/?missing_language=en
GET /api/v1/admin/actors/?missing_language=en
```

These existing endpoints now accept `?missing_language=<code>` to filter for entities
that don't have a translation in that language. Use this to build a queue for translation.

---

## Typical bulk upload workflow (no metadata)

```
for each video file:
  1. POST /admin/videos/ { "video_storage_id": 1, "image_storage_id": 2 }
     → get id, storage_path
  2. Encode video → HLS + trailer + poster
  3. SFTP upload all files to storage_path
  4. POST /admin/videos/{id}/complete-upload/ { renditions, assets }
     → status: ready

Later (manual or LLM):
  5. GET /admin/videos/?missing_language=en → queue
  6. GET /admin/videos/{id}/ → context
  7. PATCH /admin/videos/{id}/ { translations: [...] }
```

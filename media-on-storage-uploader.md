# PATCH (uploader) — изображения актёров/тегов на image-storage

Дата: 2026-06-18. Меняет контракт `POST/PATCH /admin/actors/` и `/admin/tags/`.
Программа загрузки должна обновить отправку изображений.

## Суть

Изображения сущностей (фото/обложка актёра, превью тега) больше **не загружаются
файлом на бэкенд**. Как и видео-медиа (ADR-29), они живут на внешнем
**image-storage** (`StorageServer type=image`): программа сама заливает картинку на
сервер и передаёт в API только `image_storage_id` + относительный путь. Бэкенд
хранит метаданные и собирает абсолютный URL на чтении.

Django `ImageField`/MEDIA удалены. Старый `multipart/form-data` с файлами
`photo`/`cover_image`/`preview_image` больше не поддерживается.

## Что изменить в программе

### Актёры — `POST /api/v1/admin/actors/` (теперь JSON)

Было (multipart): `photo: <file>`, `cover_image: <file>`.
Стало (JSON-поля):

```jsonc
{
  "gender": "woman",
  "image_storage_id": 3,                 // pk StorageServer type=image; иначе 400
  "photo_path": "actor/123/photo.webp",  // относительный путь на этом сервере
  "cover_path": "actor/123/cover.webp",  // опц.
  "country_id": 10, "body_type_id": 11,  // как раньше (pk тега)
  "translations": [{"language":"ru","name":"Имя","slug":"imya"}]
}
```

Алгоритм: обработать изображение локально → залить на выбранный image-storage
(тем же транспортом, что и видео-медиа: sftp/rsync/s3/local) → прислать
`image_storage_id` + пути. `PATCH` — те же поля частично.

Ответ (`GET/POST/PATCH`) теперь содержит: `image_storage_id`, `photo_path`,
`cover_path`, а также готовые абсолютные URL `photo` и `cover_image`
(`image_storage.public_base_url` + path).

### Теги — `POST /api/v1/admin/tags/` (теперь JSON)

Было: `multipart` с `preview_image: <file>`.
Стало:

```jsonc
{
  "is_category": false, "is_body_type": false,   // флаги вида (без изменений)
  "image_storage_id": 3,
  "preview_image_path": "tag/teg/preview.webp",
  "translations": [{"language":"ru","name":"Тег","slug":"teg"}]
}
```

Ответ содержит `image_storage_id`, `preview_image_path` и готовый URL `preview_image`.

### Валидация
- `image_storage_id` должен ссылаться на `StorageServer` с `type=image` — иначе `400`.
- `image_storage_id`/пути опциональны (если изображения нет — не присылать).

## Чек-лист интеграции
- [ ] Убрать multipart-загрузку `photo`/`cover_image`/`preview_image` на бэкенд.
- [ ] Заливать обработанные изображения на image-storage (как видео-медиа).
- [ ] Слать `image_storage_id` + `*_path` в JSON при создании/обновлении актёра/тега.
- [ ] Для превью брать готовый URL из ответа (`photo`/`cover_image`/`preview_image`).

> Примечание: SEO-коллекции (`cover_image`/`og_image`) переведены на тот же механизм
> (`image_storage` + `*_path`), но управляются через Django Admin, а не программой загрузки.

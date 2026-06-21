# API changes — reference

Дельта к API (новые/изменённые эндпоинты) относительно ТЗ. ТЗ (`UPLOADER_SPEC.md` /
`FRONTEND_SPEC.md`) **не переписываем** — фиксируем здесь.

Формат: для каждого эндпоинта — метод+путь, пример запроса, пример ответа с типами.
Типы в комментариях (`// str`, `// int|null`, `// T[]`). Помечено: ➕ новое поле, ✏️ изменено,
⚠️ ломающее. Языкозависимые поля зависят от `?lang=` (приоритет: `?lang` → `Accept-Language` →
`DEFAULT_LANGUAGE`).

---

## 1. Видео — деталь

`GET /api/v1/videos/{slug}/?lang=ru`

```jsonc
{
  "uuid": "e4…-…",            // str (uuid)
  "duration": 600,             // int (сек)
  "is_indexable": true,        // bool
  "published_at": "2026-06-01T10:00:00Z", // str (iso)|null
  "views_count": 1200,         // int
  "likes_count": 80,           // int
  "dislikes_count": 5,         // int
  "comments_count": 12,        // int
  "favorites_count": 30,       // int
  "trending_score": 0.0,       // float
  "language": "ru",            // str
  "fallback_language": null,   // str|null  (язык, если отдан фолбэк)
  "title": "Название",        // str
  "slug": "nazvanie",          // str
  "description": "…",          // str
  "seo_title": "…", "seo_description": "…", "seo_h1": "…", // str
  "faq": [                      // ➕ {question:str, answer:str}[]  (по языку)
    {"question": "…?", "answer": "…"}
  ],
  "date_modified": "2026-06-10T09:00:00Z", // ➕ str (iso)
  "rating": {                   // ➕ object|null (null если голосов < 5)
    "rating_value": 4.2,        // float (1..5)
    "rating_count": 85,         // int
    "best_rating": 5,           // int
    "worst_rating": 1           // int
  },
  "sources": {"mp4": {}, "hls": "https://…/playlist.m3u8", "trailer": "https://…/trailer.mp4"},
  "poster": "https://…/poster.webp",        // str|null (primary)
  "thumbnails": [                            // ➕ str[]  все постеры (16:9/4:3/1:1), primary первым
    "https://…/poster.webp", "https://…/poster_1x1.webp"
  ],
  "screens": ["https://…/screens/1.webp"],   // str[]
  "categories": [{"uuid":"…","name":"…","slug":"…"}], // {uuid,name,slug}[]
  "studios":    [{"uuid":"…","name":"…","slug":"…"}], // ➕ {uuid,name,slug}[]
  "tags":       [{"uuid":"…","name":"…","slug":"…"}], // {uuid,name,slug}[] (без категорий/студий/атрибутов)
  "actors":     [{"uuid":"…","name":"…","slug":"…","gender":"woman"}],
  "actor_attributes": {"country":[{"uuid":"…","name":"…","slug":"…"}], "hair_color":[…], "…":[]},
  "slugs": {"ru": "nazvanie", "en": "title"}  // {lang:str}
}
```

---

## 2. Актёр — деталь / список

`GET /api/v1/actors/{slug}/?lang=ru`  ·  `GET /api/v1/actors/?lang=ru&sort=popular`

```jsonc
{
  "uuid": "…",                 // str (uuid)
  "gender": "woman",           // str (woman|man|unknown)
  "birth_date": "1990-05-01",  // str (date)|null
  "birth_place": "Прага, Чехия", // ➕ str
  "career_start_year": 2015,   // ➕ int|null
  "career_end_year": 2021,     // ➕ int|null
  "height": 170,               // int|null
  "weight": 55,                // int|null
  "is_indexable": true,        // ➕ bool
  "wikidata_id": "Q42",        // ➕ str
  "external_links": ["https://instagram.com/x"], // ➕ str[] (url)
  "videos_count": 40,          // int
  "language": "ru", "fallback_language": null,
  "name": "Имя", "slug": "imya",  // str
  "bio": "…", "short_bio": "…",   // str
  "aliases": ["алиас1", "алиас2"], // ✏️ str[]  теперь ЛОКАЛИЗОВАН (по языку)
  "seo_title": "…", "seo_description": "…", // str
  "date_modified": "2026-06-10T…Z", // ➕ str (iso)
  "photo": "https://…/photo.webp",       // str|null
  "cover_image": "https://…/cover.webp", // str|null
  "og_image": "https://…/og.webp",       // ➕ str|null
  "country":   {"uuid":"…","name":"Чехия","slug":"…"}, // {uuid,name,slug}|null
  "body_type": null, "bra_size": null, "boobs_type": null,
  "hair_color": {"…"}, "eye_color": null,

  // только в DETAIL (не в списке):
  "rating": {"rating_value":4.3,"rating_count":120,"best_rating":5,"worst_rating":1}, // ➕ object|null
  "studios": [{"uuid":"…","name":"…","slug":"…"}]  // ➕ {uuid,name,slug}[] (из видео актёра)
}
```

---

## 3. Теги / категории / студии — список и деталь

`GET /api/v1/tags/?lang=ru`  ·  `GET /api/v1/tags/{slug}/?lang=ru`
`GET /api/v1/categories/…`  ·  ➕ `GET /api/v1/studios/…`  (та же форма)

Studios — ➕ новый раздел, полный аналог categories:
`GET /studios/`, `/studios/{slug}/`, `/studios/{slug}/videos/`, `/studios/{slug}/related/`,
`/studios/popular/`.

```jsonc
{
  "uuid": "…",                 // str (uuid)
  "is_category": false,        // bool
  "is_country": false, "is_body_type": false, "is_bra_size": false,
  "is_boobs_type": false, "is_hair_color": false, "is_eye_color": false, // bool
  "sort_order": 0,             // int
  "is_indexable": true,        // ➕ bool
  "videos_count": 42,          // int
  "language": "ru", "fallback_language": null,
  "name": "Имя", "slug": "imya",  // str
  "description": "…",          // str (длинный текст, переводимый)
  "faq": [{"question":"…","answer":"…"}], // ➕ {question,answer}[] (по языку)
  "aliases": ["…"],            // ✏️ str[] теперь ЛОКАЛИЗОВАН
  "seo_title": "…", "seo_description": "…", "seo_h1": "…",
  "date_modified": "2026-06-10T…Z", // ➕ str (iso)
  "preview_image": "https://…/preview.webp", // str|null
  "og_image": "https://…/og.webp"            // ➕ str|null
}
```

---

## 4. Каталог видео — фильтр по студиям

➕ Параметр `studios` (CSV translated-slug, overlap-семантика — как `categories`).

`GET /api/v1/videos/?lang=ru&studios=brazzers,vixen&page=1`

Ответ — пагинированный список `VideoCard` (форма не менялась):

```jsonc
{
  "count": 12, "next": "…|null", "previous": "…|null",
  "results": [
    {"uuid":"…","duration":600,"views_count":1200,"likes_count":80,"dislikes_count":5,
     "comments_count":12,"published_at":"…","title":"…","slug":"…","language":"ru",
     "poster":"https://…","trailer":"https://…"}
  ]
}
```

---

## 5. Поиск

➕ `GET /api/v1/search/studios/?q=brazzers&lang=ru` — пагинированный список тегов-студий
(форма как `TagSerializer` из §3).

✏️ `GET /api/v1/search/?q=…&lang=ru` — в ответ добавлена секция `studios`:

```jsonc
{
  "videos":     [ /* VideoCard[] */ ],
  "tags":       [ /* Tag[] */ ],   // ✏️ больше НЕ включает студии
  "categories": [ /* Tag[] */ ],
  "studios":    [ /* Tag[] */ ],   // ➕
  "actors":     [ /* Actor[] */ ]
}
```

✏️ `GET /api/v1/search/suggestions/?q=…&lang=ru` — `type` может быть `"studio"`:

```jsonc
[ {"type": "tag|category|studio|actor", "label": "…", "slug": "…"} ]
```

---

## 6. SEO-мета

Общая форма ответа (`/api/v1/seo/{type}/{slug}/?lang=ru`):

```jsonc
{
  "entity_type": "video",       // str
  "slug": "…", "language": "ru", "fallback_language": null, // str / str|null
  "canonical": "https://front/…",  // str (url)
  "robots": "index,follow",        // str ("index,follow"|"noindex,follow")
  "alternates": {"ru": "https://front/…", "en": "…"}, // {lang:url}
  "meta": {
    "title": "…", "description": "…", "h1": "…",
    "image": "https://…",         // ✏️ для tag/category — теперь og_image (фолбэк preview)
    "open_graph": {"title":"…","description":"…","image":"…","type":"website"},
    "twitter": {"card":"summary_large_image","title":"…","description":"…","image":"…"}
  },
  "json_ld": { /* см. ниже по типам */ }
}
```

### `/seo/video/{slug}/` — `json_ld` (VideoObject)
```jsonc
{
  "@context": "https://schema.org", "@type": "VideoObject",
  "name": "…", "description": "…",
  "thumbnailUrl": ["https://…/poster.webp", "https://…/poster_1x1.webp"], // ✏️ теперь МАССИВ
  "uploadDate": "…",                       // str|null
  "dateModified": "…",                     // ➕ str (iso)
  "url": "https://front/video/…",
  "aggregateRating": {"@type":"AggregateRating","ratingValue":4.2,"ratingCount":85,
                      "bestRating":5,"worstRating":1}, // ➕ есть при голосах ≥5
  "productionCompany": [{"@type":"Organization","name":"Acme Studio"}] // ➕ из студий видео
}
```
✏️ Если у видео есть `faq`, `json_ld` = `{"@context", "@graph": [VideoObject, FAQPage]}`.

### `/seo/actor/{slug}/` — `json_ld` (Person)
```jsonc
{
  "@context": "https://schema.org", "@type": "Person",
  "name": "…", "description": "…", "url": "…",
  "dateModified": "…",                     // ➕
  "birthPlace": "Прага, Чехия",           // ➕ при наличии
  "birthDate": "1990-05-01",               // ➕ при наличии
  "nationality": "Чехия",                 // ➕ из country актёра
  "worksFor": [{"@type":"Organization","name":"Acme Studio"}], // ➕ из студий видео актёра
  "sameAs": ["https://www.wikidata.org/wiki/Q42","https://instagram.com/x"], // ➕
  "aggregateRating": {"@type":"AggregateRating","ratingValue":4.3,"ratingCount":120,
                      "bestRating":5,"worstRating":1} // ➕
}
```

### `/seo/tag/{slug}/`, `/seo/category/{slug}/`
- ➕ `json_ld.dateModified`; ✏️ `meta.image` = og_image.
- ✏️ при `faq` — `json_ld` = `@graph [CollectionPage, FAQPage]`.

### ➕ `/seo/studio/{slug}/`
Та же форма, что tag/category (`@type: CollectionPage`).

---

## 7. Sitemaps
- ✏️ `GET /sitemap-videos.xml` — namespace `<video:video>` (thumbnail_loc, title, player_loc=
  `/embed/<slug>`, duration, publication_date, family_friendly=no, view_count, tag, rating).
- ➕ `GET /sitemap-images.xml` — `<image:image>` (постеры+скрины видео, фото актёров, локализованный
  `<image:title>`); добавлен в `sitemap.xml`.
- Студии попадают в `sitemap-tags.xml` с URL `/studio/<slug>`.
- В sitemap/SEO попадают tag/actor только при `videos_count >= 3` (`SEO_MIN_INDEXABLE_VIDEOS`) и
  `is_indexable=true`.

---

## 8. Запись (admin / uploader) — ⚠️ изменения контракта

### `POST|PATCH /api/v1/admin/videos/`
```jsonc
{
  "external_id": "src-1",
  "video_storage_id": 1, "image_storage_id": 2,
  "tags": [10, 11],          // int[] (pk)
  "categories": [20],        // int[] (pk)
  "studios": [30],           // ➕ int[] (pk тегов-студий)
  "actors": [40],            // int[]
  "translations": [
    {"language":"ru","title":"…","slug":"…","description":"…",
     "faq":[{"question":"…","answer":"…"}], // ➕ по языку
     "seo_title":"…","seo_description":"…","seo_h1":"…"}
  ]
}
```

### `POST|PATCH /api/v1/admin/tags/`
```jsonc
{
  "external_id": "t-1",
  "is_category": false, "is_active": true,
  "is_indexable": true,            // ➕ bool
  "sort_order": 0,
  "image_storage_id": 2,
  "preview_image_path": "tag/x/preview.webp",
  "og_image_path": "tag/x/og.webp", // ➕ str
  "translations": [
    {"language":"ru","name":"…","slug":"…","description":"…",
     "faq":[{"question":"…","answer":"…"}], // ➕
     "aliases":["…","…"],                    // ⚠️ ПЕРЕЕХАЛ сюда (был на верхнем уровне)
     "seo_title":"…","seo_description":"…","seo_h1":"…"}
  ]
}
```
Студия заводится тем же эндпоинтом с `is_studio: true` (или `?kind=studio` при листинге).

### `POST|PATCH /api/v1/admin/actors/`
```jsonc
{
  "external_id": "a-1", "gender": "woman",
  "birth_date": "1990-05-01",
  "birth_place": "Прага",          // ➕
  "career_start_year": 2015,        // ➕
  "career_end_year": 2021,          // ➕
  "height": 170, "weight": 55,
  "wikidata_id": "Q42",             // ➕
  "external_links": ["https://…"],  // ➕ url[]
  "is_indexable": true,             // ➕
  "image_storage_id": 2,
  "photo_path": "actor/1/photo.webp", "cover_path": "…",
  "og_image_path": "actor/1/og.webp", // ➕
  "country_id": 5, "hair_color_id": 7, // int|null (pk тега-атрибута)
  "translations": [
    {"language":"ru","name":"…","slug":"…","bio":"…","short_bio":"…",
     "aliases":["…"],                 // ⚠️ ПЕРЕЕХАЛ сюда (был на верхнем уровне)
     "seo_title":"…","seo_description":"…"}
  ]
}
```
⚠️ Поле `studio` (был CharField) удалено — студии назначаются на видео, у актёра выводятся
производно (см. `studios` в §2).

---

## 9. Filter-subscriptions — студии

`GET|POST|PATCH /api/v1/me/filter-subscriptions/`

➕ Поле `studios` (CSV translated-slug, как `categories`) в теле и ответе подписки; лента
`/me/feed/` и `/me/feed/unread-count/` учитывают его автоматически.

```jsonc
{
  "uuid": "…",                 // str (uuid, ответ)
  "name": "Любимое",          // str
  "is_active": true,           // bool
  "sort_order": 0,             // int
  "include_tags": "tag1,tag2", // str (CSV slug)
  "exclude_tags": "",          // str
  "categories": "cat1",        // str
  "studios": "brazzers,vixen", // ➕ str (CSV slug)
  "actors": "anna",            // str
  "q": "",                     // str
  "duration_min": null, "duration_max": null, // int|null
  "actor_country": "", "actor_body_type": "", "actor_bra_size": "",
  "actor_boobs_type": "", "actor_hair_color": "", "actor_eye_color": "", // str
  "created_at": "…", "updated_at": "…" // str (iso, ответ)
}
```

# ТЗ — Модуль «Коллекции» для загрузчика (Collections Admin)

> Дополнение к `docs/UPLOADER_SPEC.md`. Описывает работу staff-загрузчика с **коллекциями**
> (`SeoCollection`, `apps/seo`): чтение/поиск, создание, редактирование, управление составом
> (фильтры по тегам/актёрам, закреплённые видео, видео-обложка) и загрузку изображений
> (обложка + OG). Переиспользует инфраструктуру основного загрузчика: JWT-аутентификацию (§5),
> выбор storage-серверов (§3.1, §7.7) и заливку файлов на сторадж (§10).
>
> Все эндпоинты ниже **реализованы и работают** (`/api/v1/admin/collections/…`, `apps/seo/api/v1`).
> Контракт совпадает по паттерну с `/admin/actors/` / `/admin/tags/` (`UPLOADER_SPEC §12`), чтобы
> переиспользовать клиентский код. Удаление коллекций в API не предусмотрено (только Django Admin —
> чтобы не рвать M2M-связи).

---

## 1. Назначение и контекст

Коллекция (`SeoCollection`) — редакционная посадочная страница, которая агрегирует видео по правилам
и имеет собственные мультиязычные SEO-мета. Состав витрины строится так
(`apps/seo/selectors/collections.py`):

1. сначала **закреплённые** видео (`pinned_videos`), первыми;
2. затем видео под **include**-фильтрами (`include_tags` ∪ `include_actors`) минус **exclude**-фильтры
   (`exclude_tags`, `exclude_actors`); закреплённые из exclude не выкидываются;
3. остальные сортируются по `sort_mode` (`newest | popular | trending | most_liked`).

Пользователь — **оператор-наполнитель (staff)**. Типовые операции: найти/просмотреть коллекцию →
создать → задать переводы и правила состава → загрузить обложку → опубликовать (`is_active=true`).
Отдельного pipeline статусов (как у видео) у коллекций нет — видимостью управляет `is_active`.

Как и везде: **бэкенд не проксирует файлы**. Изображения коллекции загрузчик заливает напрямую на
image-сторадж, а в API передаёт только `image_storage_id` + относительные пути (ADR-29).

---

## 2. Модель коллекции (поля)

Источник: `apps/seo/models.py`.

### 2.1 Поля коллекции (не переводимые)

| Поле | Тип | Назначение | Запись |
|---|---|---|---|
| `id` | int (pk) | внутренний id, **адресация admin-эндпоинтов** | read-only |
| `uuid` | UUID | публичный идентификатор | read-only |
| `is_active` | bool | видимость в публичном API (аналог «опубликовано») | да |
| `is_indexable` | bool | SEO-индексируемость (`noindex` при `false`) | да |
| `published_at` | datetime\|null | дата публикации | да |
| `sort_order` | int (≥0) | порядок в списке коллекций | да |
| `sort_mode` | enum | порядок видео внутри: `newest/popular/trending/most_liked` | да |
| `image_storage` | FK StorageServer(type=image) | где лежат картинки | да (`image_storage_id`) |
| `cover_image_path` | str(500) | относит. путь обложки на сторадже | да |
| `og_image_path` | str(500) | относит. путь OG-картинки | да |
| `cover_video` | FK Video (SET_NULL) | видео-обложка (постер берётся из него) | да (`cover_video_id`) |
| `canonical_url` | url | SEO canonical | да |
| `meta_robots` | str(50) | SEO robots | да |
| `priority` | float (0..1) | приоритет sitemap (default 0.5) | да |
| `changefreq` | enum | частота sitemap (default `weekly`) | да |
| `include_tags` | M2M Tag | включить видео с этими тегами | да (список id) |
| `exclude_tags` | M2M Tag | исключить видео с этими тегами | да (список id) |
| `include_actors` | M2M Actor | включить видео с этими актёрами | да (список id) |
| `exclude_actors` | M2M Actor | исключить видео с этими актёрами | да (список id) |
| `pinned_videos` | M2M Video | закреплённые видео (всегда первыми) | да (список id) |

### 2.2 Поля перевода (`SeoCollectionTranslation`, на каждый язык)

| Поле | Тип | Обяз. | Назначение |
|---|---|---|---|
| `language` | str(10) | да | код языка (`ru`, `en`, …) |
| `title` | str(255) | да | название коллекции |
| `slug` | slug(255) | да | URL; **уникален в паре `(language, slug)`** глобально |
| `h1` | str(255) | нет | H1 страницы |
| `seo_title` | str(255) | нет | meta title |
| `seo_description` | text | нет | meta description |
| `short_description` | text | нет | тизер для карточки списка |
| `content` | text | нет | редакционный текст страницы |

Ограничения: `(collection, language)` — один перевод на язык; `(language, slug)` — slug уникален в
пределах языка по всем коллекциям (конфликт → `400`).

---

## 3. Аутентификация и общие правила

Как в `UPLOADER_SPEC §5`:

- `POST /api/v1/auth/login/ {username,password}` → `{access, refresh}`; далее `Authorization: Bearer <access>`.
- Все `/api/v1/admin/collections/…` — `IsAdminUser` (только staff). Аноним → `401`; не-staff → `403`.
- `401` → refresh-flow; `429` → учитывать `Retry-After`.
- Пагинация списка — LimitOffset (`?limit=&offset=`, default 50, max 200);
  ответ `{count, next, previous, results:[…]}`.
- Ошибки — стандартный DRF: `{"detail": "..."}` (404/permission) либо `{"<поле>": ["..."]}` (валидация, 400).
- Тело запросов — `application/json` (рекомендуется) либо `multipart/form-data` (тогда вложенные
  `translations` и списки id передавать **JSON-строкой**).

---

## 4. Чтение (поиск/просмотр)

### 4.1 Список
`GET /api/v1/admin/collections/?q=<поиск>&lang=ru&is_active=true|false&missing_language=<lang>&missing_translations=true`

- `q` — поиск по `title`/`slug` переводов (icontains).
- `lang` — на каком языке отдавать «плоские» `title`/`slug` (fallback на `DEFAULT_LANGUAGE`).
- `is_active=true|false` — фильтр по видимости (без параметра — **все, включая скрытые**).
- `missing_language=<lang>` — у коллекции нет перевода на этот язык; `missing_translations=true` —
  не на всех `SUPPORTED_LANGUAGES` (для дозаполнения).

Каждый элемент `results[]` — полный объект (см. §4.2).

### 4.2 Одна коллекция
`GET /api/v1/admin/collections/{id}/` →

```json
{
  "id": 42,
  "uuid": "…",
  "is_active": true,
  "is_indexable": true,
  "published_at": "2026-06-28T10:00:00Z",
  "sort_order": 0,
  "sort_mode": "newest",
  "canonical_url": "",
  "meta_robots": "",
  "priority": 0.5,
  "changefreq": "weekly",
  "image_storage_id": 3,
  "cover_image_path": "collection/42/cover.webp",
  "og_image_path": "collection/42/og.webp",
  "cover_video_id": 123,
  "include_tags": [1, 2], "exclude_tags": [],
  "include_actors": [10], "exclude_actors": [],
  "pinned_videos": [123, 124],
  "created_at": "…", "updated_at": "…",
  "title": "Лучшее",
  "slug": "luchshee",
  "translations": [
    {"language":"ru","title":"Лучшее","slug":"luchshee","h1":"","seo_title":"","seo_description":"","short_description":"","content":""},
    {"language":"en","title":"Best","slug":"best","h1":"","seo_title":"","seo_description":"","short_description":"","content":""}
  ],
  "missing_languages": ["de"],
  "cover_image": "https://img-01.example.com/collection/42/cover.webp",
  "og_image": "https://img-01.example.com/collection/42/og.webp",
  "cover_poster": { "url": "https://…/poster.webp", "width": 1280, "height": 720 }
}
```

- M2M (`include_tags`/`…`/`pinned_videos`) — **списки целочисленных id** (pk); те же, что отправляются
  при записи и приходят из `/admin/tags|actors/` и `/admin/videos/`.
- `title`/`slug` — выбранный перевод по `lang` (с fallback); полный набор — в `translations[]`.
- `cover_image`/`og_image`/`cover_poster` — собранные публичные URL (read-only, для превью). На запись
  идут `image_storage_id` + `*_path` (и `cover_video_id`). `cover_poster` = `null`, если у видео-обложки
  ещё нет постера.

---

## 5. Создание

`POST /api/v1/admin/collections/` — присылать только нужное (остальное — дефолты):

```json
{
  "is_active": false,
  "is_indexable": true,
  "sort_mode": "newest",
  "sort_order": 0,
  "include_tags": [1, 2],
  "include_actors": [10],
  "exclude_tags": [],
  "exclude_actors": [],
  "pinned_videos": [123, 124],
  "cover_video_id": 123,
  "translations": [
    {"language":"ru","title":"Лучшее за месяц","slug":"luchshee-za-mesyac","short_description":"…"},
    {"language":"en","title":"Best of the month","slug":"best-of-the-month"}
  ]
}
```

- Обязательно: **≥1 перевод**, в каждом — `language`, `title`, `slug` (иначе `400`, ключ `translations`).
- Изображения на этом шаге можно **не указывать** (их кладут после — для пути нужен `id`, см. §6.2).
- Ответ `201` — полный объект (§4.2) с присвоенным `id`.
- Ошибки `400`: конфликт `(language, slug)`; несуществующий pk в M2M/FK; `image_storage_id`, указывающий
  на сервер **не** `type=image`.

> **Идемпотентности по `external_id` нет** (коллекции — ручной контент, не каталожный импорт):
> повторный `POST` создаёт новую запись. Дозаполнение/правка — только через `PATCH {id}` (§6).

---

## 6. Редактирование и загрузка обложки

### 6.1 Частичное обновление
`PATCH /api/v1/admin/collections/{id}/` — слать только изменённые поля:

- **Скаляры/FK** (`is_active`, `sort_mode`, `published_at`, `image_storage_id`, `*_path`,
  `cover_video_id`, …) — перезаписываются.
- **Переводы** — upsert по языку (`update_or_create`). Не присланный перевод не трогается
  (удаление перевода — в Django Admin).
- **M2M-списки** — переданный список **полностью заменяет** текущий набор (`set`). Чтобы очистить —
  прислать `[]`. Не присланное M2M-поле не меняется.

### 6.2 Пайплайн обложки/OG (ADR-29)
Изображения лежат на image-сторадже; бэкенд хранит `image_storage_id` + путь и собирает URL на чтение
(`build_storage_url`). Последовательность:

1. **Создать коллекцию** (`POST`, §5) → получить `id` (нужен для пути — аналог `storage_path` у видео).
2. **Выбрать image-сервер:** `GET /api/v1/admin/storage-servers/?type=image` → взять `id`, `backend`,
   `upload_host/upload_port/upload_path`, `public_base_url` (креды — из локального конфига, `UPLOADER_SPEC §4`).
3. **Подготовить картинки** локально (Pillow → `webp`): обложка и OG (рекомендуется 1200×630 для OG).
4. **Залить на сторадж** по `backend` (sftp/rsync/s3/minio/local — `UPLOADER_SPEC §10`), по соглашению:
   - обложка → `collection/<id>/cover.webp`
   - OG → `collection/<id>/og.webp`
   (sftp создаёт каталог `mkdir -p`; nginx раздаёт любой путь под корнем — отдельная настройка не нужна).
5. **Записать пути:** `PATCH /api/v1/admin/collections/{id}/`
   ```json
   { "image_storage_id": 3, "cover_image_path": "collection/42/cover.webp", "og_image_path": "collection/42/og.webp" }
   ```
6. Проверить превью: `cover_image`/`og_image` в ответе должны стать абсолютными URL.

> Учёт места (`reserve_space`) для картинок не ведётся (как у тегов/актёров). Форматы — `webp`.

### 6.3 Видео-обложка и состав
- `cover_video_id` — pk видео (из `/admin/videos/` или поиска). Постер коллекции тогда берётся из этого
  видео (`cover_poster`); удаление видео коллекцию не ломает (`SET_NULL`).
- `pinned_videos`/`include_*`/`exclude_*` — списки pk. Кандидатов искать через `/admin/videos/?q=` и
  `/admin/tags|actors/?q=`.

---

## 7. Сценарий в загрузчике (мастер)

1. **Список/поиск** (`GET /admin/collections/?q=`), кнопка «Создать».
2. **Переводы** (вкладки языков, `ru` обязателен): `title`, `slug` (автоген из title, правится),
   `short_description`, свёрнутый SEO-блок (`h1`, `seo_title`, `seo_description`, `content`).
3. **Состав:** мультиселекты include/exclude тегов и актёров (поиск через `/admin/tags|actors/`),
   `pinned_videos` (поиск через `/admin/videos/`), `cover_video`, `sort_mode`.
4. **Параметры:** `is_active`, `is_indexable`, `sort_order`, `published_at`, sitemap (`priority`,
   `changefreq`), `canonical_url`, `meta_robots`.
5. **Сохранить черновик** (`POST`, `is_active=false`) → получить `id`.
6. **Обложка/OG:** выбрать image-сервер, подготовить webp, залить в `collection/<id>/…`,
   `PATCH` с путями (§6.2); показать превью.
7. **Опубликовать:** `PATCH {id} {is_active:true}` (+ `published_at`).
8. Дальнейшая правка — `PATCH` по `id`.

---

## 8. Чек-лист соответствия

- [ ] Staff-логин + Bearer; обработка 401/403/429; LimitOffset-пагинация и DRF-ошибки.
- [ ] Список/поиск (`q`, `lang`, `is_active`, `missing_*`) и detail по `id`.
- [ ] Создание с ≥1 переводом; `(language, slug)`-конфликт → 400; `image_storage_id` только `type=image`.
- [ ] `PATCH`: скаляры/FK, upsert переводов по языку, замена M2M через `set` (очистка — `[]`).
- [ ] include/exclude теги/актёры, `pinned_videos`, `cover_video` — по целочисленным id.
- [ ] Обложка/OG: image-сервер → заливка `collection/<id>/{cover,og}.webp` → `PATCH` путей →
      превью по собранному URL (ADR-29, без `reserve_space`).
- [ ] DELETE не используется (удаление — Django Admin; API отвечает `405`).

# ТЗ — Десктоп-программа подготовки и загрузки видео (Content Uploader)

> GUI-приложение под **Windows**, которое локально кодирует видео (ffmpeg из PATH), готовит трейлер, HLS-плейлист,
> скриншоты и обложку, заливает файлы на выбранный storage-сервер и регистрирует видео на сайте через **Content
> API** бэкенда. Документ «подбит» под реальные возможности бэкенда (см. `idea.md §16.11`, `storage.md §2,§7–§9`,
> `docs/FRONTEND_SPEC.md`). Раздел §12 — обязательные доработки бэкенда, без которых часть функций (добавление
> тегов/актёров из программы) невозможна.

---

## 1. Назначение и контекст

Программой пользуется **оператор-наполнитель (staff)**. Один прогон = «мастер» подготовки одного видео:
выбор файла → выбор разрешений → метаданные (+переводы) → теги/категории/актёры (выбор и добавление новых) →
выбор сервера → локальная подготовка файлов (ffmpeg) → выбор обложки → загрузка на сервер → регистрация на сайте.

Бэкенд **не проксирует файлы**: программа сама заливает их на storage-сервер (sftp/rsync/s3/minio/nginx),
а в API передаёт только метаданные. Бэкенд резервирует место, хранит учёт и собирает публичные URL.

**Публикация (`is_publish`) программой не выполняется** — это делает админ в Django Admin при `status=ready`
(§16.11). Программа доводит видео до `status=ready`.

---

## 2. Технологический стек (рекомендация)

- **Язык/GUI:** Python 3.12+ + **PySide6 (Qt)** — нативный вид под Windows, удобные воркеры/треды для долгих
  операций (ffmpeg/upload), простой запуск subprocess, упаковка через **PyInstaller** в `.exe`.
  *Альтернативы:* .NET 8 + WPF (максимально нативно), Electron + Node (если важен веб-стек). Дальше примеры на Python.
- **ffmpeg/ffprobe:** вызов из терминала (`subprocess`), бинарники в `PATH` (дано).
- **HTTP:** `httpx`/`requests` (JWT bearer).
- **Загрузка:** `paramiko` (SFTP), системный `rsync.exe`/`scp` (rsync), `boto3` (S3), `minio` (MinIO).
- **Изображения:** `Pillow` (конвертация/ресайз обложки и скриншотов в webp).
- **Конфиг/секреты:** локальный зашифрованный файл (Windows DPAPI / `keyring`).

---

## 3. Предусловия со стороны бэкенда

### 3.1 Готово и используется как есть
- `POST /api/v1/auth/login/` — staff-логин (JWT bearer + refresh-rotation). Permission `IsAdminUser`.
- `GET /api/v1/admin/storage-servers/?type=video|image` — список серверов для выбора.
- `POST /api/v1/admin/videos/` — создание записи, резерв места, upload-инструкции (идемпотентно по `external_id`).
- `POST /api/v1/admin/videos/{id}/complete-upload/` — регистрация renditions/assets, проверка обязательных файлов.
- `POST /api/v1/admin/videos/{id}/verify-files/` — повторная проверка.
- Вложенные `translations` в создании видео — поддержаны.
- Передача `tags`/`categories`/`actors` — **по целочисленным id** (pk).

### 3.2 Admin-эндпоинты тегов/актёров — **РЕАЛИЗОВАНО (STAGE-16)**
Программе нужно **выбирать и добавлять** теги/категории/актёров и получать их **целочисленные id** (которые
ожидает `POST /admin/videos/`). Публичные `/tags/`,`/actors/` отдают только `uuid` (anti-leak) и read-only,
поэтому добавлены staff-эндпоинты (по образцу `/admin/storage-servers/`), см. готовый контракт в §12:
`GET/POST /admin/tags/` (фильтр `is_category`), `GET/PATCH /admin/tags/{id}/`,
`GET/POST /admin/actors/` (multipart с фото), `GET/PATCH /admin/actors/{id}/`. Все — `IsAdminUser`, отдают
целочисленный `id`, upsert по `external_id`, вложенные переводы. DELETE не предусмотрен (удаление — в Django Admin).

---

## 4. Конфигурация программы

Хранится локально (зашифровано):
- **API:** `base_url` (`https://api.example.com/api/v1/`), staff `username`/`password` (или только username +
  ввод пароля при старте).
- **Локальный режим (dev, STAGE-17):** если у сервера `backend=local`, креды не нужны — файлы просто
  копируются в `upload_path` (`D:/Content`). Backend заводится командой `manage.py seed_local_storage
  --path D:/Content` и раздаётся в DEBUG по `/local-storage/<slug>/<path>`. См. §10.
- **Учётные данные серверов загрузки** (по `server_id`/`slug`): протокол (sftp/rsync/s3/minio/nginx),
  `username`, ключ/пароль/`secret_key`, для S3 — `access_key`/`bucket`/`endpoint`/`region`.
  > Почему локально: `GET /admin/storage-servers/` и upload-инструкции из `POST /admin/videos/` отдают
  > `upload_host`/`upload_port`/`upload_path`/`backend`/`public_base_url`, но **не отдают секреты загрузки**
  > (по безопасности). Соответствие «server_id → креды» оператор настраивает один раз в программе.
- **Пресеты кодирования** — фиксированные 1080p/720p/480p с заданными битрейтами (§7.3), число скриншотов,
  рабочая папка (temp).
- **Параллелизм** — `max_concurrent_encodes` (одновременных ffmpeg-процессов в пуле), по умолчанию `3`, **максимум 10**
  (настраивается ползунком/полем). Опц. `ffmpeg_threads` на процесс (по умолчанию `0` = авто).
- **Трейлер** (§8.4, всё настраивается): режим позиций — `percent` (список процентов таймлайна, по умолчанию
  `[10, 25, 50, 75, 90]`) **или** `even` (равномерно: `trailer_count`, `offset_start_pct`, `offset_end_pct`);
  `segment_seconds` (длина одного сегмента, по умолчанию `5`).
- **Водяной знак** (§8.7, опционально): путь к PNG, угол (`top-left|top-right|bottom-left|bottom-right`),
  отступы `offset_x`/`offset_y` (px), масштаб `scale_pct` (% от ширины кадра, опц.), `opacity` (0..1).

---

## 5. Аутентификация
- При старте: `POST /auth/login/ {username,password}` → `{access, refresh}`. Хранить в памяти.
- Все admin-вызовы: `Authorization: Bearer <access>`.
- `401` → `POST /auth/refresh/ {refresh}` (rotation, сохранить новую пару); при неуспехе — снова логин.
- `403` на `/admin/*` — аккаунт не staff: показать ошибку «нет прав».

---

## 6. Основной сценарий (мастер, по шагам)

1. **Файл** — выбрать видео; `ffprobe` → длительность, разрешение, fps, кодеки, битрейт, аудио.
2. **Разрешения** — отметить рендишены (≤ высоты источника, без апскейла); видны опции кодека и **оценка размера**
   каждого файла и **суммарный вес**.
3. **Метаданные** — название/описание + **переводы** (вкладки `ru`/`en`…); slug автогенерируется, правится.
4. **Таксономия** — выбрать теги, категории, актёров (мультиселект с поиском); кнопки «＋ добавить» (новые окна).
5. **Серверы** — выбрать `video_storage` (обязательно) и `image_storage` (опц.); видно свободное место/здоровье.
6. **Подготовка** — ffmpeg: рендишены, HLS, трейлер, скриншоты; прогресс по этапам.
7. **Обложка** — выбрать из скриншотов / захватить произвольный кадр / загрузить свою картинку → `poster.webp`.
8. **Регистрация+загрузка** — `POST /admin/videos/` → upload-инструкции; залить файлы на сервер(а);
   `complete-upload/` → `verify-files/`. Показать итог (`status=ready`).
9. Видео уходит на публикацию (через Django Admin) — программа сообщает «готово к публикации».

Шаги 1–7 можно проходить нелинейно; финальная кнопка «Загрузить и опубликовать запись» активна, когда все
обязательные данные заполнены и файлы подготовлены.

---

## 7. Экраны и окна

### 7.1 Окно входа / настроек
Поля API/credentials (§4), кнопка «Проверить подключение» (login + `GET /admin/storage-servers/`).

### 7.2 Главное окно (выбор источника)
- Drag-and-drop / «Выбрать файл».
- Панель «Источник»: путь, контейнер, длительность (мм:сс), `WxH`, fps, видео-кодек/битрейт, аудио-кодек/каналы/битрейт
  (всё из `ffprobe -show_format -show_streams -of json`).
- Превью первого кадра.

### 7.3 Панель рендишенов + опции кодирования + оценка размера
**Фиксированный набор разрешений 1080p / 720p / 480p** (чекбоксы; по умолчанию все доступные при
`height ≤ source_height` — без апскейла). Битрейты подобраны под небольшой сайт с упором на мобильный просмотр
(не студийное качество). Целевой профиль — H.264 (`libx264`, `high`, `yuv420p`), AAC, `+faststart`.

| ✓ | Файл | Высота | Видео битрейт (target) | maxrate / bufsize | Аудио | ≈ размер/мин |
|---|---|---|---|---|---|---|
| ☑ | 1080.mp4 | 1080 | **3000 kbps** | 4500k / 6000k | 128 kbps | ~23 МБ |
| ☑ | 720.mp4 | 720 | **1800 kbps** | 2700k / 3600k | 128 kbps | ~14 МБ |
| ☑ | 480.mp4 | 480 | **900 kbps** | 1400k / 1800k | 96 kbps | ~7.5 МБ |

- Битрейты — значения по умолчанию, редактируются в настройках пресетов (§4). Кодирование — по целевому битрейту
  (ABR: `-b:v` + `-maxrate`/`-bufsize`) ради предсказуемого веса; опц. режим CRF (`-crf` + `-maxrate` как потолок).
- Глобальные опции: `preset` (`veryfast…slow`, по умолч. `medium`), частота ключевых кадров `-g` (согласована с
  HLS-сегментом), опц. `libx265` (тогда битрейты можно снизить ~на 30–40%).
- **Параллелизм:** рендишены/сегменты трейлера/скриншоты кодируются пулом до `max_concurrent_encodes` процессов
  (по умолч. 3, макс. 10 — §4). При 3 включённых рендишенах они идут одновременно (если позволяет пул/CPU).
- **Обязательные файлы бэкенда** (`storage.md §9.3`): `720.mp4`, `480.mp4`, `playlist.m3u8`, `trailer.mp4`
  (1080 — опционально). Программа **не даёт снять** 720/480 (без них видео не пройдёт `verify-files`).
- **Оценка размера** (см. §9): пересчитывается при изменении набора; внизу «Итого ≈ N ГБ»
  (renditions + HLS + трейлер + скриншоты + обложка) → в `estimated_video_size_bytes` / `estimated_images_size_bytes`.

### 7.4 Метаданные + переводы
- Вкладки по языкам (`ru`, `en`, … из списка поддерживаемых; язык по умолчанию `ru` обязателен).
- На каждый язык: **Title**, **Slug** (автоген из title, транслит/slugify, правится, проверка уникальности —
  опц. через бэкенд), **Description**, плюс свёрнутый блок **SEO** (`seo_title`, `seo_description`, `seo_h1`).
- Маппинг → `translations: [{language, title, slug, description, seo_title?, seo_description?, seo_h1?}, …]` в
  `POST /admin/videos/`.

### 7.5 Окно «Добавить актёра» (отдельное, полная форма + загрузчик фото)
Поля:
- **Фото** (загрузчик, превью, кроп; → `photo`), **Обложка** (`cover_image`) — опц.
- `gender` (woman/man/unknown), `birth_date`, `height`, `weight`, `aliases` (теги-чипы).
- **Атрибуты** (FK на теги, выбор из существующих тегов): `country`, `body_type`, `bra_size`, `boobs_type`,
  `hair_color`, `eye_color`.
- **Переводы** (вкладки языков): `name`, `slug`, `bio`, `short_bio`, `seo_title`, `seo_description`.
- Кнопка «Сохранить» → `POST /admin/actors/` (multipart; см. §12.3) → возвращается `{id, …}`, новый актёр
  добавляется в мультиселект главного окна и сразу выбран.

### 7.6 Добавление тега / категории (инлайн-диалог + переводы)
- Поля: `is_category` (переключатель тег/категория), `aliases`, `preview_image` (опц.), и **переводы**
  (`name`, `slug`, `description`, `seo_*`) по языкам.
- «Сохранить» → `POST /admin/tags/` → `{id, …}`, добавляется в список и выбирается.

### 7.7 Выбор серверов
- Списки из `GET /admin/storage-servers/?type=video` и `?type=image`. Для каждого — `name`, `priority`,
  `health_status`, свободно (`capacity_limit_gb − used − reserved`), бейдж `is_writable` (невыбираемые помечены).
- `video_storage` обязателен; `image_storage` опц. (если не выбран — картинки лягут на video-сервер).

### 7.8 Выбор обложки (3 источника)
1. **Из скриншотов** — галерея сгенерированных `screens/*.webp`, клик = выбор.
2. **Произвольный кадр** — слайдер по таймлайну + «Захватить кадр» (ffmpeg seek + extract, см. §8.6).
3. **Своя картинка** — загрузить файл (Pillow → ресайз/обрезка под формат постера → webp).
Результат → `poster.webp` (asset `kind=poster`, помечается основным). Превью выбранной обложки крупно.

### 7.9 Прогресс
- Этапы с прогресс-барами: Кодирование (по рендишенам, парсинг `ffmpeg -progress`), HLS, Трейлер, Скриншоты,
  Загрузка (по файлам, % и скорость), Регистрация (create→upload→complete→verify).
- Лог операций; кнопки «Отмена» (с откатом — см. §13), «Повторить» при сбоях.
- Итог: `status` от бэкенда (`ready` / `upload_failed` + `missing_files`).

---

## 8. Локальный ffmpeg-пайплайн

Рабочая структура (`temp/<external_id>/`), имена строго под бэкенд:
```
720.mp4 480.mp4 [1080.mp4] trailer.mp4 playlist.m3u8 seg_000.ts seg_001.ts …
screens/1.webp screens/2.webp … poster.webp
```
Все этапы кодирования запускаются через **пул процессов** до `max_concurrent_encodes` (§4, по умолч. 3, макс. 10):
рендишены, сегменты трейлера и скриншоты ставятся в очередь и выполняются параллельно с учётом лимита.
Прогресс каждого процесса — из `-progress pipe:1 -nostats`.

### 8.1 Probe
`ffprobe -v quiet -print_format json -show_format -show_streams "<input>"` → длительность (`format.duration`),
видео-поток (`width/height/avg_frame_rate/bit_rate/codec_name`), аудио.

### 8.2 Рендишены (mp4, H.264/AAC, ABR + опц. водяной знак)
Битрейты по высоте (§7.3): 1080→3000k, 720→1800k, 480→900k (аудио 128k/128k/96k). Шаблон команды для высоты `H`,
целевого битрейта `VB`, maxrate `MR`, bufsize `BS`, аудио `AB`:
```
ffmpeg -y -i "<input>" [-i "<watermark.png>"] <FILTER> \
  -c:v libx264 -preset <preset> -b:v <VB> -maxrate <MR> -bufsize <BS> \
  -profile:v high -pix_fmt yuv420p -g <keyint> \
  -c:a aac -b:a <AB> -movflags +faststart -threads <ffmpeg_threads> "<H>.mp4"
```
- Без водяного знака: `<FILTER>` = `-vf "scale=-2:<H>"`.
- С водяным знаком (§8.7): `<FILTER>` = `-filter_complex "<WM_CHAIN>"` (scale источника + overlay PNG).
- `-threads <ffmpeg_threads>` (§4; `0` = авто). Несколько рендишенов идут параллельно через пул (§8 intro).
- `-g`(keyint) согласовать с длиной HLS-сегмента.

### 8.3 HLS (playlist.m3u8 + сегменты)
Сегментировать (обычно из 720p):
```
ffmpeg -y -i "720.mp4" -c copy -f hls -hls_time 6 -hls_playlist_type vod \
  -hls_segment_filename "seg_%03d.ts" "playlist.m3u8"
```
(Опц. multi-variant master playlist по нескольким рендишенам.) Все `.ts` + `playlist.m3u8` грузятся на video-сервер.

### 8.4 Трейлер (trailer.mp4) — нарезка из нескольких сегментов
Трейлер собирается из **N коротких сегментов**, равномерно распределённых по таймлайну, и склеивается в один файл.
Всё настраивается (§4):

**Позиции сегментов** (старт каждого, сек) — два режима:
- `percent` (по умолчанию): список процентов `P[]` = `[10, 25, 50, 75, 90]` → `start_i = duration * P_i / 100`.
- `even` (равномерно по шагу): для `N = trailer_count`, отступов `offset_start_pct`/`offset_end_pct`:
  `span = duration*(1 - offset_start_pct/100 - offset_end_pct/100)`, `step = span / (N-1)` (при N=1 — центр),
  `start_i = duration*offset_start_pct/100 + step*i`, `i = 0..N-1`. «Шаг» = `step`.
- Длина каждого сегмента — `segment_seconds` (по умолч. `5`). Защита краёв: `start_i` зажимать так, чтобы
  `start_i + segment_seconds ≤ duration`.

**Шаг 1 — извлечь сегменты** (каждый перекодируется в единый формат для безопасной склейки; водяной знак — если включён):
```
ffmpeg -y -ss <start_i> -i "<input>" -t <segment_seconds> [-i "<watermark.png>"] <FILTER:720> \
  -c:v libx264 -preset veryfast -b:v 1800k -maxrate 2700k -bufsize 3600k \
  -profile:v high -pix_fmt yuv420p -c:a aac -b:a 128k -movflags +faststart \
  -threads <ffmpeg_threads> "seg_trailer_<i>.mp4"
```
(`<FILTER:720>` — как в §8.2 для высоты 720; сегменты тоже идут через пул процессов.)

**Шаг 2 — склейка** (concat demuxer, без перекодирования — параметры сегментов идентичны):
```
# list.txt:  file 'seg_trailer_0.mp4'  / file 'seg_trailer_1.mp4' ...
ffmpeg -y -f concat -safe 0 -i list.txt -c copy "trailer.mp4"
```
В UI показывать вычисленные таймкоды сегментов (мм:сс) и итоговую длину трейлера (`N × segment_seconds`).

### 8.5 Скриншоты (screens/N.webp)
N кадров на равных интервалах (`N` из настроек):
```
ffmpeg -y -i "<input>" -vf "fps=<N>/<duration>,scale=640:-2" -vsync vfr "screens/%d.webp"
```
или поштучно `-ss <t> -frames:v 1` для точных таймштампов. `relative_path` = `screens/1.webp` …, `sort_order` по порядку.

### 8.6 Обложка (poster.webp)
- Из скриншота: копия выбранного `screens/k.webp` → `poster.webp` (ресайз под постер-формат).
- Произвольный кадр: `ffmpeg -y -ss <t> -i "<input>" -frames:v 1 -vf "scale=<W>:-2" poster_raw.png` → Pillow → webp.
- Своя картинка: Pillow open → resize/crop → `poster.webp`.
- Водяной знак на обложку **не накладывается** (постер берётся из кадра/картинки; знак — только на видео).

### 8.7 Водяной знак (PNG overlay)
Опционально (§4): PNG-картинка в один из углов с отступами; применяется к **рендишенам и трейлеру** (см. `<FILTER>`/
`<WM_CHAIN>` в §8.2/§8.4). Поскольку источник всё равно перекодируется, знак «впекается» в видео (HLS делается
`-c copy` из 720.mp4 и тоже получает знак).

`<WM_CHAIN>` (filter_complex), где вход `[0]` — видео, `[1]` — PNG:
```
[0]scale=-2:<H>[base];
[1]format=rgba,scale=<WMW>:-1,colorchannelmixer=aa=<opacity>[wm];
[base][wm]overlay=<X>:<Y>
```
- `<WMW>` — ширина знака: `scale_pct`% от ширины кадра (`scale=iw*<scale_pct>/100`) либо нативная (`scale=-1:-1` → опустить фильтр scale у `[1]`).
- `<opacity>` — `colorchannelmixer=aa=<0..1>` (1 = непрозрачный).
- Позиция `<X>:<Y>` по углу и отступам `ox`/`oy` (W/H — кадр, w/h — знак):

| Угол | X | Y |
|---|---|---|
| top-left | `ox` | `oy` |
| top-right | `W-w-ox` | `oy` |
| bottom-left | `ox` | `H-h-oy` |
| bottom-right | `W-w-ox` | `H-h-oy` |

UI: выбор PNG, превью наложения на стоп-кадре, выбор угла, поля отступов, ползунки масштаба/прозрачности.

---

## 9. Оценка размера (до кодирования)

Для рендишена: `size_bytes ≈ (video_bitrate_bps + audio_bitrate_bps) × duration_sec / 8` по целевым битрейтам
из §7.3 (1080→3000k, 720→1800k, 480→900k + аудио). В ABR-режиме это точная оценка; в CRF — приблизительная
(помечать «≈»).
- **Трейлер:** длительность = `trailer_count × segment_seconds` (§8.4), битрейт как у 720p → `(1800k+128k)×dur/8`.
- **HLS** ≈ размер исходного рендишена (720.mp4, `-c copy`). Скриншоты/постер: webp ~50–300 КБ × количество.
- **`estimated_video_size_bytes`** = Σ(renditions video-сервера) + трейлер + HLS; **`estimated_images_size_bytes`**
  = постер + скриншоты (если есть image-сервер; иначе всё в video). Эти суммы → в `POST /admin/videos/` для резерва.

---

## 10. Загрузка на сервер

Координаты берутся из ответа `POST /admin/videos/` (`storage_path`, `video_storage`/`image_storage` с
`upload_host/upload_port/upload_path/backend`). Креды — из локального конфига (§4). Целевая папка =
`<upload_path>/<storage_path>` (напр. `/srv/video/123/`). Раскладка файлов — по `expected_files` из ответа
(видео/HLS/трейлер → video-сервер; постер/скриншоты → image-сервер, либо всё на video если image не выбран).

Реализовать загрузчики по `backend`:
- **local** — *режим локального тестирования (STAGE-17):* просто `shutil.copy/move` подготовленных файлов в
  `upload_path` (напр. `D:/Content/video/{id}/...`). Креды не нужны. Структура создаётся локально; позже
  переносится на прод `rsync`-ом, на бэкенде меняется только `public_base_url`. Бэкенд раздаёт эти файлы в
  DEBUG по `GET /local-storage/<slug>/<path>` — плеер/фронт работают локально (см. §3.2, бэкенд-команда
  `manage.py seed_local_storage --path D:/Content`).
- **sftp** — paramiko (создать каталоги, залить, проверить размеры).
- **rsync** — `rsync -avz -e ssh <local>/ user@host:<path>/`.
- **s3 / minio** — boto3/minio put_object с ключами вида `<storage_path><file>`.
- **vds_nginx** — статический nginx; заливка по sftp/rsync на его путь.
Параллельная загрузка с прогрессом и ретраями; контроль контрольных сумм/размеров.

---

## 11. Интеграция с Content API (последовательность)

### 11.1 Создание записи
`POST /api/v1/admin/videos/` (Bearer):
```json
{
  "external_id": "<стабильный id источника>",
  "duration": 1850,
  "video_storage_id": 1,
  "image_storage_id": 3,
  "tags": [1,2],
  "categories": [4],
  "actors": [10,11],
  "estimated_video_size_bytes": 6000000000,
  "estimated_images_size_bytes": 1200000,
  "translations": [
    {"language":"ru","title":"…","slug":"…","description":"…"},
    {"language":"en","title":"…","slug":"…","description":"…"}
  ]
}
```
Ответ `201` (или `200` если запись с этим `external_id` уже в загрузке — идемпотентно):
```json
{ "id":123, "external_id":"…", "status":"uploading", "storage_path":"video/123/",
  "video_storage":{ "id":1,"backend":"sftp","public_base_url":"…","upload_host":"…","upload_port":22,"upload_path":"/srv/video/123/" },
  "image_storage":{ … | null },
  "expected_files":{ "video_storage":["1080.mp4","720.mp4","480.mp4","playlist.m3u8","trailer.mp4"], "image_storage":["poster.webp","screens/1.webp"] } }
```
- **`external_id`:** генерировать стабильно (например `sha1(file)` или сохранённый GUID), чтобы повтор после сбоя
  не плодил записи. `409 Conflict` — `external_id` уже доведён до `ready/published/archived` (показать «уже загружено»).
- Бэкенд зарезервировал место по `estimated_*` — поэтому суммы должны быть реалистичными.

### 11.2 Загрузка файлов
Залить подготовленные файлы по координатам из ответа (§10), строго с именами как в `expected_files`/§8.

### 11.3 Подтверждение
`POST /api/v1/admin/videos/{id}/complete-upload/`:
```json
{
  "renditions": [
    {"quality":"720","format":"mp4","filename":"720.mp4","width":1280,"height":720,"size_bytes":1400000000,"duration":1850,"bitrate":2500000},
    {"quality":"480","format":"mp4","filename":"480.mp4","width":854,"height":480,"size_bytes":700000000,"duration":1850,"bitrate":1200000}
  ],
  "assets": [
    {"kind":"playlist","filename":"playlist.m3u8","relative_path":"playlist.m3u8"},
    {"kind":"trailer","filename":"trailer.mp4","relative_path":"trailer.mp4","size_bytes":50000000},
    {"kind":"poster","filename":"poster.webp","relative_path":"poster.webp","size_bytes":120000,"width":1280,"height":720},
    {"kind":"screenshot","filename":"1.webp","relative_path":"screens/1.webp","sort_order":1,"size_bytes":90000}
  ]
}
```
Ответ: `{"id":123,"status":"ready","message":"Upload completed successfully"}` — успех;
либо `{"status":"upload_failed","missing_files":[…]}` — не хватает обязательных файлов (бэкенд сразу
освобождает резерв). Программа показывает, какие файлы недозалиты, даёт «Перезалить и повторить».
- **`format`** рендишена: `mp4` для mp4-файлов. Плейлист — **asset `kind=playlist`** (не rendition).
- `quality` — строка («1080»/«720»/…); `width/height/size_bytes/bitrate/duration` — фактические после кодирования.
- Идемпотентно: повтор при уже `ready` не списывает место дважды.

### 11.4 Проверка
`POST /api/v1/admin/videos/{id}/verify-files/` → `{id,status,files:{…:true/false},missing_files:[…]}`.
Финальный контроль перед «готово к публикации».

---

## 12. Admin API тегов/актёров — **РЕАЛИЗОВАНО (STAGE-16)**

> Staff-only (`IsAdminUser`, тот же JWT bearer), отдают целочисленный `id`, upsert по `external_id`, вложенные
> переводы; пагинация LimitOffset (`?limit=&offset=`). Адресация по pk. DELETE не предусмотрен (удаление — в
> Django Admin, чтобы не рвать M2M-связи с видео).

### 12.1 Теги/категории
- `GET /api/v1/admin/tags/?is_category=true|false&q=<поиск>&lang=ru` → список
  `{count,next,previous,results:[{ id, uuid, external_id, is_category, is_active, sort_order, videos_count,
  aliases, preview_image, name, slug, translations:[{language,name,slug,description,seo_*}] }]}` (`name`/`slug`
  — в `lang` с fallback; `q` ищет по name/slug/aliases; без `is_category` — все).
- `POST /api/v1/admin/tags/` (JSON; `multipart/form-data` если с `preview_image`):
  ```json
  { "external_id":"…", "is_category":false, "is_active":true, "sort_order":0, "aliases":["hd"],
    "translations":[{"language":"ru","name":"Тег","slug":"teg","description":"…","seo_title":"…"}] }
  ```
  → `201` (полный объект с `id`). Upsert по `external_id` (повтор → тот же `id`, переводы обновляются по языку).
  Конфликт `(language, slug)` → `400`. В multipart `translations`/`aliases` передавать JSON-строкой.
- `GET /api/v1/admin/tags/{id}/` — один тег. `PATCH /api/v1/admin/tags/{id}/` — частичное обновление
  (в т.ч. переводов по языку).

### 12.2 / 12.3 Актёры
- `GET /api/v1/admin/actors/?q=<поиск>&lang=ru` → список
  `{count,next,previous,results:[{ id, uuid, external_id, gender, birth_date, height, weight, aliases,
  is_active, videos_count, photo, cover_image, country_id, body_type_id, bra_size_id, boobs_type_id,
  hair_color_id, eye_color_id, name, slug, translations:[{language,name,slug,bio,short_bio,seo_*}] }]}`.
- `POST /api/v1/admin/actors/` — JSON или **`multipart/form-data`** (файлы `photo`, `cover_image`):
  ```
  external_id?, gender, birth_date?, height?, weight?, aliases[]?,
  country_id?, body_type_id?, bra_size_id?, boobs_type_id?, hair_color_id?, eye_color_id?,   # FK на теги (pk)
  translations: [{language,name,slug,bio?,short_bio?,seo_title?,seo_description?}]            # >=1
  photo?: <file>, cover_image?: <file>
  ```
  → `201` (полный объект с `id`). Upsert по `external_id`. В multipart `translations`/`aliases` — JSON-строкой.
  Конфликт `(language, slug)` → `400`.
- `GET /api/v1/admin/actors/{id}/`, `PATCH /api/v1/admin/actors/{id}/`.

> Поток загрузчика: `GET /admin/tags|actors/` для выбора (взять `id`) → при «＋ добавить» `POST` (получить `id`)
> → передать собранные `id` в `tags`/`categories`/`actors` при `POST /admin/videos/` (§11.1).

---

## 13. Ошибки, ретраи, возобновление

- **Сетевые/upload-сбои:** ретрай файла (экспоненциальная задержка), резюмирование незавершённой заливки;
  кнопка «Повторить». `external_id`-идемпотентность не плодит записи при повторном `create`.
- **`complete-upload` → `*_failed` / `missing_files`:** показать список, дать дозалить и повторить `complete-upload`
  (бэкенд освобождает резерв при провале немедленно; зависшие резервы добивает `release_stale_reservations`).
- **`409 Conflict`:** видео с этим `external_id` уже опубликовано/готово — предложить открыть существующее, не дублировать.
- **Отмена прогона:** удалить локальный temp; если запись уже создана и файлы залиты частично — оставить как
  `uploading` (бэкенд сам освободит резерв через `release_stale_reservations`), либо дозавершить позже по тому же `external_id`.
- **Токен истёк (401):** refresh-flow прозрачно.
- **ffmpeg ошибка:** показать stderr-хвост, не переходить к загрузке.

---

## 14. Нефункциональные требования

- **Производительность:** кодирование/загрузка — в фоновых тредах (UI не блокируется), прогресс из `ffmpeg -progress`.
- **Безопасность:** креды серверов и API — в защищённом хранилище ОС (DPAPI/keyring), не в открытом конфиге;
  токены — только в памяти; не логировать секреты.
- **Логирование:** файл-лог прогонов (этапы, коды ответов API, имена/размеры файлов) для разбора инцидентов.
- **Кроссплатформенность:** целевая — Windows; ffmpeg/ffprobe/rsync ожидаются в `PATH`.
- **Конфиг пресетов** — редактируемый (битрейты/CRF/число скриншотов/длина трейлера) без пересборки.

---

## 15. Чек-лист соответствия

- [ ] Staff-логин + refresh; все вызовы под Bearer; обработка 401/403/409/429.
- [ ] Probe источника; фикс-пресеты 1080/720/480 с битрейтами (§7.3); без апскейла; оценка размера per-file + total.
- [ ] Пул кодирования `max_concurrent_encodes` (по умолч. 3, макс. 10), настраиваемый.
- [ ] Трейлер из N сегментов (по умолч. 5×5с на 10/25/50/75/90%), режимы `percent`/`even`, склейка concat.
- [ ] Водяной знак PNG (угол + отступы + масштаб/прозрачность) на рендишенах и трейлере; превью наложения.
- [ ] Метаданные с переводами по языкам (минимум `ru`); slug-генерация.
- [ ] Мультиселект тегов/категорий/актёров + добавление новых (§12); актёр — отдельное окно с фото и переводами.
- [ ] Выбор video/image серверов из `/admin/storage-servers/`.
- [ ] ffmpeg: рендишены (вкл. обязательные 720/480), HLS playlist.m3u8, trailer.mp4, screens/*.webp.
- [ ] Обложка: из скриншота / произвольный кадр / своя картинка → poster.webp.
- [ ] Загрузка на сервер по протоколу + раскладка по `expected_files`.
- [ ] Конвейер API: create → upload → complete-upload → verify-files; идемпотентность по `external_id`.
- [ ] Прогресс, отмена с откатом, ретраи, понятные сообщения об ошибках/недозалитых файлах.
- [ ] Итог: видео в `status=ready`, сообщение «готово к публикации» (публикация — в Django Admin).

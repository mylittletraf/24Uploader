# Загрузчик-задача: новые поля актрис + «общие теги» в стафф-API

Хендофф для программы-загрузчика (content uploader). Расширён стафф-API актрис
(`/api/v1/admin/actors/`). Изменения **обратно совместимы** — новые поля опциональны.

## 1. Что добавилось в запись актрисы

`POST /api/v1/admin/actors/` (создание) и `PATCH /api/v1/admin/actors/{id}/` (обновление)
принимают новые поля:

| Поле запроса | Тип | Описание |
|---|---|---|
| `ethnicity_id` | `int \| null` | PK тега-этничности (как прочие `<attr>_id`) |
| `measurements` | `string` | Параметры, свободный текст (напр. `"90-60-90"`) |
| `piercings` | `string` | Пирсинг, свободный текст |
| `has_tattoos` | `bool` | Наличие татуировок |
| `common_tag_ids` | `int[]` | PK «общих тегов»: **контент-теги + категории** |

Существующие атрибут-поля без изменений: `country_id`, `body_type_id`, `bra_size_id`,
`boobs_type_id`, `hair_color_id`, `eye_color_id` (теперь к ним добавлен `ethnicity_id`).

### Ограничения валидации
- `ethnicity_id` — должен быть PK существующего тега; по смыслу — тег с `is_ethnicity=true`
  (как `country_id` ожидает страну). Сам сервер тип не валидирует жёстко, кладите корректный тег.
- `common_tag_ids` — принимаются **только** контент-теги и категории (теги с `is_studio=false` и
  всеми атрибут-флагами `false`). Передача студии/атрибут-тега → `400`.
- `common_tag_ids` на `PATCH` **заменяет** весь набор (set-семантика). Не передавать поле = не
  трогать; передать `[]` = очистить.

## 2. Где взять допустимые id

- Этничность и прочие атрибуты: `GET /api/v1/actors/attributes/` → ключ `ethnicity` (и др.) со
  списком `{uuid,name,slug}`. Сопоставление в PK — через справочник тегов
  (`/api/v1/admin/tags/` или существующий механизм, которым уже берутся `country_id` и т.п.).
- Common tags: те же контент-теги и категории, что вы уже выбираете для видео.

## 3. Чтение

`GET /api/v1/admin/actors/{id}/` (`AdminActorReadSerializer`) теперь отдаёт:
- `ethnicity_id` (int | null) — наряду с остальными `<attr>_id`;
- `measurements`, `piercings`, `has_tattoos`;
- `common_tags` — список лейблов `{uuid,name,slug}` (для отображения текущего набора).

## 4. Примеры

Создание:
```http
POST /api/v1/admin/actors/
Content-Type: application/json

{
  "external_id": "site-123",
  "gender": "woman",
  "ethnicity_id": 42,
  "measurements": "90-60-90",
  "piercings": "пупок",
  "has_tattoos": true,
  "common_tag_ids": [11, 12, 305],
  "translations": [
    {"language": "ru", "name": "Анна", "slug": "anna"}
  ]
}
```
→ `201`, тело включает `id`, `ethnicity_id`, новые скаляры и `common_tags`.

Обновление (заменить общие теги, проставить татуировки):
```http
PATCH /api/v1/admin/actors/777/
Content-Type: application/json

{ "has_tattoos": true, "common_tag_ids": [11, 12] }
```

## 5. Семантика upsert
Поведение не изменилось: при наличии `external_id` без явного `instance` сервис апсёртит актрису по
`external_id`; `common_tags` и атрибуты применяются к найденной/созданной записи. Поля, которые не
переданы в запросе, не меняются.

## 6. Зачем нужны common tags (контекст)
Эти теги задаются на актрисе один раз и автоматически **подмешиваются** в теги всех её видео на
чтение (без записи в video.tags). То есть загрузчику **не нужно** дублировать их на каждое видео —
достаточно проставить на актрисе.

## 7. Чек-лист
1. Создание/обновление актрисы с `ethnicity_id`, `measurements`, `piercings`, `has_tattoos`,
   `common_tag_ids` возвращает `2xx` и сохраняет значения (проверяется через `GET`).
2. Передача студии в `common_tag_ids` → `400`.
3. Повторный `PATCH` с другим `common_tag_ids` заменяет набор.

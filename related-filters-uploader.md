# PATCH (uploader) — Tag-флаги видов + выбор атрибут-тегов

Дата: 2026-06-17. Затрагивает программу загрузки контента. Дополняет
`docs/UPLOADER_SPEC.md` §7.5/§7.6/§12.1.

## Что нового

У тега (`Tag`) теперь есть **вид**: помимо `is_category` добавлены булевы флаги под
атрибуты актёра. Это нужно, чтобы при заполнении атрибутов актёра выбирать теги из
правильной категории (рост/цвет волос/страна и т.д.) и для точных related-рекомендаций.

Новые флаги (все `BooleanField`, default `false`):

```
is_country, is_body_type, is_bra_size, is_boobs_type, is_hair_color, is_eye_color
```

Соглашение: тег — ровно один вид (контент-тег / категория / один атрибут). Контент-тег
= все флаги `false`.

## Изменения API (staff, `IsAdminUser`)

### 1. Листинг тегов по виду — новый параметр `kind`

```http
GET /api/v1/admin/tags/?kind=body_type&lang=ru
```

`kind` ∈ `content | category | country | body_type | bra_size | boobs_type | hair_color | eye_color`.
Отдаёт только теги соответствующего вида. Неизвестный `kind` → `400`
`{"kind":["Must be one of: content, category, country, ..."]}`.

Старый `?is_category=true|false` сохранён (для совместимости). `kind` имеет приоритет.

### 2. В ответах тегов появились флаги

`GET /admin/tags/`, `GET /admin/tags/{id}/` и публичный `GET /tags/{slug}/` теперь
включают в каждом объекте:

```json
"is_category": false,
"is_country": false, "is_body_type": true, "is_bra_size": false,
"is_boobs_type": false, "is_hair_color": false, "is_eye_color": false
```

### 3. Создание/обновление тега принимает флаги

```http
POST /api/v1/admin/tags/
```
```json
{
  "external_id": "bt-slim",
  "is_body_type": true,
  "translations": [{"language": "ru", "name": "Стройная", "slug": "slim"}]
}
```
Флаги опциональны (default `false`). Upsert по `external_id` — как раньше.

## Поток в окне «Добавить актёра» (§7.5)

Атрибуты актёра (`country, body_type, bra_size, boobs_type, hair_color, eye_color`)
по-прежнему передаются как `<attr>_id` = **pk тега** в `POST/PATCH /admin/actors/`.

Алгоритм для каждого атрибута:

1. Подгрузить кандидатов нужного вида:
   `GET /api/v1/admin/tags/?kind=<attr>&lang=ru` (напр. `?kind=body_type`).
2. Пользователь выбирает тег → берём его `id`.
3. Нет подходящего тега → «＋ добавить»: `POST /admin/tags/` с флагом вида
   (`{"is_body_type": true, "translations":[…]}`) → получаем `id`.
4. Отправляем `body_type_id: <id>` (и аналогично остальные) в payload актёра.

Пример payload актёра (без изменений по форме, только источник `*_id` — kind-листинг):

```json
{
  "external_id": "act-1",
  "gender": "woman",
  "country_id": 10, "body_type_id": 11, "hair_color_id": 12,
  "translations": [{"language":"ru","name":"Имя","slug":"imya"}]
}
```

## Чек-лист интеграции

- [ ] Пикеры атрибутов актёра тянут теги через `?kind=<attr>`, а не общий список.
- [ ] Создание атрибут-тега ставит соответствующий `is_<attr>=true`.
- [ ] Контент-теги/категории создаются как раньше (`is_category` или без флагов).

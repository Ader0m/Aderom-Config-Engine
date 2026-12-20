# ogg_editor

Модуль просмотра и редактирования комментариев X-Ray в `.ogg`-файлах.
Работает с деревом VFS через `ctx.services`, с проектом и патчем — через
платформенные `ctx.projects`/`ctx.documents`.

## Возможности

Предоставляет:

- `audio.ogg.editor` — редактор комментариев `.ogg`.

Зависимости:

- `requires: [{"id": "base"}]` — намеренная зависимость по ADR-35;
- `needs: section.graph` — обязательная capability `base`;
- `optional_needs: item.section.dragdrop` — при отсутствии dragdrop
  редактор работает без интеграции с карточкой предмета.

## Манифест

- `id`: `ogg_editor`
- `sdk.min`: `0.28.0`
- `requires`: `base`
- `needs`: `section.graph`
- `optional_needs`: `item.section.dragdrop`
- `enabled_by_default`: `true`
- `trust`: `trusted` (принимается только для id из `SHIPPED_MODULE_IDS`)

## Границы

- Модуль импортирует `sdk`, PyQt и собственную внешнюю зависимость
  `soundfile` (для прослушивания; при её отсутствии модуль деградирует).
- Разбор секций/полей LTX идёт через SDK-проекцию
  `sdk.features.documents.parse_ltx_document` (ADR-56), без собственного
  парсера.
- Прямого импорта `core`, `app`, `ui` и других модулей нет.
- Оригиналы `.ogg` не изменяются; изменения идут через проектный
  черновик и патч-конвейер.
- Вкладка хранит только UI-состояние: данные и dirty-состояние
  принадлежат черновику проекта (`ctx.projects`/`ctx.documents`).
  `PROJECT_SAVED` обрабатывает один revision-aware обработчик модуля.
- Тяжёлая работа выполняется через `ctx.tasks`.
- Команды модуля `ogg_editor.window`, `ogg_editor.open`, `ogg_editor.add`
  имеют по одному обработчику; меню и действия используют те же методы,
  дублирующие команды и алиасы не регистрируются (ADR-57).

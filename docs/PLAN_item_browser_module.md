# План: `item_browser` как полноценный модуль и общие сервисы SDK

Статус: **план, не нормативный документ**. Требует ADR и решения оператора
до начала реализации. Документ фиксирует целевую задачу, этапы, границы
ответственности, проверки и требования к очистке документации.

## 1. Цель

Убрать предметный домен из `app/features/items` и предметные крючки из
платформы. Превратить `modules/item_browser` в самостоятельный модуль:
домен + UI + capability, использующий только `sdk` и `ctx`. Платформа
получает общие сервисы через SDK, без предметных слов. Документация
перестаёт говорить, что половина `item_browser` живёт в `app`.

Дословно задача звучит так: **код предметного домена и UI переезжает в
`modules/item_browser`; всё, что этот код берёт у платформы (кэш,
VFS/ассеты, локализация, текстуры, процессы, действия редактора и т. п.),
становится публичными SDK-сервисами; модуль не импортирует `core`, `app`,
`ui` и не получает внутренние объекты платформы.**

## 2. Исходное состояние

- `modules/item_browser` — ~11 тыс. строк UI-кода: `item_viewer.py`
  (9 322 строки), `multi_edit.py`, `module.py`, `tasks.py`, `session.py`,
  `weapon_ammo.py`. Модуль не импортирует `core`, `app`, `ui` и другие
  модули.
- `app/features/items` — ~2,3 тыс. строк предметного домена: каталог
  (`catalog.py`), иконки (`icons.py`), локализация предметов, создание
  (`creation.py`), правка текста (`text_edit.py`), прицельные варианты
  (`scope_variants.py`), сервис `ItemFeatureService`.
- Домен использует внутренности платформы (полный инвентарь зависимостей,
  которые после переноса станут импортами модуля и потребуют SDK-замены):
  - `core.api.localization`: `LocalizationEntry`, `LocalizationTable`,
    `LocalizationService`, `LOCALIZATION_VERSION`, `edit_localization_text`,
    `append_localization_strings`, `localization_string_ids`, а также
    `localization.load/signature` через `ItemFeatureService`
    (`__init__.py`, `creation.py`, `text_edit.py`, `service.py`,
    `catalog.py`);
  - `core.api.vfs`: `read_text_safe`, `resolve_asset_path`
    (`catalog.py`), `safe_filename_component` (`creation.py`);
  - `core.api.cache`: `CacheService` (`get_or_compute`, `get`, `set`,
    `clear_namespace`, `register_backend`), `ObjectCache` (дисковые и
    memory-бандлы), `file_stamp`, `file_subtree_signature`,
    `project_overlay_signature` (`catalog.py:486-499`, `icons.py:87-102`,
    `145-226`);
  - `core.api.graphics`: `TextureRegion`, `read_dds_region`
    (`icons.py`);
  - `core.api.paths`: `path_key` (`catalog.py`, `icons.py`);
  - `core.api.parallel`: `can_spawn_processes`, `default_workers`;
    `ProcessExecutor.workers()` и `ProcessExecutor.map(...)`
    (`icons.py:27,238-272`);
  - `app.processes.ProcessCancelled` (`icons.py:23`);
  - резолвер: `self._resolver.assemble_resolved(...)` (`catalog.py:746`),
    `resolver` в `ItemFeatureService` (`service.py:39,48`);
  - `ForestRef.rel_paths` читается в `catalog.find_root` без гарантии
    контракта (`catalog.py:531-540`); сейчас есть fallback по
    `scan_dir`, но поведение ранжирования `find_root` зависит от
    наличия относительных путей — SDK-контракт леса должен дать
    эквивалент;
  - `runtime_guard.heavy_operation` (`catalog.py`, `icons.py`).
- Платформа содержит предметные крючки:
  - `main.py` создаёт `ItemFeatureService`;
  - `PlatformApi.items`, `ui/controllers/resolved.py` (`item_entry`,
    `open_item_card_at_cursor`, `_request_item_card`,
    `Events.ITEM_CARD_REQUESTED` + `ItemCardRequest`);
  - `ui/editor.py`: пункт «Открыть карточку предмета», `Ctrl+Shift+I`,
    сигнал `item_requested`;
  - `ui/platform_api.py`: команда `ui.item_card_at_cursor`;
  - `ui/main_window.py`: проверка `ITEM_SECTION_MIME`;
  - `ui/platform/sdk_bridge/items.py` (`ItemCatalogApiAdapter`) и
    конвертеры в `common.py`;
  - `ModuleContext.items` / `ctx.items` выдаётся всем модулям.
- Модуль `item_browser` объявляет capability `items.catalog`, но его
  провайдер — обёртка над платформенным `ctx.items`.
- `death_loot` требует `items.catalog` от `item_browser`, хотя данные
  лежат в платформе.
- ADR-33 и раздел 10.4 целевой архитектуры модулей фиксируют текущую
  схему «домен в `app/features/items`, UI в модуле». Это является
  предметом замены через новый ADR.
- В документации и примерах встречаются старые/противоречащие
  утверждения, которые нужно вычистить (см. раздел 7).

## 3. Целевое состояние

- `modules/item_browser` владеет доменом и UI:
  - каталог предметов, иконки, локализация предметов, создание предмета,
    правка текста, прицельные варианты, патроны;
  - карточка, таблица, мультиредактирование, drag-and-drop;
  - capability `items.catalog` и `item.section.dragdrop`;
  - окна, команда, меню, shortcut «Открыть карточку предмета»,
    настройка проекта.
- Модуль импортирует только `sdk`, PyQt и собственный пакет.
- `sdk` предоставляет общие платформенные механизмы без предметных слов:
  кэш, VFS/ассеты, локализацию/данные, текстуры, process-map,
  generic-действия редактора.
- `app/features/items` удалён; `app` не знает про предметы.
- Платформа (`main.py`, `PlatformApi`, `ui/controllers/resolved.py`,
  `ui/editor.py`, `ui/main_window.py`, `sdk_bridge`) не содержит
  предметной логики.
- `death_loot` зависит от `items.catalog`, который честно предоставляет
  модуль `item_browser`.
- `ogg_editor` и `item_browser` — два эталонных полных модуля в
  документации: компактный и крупный (с доменом).

### 3.1. Как это связывается: без «прокидывания» внутренностей

План не означает «передать в модуль `CacheService`, `ProcessExecutor`,
`resolver` или `core.api.*`». Схема такая:

```text
core / app / platform
  CacheService, ProcessExecutor, ResolverService, DataServices,
  DDS-декодер, VFS, UI-редактор
        │ единственная реализация механизма
        ▼
платформенные адаптеры (ui/platform/sdk_bridge, composition root)
  реализуют SDK-протоколы поверх существующих сервисов
        │ ModuleContext:
        │ ctx.cache, ctx.assets/vfs, ctx.localization/data,
        │ ctx.textures, ctx.tasks/process, ctx.ui, ctx.documents ...
        ▼
modules/item_browser
  домен + UI; импортирует только sdk, PyQt и собственный пакет
```

- В `sdk` живут только контракты/DTO (протоколы `CacheApi`, `AssetsApi`,
  `ProcessApi`, `UiApi` и т. п.); `sdk` не импортирует `core`/`app`.
- Адаптеры, которые связывают SDK-контракт с `core`/`app`, находятся в
  платформенном слое (`ui/platform/sdk_bridge`/composition root).
- Модуль получает через `ctx` только SDK-интерфейсы и не знает, что за
  `ctx.cache` стоит `CacheService`, а за `ctx.tasks` — `ProcessExecutor`.
- В таблице этапа 1 колонка «Что заменяет» перечисляет текущие импорты
  `app/features/items`, которые **удаляются из модуля** и заменяются
  вызовами SDK-контрактов, а не объекты, которые передаются модулю.

## 4. Граница ответственности

Модуль может владеть доменной логикой и формировать удобные запросы на
изменение конфигурации: доменные правила, валидацию, намерение (какие
секции/поля/значения менять, как группировать), доменный UI и подписи.

Платформа владеет семантикой изменения конфигов: разбор LTX/DLTX,
наследование и родительские секции, разрешение конфликтов, планирование
и оптимизацию правок, транзакции, undo/redo, черновики, overlay,
preview и commit. Модуль не содержит собственного парсера LTX, своего
планировщика, писателя, кэша, очереди или обходного пути изменения
документов.

Отдельная задача по наследованию правок и impact-анализу описана в
`docs/PLAN_death_loot_edit_impact.md`. Если оба плана выполняются вместе,
`item_browser` должен использовать тот же канонический вход правки полей,
что и `death_loot`; не оставлять два публичных пути.

## 5. ADR и предусловия

До кода нужны ADR (по правилам AGENTS это STOP + ADR для нормативных
изменений и публичного SDK):

1. **ADR о границе предметного домена**: домен предметов принадлежит
   модулю `item_browser`; платформа предоставляет общие механизмы через
   SDK. Заменяет часть ADR-33; уточняет ADR-50, где путь
   `app/features/items/scope_variants.py` указан как доменный.
2. **ADR на изменение публичного SDK**:
   - добавить общие SDK-сервисы (см. этап 1);
   - удалить `ModuleContext.items` / `ctx.items` и платформенный
     `ItemCatalogApiAdapter` / `ui.item_card_at_cursor`;
   - удалить `Events.ITEM_CARD_REQUESTED` и `ItemCardRequest` в пользу
     generic-контекста действий редактора (см. этапы 1 и 3);
   - поднять `SDK_VERSION`, обновить `docs/architecture/public-api.json`.
3. В ADR зафиксировать судьбу `TextureRegion` и других DTO при выносе
   общих сервисов: либо оставить контракт в `sdk.features.items`, либо
   вынести общий DTO в общий SDK-модуль без дублирования имён.

Не оставлять временные shim, legacy-алиасы, вторые входы и обходные
пути: старый путь удаляется в том же изменении, где появляется замена.

## 6. Этапы реализации

### Этап 1. Общие SDK-сервисы

Открыть стабильные SDK-контракты поверх существующих владельцев
платформы и реализовать платформенные адаптеры для них. Не
экспортировать `core.api.*` напрямую в модули, не передавать модулю
`CacheService`/`ProcessExecutor`/`ResolverService`/`DataServices` и не
создавать второй кэш/парсер/пул процессов.

| Сервис | Назначение | Что заменяет | Владелец механизма |
|---|---|---|---|
| `ctx.cache` | namespace, логический ключ, версия, `fingerprint`, `get`, `set`, `get_or_compute`, single-flight, `clear_namespace`; платформа сама владеет памятью/диском/LRU/бэкендами и вычисляет непрозрачный отпечаток/снимок по объявленным зависимостям `CacheDeps` (пути, лес+корень поддерева, overlay, значения); API должно покрывать и region-кэш, и disk/memory-бандлы, и очистку namespace | `CacheService` (`get`, `set`, `get_or_compute`, `clear_namespace`, `register_backend`), `ObjectCache`, `file_stamp`, `file_subtree_signature`, `project_overlay_signature`, ручной SHA1-ключ в `catalog.py` и `icons.py` | существующий `CacheService` |
| VFS/ассеты | поиск ассета по виду/имени, список файлов леса (`forest.files`) и относительные пути/ранжирование (эквивалент `rel_paths`), безопасное имя файла проекта; эффективное чтение текста/байтов — через `ctx.documents` (ADR-54) | `core.api.vfs.read_text_safe`, `resolve_asset_path`, `safe_filename_component`; необязательный `ForestRef.rel_paths` в `catalog.find_root` | `core.api.vfs` / VFS-платформа |
| Локализация/данные | загрузка строковых таблиц с overlay, индекс, сигнатура, DTO строк (`LocalizationEntry`/`LocalizationTable` или SDK-эквиваленты), `LOCALIZATION_VERSION`, `edit_localization_text`, `append_localization_strings`, `localization_string_ids` | `core.api.localization` целиком, `services.data.localization`/`localization_index` | существующий `DataServices`/`LocalizationService` |
| Текстуры | декодирование DDS-региона/информации без Qt, в фоне; DTO `TextureRegion` | `core.api.graphics.read_dds_region`, `TextureRegion` | `core.graphics.dds` |
| Process/parallel + отмена | `can_spawn_processes()`, бюджет/число worker'ов (`workers()`), process-map/параллельная тяжёлая сборка top-level worker'ом с `operation_key`, `chunksize`, прогрессом и отменой; SDK-ошибка/сигнал отмены вместо `ProcessCancelled` | `core.api.parallel.can_spawn_processes/default_workers`, `ProcessExecutor.workers()`, `ProcessExecutor.map`, `app.processes.ProcessCancelled` | существующий `ProcessExecutor`/`TaskService` |
| Резолвер | вызов `assemble_resolved` через существующий SDK-контракт `ctx.services.assemble_resolved` (с `overlay`, `log`, при необходимости `include_sections`), без передачи сырого `resolver_service` в модуль | `self._resolver.assemble_resolved` (`catalog.py:746`), `resolver` в `ItemFeatureService` | `CoreApi`/`ResolverService` |
| Действия редактора | регистрация действия для секции под курсором (label, shortcut, predicate, handler); платформа передаёт generic-контекст `tab_id`, `section`, `line_number`; generic-карточка секции (`section_card_requested`, `SectionCardMixin`) сохраняется как отдельная платформенная функция | `item_requested`, `Ctrl+Shift+I`, `ui.item_card_at_cursor`, `Events.ITEM_CARD_REQUESTED` | `UiApi`/платформенный редактор |
| Drop MIME | приём drag-and-drop модуля без предметной константы в платформенном окне | `MainWindow` + `ITEM_SECTION_MIME` | UI-платформа (generic-реестр MIME или generic-приём) |

Требования к сервисам:

- ключ кэша обязан учитывать снимок/ревизию overlay/версию правил;
- `ctx.cache` не должен заставлять модуль создавать `ObjectCache` или
  регистрировать бэкенды; параметры дисковых namespace (лимиты)
  задаются платформой/политикой namespace;
- зависимости кэша от файлов (`file_stamp`, подписи леса/overlay)
  вычисляет платформа, а не модуль;
- тяжёлая работа не выполняется в UI-потоке; отмена process-map
  доходит до модуля через SDK-контракт, а не через импорт `app`;
- API типизировано, проверяется тестами и фиксируется в `public-api.json`;
- `ctx.paths.key/same` — единственная идентичность пути;
- `sdk.contracts.heavy.heavy_operation` — маркировка тяжёлых операций.

### Этап 2. Перенос домена в `modules/item_browser`

Перенести `src/app/features/items/{catalog,creation,icons,scope_variants,text_edit,service,__init__}.py`
во внутренний пакет модуля (`modules/item_browser/domain/…`).

- Заменить все импорты `core.api.*` и `app.*` на SDK-сервисы
  `ctx.*`/`sdk.*` по полному инвентарю из раздела 2:
  - `core.api.localization` → сервис локализации/данных SDK
    (загрузка/индекс/сигнатура, DTO строк, `edit_localization_text`,
    `append_localization_strings`, `localization_string_ids`,
    `LOCALIZATION_VERSION` или их SDK-аналоги);
  - `core.api.vfs` → сервис VFS/ассетов SDK (`resolve_asset_path`,
    `safe_filename_component`, список/относительные пути леса); чтение
    эффективного текста — через `ctx.documents.read_effective_*`
    (ADR-54), asset-чтение бинарников — через `ctx.textures`;
  - `core.api.cache`/`ObjectCache`/`file_stamp`/signatures →
    `ctx.cache` (без регистрации backend'ов и создания `ObjectCache` в
    модуле; проверить покрытие region-кэша, disk/memory-бандлов и
    `clear_namespace`);
  - `core.api.graphics` → SDK-сервис текстур (`TextureRegion`,
    декодирование DDS-региона);
  - `core.api.parallel`/`ProcessExecutor.workers()`/`map`/
    `app.processes.ProcessCancelled` → SDK process/parallel API и
    SDK-отмена;
  - сырой `resolver` → `ctx.services.assemble_resolved`;
  - `core.api.paths.path_key` → `ctx.paths`;
  - `runtime_guard.heavy_operation` → `sdk.contracts.heavy.heavy_operation`.
- Явно проверить `find_root` (`catalog.py`): сейчас он читает
  необязательный `forest.rel_paths`; SDK-сервис леса должен отдавать
  относительные пути/эквивалент, чтобы ранжирование и fallback
  поведения не изменились.
- Убрать `ItemFeatureService` как платформенный сервис; модуль сам
  создаёт доменный сервис через `ctx`.
- Модуль реализует `items.catalog` поверх собственного домена;
  провайдер capability живёт в модуле.
- `item_entry(tab_id, section)` перенести из `ui/controllers/resolved.py`
  в модуль: модуль читает resolved-документ через
  `ctx.documents.resolved_draft(tab_id)` и SDK-проекцию
  `sdk.features.documents` (`section_block`/`parse_ltx_document`).
- `item.section.dragdrop` остаётся в модуле.
- Внутри модуля остаются доменные dataclass'ы и конвертация в SDK-DTO
  `sdk.features.items` на границе capability.

### Этап 3. Очистка платформы от предметных крючков

- `main.py`: убрать создание `ItemFeatureService`, `items=` в
  `PlatformApi` и `build_module_context`.
- `ui/platform_api.py`: убрать `self.items`, `request_item_card_at_cursor`.
- `ui/controllers/resolved.py`: убрать `item_entry`,
  `open_item_card_at_cursor`, `_request_item_card`, подключение
  `item_requested`; оставить generic-логику.
- `ui/editor.py`: убрать только предметные крючки — зашитые пункт
  «Открыть карточку предмета», `Ctrl+Shift+I`, сигнал `item_requested`
  и `open_item_under_cursor` в его item-варианте; действия регистрируются
  модулем через generic-API секции под курсором.
  **Не удалять** платформенное generic-действие карточки секции:
  `section_card_requested` (`ui/editor.py:1566`), пункт «Открыть карточку
  секции» (`ui/editor.py:2031`) и его wiring `_wire_section_card`/
  `open_section_card` в `ui/controllers/resolved.py:1764` и
  `ui/controllers/section_card.py`. Если generic-механизм действий
  редактора из этапа 1 заменяет прямой сигнал — перенести/сохранить
  карточку секции как платформенную функцию и покрыть тестами
  `tests/test_section_card_platform.py`.
- `ui/main_window.py`: убрать `ITEM_SECTION_MIME` из платформенного кода.
- `ui/platform/sdk_bridge/items.py` и предметные конвертеры в `common.py`
  удалить; `ModuleContext.items` удалить.
- Удалить `Events.ITEM_CARD_REQUESTED` и `ItemCardRequest` из SDK
  (публичное удаление — через ADR/версию SDK). Если позже появится
  межмодульная потребность открыть карточку предмета, она оформляется
  как capability/команда модуля в namespace `item_browser.*` отдельным
  ADR, а не возвращением предметного `ui.*`-события.
- Удалить `src/app/features/items` целиком.

### Этап 4. Тесты

- Перенести тесты, импортирующие `app.features.items.*`, на
  `modules.item_browser...`: `test_item_catalog.py`,
  `test_item_feature_cache.py`, `test_item_icons.py`,
  `test_item_scope_variants.py`, `test_item_text_edit.py`,
  `test_item_text_retarget.py`, `test_item_creation.py`,
  `test_app_item_creation.py`, `test_infra_helpers.py`,
  `test_heavy_guard.py`, `test_parser_unify.py`.
- Заменить тесты `ItemCatalogApiAdapter` на тесты capability-провайдера
  модуля.
- Обновить:
  - `test_module_api.py` — `ctx.items` больше нет;
  - `test_module_manifest.py` — `item_browser` по-прежнему предоставляет
    `items.catalog` и `item.section.dragdrop`, но реализация теперь
    модульная;
  - `test_module_loader.py` — различать стадии:
    - `discover()` возвращает `death_loot` даже при отключённом
      `item_browser` (он не отфильтрован по capability на этой стадии);
      проверять, что `item_browser` отсутствует в `candidates` и имеет
      `records["item_browser"].state == DISABLED`;
    - пропуск `death_loot` по `needs: items.catalog` проверять через
      `discover_and_load()`: `records["death_loot"].state == SKIPPED` и
      `loader.skipped["death_loot"]` содержит `missing_capability`
      (не через `discover()`);
    - `base` остаётся загружаемым;
  - `test_commands_cleanup.py` (в частности `ItemBrowserCommandsCleanupTest`):
    убрать ожидание платформенной команды `ui.item_card_at_cursor`;
    проверить, что остаётся каноническая `item_browser.item_viewer`,
    отсутствуют `item_browser.open_item_card` и платформенный предметный
    пункт меню; действие «карточка под курсором» регистрируется через
    generic-действие редактора (без второго item-команды/алиаса);
  - `test_events_namespace.py`: убрать проверку
    `Events.ITEM_CARD_REQUESTED`, проверить оставшиеся generic-события;
  - `test_infra_helpers.py`: импорт `app.features.items.creation` и
    связанные helper-проверки перевести на модуль/новые SDK-пути;
  - `test_app_integration.py` — состав платформы;
  - `test_heavy_guard.py`, `test_parser_unify.py`,
    `test_ui_thread_contract.py` — новые пути, SDK-кэш/процессы;
  - `test_module_manifest.py`/архитектурные тесты — удалены
    `ItemCardRequest`/`ITEM_CARD_REQUESTED`;
  - `test_section_card_platform.py` — generic-карточка секции не
    сломана после чистки `ui/editor.py`/`resolved.py`.
- Добавить регрессионные проверки:
  - `ui`, `app`, `core` не импортируют предметный домен и не содержат
    `ITEM_SECTION_MIME`/`ItemCardRequest` в платформенных путях;
  - `modules/item_browser` импортирует только `sdk`, PyQt и свой пакет;
  - карточка под курсором работает через generic-действие редактора;
  - кэш и производительность каталога/иконок не хуже прежних;
  - `item_browser` можно отключить; `base` работает.
- Финальная проверка: `pytest -q`, `compileall -q src`,
  `git diff --check`, `python -m tools.verify` → `ARCH OK`; baseline не
  вырос, legacy-исключения не расширены.

## 7. Документация (обязательная часть DoD)

Правило: **актуальные документы переписываются, а не дополняются**.
Старые пути и примеры не оставляются рядом с новыми даже с пометкой
«раньше было так». История остаётся только в ADR/архиве.

Это не правка одной таблицы, а полный аудит активной документации.
Известные места на момент составления плана (номера строк могут
смещаться — обязателен полный `rg` по перечисленным шаблонам, а не только
указанные строки):

| Файл | Известные устаревшие места | Что делать |
|---|---|---|
| `docs/Целевая архитектура приложения.md` | Не только таблица «Доменные предметы», но и активные разделы/примеры с `app/features/items` и `ctx.items`: текущие строки 710, 1403, 1548, 1585, 1932, 2056; ADR-таблица: строки 1317 (ADR-33), 1333 (ADR-50); `ui.item_card_at_cursor`: строки 1968, 1982. Ранее указанные в ревью 828/1520/1687/1724/2071/2107/2121/2195 — те же смысловые места, проверять по шаблонам после любых сдвигов | Активные разделы переписать на домен в `modules/item_browser` + SDK-сервисы; предметные `ui.item_card_at_cursor`/`ctx.items`/`app/features/items` удалить из примеров; строки ADR-33/50 пометить `superseded`/исторические и оставить исторические имена только там |
| `docs/Целевая архитектура модулей.md` | Раздел 5, таблица `ctx.items` (строка 494); раздел 10.4, схема `app/features/items`/`modules/item_browser` (строка 1008); проверить также разделы 4.x/5/6/10/12 о `items.catalog` и `ctx.items` | Убрать `ctx.items` из списка feature-API; в 10.4 зафиксировать `sdk/features/items` (контракт) → `modules/item_browser` (домен + UI) → `death_loot`/`ogg_editor`; правило доменной логики модуля и границы с платформой |
| `docs/Инструкция для нейросети — создание модулей.md` | Строки 134, 145, 184: `ctx.items`, `app`/`ctx.items` | Переписать на SDK-сервисы/`ctx.*`; убрать «логика живёт в app/ctx.items» |
| `AGENTS.md` | Строка 273: `ctx.items` в `MOD-001` | Согласовать с ADR: либо заменить на актуальный SDK-контракт, либо зафиксировать новый; не оставлять `ctx.items` как норму |
| `docs/README.md` | Строки 252, 335: `app/features/items/catalog.py`, `app/features/items/scope_variants.py`; проверить весь текущий статус на старые пути | Переписать актуальные пункты, без старого пути; историю в текущий статус не добавлять |
| `README.md` (корневой) | Проверить описание модулей/примеры; в текущем дереве файл 147 строк, и строк 252/335 с `app/features/items` нет — они в `docs/README.md` (ревью, вероятно, имело в виду его). Аудит всё равно обязателен для обоих | Обновить описание `item_browser` как модуля с доменом+UI, убрать любые старые примеры |
| `docs/REPORT_item_browser_tab_restore.md` | Строка 34: `Events.ITEM_CARD_REQUESTED` | Перенести в `docs/archive/` или явно пометить историческим и не ссылаться как на актуальный источник |
| `docs/archive/**` | Исторические ADR/старые документы | Не редактировать как актуальные; активные документы не должны на них опираться как на норму |
| `src/modules/README.md`, `src/modules/item_browser/README.md`, `src/modules/death_loot/README.md` | Старые описания «UI-only»/«домен в app»/ручного наследования | Переписать; `item_browser` и `ogg_editor` — примеры полных модулей |

Правила для ADR и doc-проверки:

- активные документы, README, инструкции, `AGENTS.md` (кроме явно
  исторических строк ADR-реестра) не должны содержать старые имена и
  пути;
- ADR-33/ADR-50 и их строки в ADR-реестре могут упоминать старые пути
  только как исторические: с пометкой `superseded by ADR-X` (или явным
  маркером исторического) и без использования как текущего примера;
- архив (`docs/archive/**`) и старые ADR-файлы не проверяются на старые
  имена, но активные docs не должны на них ссылаться как на актуальную
  норму;
- doc-тест должен явно исключать только `docs/archive/**` и явно
  размеченные исторические ADR-строки/файлы; нельзя делать общий
  allowlist по всему файлу, иначе старые примеры снова просочатся.

Обновить также:

- новый ADR + пометки `superseded by ...` у ADR-33 и ADR-50 (историю
  ADR не переписывать, но убрать их старые примеры из активных
  документов);
- `src/modules/README.md`: `item_browser` — полноценный модуль с доменом
  и UI; `item_browser` и `ogg_editor` — примеры модулей;
- `src/modules/item_browser/README.md`: переписать вводную часть и
  «Границы», убрать упоминания `app/features/items` и «UI-only»,
  перечислить используемые SDK-сервисы;
- `README.md` (корневой) и `docs/README.md` (актуальный статус, без
  истории изменений);
- `docs/architecture/public-api.json`, при необходимости
  `rules.json`/`windows.json`/`legacy-baseline.json`; новый SDK-контракт
  и удалённые имена должны совпадать с `src/sdk` и `sdk.__all__`;
- исторические отчёты, если они противоречат новой картине, переносить
  в `docs/archive/` или явно помечать как исторические и не
  использовать как актуальные ссылки.

После реализации добавить/включить проверку документации, запрещающую в
активных документах и README старые сущности: `app/features/items`,
`app.features.items`, `ctx.items`, `ItemFeatureService`,
`ItemCatalogApiAdapter`, `Events.ITEM_CARD_REQUESTED`, `ItemCardRequest`,
`ui.item_card_at_cursor`, а также утверждения «item_browser — только UI» /
«домен в app». Для ADR/архива — только явно помеченные исторические
упоминания.

## 8. Риски и примечания

- Кэш/производительность: перенос логики кэширования в SDK не должен
  ухудшить время сборки каталога и загрузки иконок; нужны регрессионные
  замеры/тесты.
- Process-worker в модуле должен оставаться picklable top-level функцией;
  проверить работу в дочернем процессе.
- `item_viewer.py` (~9,3 тыс. строк) — отдельная задача по разбиению
  внутри модуля; не смешивать с переносом границы.
- Удаление публичных имён (`ctx.items`, `ItemCardRequest`,
  `Events.ITEM_CARD_REQUESTED`) — pre-1.0 допустимо только через
  ADR/версию SDK и без legacy-алиасов.
- Если параллельно выполняется план `death_loot` (семантический
  impact/strategy правок), согласовать единый канонический вход правки
  полей и один набор изменений `DocumentApi`/`SDK_VERSION`.

## 9. Порядок и зависимости

1. ADR-пакет и фиксация контрактов SDK.
2. Общие SDK-сервисы (этап 1).
3. Перенос домена в `item_browser` и удаление `app/features/items`
   (этапы 2–3) — одним согласованным изменением, без временного
   двойного владения.
4. Тесты, зачистка документации, `python -m tools.verify`.

# ACE — документация

Дата: 15.12.2026.

Это единственная точка входа в документацию ACE. Здесь описаны карта
документов, текущее состояние и обязательный протокол для AI-агента.

## 1. Карта документов

| Документ | Назначение |
|---|---|
| `README.md` | Вход в проект для человека и AI: обзор, архитектура, запуск проверок |
| `docs/README.md` | Карта, текущий режим, протокол для AI |
| `docs/Целевая архитектура приложения.md` | Целевая архитектура, инварианты, слои и правила |
| `docs/Целевая архитектура модулей.md` | Контракт модулей, lifecycle, capabilities, SDK |
| `docs/Инструкция для нейросети — работа с приложением.md` | Слои, запреты, операции, кэш, патчи, тесты, stop-условия |
| `docs/Инструкция для нейросети — создание модулей.md` | Манифест, lifecycle, capabilities, ответственность модуля |
| `docs/PLAN_item_browser_module.md` | План: `item_browser` как полноценный модуль и общие сервисы SDK |
| `docs/PLAN_death_loot_edit_impact.md` | План: наследование и конфликты правок в платформе, очистка `death_loot` |
| `docs/architecture/rules.json` | Единственный реестр архитектурных правил и их проверок |
| `docs/architecture/windows.json` | Реестр окон: owner, kind, spec_key |
| `docs/architecture/legacy-baseline.json` | Legacy-долг по правилам; ratchet только вниз |
| `docs/architecture/public-api.json` | Снимок публичного API и версии SDK для проверки `API-003` |
| `docs/Верификация движка X-Ray_ От C++ к Python — как воспроизвести идентичную логику генерации конфигураций без запуска игры.pdf` | Справочная верификация движка |
| `docs/Карта горячих клавишь.txt` | Пользовательские горячие клавиши |

`AGENTS.md` в корне — постоянный контракт для AI-агента и людей.
`tools/arch.py` — исполняемая проверка правил, `tools/verify.py` —
единый Definition of Done. Текущий публичный API определяется `src/sdk`
и `sdk.__all__`; примеры в целевых документах сверяются с ним. При
расхождении документа и текущего SDK агент останавливается и спрашивает
оператора, а не копирует устаревшее имя.

Исторические документы, старые ADR и журнал миграции находятся в
локальном `docs/archive/` (каталог не входит в git). Машиночитаемый
baseline — в `docs/baseline/`. Архив не является источником правил.

---

## 2. Текущий режим

| Параметр | Значение |
|---|---|
| Режим | **migration / guardrails** |
| Этапы 0–7 | завершены |
| Этап 8 | 8.1–8.2, 8.4–8.6 выполнены; **8.3 (19023/19024) открыт**; боевой release gate не объявлен |
| Этап 9 | 9.1–9.6 выполнены; поколенческая очистка кэша остаётся отдельным пунктом |
| P0-10 | `PATH-KEY-SWEEP` выполнен: `path_key` применён к `file_subtree_signature`, `WorkspaceSession.root_for/roots_for`; overlay-ревизия UI и `TreeServices` согласована; ADR-61/PERF-001 закрывают доступ к полному токену overlay из UI; SDK `0.25.0` не менялся |
| P1-04 | `READ-API-UNIFY` выполнен (ADR-54, SDK `0.22.0`) |
| P1-05 | `WRITE-API-UNIFY` выполнен (ADR-55, SDK `0.23.0`) |
| P1-06 | `PARSER-UNIFY` выполнен (ADR-56, SDK `0.24.0`) |
| P1-07 | `COMMANDS-CLEANUP` выполнен (ADR-57, публичный SDK не менялся, `0.24.0`) |
| P1-08 | `OVERLAY-SIGNATURE` выполнен (ADR-58, SDK `0.25.0`) |
| P1-09 | `CACHE-SERVICE` выполнен (ADR-59, публичный SDK не менялся, `0.25.0`) |
| Контракт модулей | Удалён избыточный `optional_requires`; необязательная зависимость выражается только capability через `optional_needs` (ADR-64, SDK `0.26.0`) |
| Legacy-очистка | Удалены legacy-конструкторы `cache`/`resolved_cache`/`FileCacheSystem` и one-time миграции старых проектов и черновиков; поддерживается только текущая схема проекта (ADR-65) |
| P2-01 | `DRAFT-WRITERS` выполнен: единые писатели черновиков, сериализатор и кэш `line_sources` в `DraftStore`; публичный SDK не менялся (`0.25.0`) |
| P2-02 | `EDIT-ENGINE` выполнен: единый движок правки строк/полей/секций в `core.patching.ltx.document`, `app.documents` делегирует через порт, карточка без `edit_section_text`/inline-подгонки `line_sources`; публичный SDK не менялся (`0.25.0`) |
| P2-03 | `PROJECT-LIFECYCLE` выполнен: единый сценарий create/load/delete/close/flush в `ProjectService`, `create` не вызывает внутренний `load`, `save_tabs`/`load_tabs` выполняются в фоновых задачах жизненного цикла, UI получает готовые записи вкладок; публичный SDK не менялся (`0.25.0`) |
| P2-04 | `TASK-DEDUP` выполнен: единый `_run_task`-контракт в модулях и UI-контроллерах, один helper зависимостей `vfs.rebuild`/`vfs.prebuild`, локальные `_running`/`_inflight`/поколения и `_entry_refresh_tokens` удалены; single-flight/отмена/ревизия в `operation_key` принадлежат `TaskService`; публичный SDK не менялся (`0.25.0`) |
| P2-05 | `SEARCH-UNIFY` выполнен: единый движок и агрегация VFS-поиска в `core.tools.text_search` (`search_text_files`, `search_text_file_job`), `app.search.VfsSearchService` — процессный адаптер без собственной агрегации, UI вызывает только `search_service.search_text` без fallback; один `EditorFindBar` для raw/resolved редакторов, дубль `ResolvedFindBar` удалён; публичный SDK не менялся (`0.25.0`) |
| P2-06 | `INFRA-HELPERS` выполнен: единые XML/строковые, safe filename, app root/config dir и theme/hint helper-ы, один `write_json_atomic`; helper-ы для `app` доступны через внутренние порты `core.api.*` (ADR-60); публичный SDK `0.25.0` не менялся |
| P2-08 | `META-HELPERS` выполнен: единый rollback метаданных (`_update_project_metadata`), единый change-map scheduler для text/resolved, asset-предпросмотр через `ProjectAssetRegistry.relative_for_path`, единственный `resolved_key`-резолвер; публичный SDK `0.25.0` не менялся |
| P2-07 | `OGG-STATE` выполнен: вкладка `.ogg` не хранит `_saved_data/_saved_text`, dirty/сохранённое состояние принадлежит черновику проекта; один parse-payload helper; один revision-aware `PROJECT_SAVED`-обработчик; публичный SDK `0.25.0` не менялся |
| Дельта черновиков | Формат `line-delta-v1` (ADR-62): база `<key>.<sha>.base` + дельта строк для text/resolved, единый `SectionIndex` и `SavedDraft.sections/full`, потоковая запись текста `PatchWriter`; resolved-черновик версии 5 хранит provenance `sections`; legacy-миграция удалена ADR-65; публичный SDK `0.25.0` не менялся |
| Проверка | `python -m tools.verify` (pytest, compileall, `git diff --check`, arch-ratchet); `pytest -q` включает subprocess smoke/интеграционные сценарии `tests/test_app_integration.py` (запуск через `main.bootstrap`, открытие документа и окна модуля, правка нескольких секций, сохранение, preview/commit, переоткрытие проекта) |
| SDK | `0.32.0`; публичный набор — `sdk.__all__` по allowlist; пакетная правка resolved-полей `DocumentApi.apply_resolved_edits_async` (ADR-66); аддитивная resolved-структура секций с родителями и происхождением в `CoreApi.assemble_resolved(..., include_sections=True)` (ADR-67); общие сервисы модулей `ctx.cache`/`ctx.assets`/`ctx.localization`/`ctx.textures` и процессный `ctx.tasks.process_map`/`TaskCancelled` (ADR-68); общие действия редактора над секцией под курсором (`UiApi.register_editor_section_action`, `EditorSectionActionContext`) и реестр drop-MIME (`UiApi.register_drop_mime`) (ADR-69); единый DTO `LocalizationEntry` вместо `LocalizationString`, data-only DTO локализации и операции `ctx.localization.lookup`/index (ADR-70); семантический impact-анализ правок resolved-полей и стратегии наследования (`ResolvedImpactEntry`/`ResolvedImpactReport`, `DocumentApi.analyze_resolved_edits_async`, константы `INHERITANCE_MODE_*`, необязательные `inheritance_mode`/`blocking_value`, provenance `sections`, ADR-71), SDK `0.32.0` |
| Impact наследования | `core.semantic.impact` через `core.api.impact` (refresh provenance, analyze, plan strategies, без изменения `Resolver4`); единый платформенный конвейер полевых правок и raw-классификации в `ui/controllers/resolved.py`; настройка проекта `platform.inheritance_edit_policy` (built-in, owner `platform`: `preserve_children` по умолчанию, `propagate_children`, `ask`; явный режим > проект > `preserve_children`); в окне проекта настройки с owner `platform` показываются в основной форме под DXML-патчами, настройки модулей — под разделителем «Настройки модулей» с отдельным заголовком каждого модуля (отображаемое имя из манифеста); generic-диалог `ResolvedInheritanceDialog` (owner `platform`, `docs/architecture/windows.json`); provenance живого документа в `ResolvedDraftInfo.sections`/`sections` у `open_resolved_tab`/`update_resolved_draft` и в resolved-черновике версии 5 (`ProjectResolvedDraft.sections`, без миграции); LTX-семантические правки требуют provenance, без него — явная ошибка без обходного direct apply (ADR-71); при недоступном файле-владельце LTX-полевая правка возвращает явную ошибку без fallback в `ProjectResolvedDraft` (ADR-72); ввод текста в resolved-вкладке идёт через платформенный вход правки текста: полевое изменение классифицируется и проходит impact с проектным режимом (при `ask` — `ResolvedInheritanceDialog`), не-полевое остаётся raw и сохраняет provenance |
| Владельцы resolved-правок | Impact-план resolved-документа — производная проекция: `plan.edits` раскладываются `app.resolved_owners.prepare_owner_draft_updates` по физическим файлам-владельцам (локальный ключ — по `line_sources`/provenance, унаследованный или новый — по объявлению секции, при необходимости через semantic provenance); изменения атомарно применяются к `ProjectDraft` файлов-владельцев через `ProjectService.apply_owner_draft_updates`, `ProjectResolvedDraft` для того же поля не создаётся; при невозможности маршрута LTX-полевая правка возвращает явную ошибку без fallback в `ProjectResolvedDraft` (`prepare_owner_draft_updates -> None` — не разрешение на прежний resolved-путь); `ProjectResolvedDraft`/`resolved_edits` остаются для XML resolved-документов, raw/не-полевых правок resolved-текста и корневого снимка без живого документа; существующие field-only resolved-черновики затронутых файлов переносятся в черновики-владельцы и удаляются в той же транзакции; живой resolved-документ обновляется как проекция (`owner_projected`), связанные открытые вкладки пересобираются, а после сохранения файла-владельца вкладки инвалидируются и пересобираются штатным механизмом зависимой пересборки; прямые `FieldEditIntent`/`RenameFieldIntent`/`DeleteFieldIntent`/`InsertFieldIntent` и `ResolvedDocumentSession.apply_field_edit`/`delete_field`/`rename_field`/`insert_field` ограничены XML (`ValueError` для LTX), устаревшие `PreparedFieldEdit`/`prepare_field_edit*`/`prepare_field_edits_batch` и старый line-edit путь карточки `item_browser` удалены (ADR-72) |
| Общие сервисы модулей | Действуют (ADR-68, ADR-70): `CacheApi`/`AssetsApi`/`LocalizationApi`/`TextureApi` в `sdk.features.*` с платформенными адаптерами в `ui/platform/sdk_bridge`, namespace-кэш над `CacheService` с платформенным отпечатком по `CacheDeps` (модуль не считает метки/подписи/SHA1), VFS-ассеты (`forest_files` по `forest.files`, `AssetsApi.file_exists` без прямых проб ФС в модуле) и эффективное чтение через `ctx.documents`, общий сервис локализации `DataServices`/`LocalizationService`, data-only DTO `LocalizationEntry`/`LocalizationTable`/`LocalizationSet` и операции поиска `ctx.localization.lookup`/index (алгоритмы — только в `core.localization`/`core.catalogs.localization`), текстуры DDS без Qt (`TextureApi.decode_region_worker()` — top-level callable без live-сервисов для процессного worker'а); канонический контракт — SDK-типы `TextureRegion`/`TextureInfo`/`TextureError`, декодер и worker — `core.api.graphics`/`core.graphics.dds`, `sdk_bridge.textures` только data-only переводит DTO/ошибки; `TextureRegion` живёт в `sdk.features.textures`; `TaskApi.process_map`/`process_workers`/`can_spawn_processes`, `TaskCancelled` |
| Домен item_browser | Предметный домен и UI принадлежат модулю `item_browser`: `modules/item_browser/domain/` использует только SDK/`ctx`; capability `items.catalog` и `item.section.dragdrop` реализует модуль; платформа предоставляет общие механизмы без предметных крючков (ADR-69) |
| Запись патчей | **экспериментальная**: `PATCH_WRITE_EXPERIMENTAL=True` (ADR-37); откат — `False`; паритет 19023/19024 не подтверждён |
| Данные проекта | схема `3`; поддерживается только текущая схема без миграций; карта изменённых строк черновиков; черновики текста/resolved — база + дельта строк `line-delta-v1` (ADR-62); resolved-черновик версии 5 с обязательными `sections` (provenance); старые форматы не читаются (ADR-65) |
| Кэш | `generated/cache-v2/*`; кэши старого формата не читаются (только пересборка) |
| Снимок VFS | `WorkspaceSession.snapshot_id`; смена overlay — новая ревизия |
| Патч и снимок | план предпросмотра и `expected_snapshot_id` записи привязаны к `forest.cache_id` (ADR-22); правки проекта отсекает токен предпросмотра на основе `overlay.revision_token` (`ace-overlay-v2`, ADR-58/61/63; в UI не читается) |

### LTX Override и наследуемые значения

- Если ключ объявлен в редактируемой секции, Override копирует
  файл-победитель и заменяет строку в копии.
- Если ключ наследуется, но целевая секция есть в файле-победителе,
  Override копирует файл и добавляет локальное переопределение в эту
  секцию. Секция-предок и соседние наследники не изменяются. Вставка
  новой строки-ключа в resolved-правке (например, добавление предмета в
  существующую секцию) обрабатывается так же: ключ добавляется в копию
  секции файла-победителя.
- Если целевой секции в файле-победителе нет, изменение (включая новый
  ключ) выражается DLTX-дельтой для корня загрузки.
- Если для DLTX-дельты не удаётся определить корень загрузки, план
  блокируется: патч, который не загрузится, не считается рабочим.
- Полная копия Override выравнивает отступы ключей и колонку `=` по
  стилю секции; значения, комментарии и черновики проекта не изменяются.
- Resolved-правка меняет только выбранные секции. Если правка
  строки-объявления секции-предка изменила бы унаследованное значение
  неизменённых секций-наследников, Override/DLTX-план добавляет им явное
  локальное переопределение со старым значением (например, при правке
  `[decoder] cost` секция `[recover_mutant_data_device]:decoder` получает
  `cost = 50`). Файл для локального переопределения ищется по реальному
  объявлению секции среди источников её строк, а не только по источнику
  заголовка resolved-вида. Обратная правка унаследованного значения в
  секции-наследнике добавляет локальную строку только в неё и не
  затрагивает предка. Новый ключ, добавленный в секцию-предка, ожидаемо
  наследуется её потомками и не считается незапланированным изменением.
  Полный round-trip остаётся строгим и сообщает о любом другом
  незапланированном изменении.

### Покраска LTX, операции и насечки

- Покраска LTX разделена на две части. UI-поток получает только View-часть:
  `styleText` красит запрошенную Scintilla область просмотра (и строку при
  правке), не запуская полный проход по файлу. Фоновый проход идёт в общем
  `ProcessExecutor` порциями по 64 КБ (`app.lexing.split_ltx_chunks`/
  `tokenize_ltx_chunk`, компактные style-runs через IPC); готовый кэш
  применяется к viewport при прокрутке без повторной токенизации.
  Операция `platform.lexer:<путь>` показывает прогресс фонового прохода и
  отменяется без блокировки UI: сохранение, открытие и ввод не ждут
  покраску.
- Полный проход сначала красит видимое окно редактора, затем остальной
  файл по порядку. Переход к строке из карточки предмета показывает
  подсветку без ожидания прохода с первой строки.
- При загрузке проекта отсутствующие карты изменённых строк черновиков
  пересчитываются фоновыми задачами; готовые диапазоны применяются к
  уже открытым вкладкам (`EditorTabs.set_change_ranges`).
- Открытие, синхронизация и перезагрузка проекта обновляют resolved-
  вкладку единым `refresh_resolved_view`: сохраняются `change_ranges`,
  `sources_visible`, dirty-состояние и позиция просмотра; перезагрузка
  обрабатывает каждую вкладку один раз.
- Сохранение файла, входящего в include/DLTX-поддерево открытого
  resolved-документа, а также файлового черновика raw LTX/XML того же
  `root_path` инвалидирует зависимую resolved-вкладку: на время
  фоновой пересборки вкладка получает `[read-only]` и «часики», после
  завершения документ подменяется с сохранением позиции просмотра, а на
  строки, изменённые относительно исходного текста, ставится карта
  изменений. Вкладки с несохранёнными правками или собственным
  resolved-черновиком автоматически не перезаписываются. Та же карта
  строится при открытии или восстановлении resolved-вкладки без
  собственного resolved-черновика: исходный resolved-текст собирается без
  overlay проекта и сравнивается с текущим, поэтому правки
  файлов-владельцев подсвечиваются и в ранее не открытой вкладке.
- Режим правки вкладок после создания/загрузки проекта: resolved-вкладки
  (включая файлы, подключённые через include, а не только корни дерева)
  пересобираются из проекта и становятся редактируемыми; сырой LTX
  (`[Raw]`) при активном проекте редактируется в черновике проекта (без
  проекта остаётся только для чтения через общий `can_edit_documents()`),
  DLTX-патч `mod_*.ltx` и raw XML также редактируются в черновике проекта.
  Правка raw LTX идёт буквально в файловый `ProjectDraft` без
  impact-анализа resolved-полей; owner-routing resolved-правки синхронизирует
  уже открытые raw-вкладки файлов-владельцев (`_sync_open_file_views`), не
  перетирая активный ввод. Перезагрузка вкладок проекта сохраняет
  readonly/уведомление сырой вкладки (`EditorTabs.reload_path` →
  `CodeEditor.show_text`), а у resolved-вкладки в режиме только для чтения
  показывается явное уведомление с причиной.
- Заголовок недоступного для правки документа получает тег
  `[read-only]` перед `[Res]`/`[Raw]` (и перед именем другого файлового
  документа); при разрешении правки тег снимается. Заголовок вкладки
  выводится из чистого базового имени, dirty-метка `* ` и `[read-only]`
  добавляются представлением вкладки (`EditorTabs`), а `session_tabs`
  сохраняет чистое имя без служебных префиксов.
- Текстовые и resolved-черновики хранятся как база + дельта строк
  (`line-delta-v1`, ADR-62): `DraftStore` пишет базу один раз и
  перезаписывает только дельту; `section_index` даёт список секций,
  затронутых переходом от предыдущего сохранения, в
  `SavedDraft.sections/full`. `stage_text_draft` не сериализует payload в
  UI-потоке: дельта и section-scope считаются в worker'е. Сохранение и
  автосохранение не снимают dirty, не публикуют устаревший
  `PROJECT_SAVED` и не разрешают waiter по старой ревизии; отложенный
  запрос сохраняет последний текст.
- `ProjectOverlay.revision_token` (ADR-63, версия `ace-overlay-v2`):
  digest `line_sources` кэшируется на overlay и разделяется scoped-
  проекциями; повторные ключи резолвера/каталога после сохранения не
  пересчитывают миллион строк. Активация пустого проекта без изменённых
  путей не вызывает полную инвалидацию кэша и лишнюю предсборку дерева.
- Сохранение resolved-документа идёт только через общего resolved-writer
  и общую очередь `request_project_save`/`ProjectService`
  (`SavedDraft kind="resolved"`, без прямых записей JSON из UI/модулей):
  no-op сохранение не увеличивает `revision`; `write_staged_draft == False`
  и ошибка пачки не оставляют частично помеченных сохранёнными
  черновиков; `mark_clean`/`mark_saved` не применяют устаревший текст.
- Запись текстовых черновиков сведена к одному async
  `ctx.documents.save_text_draft(...)` (ADR-55, SDK `0.23.0`): один
  файл — `(path, text, on_done=..., original_text=...)`, пачка —
  `(((path, text), ...), on_done=...)` с атомарным откатом. Ctrl+S,
  автосохранение, закрытие, single/batch идут через одну платформенную
  очередь (`ProjectSaveQueue`) и `ProjectService`: один активный воркер
  на путь, single во время batch и повторные вызовы не создают второй
  воркер (pending-замена сохраняет последний текст, в том числе перед
  закрытием/сменой проекта), откат пачки не перезаписывает более новую
  правку, а инвалидация после сохранения везде идёт через
  `_invalidate_saved_paths` без `mark_preview_stale`. Старые
  `write_project_text*` удалены без shim'ов; модули не содержат
  собственных очередей `_text_save_jobs`/`_field_jobs`.
- Сохранение asset-черновика (`ctx.projects.save_project_asset`) — один
  вызов: черновик обновляется в памяти, а JSON пишется общей очередью
  `request_project_save` в фоне (`SavedDraft kind="asset"` с
  `revision`/`size`); async-результат передаётся через
  `on_done(ok, error)` в UI-потоке (ADR-55). OGG не делает
  `update_project_asset + save_project_asset`. Asset-пути учитываются в
  `changed_paths` и инвалидации после сохранения (`_invalidate_saved`).
- Инвалидация кэшей идёт только через фасад
  `_invalidate_paths`/`_invalidate_resolver_cache` с единой политикой
  `mark_preview_stale`; контроллеры не вызывают `cache_control`
  напрямую, а смена/удаление проекта и откат инвалидируют кэш и
  помечают предпросмотр устаревшим ровно один раз.
- Фоновые задачи сведены к единому контракту `_run_task` (operation_key,
  title, owner/адаптер owner для модуля, depends_on, on_log,
  кооперативная отмена предыдущего handle, обработка ошибки запуска):
  модульные пакеты используют общий для пакета `TaskRunnerMixin`
  (`modules/*/tasks.py`), UI-контроллеры — `ui.platform.task_runner`.
  Активные зависимости `vfs.rebuild`/`vfs.prebuild` вычисляет один helper
  (`active_vfs_dependencies` в UI и `_vfs_dependencies` в модулях);
  сборка каталога предметов только ждёт активную предсборку VFS и не
  запускает новую при открытии окна (устаревший `system.ltx` резолвится
  самой задачей каталога, но при живом resolved-черновике повторный
  `assemble_resolved` не вызывается); частичная правка/сохранение одной
  секции обновляет её точечно и не помечает весь каталог устаревшим;
  локальные `_running`/`_inflight`/генерации, `_entry_refresh_tokens`,
  `_scan_revision`/`_filter_revision`/`_drop_revision`/`_fields_revision`,
  `_request_seq`/`_stale_seq`/`_project_seq`/`_root_resolve_seq` и
  прямые `tasks.run` в модулях/контроллерах удалены. Single-flight и
  отмена принадлежат `TaskService`; заменяющие операции включают
  уникальный токен запроса в `operation_key`, а устаревший результат
  отбрасывается по отменённому handle/снимку/проекту.
- Все VFS/проектные и доменные кэши сведены к `CacheService` (ADR-59):
  каталоги секций/include/цветов/локализации (`catalog.*`), XML-файлы,
  зависимости, скрипты и DXML (`xml.*`), ключи и результаты резолва
  (`resolve.*`), VFS-пути (`vfs.resolve`), имена патч-модов
  (`patching.names`, ограниченный LRU), предпросмотр патча
  (`project.preview`, ограничен 128 записями/32 млн символов), item- и
  localization-кэши. Ключ включает версию правил и `snapshot_id`;
  legacy single-flight и ручные кэши (`_inflight`, `_key_cache`,
  `_dep_cache`, `_preview_cache`, модульные `_fields_cache`,
  `_entry_blocks`, `_entry_refresh_inflight`) удалены; single-flight
  вычислений выполняет только `CacheService.get_or_compute`.
- Открытие файла сведено к каноническому `open_document(path, *,
  context, line=None, search=None, raw=False, quiet=False,
  request_id=None, owner=None)` (ADR-51, SDK `0.19.0`): дерево,
  контекстные меню, граф, карточка и SDK-методы вызывают только его;
  `FileOpenHandler` — явный абстрактный контракт, `TabSpec`/`open_tab`
  несут `source_path` и `request_id`. Старые входы открытия и
  `DocumentViewerApi`/`document.viewer.*` удалены без shim'ов.
- Открытие resolved-вкладок сведено к одному
  `ctx.documents.open_resolved_tab(..., document_format=None)` для LTX/XML
  и одному `ctx.documents.open_resolved_document(tab_id, line_number=None)`
  (ADR-52, SDK `0.20.0`); `open_xml_resolved_tab` и
  `ensure_resolved_document` удалены из публичного контракта и адаптеров.
  Общая фабрика `sdk.features.documents.make_tab_id`/`normalize_document_format`
  строит `tab_id` для LTX/XML, сырых вкладок, карточек и модулей;
  `item_browser` использует общий сервис `update_resolved_draft`,
  фабрику без локальных копий и единый raw-presenter (ADR-53, SDK
  `0.21.0`). Сохранены P0-02/P0-03/P0-08: формат XML
  при восстановлении, `sources_visible`/`change_ranges`/dirty/viewport,
  `request_id` только своего запроса и перерезолв после `PROJECT_CHANGED`.
- Показ сырого текста сведён к единому платформенному raw-presenter
  `ctx.ui.show_raw_text(..., tab_id, readonly, notice, line_number,
  request_id, owner)` (ADR-53, SDK `0.21.0`). Форматные обработчики
  отдают только метаданные `FileOpenHandler.raw_metadata(path) ->
  RawTextMetadata | None` (`title`, `tab_id`, `readonly`, `notice`);
  текст читает и показывает платформа. `open_document(..., raw=True)`
  для LTX/XML/OGG не использует generic default `TextEditorHandler`, а
  `show_text`, `LtxFileOpener.open_raw`/`_read_raw`, `XmlFileOpener.open_raw`
  и raw-параметр `FileOpenRouter.open` удалены без shim'ов.
- Чтение пользовательских данных сведено к единому
  `ctx.documents.read_effective_text(path) -> EffectiveText` и
  `ctx.documents.read_effective_bytes(path) -> EffectiveBytes`
  (ADR-54, SDK `0.22.0`). DTO несут `has_draft` и `exists` и различают
  отсутствие черновика и существующий пустой черновик; пустой черновик не
  подменяется оригиналом. Удалены `DocumentApi.read`/`read_project_text`,
  `PlatformApi.document_text`/`read_project_asset`,
  `ProjectApi`/`ProjectAssetsApi.read_project_asset` и
  `CoreApi.read_text`/`read_xml_text`; модули не содержат прямых
  `Path.read_*` и fallback-чтений. `LtxFileOpener._read_raw` отсутствует
  (ADR-53), сырой текст читает платформа через `read_effective_text`.
- Правка строк/полей/секций LTX сведена к единому движку
  `core.patching.ltx.document` (`apply_line_edit`, `edit_ltx_field`,
  `fit_sources`, `prepare_line_edit`); `app.documents` использует его через
  порт `core.api.documents`, `ResolvedDocumentSession` строит полевые
  правки тем же движком, а карточка `item_browser` не содержит отдельной
  `edit_section_text` и inline-подгонки `line_sources`. Публичная функция
  `edit_section_text` осталась только тонким адаптером порта к движку;
  публичный SDK не менялся.
- Разбор LTX/DLTX/секций/строк сведён к каноническому парсеру ядра
  `core.patching.ltx.document` и SDK-проекции `sdk.features.documents`
  (`parse_ltx_document`, `parse_section_header`, `parse_key_line`,
  `parse_value`, `split_csv`, `strip_comments`, `declared_sections`,
  `section_at_line`, `section_bounds`, `section_block`, `field_line`;
  ADR-56, SDK `0.24.0`). Модули и домен `item_browser` используют
  проекцию и не содержат частных парсеров; удалены
  `ItemViewerFeature._section_block`, регулярный
  `ItemCatalogService._section_block` и `_parse_document`/`_SECTION_RE`/
  `_KEY_RE` в `ogg_editor/sections.py`, а `core/tree/graph.py` переведён
  на ядровый разбор заголовков/ключей. Повторный `parse_key_line` в ядре
  удалён; `section_block` возвращает блок последнего объявления секции;
  зеркальные функции проверяются parity-тестами с ядром и `Resolver4`.
  Семантика `Resolver4` и формат данных не менялись.
- Именованные сырые вкладки (DLTX-патчи) восстанавливаются с прежним
  `tab_id`: маршрут открытия `.ltx` выбирает resolved-обработчик и не
  подменяет сырую вкладку.
- Открытие `.ogg` из дерева, проводника и через `audio.ogg.editor`
  идёт общим маршрутом `FileOpenRouter` → `SoundOpenHandler` →
  `ogg_editor.open`; обработчик возвращает реальный результат команды.
  Фоновые задачи проводника (`scan/filter/fields/section_drop`) включают
  ревизию в `operation_key`, отменяют предыдущую задачу и не применяют
  устаревший результат. Вкладка `.ogg` хранит только UI-состояние:
  данные и dirty-состояние принадлежат черновику проекта
  (`ctx.projects`/`ctx.documents`); `PROJECT_SAVED` обрабатывает один
  revision-aware обработчик модуля, а загрузка и внешняя правка
  разбирают payload одним helper-ом.
- Каталог записи патч-мода запоминается в `config/app.json`
  (`last_patch_dir`); диалог открывается в нём.
- Notepad++ всегда открывает файлы с `-ro`: внешний редактор не
  сохраняет правки в оригиналы ни при активном проекте, ни без него.
  Сборка+открытие resolved идёт единым платформенным путём
  (`platform.assemble:*`); `base` вызывает каноническую команду
  `platform.assemble_open`.
- Команды и действия сведены к одному обработчику (ADR-57): удалены
  мёртвые `common.*`, дубль `base.assemble_open`, неиспользуемые
  `base.open_*` и дубль команды открытия карточки предмета; меню,
  контекстные/файловые действия и команды ссылаются на один метод.
  «Открыть исходный файл» и «Открыть в Notepad++» для всех файлов
  принадлежат платформе; `base` оставляет только LTX/XML-действия и
  `base.section_graph`. Публичный SDK и `SDK_VERSION` (`0.24.0`) не
  менялись.
- Ревизия и подпись overlay сведены к одному источнику —
  `ProjectOverlay.revision_token` (ADR-58, SDK `0.25.0`): всегда
  непустой канонический SHA1 содержимого overlay, включая `source_files`,
  `resolved_edits` с `line_sources`, `new_files`, `asset_files` и
  `new_assets`; `revision` и `core.api.cache.project_overlay_signature`
  читают то же значение. `OverlayBuilder` не считает собственный токен,
  `overlay_content_signature` и дублирующие SHA1 в XML-резолвере и
  `patching/targets.py` удалены; проекции ядра идут через
  `ProjectOverlay.scoped`. `PreviewSnapshot.capture` один раз строит
  снимок и канонический overlay; токен предпросмотра использует
  `overlay.revision_token`, а `build_preview`/`preview_revision_token`/
  `write_preview` проверяют один и тот же токен (включая asset-only
  правки). По ADR-61 полный токен overlay читается/считается только в
  фоновых задачах; UI для инвалидации и ключей использует монотонную
  `ProjectService.content_revision` и не блокирует поток хешированием.
  Схема проекта и формат данных не менялись.
- `===INSTALL===.ps1` отказывается устанавливать ACE, пока запущен
  `ModOrganizer` (MO2): установка меняет `ModOrganizer.ini` и `gamedata`.
- Опасные изменения патча больше не подтверждаются отдельной модалкой
  и не занимают отдельную полосу в окне предпросмотра: их список идёт в
  журнал диагностики предпросмотра, а нажатие «Записать в патч-мод»
  передаёт эти ключи в `CommitAuthorization`. Прямой вызов записи без
  окна опасный патч не пишет.

### Прицелы оружия в просмотре предметов

- Прицельные варианты оружия (`1icon_layer` + `parent_section`, например
  `wpn_saiga12s_isg_0kp2`) группируются в один базовый экземпляр
  (`wpn_saiga12s_isg`); отдельными строками каталога они не показываются,
  но находятся поиском по своей секции и секции прицела. Поиск, открытие
  карточки и drag-and-drop варианта перенаправляются на базовое оружие.
- Секции без найденной секции прицела (в том числе `custom`-оружие)
  остаются самостоятельными предметами.
- У базового оружия в карточке (preview и вкладка) появляется кнопка с
  иконкой прицела; она открывает отдельное окно прицелов этого оружия.
  В окне показываются иконка и имя прицела из его секции и фиксированная
  модель полей: ключи, которые хотя бы у одного текущего прицельного
  варианта отсутствуют в базе или отличаются от неё. В строке показывается
  текущее значение варианта, поэтому можно менять и неизменённые поля
  (например, вес оружия); отсутствующий ключ показывается пустым и
  добавляется правкой. Карточка окна подключается к единому набору
  edit-колбэков `ItemViewerFeature` (как карточки основного окна и
  патронов): значения правятся через существующий конвейер черновиков
  `ctx.documents` в секции варианта, ключи фиксированной модели остаются
  только для чтения.
- Группировка и модель полей — доменные правила
  `modules/item_browser/domain/scope_variants.py`; DTO и capability `items.catalog`
  расширены аддитивно (`ItemWeaponScopeGroup`, `ItemWeaponScopeVariant`,
  `ItemCatalog.scope_groups`, `ItemCatalog.scope_field_keys`,
  `build_weapon_scope_variant`), SDK `0.18.0`; канонический вход
  открытия и единый `FileOpenHandler` — ADR-51, SDK `0.19.0`; единый
  вход resolved-вкладок и общая фабрика `tab_id` — ADR-52, SDK `0.20.0`;
  единый raw-presenter и метаданные форматов — ADR-53, SDK `0.21.0`;
  единый API чтения effective-текста/байтов — ADR-54, SDK `0.22.0`;
  единый write API черновиков (`save_text_draft`, resolved через очередь,
  asset-save с async-результатом) — ADR-55, SDK `0.23.0`; единый
  LTX/DLTX-парсер и SDK-проекция разбора (`sdk.features.documents`) —
  ADR-56, SDK `0.24.0`; единый канонический токен overlay и снимка
  предпросмотра — ADR-58, SDK `0.25.0`.

### Патроны оружия в просмотре предметов

- У оружия (`kind = w_*`, кроме `w_ammo`, `w_misc` и `w_base`, и не
  `show_ammo = false`) в карточке слева от кнопки прицела показывается
  кнопка с иконкой трёх патронов (альфа-маска, окрашенная цветом темы).
  Она открывает одно окно `WeaponAmmoWindow` на оружие. Навесное
  оборудование (`w_misc`: прицелы, глушители, подствольники) иконку
  патронов не получает.
- Текущие патроны оружия читаются из поля `ammo_class` его секции.
  Окно показывает их по умолчанию; флажок «Показывать все патроны»
  добавляет в галерею остальные патроны каталога (кроме `fake_ammo`).
  Добавление и удаление меняют только значение `ammo_class` через общий
  конвейер правок `ctx.documents`; иконки и секции патронов
  переиспользуются из уже загруженного каталога просмотра предметов.
- Карточка патрона использует единый набор edit-колбэков карточки
  предмета: поля и текст выбранного патрона правятся через
  `ctx.documents` в секции патрона, а не оружия; список и карточка
  синхронизируются после изменения проекции.
- Правила определения оружия/патронов и разбора `ammo_class` —
  `src/modules/item_browser/weapon_ammo.py`; окно зарегистрировано в
  `docs/architecture/windows.json`, публичный API SDK не менялся.

### Табличный вид просмотра предметов

- Окно просмотра предметов по умолчанию разворачивается на весь экран.
  В правом верхнем углу под заголовком — переключатель вида: «Обычные
  значки» (существующая галерея и карточка) и «Таблица»; поиск
  применяется с задержкой 200 мс.
- Поиск применяется с задержкой 200 мс; отправка по Enter применяет
  фильтр сразу, а пустая строка (включая пробелы) отменяет текстовый
  поиск и показывает все предметы согласно выбранному `kind`.
- Таблица строится по отфильтрованному каталогу (строка поиска и
  выбранные `kind` действуют и в таблице): первая колонка — «Имя секции»,
  далее — поля видимых строк, кроме названия/описания (`inv_name`,
  `inv_name_short`, `description`). Используется общий
  `ItemListModel`/`ItemFilterProxy`, без второго источника данных и
  без новых публичных API SDK.
- Ячейки таблицы, кроме «Имя секции», редактируются при активном проекте
  и доступном resolved-документе через тот же одиночный обработчик поля
  `ItemViewerFeature`, что и карточка (`ctx.documents`); модель не меняет
  `ItemEntry` локально. Пустая ячейка колонки добавляет поле в секцию;
  в режиме мультивыбора и переноса столбцов правка отключена. После
  изменения проекции таблица получает уведомление и перерисовывает
  значение и новые колонки.
- Положение столбцов таблицы редактируется по долгому удержанию ЛКМ по
  заголовку или через ПКМ-опцию «Редактировать положение столбцов»:
  над каждым столбцом, кроме «Имя секции», появляются кнопки `<<`, `>>`,
  `<`, `пин`, `>`; кнопка «Закрыть» заменяется красной акцентной кнопкой
  «Завершить редактирование положения столбцов» в одну строку.
  «Имя секции» всегда индекс 0 и закреплено. Закреплённые столбцы идут
  блоком сразу после него: пин переносит столбец в конец закреплённого
  блока, открепление — в начало незакреплённого; перемещение работает
  только внутри своей группы (между закреплёнными или между
  незакреплёнными), на границе групп недоступно. Индексы закреплённых
  столбцов сохраняются при смене `kind`/фильтра; отсутствующий или
  полностью пустой закреплённый столбец остаётся на месте пустым.
- Незакреплённые столбцы со всеми пустыми значениями ставятся в конец
  (после непустых) в пределах своего сегмента; закреплённые пустые
  остаются на месте. Пользователь может свободно переставлять любые
  незакреплённые столбцы; при смене `kind` или поиска авто-расположение
  пустых включается снова — чтобы столбец не уезжал, его закрепляют.
  Сброс к базовому порядку также включает авто-расположение.
- Положение столбцов сохраняется глобально (`config/layout.json` через
  `ctx.ui.save_state`) и отдельно для каждого проекта. Модуль
  регистрирует настройку проекта «Положение столбцов в просмотре
  предметов» (`item_browser.columns_position`): «Как сейчас» копирует
  глобальные настройки, «По умолчанию» сбрасывает к базовому порядку.
  Настройка использует существующий реестр `ProjectSetting` и
  `module_settings`, схема проекта не менялась.

### Мультиредактирование предметов

- В основном окне просмотра предметов кнопка «Мультиредактирование»
  включает табличный режим выбора: слева от имени секции появляются
  чекбоксы; клик мышью по строке или чекбоксу добавляет/убирает предмет
  без сброса остальных выбранных, есть «Выбрать видимые» и «Очистить».
  На этапе выбора окно остаётся активным: фильтр `kind` и переключение
  вида доступны; при смене `kind` текущий выбор сохраняется, а новый
  фильтр влияет на видимые строки и «Выбрать видимые». Блокируется только
  окно на время открытого окна мультиредактирования.
- Набор выбранных секций (`EditSet`) хранится в `ItemViewerFeature`,
  привязан к активному проекту/resolved-документу, переживает смену
  вида/фильтра и очищается при смене проекта или документа.
- Кнопка «Начать мультиредактирование (N)» открывает отдельное окно
  `ItemMultiEditDialog` (модально только для окна просмотра): список
  выбранных предметов, таблица полей со статусами «общее значение»,
  «разные значения» (с распределением) и «отсутствует у части»,
  фильтр полей. Названия и описания (`inv_name`, `inv_name_short`,
  `description`) исключены; защищённые `kind`, `parent_section`,
  `inv_grid_*` показываются только для просмотра. Доступны «Заменить
  значение», «Добавить отсутствующим», «Удалить поле» и для списковых
  значений (с разделителем `,`/`;`) — «Добавить элемент»/«Убрать
  элемент».
- Правки накапливаются в окне и применяются одной кнопкой «Применить
  изменения» (итог «N полей × M предметов») одной фоновой атомарной
  пакетной операцией через `ctx.documents.apply_resolved_edits_async` и
  `TaskService`; в окне показываются прогресс, отмена и ошибки. Весь
  пакет — один шаг undo/redo; ошибка или отмена откатывает весь пакет.
  После завершения обновляются табличный вид и открытые карточки.
- Пакетный движок — `core.patching.ltx.document.plan_ltx_field_batch`
  (один разбор документа, канонический движок полей), для больших
  документов планирование идёт через `ProcessExecutor` без передачи
  карты `line_sources`; фиксация LTX-полей — owner-routing в черновики
  файлов-владельцев, а `BatchFieldEditIntent(..., persist=False,
  owner_projected=True)` — проекция живого документа (ADR-72);
  `ProjectResolvedDraft` и `BatchFieldEditIntent` с записью остаются для
  XML resolved-документов, raw/не-полевых правок и корневого снимка без
  живого документа (ADR-66, ADR-72, SDK `0.27.0`).

### Атомарная запись JSON

- Настройки приложения (`config/app.json`), раскладка окон, предпочтения
  открытия, `config/modules.json` и метаданные проекта пишутся только
  через `app.json_io.write_json_atomic`.
- Временный файл получает имя `<name>.tmp.<pid>.<tid>`, при ошибке
  удаляется, целевой файл заменяется атомарным `os.replace`.

### Общие инфраструктурные helper-ы

- XML-экранирование/разэкранирование и разбор атрибутов тегов —
  `core.xml.text`; строковые таблицы пишутся только через
  `core.localization.append_localization_strings`,
  `edit_localization_text` и `localization_string_ids`. Поиск/перевод
  строк и префиксы индекса принадлежат `core.localization`
  (`translate_string`/`lookup_string_entry`/`lookup_table`) и
  `core.catalogs.localization` (`index_text`/`index_entry`/`index_prefix`);
  SDK DTO локализации — только данные, а модуль получает операции через
  `ctx.localization.lookup`/`index_text`/`index_entry`/`index_prefix`
  (ADR-70).
- Безопасное имя файла/тега — `core.tools.text.safe_filename_component`;
  каталог portable-приложения и кандидаты `configs` —
  `app.paths.application_root`/`config_dir_candidates`; каталог снимка —
  `core.tools.fs.forest_config_dir`.
- Относительный путь файла VFS — единая политика
  `core.tools.fs.forest_rel_path`: `forest.rel_paths` → путь относительно
  `forest.scan_dir` через `core.tools.fs.rel_path` → имя файла.
  `TreeServices.rel_path`/`relative_path`/`forest_files`,
  `core.tree.query` и `core.patching.targets.xml_relative_path` используют
  её; `TreeServices` и адаптер `ctx.assets` только делегируют
  каноническим владельцам `core.tools.fs`/`core.tools.text`/
  `core.tools.vfs` (без промежуточного слоя `core.api.vfs`), а
  `core.api.vfs` остаётся портом-реэкспортом для `app`.
- Тема и подсказки используют общие `theme_service()`/палитру и
  helper-ы `ui.platform.hints.helpers`/`triggers.token_end`.
- Метаданные активного проекта меняются только через
  `ProjectService._update_project_metadata` с откатом при ошибке
  записи. Карта изменённых строк text/resolved планируется одним
  `_schedule_change_map`; asset-путь в предпросмотре считает
  `ProjectAssetRegistry.relative_for_path`; ключ resolved-черновика
  строит только `app.projects.models.resolved_key`.
- Процессные пулы приложения и предсборки создаются единым входом
  `core.api.parallel.create_process_pool(context, processes=...)`.
  Результаты читаются через `SimpleQueue.get()` (`recv_bytes()` →
  `bytes`), а не через `Connection.recv()` с временным `memoryview`:
  в CPython 3.10 сборка мусора во время распаковки результата могла
  аварийно завершить процесс при открытии окна просмотра предметов или
  фоновой сборке (gh-77894).
- Подсветка журнала диагностики создаёт `QTextCharFormat` отдельно и
  присваивает его `selection.format`: запись `selection.format.set...` в
  PyQt5 образует цикл `ExtraSelection ↔ QTextCharFormat`, сборка которого
  GC в фоновом потоке аварийно завершает процесс.
- Автоматический циклический GC отключён в `bootstrap`; поколения
  собирает `ui.platform.gc_scheduler.MainThreadGcScheduler` таймером в
  потоке `QApplication` (частая сборка поколения 0 и периодическая полная).
  Это исключает финализацию PyQt-циклов в рабочих потоках `TaskService`
  во время фоновых задач вроде подсказок или предсборки.

### Лут из трупов (death_loot)

- Модуль `death_loot` («Инструменты → Настроить лут из трупов») показывает и правит
  таблицу дропа из `items/settings/death_generic.ltx` с учётом include,
  DLTX, overlay и наследования секций.
- Секции, упорядоченные родители и происхождение значений приходят из
  `ctx.services.assemble_resolved(..., include_sections=True)` (ADR-67):
  `ResolvedLtxResult.sections` содержит `parents` и для каждого значения
  `source_section`/`parent`/`chain`; каскад нескольких родителей считается
  той же семантической моделью `Resolver4`. В SDK `0.32.0` эта модель
  передаётся в живой resolved-документ как provenance (`sections` у
  `open_resolved_tab`/`update_resolved_draft`, `ResolvedDraftInfo.sections`),
  сохраняется в resolved-черновике версии 5 (`sections`) и используется
  платформенным impact-анализом (ADR-71); без provenance LTX-семантическая
  правка возвращает явную ошибку. LTX-поля хранятся в черновиках
  файлов-владельцев; при недоступном владельце — явная ошибка без fallback
  в `ProjectResolvedDraft` (ADR-72).
- Окно: слева группы «Базовые секции» / «Лут-секции» (фракция по
  алфавиту, ранги в игровом порядке, приватные снизу) / «Служебные
  секции» с подчёркнутыми полужирными заголовками, поиск и мультифильтр
  `kind`; справа режимы «Значки» и компактная «Таблица»
  (без иконок, при расширении окна — больше колонок); предметы
  отсортированы по алфавиту отображаемого имени. «Режим поиска»:
  «По секции» (текущая секция) и «Общий» — поиск предмета по всем
  секциям в процессном worker'е (`ctx.tasks.run_process`) с таблицей
  результатов «Предмет | Секция | Шанс | Кол-во | Исп. | Источник» и
  теми же бейджами происхождения; двойной клик переходит в найденную
  секцию. У предмета
  редактируются шанс `0..1`, количество из `[item_count]` и количество
  использований для multiuse-предметов (`__N` в ключе скрыт, показываются
  имя/иконка базовой секции). Предметы с эффективным шансом `0.0` скрыты.
- Бейджи «локально» / «унаследовано от `[source]`» / «переопределено»;
  клик по бейджу и ссылкам родителей/наследников переводит на секцию.
  Для унаследованного значения бейдж ведёт в секцию-источник, а
  промежуточный родитель указывается в тултипе строкой «Через родителя».
  Ссылки в шапке используют токен темы `link` — тёмно-сиреневый
  `#C586C0` из палитры Visual Studio 2022 Dark+.
  Предметы, чьей секции нет в `system.ltx` (с учётом суффикса `__N`:
  `drug_coagulant__1` → `drug_coagulant`), показываются ID в мягком
  акцентном цвете кнопок темы (`accent`).
- Правки шанса и других семантических полей идут через канонический
  платформенный impact-конвейер (`ctx.documents.apply_resolved_edits_async`
  и полевые входы): наследников, стратегию, подтверждение и атомарное
  применение определяет платформа (ADR-71). Режим шага: явный режим >
  настройка проекта `platform.inheritance_edit_policy` > встроенный
  `preserve_children`. `_edit_chance` передаёт явный `ask`; при
  необходимости платформа открывает generic-диалог
  `ResolvedInheritanceDialog` (владелец — платформа): наследники,
  «Было/Станет», ручная правка значений, «НЕ применять к наследникам» и
  «Отмена», которая отменяет весь пакет без частичных правок.
  `_edit_uses` передаёт `preserve_children` и `blocking_value="0.0"` для
  нового ключа (старый ключ — `delete` для локального без родителя, иначе
  `set 0.0`); `_add_item` — явный `propagate_children` с
  `blocking_value="0.0"`, а исключённые секции добавляются как
  `preserve_children` с `0.0`; `_delete_item` использует проектный режим.
  Собственного обхода наследников, симуляции каскада и доменного диалога
  родителя в модуле нет.
- Удаление (ПКМ) ставит локальный шанс `0.0` (через канонический вход с
  проектным режимом); добавление — drag-and-drop из `item_browser` или
  выбор из каталога, затем окно `AddItemDialog` с параметрами (шанс,
  количество, использования), поиском по имени секции, предпросмотром
  секций, где предмет появится в итоге, и кнопками «Добавить»/«Отмена».
  Предпросмотр и список секций-кандидатов строятся по отчёту платформы
  `ctx.documents.analyze_resolved_edits_async` (read-only, без локальной
  симуляции каскада; устаревшие колбэки/закрытый диалог защищены токеном).
  Клик по наследнику исключает его из добавления, кнопка «Не добавлять в
  другие секции» исключает всех, кроме секции назначения (после нажатия
  меняет надпись на «Добавить во все секции»). Шанс по умолчанию `1.0`;
  при отсутствии добавляются `[item_count] = 1, 1` и
  `[clean_body] = 0.0`. В режиме «Значки» карточки каждой строки
  выравниваются по самой большой карточке этой строки; высота строк может
  различаться. Нижний блок карточки прижат к низу: бейджи в строке на
  одной линии и идут сразу под последним полем (зазор не больше 20 px),
  без пустоты под ними; свободная высота остаётся между иконкой и
  названием.
- Окна модуля: `DeathLootWindow`, `ItemPickerDialog`, `AddItemDialog`;
  `ResolvedInheritanceDialog` — платформенный диалог (owner `platform`),
  не окно модуля. Зависимость модуля — capability `items.catalog`
  (`>= 1.2.0`), `sdk.min = 0.32.0`.

### Открытые пункты

- 8.3: 19023/19024 не локализовано; нужен игровой дамп.
- Поколенческая очистка дискового кэша.
- Активного legacy-долга `getattr`/`callable` в
  `docs/architecture/legacy-baseline.json` нет (`counts: {}`); новые
  нарушения не допускаются. UI-доступ к патч-моделям и UI-diff закрыты.
- UI-поток: `tests/test_ui_thread_contract.py` печатает тяжёлые вызовы
  вне `ctx.tasks` и замеры больших списков; ориентиры 50/16 мс —
  стремление, отчёт — `generated/ui-thread-budget.txt`.
- UI-поток: атомарная запись нескольких черновиков сведена к единому
  `save_text_draft` (ADR-55), сырая правка строки — ADR-44
  (`apply_resolved_line_edit_async`); LTX-полевые правки идут
  impact/owner-routing (ADR-71/ADR-72). Открытие сырого LTX, загрузка
  вкладки OGG, чтение текста по умолчанию и добавление/правка OGG
  вынесены в `ctx.tasks`; статический отчёт
  `tests/test_ui_thread_contract.py` для модуля предметов пуст.
- Дерево файлов (главное окно и предпросмотр патча) по умолчанию
  сортируется по имени по возрастанию (колонка «Имя»); сортировка
  «Файлов в дереве» по убыванию остаётся явным пунктом меню «Вид».
- UI-поток: журнал диагностики вставляет многострочные stack trace
  одним `insertText`, батчит подсветку и не перестраивает extra
  selections на каждое сообщение; дерево файлов кэширует иконки,
  наполняет папки порциями по 100 элементов за проход event loop и
  перекрашивает только изменившиеся пути проекта.
- UI-поток: watchdog при паузе heartbeat пишет стеки всех Python-потоков
  (главного/UI и фоновых), чтобы было видно, какой поток или задача занял
  UI-поток/GIL; поток самого watchdog исключён из отчёта.
- Переименование и правка поля в карточке предмета (включая добавление и
  удаление строки из контекстного меню) идут семантическими входами
  `ctx.documents` (`apply_resolved_field_edit_async`/
  `rename_resolved_field_async`/`apply_resolved_edits_async`); impact-анализ
  наследования и режим проекта выполняет платформа, локального каскада и
  второго writer'а нет (ADR-71); provenance документа обязателен для
  LTX-семантических правок и сохраняется в resolved-черновике версии 5.
  Сырые `apply_resolved_line_edit_async` остаются только для подлинно сырых
  строковых операций; полевое изменение в строке платформа сама направляет
  в impact-конвейер с режимом проекта по умолчанию, а без provenance или
  при недоступном файле-владельце возвращает явную ошибку без fallback в
  `ProjectResolvedDraft` (ADR-72).
- Первое изменение текста предмета создаёт project-XML; поля
  `inv_name`/`inv_name_short`/`description` переводятся на проектные
  ключи семантическими правками полей через `ctx.documents`.
- Процессные правки resolved-документа передают только текст, секцию и
  новое значение: карта `line_sources` (миллион ссылок для `system.ltx`)
  и разобранный `LtxDocument` через IPC не пересылаются. Родитель
  прикрепляет прежнюю карту источников к готовому тексту; это убирает
  многомегабайтный pickle и GIL-паузу при первом изменении карточки.
- GIL-долг: `TaskService` остаётся пулом потоков для I/O и лёгких задач.
  Для CPU-heavy Python в `app.processes` есть общий `ProcessExecutor`
  (spawn-пул): каталог предметов, DDS-иконки и semantic diff resolved-
  текста уже выполняются в процессах. Число процессов настраивается в
  «Файл → Настройки приложения»: 3–90% доступных процессоров, по
  умолчанию 75%; настройка хранится в `config/app.json`.
- Общий `ProcessBudget` делят `ProcessExecutor` и `PrebuildService`:
  одновременная предсборка и прикладная CPU-задача не превышают
  выбранный лимит. В замороженной сборке вызывается
  `multiprocessing.freeze_support()`, поэтому spawn остаётся доступен.
- Подготовка impact-плана и строки resolved-документа
  (`prepare_impact_batch_target_job`/`prepare_line_edit_target_job`), а также
  семантический анализ resolved-черновиков в предпросмотре патча идут
  через `ProcessExecutor`.
- Планирование/генерация patch preview и полный Resolver4 round-trip
  также могут выполняться через `ProcessExecutor`: процессные worker'ы
  `core.api.patch_jobs` создают `PatchServices`/адаптер внутри процесса,
  а родитель сохраняет provenance-токен отчёта. Форматирование
  Override-копии (`format_ltx_indentation`) выполняется в этом же
  процессе; для режима override процесс используется даже на малых
  файлах.
- Прямых `multiprocessing.Pool` в `ItemIconService` и `ProjectService`
  больше нет; их прежние fallback-пулы удалены.
- Для модулей добавлен `ctx.tasks.run_process(fn, *args, ...)`
  (ADR-47, SDK `0.17.0`): top-level picklable CPU-функция выполняется в
  общем процессе, а operation/owner/отмена остаются у `TaskService`.
- Полнотекстовый поиск по VFS («Инструменты → Поиск по файловой
  системе», `Ctrl+Shift+F`) имеет один канонический
  движок и агрегацию `core.tools.text_search.search_text_files`
  (`search_text_file_job` — проверка файла); `app.search.VfsSearchService`
  только исполняет пачку файлов через `ProcessExecutor`. Прогресс, отмена и
  `snapshot_id`/`overlay_revision` остаются у `TaskService`; UI вызывает
  единственный `search_service.search_text` без fallback на синхронный
  `TreeServices.search_text`. Поиск внутри файла во всех редакторах идёт
  через одну панель `EditorFindBar` с общим debounce и навигацией.
- Core-построение графа связей также ушло в процесс
  (`core.api.graph_jobs`): module contributors собираются в родителе
  поверх готового `SectionGraph`. Граф читает только уже подготовленный
  prebuild-кэш и не запускает Resolver4 по корням. Отмена передаётся в
  процесс через cancel-sentinel и проверяется между файлами/корнями.
- Остаточный GIL-долг: только CPU-код module contributors, который
  выполняется в родителе по определению — это живое расширение графа,
  а не чистый проход по данным.

### Legacy-карантин

Активных слойных исключений **нет**.
`UI_CORE_IMPORT_ALLOWLIST` пуст; прямые импорты `core` из `ui` запрещены.
`ogg_editor.requires base` — намеренная зависимость ADR-35, а не
исключение. Legacy-конструкторы `cache`/`resolved_cache`/`FileCacheSystem`
удалены (ADR-65); production, тесты и tools работают через `CacheService`
и `cache_service`.

Машинный список legacy-долга — `docs/architecture/legacy-baseline.json`
(сейчас `counts` пуст, активных исключений нет). Baseline может только
уменьшаться; рост — ошибка `tools/arch.py check`.

---

## 3. Протокол AI-агента

1. Прочитай `README.md`, `AGENTS.md`, релевантные целевую архитектуру и
   инструкцию.
2. Перед правкой выполни `python -m tools.arch plan <paths>`.
3. Проведи инвентаризацию дублей и зафиксируй канонический вход.
4. Заполни карточку изменения: `Layer / Owner / Canonical entry /
   Duplicate audit / Data / Public API / Snapshot / Heavy op / Tests /
   Rules / ADR`.
5. После выполнения задачи обязательно актуализируй затронутые текущие
   документы: карту, статус, ссылки, примеры API, README и инструкции.
   Нормативные изменения целевой архитектуры/ADR — только через STOP.
6. Перед завершением выполни `python -m tools.verify`.
   Задача не выполнена, пока `verify` не напечатал `ARCH OK`.

Инструкции:

- [Работа с приложением](Инструкция%20для%20нейросети%20—%20работа%20с%20приложением.md) — слои, запреты, тяжёлые операции, кэш, патчи, тесты и stop-условия.
- [Создание модулей](Инструкция%20для%20нейросети%20—%20создание%20модулей.md) — манифест, lifecycle, capabilities, ответственность и SDK.

Обе инструкции обязательны для AI-агента при изменении приложения или
добавлении модуля.

---

## 4. Исторические материалы

- `docs/archive/docs/history/` — журнал миграции и старые отчёты (локально);
- `docs/archive/docs/adr/` — полные тексты старых ADR (локально);
- `docs/archive/docs/old/` — исторические документы (локально);
- `docs/baseline/` — машиночитаемый baseline и манифест.

Эти материалы не являются источником правил и не должны цитироваться как
актуальный контракт.

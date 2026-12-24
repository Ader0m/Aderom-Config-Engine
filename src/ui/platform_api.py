# -*- coding: utf-8 -*-
"""
PlatformApi — сервисы UI-платформы и точка регистраций для SDK.

Именно этот объект модуль видит как ctx.ui.
"""

from pathlib import Path
import traceback

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QApplication,
    QDialog,
    QDockWidget,
    QFileDialog,
    QMessageBox,
)

from sdk.features.projects import (
    AssetDraftInfo,
    ProjectChanged,
    ProjectSetting,
    ProjectSettingChoice,
)
from sdk.kernel.registrations import RegistrationHandle
from sdk.ui import DockSpec, TabSpec, WindowSpec
from sdk.contracts import (
    AppPaths,
    FileOpened,
    FileOpenFailed,
    SnapshotChanged,
    TreeReady,
)
from sdk.contracts.events import Events, PLATFORM_OWNER
from sdk.contracts.forest import unwrap_forest

from app.paths import PathsAdapter
from app.projects import (
    ProjectAssetRegistry,
    ProjectFileReaderRegistry,
    ProjectService,
    ProjectSettingsRegistry,
)
from app.settings import AppSettings
from app.workspace import SnapshotService, WorkspaceSession

from .app_settings import AppSettingsDialog
from .file_open_router import FileOpenRouter, normalize_context
from .input_bindings import MouseBindingManager, ShortcutManager
from .module_windows import ModuleWindowManager
from .controllers.project_controller import ProjectControllerMixin
from .controllers.project_save_queue import ProjectSaveQueue
from .controllers.resolved import (
    DEFAULT_INHERITANCE_MODE,
    INHERITANCE_MODE_ASK,
    INHERITANCE_MODE_PRESERVE,
    INHERITANCE_MODE_PROPAGATE,
    INHERITANCE_POLICY_SETTING_KEY,
    ResolvedDocumentMixin,
)
from .controllers.section_card import SectionCardMixin
from .platform.operations import OperationRegistry
from .platform.registration import RegistrationHub
from .platform.tree_summary import summarize_forest


def _is_platform_owner_value(owner):
    return owner is None or str(owner) in ("", PLATFORM_OWNER)


def _dock_area_name(window, dock):
    try:
        area = window.dockWidgetArea(dock)
    except Exception:
        return ""
    return {
        Qt.LeftDockWidgetArea: "left",
        Qt.RightDockWidgetArea: "right",
        Qt.BottomDockWidgetArea: "bottom",
    }.get(area, "")


def _coerce_paths(paths):
    """Привести пути композиционного корня к контракту ``ctx.paths``."""
    if isinstance(paths, PathsAdapter):
        return paths
    if paths is None:
        base = Path.cwd()
        return PathsAdapter(
            AppPaths(
                app_dir=base,
                generated_dir=base / "generated",
                projects_dir=base / "projects",
            )
        )

    app_dir = Path(getattr(paths, "app_dir", Path.cwd()))
    generated_dir = Path(
        getattr(paths, "generated_dir", app_dir / "generated")
    )
    projects_dir = getattr(paths, "projects_dir", None)
    if projects_dir is None:
        projects_dir = app_dir.parent / "projects"
    return PathsAdapter(
        AppPaths(
            app_dir=app_dir,
            generated_dir=generated_dir,
            projects_dir=Path(projects_dir),
        )
    )


class PlatformApi(
    ProjectControllerMixin,
    ResolvedDocumentMixin,
    SectionCardMixin,
):
    def __init__(
        self,
        events,
        commands,
        tasks,
        services,
        paths,
        hints=None,
        snapshot_service=None,
        operations=None,
        window_service=None,
        app_settings=None,
        process_executor=None,
    ):
        self.events = events
        self.commands = commands
        self.tasks = tasks
        self.services = services
        self.paths = _coerce_paths(paths)
        self.hints = hints
        self._module_loader = None
        self.window_service = window_service
        self.app_settings = app_settings or AppSettings()
        self.process_executor = process_executor
        if operations is None:
            operations = getattr(tasks, "operations", None)
        self.operations = operations or OperationRegistry()

        self.router = FileOpenRouter(
            preferences_path=(
                self.paths.app_dir / "config" / "file_open.json"
                if paths is not None
                else None
            )
        )
        self._window_manager = ModuleWindowManager(
            layout=window_service
        )
        self._docks = {}
        self._dock_specs = {}
        self._window_states = {}
        self._shortcut_manager = ShortcutManager(self.trigger_action)
        self._mouse_manager = MouseBindingManager(self.trigger_action)

        self.window = None
        self.registrations = RegistrationHub()
        self._log_buffer = []

        projects_dir = self.paths.projects_dir
        self.asset_types = ProjectAssetRegistry()
        self.project_setting_registry = ProjectSettingsRegistry()
        self.project_setting_registry.register(
            ProjectSetting(
                key=INHERITANCE_POLICY_SETTING_KEY,
                label="Изменение родителей",
                kind="choice",
                default=DEFAULT_INHERITANCE_MODE,
                choices=(
                    ProjectSettingChoice(
                        value=INHERITANCE_MODE_PRESERVE,
                        label="Сохранять значения наследников",
                    ),
                    ProjectSettingChoice(
                        value=INHERITANCE_MODE_PROPAGATE,
                        label="Применять значение к наследникам",
                    ),
                    ProjectSettingChoice(
                        value=INHERITANCE_MODE_ASK,
                        label="Ручной контроль",
                    ),
                ),
                description=(
                    "Режим по умолчанию для правок resolved-полей без "
                    "явного режима шага."
                ),
            ),
            owner="platform",
        )
        self.file_readers = ProjectFileReaderRegistry()
        self.project = ProjectService(
            projects_dir,
            asset_registry=self.asset_types,
            file_readers=self.file_readers,
            process_executor=process_executor,
            cache_service=getattr(services, "cache_service", None),
        )
        self.workspace = WorkspaceSession(
            getattr(services, "tree", services) if services is not None else None,
            snapshot_service=snapshot_service or SnapshotService(),
        )
        # Корни, которые нужно пересобрать после последней точечной
        # инвалидации. ``None`` — сборка всего леса.
        self._project_prebuild_roots = None
        # Был ли уже построен предпросмотр патча для активного проекта:
        # после него пункт меню называется «Пересобрать патч».
        self._patch_preview_ready = False
        # Асинхронная запись патч-мода: один активный проход.
        self._patch_preview_dialog = None
        self._patch_preview_theme_sub = None
        # Окно предпросмотра живёт между открытиями: инвалидация файлов
        # проекта только помечает его данные устаревшими.
        self._patch_preview_stale = False
        self._patch_preview_snapshot = ""
        self._patch_preview_token = ""
        self._patch_preview_content_revision = 0
        self._patch_preview_epoch = 0
        self._patch_log_lines = []
        self._close_pending = False
        self._close_flush_project = None
        self._close_flush_failed = False
        self._closing = False
        self._prebuild_last_state = "idle"
        self._prebuild_last_signature = None
        # Единое состояние очереди сохранения проекта (общий проход
        # autosave/request_project_save, текстовые записи, отложенные
        # замены и ожидающие asset-callback'и).
        self._save_queue = ProjectSaveQueue()
        # «Сформировать патч» ждёт завершения сохранения и повторяется.
        self._patch_preview_after_save = False

        # Отложенная навигация: ключ — id запроса открытия.
        # Несколько запросов на один путь не перетирают друг друга:
        # путь -> очередь id, а событие FILE_OPENED/FAILED несёт request_id.
        self._file_request_seq = 0
        self._pending_file_actions = {}
        self._pending_file_request_ids = {}
        self._active_file_contexts = []

        # Живые resolved-документы: один владелец текста на tab_id.
        self._resolved_documents = {}
        # Открытые read-only карточки секций: один экземпляр на
        # (вкладка, секция). Повторный запрос поднимает существующую.
        self._section_cards = {}
        self._section_card_contexts = {}

        # Очереди фоновых правок resolved-документов по tab_id.
        self._resolved_edit_queues = {}
        self._resolved_edit_active = set()

        self._file_opened_sub = events.subscribe(
            Events.FILE_OPENED,
            self._on_file_opened,
        )
        self._file_open_failed_sub = events.subscribe(
            Events.FILE_OPEN_FAILED,
            self._on_file_open_failed,
        )
        self._tab_closed_sub = events.subscribe(
            Events.UI_TAB_CLOSED,
            self._on_tab_closed,
        )
        # Закрытие dirty-вкладки сохраняет зафиксированный текст общей
        # задачей. Отдельная подписка не расширяет контракт
        # _on_tab_closed для частичных хостов (карточки, тесты).
        self._tab_closed_save_sub = events.subscribe(
            Events.UI_TAB_CLOSED,
            self._save_after_tab_close,
        )
        self._project_changed_sub = events.subscribe(
            Events.PROJECT_CHANGED,
            self._on_project_changed,
        )

        commands.register("ui.editor_undo", self.request_editor_undo)
        commands.register("ui.editor_redo", self.request_editor_redo)
        commands.register("ui.editor_find", self.request_editor_find)


    # -------------------------------------------------- запросы открытия
    def _path_key(self, path):
        """Нормализовать путь для сопоставления запроса и события."""
        return self.paths.key(path)

    def _next_file_request_id(self):
        self._file_request_seq += 1
        return self._file_request_seq

    def _queue_file_action(self, path, kind, value, request_id=None):
        """Запомнить навигацию и вернуть id запроса открытия."""
        if request_id is None:
            request_id = self._next_file_request_id()
        request_id = int(request_id)
        if request_id > self._file_request_seq:
            self._file_request_seq = request_id
        key = self._path_key(path)
        self._pending_file_actions[request_id] = (key, kind, value)
        ids = self._pending_file_request_ids.setdefault(key, [])
        if request_id not in ids:
            ids.append(request_id)
        return request_id

    def _discard_file_request(self, request_id):
        record = self._pending_file_actions.pop(int(request_id or 0), None)
        if record is None:
            return False
        key = record[0]
        ids = self._pending_file_request_ids.get(key)
        if ids:
            try:
                ids.remove(int(request_id))
            except ValueError:
                pass
            if not ids:
                self._pending_file_request_ids.pop(key, None)
        return True

    def _discard_file_requests_for_path(self, path):
        key = self._path_key(path)
        ids = self._pending_file_request_ids.pop(key, ())
        for request_id in ids:
            self._pending_file_actions.pop(request_id, None)
        return len(ids)

    def _oldest_file_request_id(self, path):
        key = self._path_key(path)
        ids = self._pending_file_request_ids.get(key) or ()
        return int(ids[0]) if ids else 0

    def _active_file_request_id(self):
        if not self._active_file_contexts:
            return 0
        return int(self._active_file_contexts[-1]["request_id"] or 0)

    def current_file_request_id(self):
        """id текущего запроса открытия (0 вне обработчика)."""
        return self._active_file_request_id()

    def current_file_owner(self):
        """Владелец текущего запроса открытия (<platform> вне обработчика)."""
        if not self._active_file_contexts:
            return PLATFORM_OWNER
        return str(
            self._active_file_contexts[-1]["owner"] or PLATFORM_OWNER
        )

    def _resolve_file_request_id(self, path, request_id=None, claim=False):
        """Выбрать request_id для события открытия.

        ``request_id`` передан явно — используем его. Иначе берём активный
        запрос (синхронный обработчик) или, если ``claim``, самый старый
        ожидающий запрос для этого пути (асинхронный обработчик).
        """
        if request_id is not None:
            return int(request_id or 0)
        active = self._active_file_request_id()
        if active:
            return active
        if claim:
            return self._oldest_file_request_id(path)
        return 0

    def _make_file_request_context(
        self,
        request_id,
        owner=None,
        path=None,
    ):
        return {
            "request_id": int(request_id or 0),
            "owner": str(owner or PLATFORM_OWNER),
            "path_key": self._path_key(path) if path is not None else None,
            "failed": False,
        }

    def _run_file_request_context(self, context, opener):
        self._active_file_contexts.append(context)
        try:
            return bool(opener())
        finally:
            if self._active_file_contexts:
                self._active_file_contexts.pop()

    def _run_file_request(self, request_id, opener, owner=None):
        """Выполнить открытие, привязав к нему request_id и владельца."""
        context = self._make_file_request_context(request_id, owner)
        return self._run_file_request_context(context, opener)

    def _pop_oldest_file_request(self, path):
        key = self._path_key(path)
        ids = self._pending_file_request_ids.get(key)
        if not ids:
            return None
        while ids:
            request_id = int(ids.pop(0))
            record = self._pending_file_actions.pop(request_id, None)
            if record is None:
                continue
            if not ids:
                self._pending_file_request_ids.pop(key, None)
            return request_id, record[1], record[2]
        self._pending_file_request_ids.pop(key, None)
        return None

    def _clear_pending_file_actions(self):
        self._pending_file_actions.clear()
        self._pending_file_request_ids.clear()

    # -------------------------------------------------- регистрации (SDK)
    def register_menu(self, menu_title, label, callback, shortcut=None,
                      action=None, owner=None):
        return self.registrations.register_menu(
            menu_title,
            label,
            callback,
            shortcut,
            action,
            owner=owner,
        )

    def register_tree_context_action(self, label, handler, predicate=None,
                                     owner=None):
        """Добавить действие в контекстное меню дерева.

        ``predicate(path)`` — необязательный фильтр: действие показывается
        только для путей, для которых он вернул truthy.
        """
        return self.registrations.register_tree_context_action(
            label,
            handler,
            predicate,
            owner=owner,
        )

    def register_file_action(self, label, handler, predicate=None,
                             owner=None):
        """Действие в контекстном меню вкладки файла.

        ``handler(path)`` вызывается платформой; имя модуля и его команды
        здесь не участвуют.
        """
        return self.registrations.register_file_action(
            label,
            handler,
            predicate,
            owner=owner,
        )

    @property
    def file_actions(self):
        return self.registrations.file_actions

    def register_editor_section_action(
        self,
        label,
        handler,
        shortcut=None,
        predicate=None,
        owner=None,
    ):
        """Зарегистрировать действие редактора над секцией под курсором."""
        action_handle = self.registrations.register_editor_section_action(
            label,
            handler,
            shortcut,
            predicate,
            owner=owner,
        )
        handles = [action_handle]
        if shortcut:
            handles.append(
                self.register_shortcut(
                    shortcut,
                    lambda value=str(label): (
                        self.run_editor_section_action(value)
                    ),
                    scope="editor",
                    owner=owner,
                )
            )

        def dispose():
            for handle in reversed(handles):
                handle.unsubscribe()

        return RegistrationHandle(dispose, str(owner or ""))

    @staticmethod
    def _editor_section_predicate_allows(predicate, context):
        if predicate is None:
            return True
        try:
            return bool(predicate(context))
        except Exception:
            return False

    def _iter_editor_section_actions(self, context, label=None):
        """Единый отбор действий редактора по метке и predicate."""
        wanted = None if label is None else str(label)
        for action_label, handler, _shortcut, predicate in (
            self.registrations.editor_section_actions
        ):
            text = str(action_label)
            if wanted is not None and text != wanted:
                continue
            if not self._editor_section_predicate_allows(predicate, context):
                if wanted is not None:
                    return
                continue
            yield text, handler

    def _execute_editor_section_action(self, label, handler, context):
        try:
            return bool(handler(context))
        except Exception:
            self.log(
                "Ошибка действия редактора %s:\n%s"
                % (label, traceback.format_exc())
            )
            return False

    def editor_section_actions_for(self, context):
        """Видимые модульные действия для контекста секции редактора."""
        return tuple(
            (
                label,
                lambda value=label, ctx=context: (
                    self.run_editor_section_action(value, ctx)
                ),
            )
            for label, _handler in self._iter_editor_section_actions(context)
        )

    def _current_editor_section_context(self):
        if self.window is None:
            return None
        tabs = getattr(self.window, "editor", None)
        if tabs is None:
            return None
        widget = tabs.currentWidget()
        if widget is None:
            return None
        from .editor import ResolvedView

        if not isinstance(widget, ResolvedView):
            return None
        return widget.editor_section_context()

    def run_editor_section_action(self, label, context=None):
        """Выполнить модульное действие редактора по метке."""
        if context is None:
            context = self._current_editor_section_context()
        if context is None or not getattr(context, "section", ""):
            return False
        selected = next(
            self._iter_editor_section_actions(context, label=label),
            None,
        )
        if selected is None:
            return False
        _action_label, handler = selected
        return self._execute_editor_section_action(label, handler, context)

    def register_drop_mime(self, mime_type, owner=None):
        return self.registrations.register_drop_mime(
            mime_type,
            owner=owner,
        )

    @property
    def drop_mime_types(self):
        return self.registrations.drop_mime_types

    def accepts_drop_mime(self, mime_type):
        return str(mime_type) in self.drop_mime_types

    @property
    def closing(self):
        return bool(self._closing)

    def add_registration_listener(self, listener):
        """Уведомлять UI об изменении модульных меню."""
        return self.registrations.add_listener(listener)

    def register_shortcut(self, key, callback, scope="global", action=None,
                          owner=None):
        return self._shortcut_manager.register(
            key,
            callback,
            scope=scope,
            action=action,
            owner=owner,
        )

    def register_mouse_binding(
        self,
        button,
        modifiers,
        callback,
        scope="global",
        event="press",
        action=None,
        owner=None,
    ):
        return self._mouse_manager.register(
            button,
            modifiers,
            callback,
            scope=scope,
            event=event,
            action=action,
            owner=owner,
        )

    def register_action_handler(self, action, handler, priority=0, owner=None):
        return self.events.subscribe(
            action,
            handler,
            priority,
            owner=PLATFORM_OWNER if owner is None else owner,
        )

    def dispatch_action(self, action, payload=None):
        return self.events.dispatch(action, payload)

    def _safe_callback(self, label, callback):
        if not callable(callback):
            self.log("Действие %s: callback не задан" % label)
            return False
        try:
            result = callback()
        except Exception:
            self.log(
                "Ошибка действия %s:\n%s"
                % (label, traceback.format_exc())
            )
            self.set_status("Ошибка действия: %s" % label, 5000)
            return False
        return bool(result)

    def trigger_action(self, action, callback, payload=None, fallback=None):
        """Выполнить UI-действие с возможностью перехвата.

        Сначала рассылается конкретное ``action``, затем общее действие
        ``fallback`` (например, ``ui.shortcut``). Если любое из них
        перехвачено, ``callback`` не вызывается. Ошибка callback'а
        логируется и не выходит в Qt event loop.
        """
        if action and self.events.dispatch(action, payload):
            return True
        if fallback and self.events.dispatch(fallback, payload):
            return True
        return self._safe_callback(action or "<callback>", callback)

    @property
    def menu_registrations(self):
        return self.registrations.menu_registrations

    @property
    def context_actions(self):
        return self.registrations.context_actions

    # -------------------------------------------------- привязка окна
    def bind_window(self, window):
        self.window = window
        self._window_manager.bind_main_window(window)
        self._shortcut_manager.attach(window)
        self._mouse_manager.attach(window)

        editor = getattr(window, "editor", None)
        if editor is not None:
            editor.document_changed.connect(self.on_document_changed)
            editor.save_requested.connect(self.save_current_document)
            editor.lexer_status.connect(self.on_lexer_status)
            editor.set_editable(self.can_edit_documents())

        buf, self._log_buffer = self._log_buffer, []
        for m in buf:
            window.log(m)

        self._update_project_status()

    # -------------------------------------------------- проект
    def _mark_invalidation_preview_stale(
        self,
        mark_preview_stale,
        reason=None,
    ):
        """Единая политика :meth:`_mark_patch_preview_stale`."""
        if not mark_preview_stale:
            return
        if reason is None:
            self._mark_patch_preview_stale()
        else:
            self._mark_patch_preview_stale(reason)

    def _invalidate_resolver_cache(
        self,
        *,
        mark_preview_stale=True,
        preview_stale_reason=None,
    ):
        """Сбросить кеш и пометить предсборку устаревшей."""
        # Полная инвалидация отменяет и точечный набор корней: иначе
        # следующая предсборка соберёт только старый «затронутый» корень
        # и оставит остальной кеш пустым.
        self._mark_invalidation_preview_stale(
            mark_preview_stale,
            preview_stale_reason,
        )
        self._project_prebuild_roots = None
        self.services.cache_control.invalidate_resolver_cache()

    def _invalidate_paths(
        self,
        paths,
        *,
        mark_preview_stale=True,
        preview_stale_reason=None,
    ):
        """Инвалидировать только корни, в поддеревья которых входят пути."""
        paths = [Path(path) for path in (paths or ()) if path is not None]
        roots = self.workspace.roots_for(paths)
        self._mark_invalidation_preview_stale(
            mark_preview_stale,
            preview_stale_reason,
        )
        if roots:
            self.services.cache_control.invalidate_paths(roots)
            self._project_prebuild_roots = roots
            self.log("Проект: инвалидированы корни: %d" % len(roots))
            return True

        if not paths:
            reason = "нет путей"
        elif not roots:
            reason = "путь не связан с корнем дерева"
        else:
            reason = "сервис не поддерживает точечную инвалидацию"
        self.log("Проект: полная инвалидация кэша (%s)" % reason)
        self._invalidate_resolver_cache(mark_preview_stale=False)
        return False


    def has_forest(self):
        return self.workspace.forest is not None

    # -------------------------------------------------- настройки
    def bind_module_loader(self, loader):
        """Привязать загрузчик для отображаемых имён модулей."""
        self._module_loader = loader

    def module_title(self, module_id):
        """Отображаемое имя модуля по его id (fallback — id)."""
        module_id = str(module_id or "")
        loader = self._module_loader
        if loader is None or not module_id:
            return module_id
        record = loader.records.get(module_id)
        if record is None:
            return module_id
        name = str(record.manifest.name or "").strip()
        return name or module_id

    def show_app_settings(self):
        """Открыть общие настройки приложения."""
        if self.window is None:
            return
        dialog = AppSettingsDialog(self.app_settings, self.window)
        if not dialog.exec_():
            return
        value = self.app_settings.set_process_workers(dialog.workers())
        if self.process_executor is not None:
            self.process_executor.reconfigure()
        self.log(
            "Настройки: процессов %d из %d"
            % (value, self.app_settings.cpu_count())
        )

    # -------------------------------------------------- операции
    def operation_snapshot(self, key):
        return self.operations.get(key)

    def cancel_operation(self, key):
        """Отменить задачу или внешнюю операцию по ключу."""
        if self.tasks is not None:
            cancel = getattr(self.tasks, "cancel_operation", None)
            if callable(cancel) and cancel(key):
                return True
        return bool(self.operations.cancel(key))

    def clear_finished_operations(self):
        return self.operations.clear_finished()

    def cancel_prebuild(self):
        self.services.prebuild.stop()
        return True

    def sync_prebuild_operation(self):
        """Показать фоновую предсборку в общем центре операций."""
        status = self.services.prebuild.status()
        state = str(status.get("state") or "idle")
        done = int(status.get("done") or 0)
        total = int(status.get("total") or 0)
        error = status.get("error")
        signature = (
            state,
            done,
            total,
            str(error or ""),
            status.get("pending"),
            status.get("generation"),
            status.get("done_generation"),
        )
        if signature == self._prebuild_last_signature:
            return
        self._prebuild_last_signature = signature
        previous_state = self._prebuild_last_state
        self._prebuild_last_state = state
        key = "vfs.prebuild"
        if state == "running":
            self.operations.upsert_external(
                key,
                owner=PLATFORM_OWNER,
                title="Предсборка VFS",
                state="running",
                done=done,
                total=total,
                error=error,
                cancel=self.cancel_prebuild,
            )
        elif state == "done":
            if (
                previous_state != "running"
                and self.operations.get(key) is None
            ):
                return
            self.operations.upsert_external(
                key,
                owner=PLATFORM_OWNER,
                title="Предсборка VFS",
                state="done",
                done=done,
                total=total,
                error=error,
            )
        else:
            snapshot = self.operations.get(key)
            if snapshot is not None and snapshot.is_active:
                self.operations.upsert_external(
                    key,
                    owner=PLATFORM_OWNER,
                    title="Предсборка VFS",
                    state="cancelled",
                    done=done,
                    total=total,
                    message="остановлено",
                )

    def can_edit_documents(self):
        return self.project.is_active

    # -------------------------------------------------- resolved-документы
    def on_lexer_status(self, message):
        """Обновляемая строка покраски файла в диагностике."""
        self.log_status("ui.lexer", message)
        if message.endswith("готово") or message.endswith("…"):
            self.set_status(message, 5000)

    def on_lexer_operation(self, state, path, done=0, total=0, error="",
                           cancel=None):
        """Показать покраску файла в диагностике и центре операций.

        Покраска идёт порциями в UI-потоке, поэтому это не задача
        ``TaskService``, а внешняя операция реестра (как предсборка).
        Начало и конец дополнительно попадают в журнал диагностики:
        строка статуса только обновляется, а история не теряется.
        """
        if path is None:
            return
        key = "platform.lexer:%s" % self.paths.key(path)
        name = Path(path).name
        title = "Покраска: %s" % name
        state = str(state or "")
        if state == "started":
            self.operations.upsert_external(
                key,
                owner=PLATFORM_OWNER,
                title=title,
                state="running",
                done=int(done or 0),
                total=int(total or 0),
                cancel=cancel,
            )
            self.log("Покраска LTX: %s" % name)
        elif state == "progress":
            self.operations.upsert_external(
                key,
                owner=PLATFORM_OWNER,
                title=title,
                state="running",
                done=int(done or 0),
                total=int(total or 0),
            )
        elif state == "finished":
            self.operations.upsert_external(
                key,
                owner=PLATFORM_OWNER,
                title=title,
                state="done",
                done=int(total or done or 0),
                total=int(total or 0),
            )
            self.log("Покраска LTX: %s — готово" % name)
        elif state == "failed":
            self.operations.upsert_external(
                key,
                owner=PLATFORM_OWNER,
                title=title,
                state="failed",
                error=str(error or ""),
            )
            self.log("Покраска LTX: %s — ошибка: %s" % (name, error))
        elif state == "cancelled":
            self.operations.upsert_external(
                key,
                owner=PLATFORM_OWNER,
                title=title,
                state="cancelled",
                message="остановлено",
                done=int(done or 0),
                total=int(total or 0),
            )

    def log(self, msg):
        if self.window is not None:
            self.window.log(msg)
        else:
            self._log_buffer.append(str(msg))

    def log_status(self, key, msg):
        """Обновить статусную строку диагностики (прогресс, кэш и т.п.)."""
        if self.window is not None:
            self.window.log_status(str(key), str(msg))
        else:
            self._log_buffer.append(str(msg))

    def set_status(self, msg, timeout=0):
        if self.window is not None:
            self.window.statusBar().showMessage(str(msg), timeout)

    def show_error(self, text):
        if getattr(self, "_closing", False):
            self.log("Ошибка при закрытии: %s" % text)
            return
        if self.window is not None:
            try:
                QMessageBox.critical(self.window, "Ошибка", str(text))
                return
            except TypeError:
                pass
        self.log("Ошибка: %s" % text)

    def ask_directory(self, initial=""):
        d = QFileDialog.getExistingDirectory(
            self.window,
            "Выбрать папку с конфигами",
            initial or "",
            QFileDialog.ShowDirsOnly,
        )
        return d or None

    def clipboard_set(self, text):
        QApplication.clipboard().setText(str(text))

    def theme_color(self, name, fallback=None):
        from .platform.theme import theme_service

        return theme_service().token(name, fallback)

    def workspace_forest(self):
        return self.workspace.forest_ref

    def publish_tree_ready(self, forest):
        """Сохранить лес у платформы и разослать лёгкий TreeReady."""
        raw = unwrap_forest(forest)
        previous_snapshot = self.workspace.snapshot_id
        self.workspace.set_forest(forest)
        current_snapshot = self.workspace.snapshot_id
        forest_snapshot = (
            self.workspace.forest_snapshot_id
            or str(getattr(raw, "cache_id", "") or "")
        )
        if self.workspace.is_stale:
            self.set_status(
                "Дерево устарело: требуется пересборка VFS",
            )
            self.log(
                "Дерево собрано для overlay %s, актуален %s: "
                "требуется пересборка VFS"
                % (
                    getattr(raw, "overlay_revision", "") or "—",
                    getattr(self.workspace.snapshot, "overlay_revision", "")
                    or "—",
                )
            )
        summary = summarize_forest(raw)
        payload = TreeReady(
            cache_id=forest_snapshot,
            generation=int(self.workspace.generation),
            summary=summary,
        )
        if current_snapshot and current_snapshot != previous_snapshot:
            self.events.publish(
                Events.SNAPSHOT_CHANGED,
                SnapshotChanged(
                    snapshot_id=current_snapshot,
                    generation=int(self.workspace.generation),
                ),
            )
        self.events.publish(Events.TREE_READY, payload)
        return payload

    def workspace_generation(self):
        return self.workspace.generation

    def attach_text_hints(
        self,
        widget,
        target=None,
        providers=None,
        enabled=True,
    ):
        if self.hints is None:
            from sdk.ui.hints import NullHintsHandle

            return NullHintsHandle()
        return self.hints.attach(
            widget,
            target=target,
            providers=providers,
            enabled=enabled,
        )

    def request_window(self, window_id):
        window_id = str(window_id or "")
        if self.dispatch_action(Events.UI_WINDOW_REQUESTED, window_id):
            return True
        dock_entry = self._docks.get(window_id)
        if dock_entry is not None:
            dock, _owner = dock_entry
            dock.show()
            dock.raise_()
            return True
        # Модуль мог уже показать окно, но не подписаться на запрос:
        # платформа сама поднимает известное окно по ключу.
        return self._window_manager.focus(window_id)

    def request_tab(self, tab_id):
        tab_id = str(tab_id or "")
        if self.dispatch_action(Events.UI_TAB_REQUESTED, tab_id):
            return True
        if self.window is None:
            return False
        editor = getattr(self.window, "editor", None)
        setter = getattr(editor, "set_current_tab", None)
        if not callable(setter):
            return False
        try:
            return bool(setter(tab_id))
        except Exception:
            self.log(
                "request_tab(%s): ошибка переключения вкладки:\n%s"
                % (tab_id, traceback.format_exc())
            )
            return False

    # -------------------------------------------------- каноническое открытие
    def open_document(
        self,
        path,
        *,
        context,
        line=None,
        search=None,
        raw=False,
        quiet=False,
        request_id=None,
        owner=None,
    ) -> bool:
        """Единый вход открытия файла для дерева, меню, модулей и SDK.

        ``context`` — контекст маршрутизации обработчиков; ``line`` и
        ``search`` задают отложенную навигацию по ``FILE_OPENED``;
        ``raw=True`` открывает исходный текст через единый raw-presenter
        ``show_raw_text`` с метаданными ``FileOpenHandler.raw_metadata``.
        По ``owner`` платформа
        помнит, от чьего имени идёт запрос, а задачи получают этого
        владельца. Результат — ``True``, если запрос принят обработчиком.
        """
        path = Path(path)
        try:
            context = normalize_context(context)
        except ValueError as exc:
            self.log("open_document: %s" % exc)
            return False
        if line is not None and search is not None:
            self.log(
                "open_document: нельзя одновременно задать line и search"
            )
            return False
        try:
            line_value = None if line is None else int(line)
            search_value = None if search is None else str(search)
            request_id_value = (
                None if request_id is None else int(request_id)
            )
        except (TypeError, ValueError) as exc:
            self.log("open_document: недопустимые параметры: %s" % exc)
            return False
        has_navigation = (
            line_value is not None or search_value is not None
        )
        if not raw and not has_navigation:
            if self.dispatch_action(Events.UI_FILE_OPEN_REQUESTED, path):
                return True

        pending_id = 0
        if has_navigation:
            kind = "line" if line_value is not None else "search"
            value = line_value if kind == "line" else search_value
            if request_id_value is None or request_id_value <= 0:
                pending_id = self._queue_file_action(path, kind, value)
            else:
                pending_id = self._queue_file_action(
                    path,
                    kind,
                    value,
                    request_id=request_id_value,
                )
        elif request_id_value is not None:
            pending_id = request_id_value
        else:
            # Открытие без навигации отменяет ожидавшие её запросы.
            self._discard_file_requests_for_path(path)

        request_context = self._make_file_request_context(
            pending_id,
            owner=owner,
            path=path,
        )
        try:
            if raw:
                ok = self._run_file_request_context(
                    request_context,
                    lambda: self._open_raw_document(
                        path,
                        context=context,
                        line=line_value,
                        quiet=quiet,
                    ),
                )
            else:
                ok = self._run_file_request_context(
                    request_context,
                    lambda: self.router.open(
                        path,
                        self,
                        context=context,
                    ),
                )
        except Exception as exc:
            self.log(
                "open_document(%s): ошибка открытия:\n%s"
                % (path, traceback.format_exc())
            )
            if pending_id:
                self._discard_file_request(pending_id)
            ok = False
            request_context["error"] = exc

        if ok:
            return True

        if pending_id:
            self._discard_file_request(pending_id)
        already_failed = bool(request_context.get("failed"))
        error = request_context.get("error")
        if error is not None:
            reason = "Ошибка открытия: %s" % error
        elif raw:
            reason = "Не найден raw-обработчик исходного файла"
        else:
            reason = "Не найден обработчик для открытия файла"
        if not already_failed:
            self.notify_file_open_failed(
                path,
                reason,
                request_id=pending_id or None,
            )
        if not quiet:
            if error is not None:
                self.show_error("Не удалось открыть %s: %s" % (path, error))
            else:
                self.show_error("%s: %s" % (reason, path))
        return False

    def _open_raw_document(
        self,
        path,
        *,
        context="view",
        line=None,
        quiet=False,
    ):
        """Открыть исходный файл через единый raw-presenter.

        Метаданные формата отдаёт ``FileOpenHandler.raw_metadata``;
        платформа читает текст фоновой задачей и показывает его через
        ``show_raw_text``. Для форматов без raw-метаданных используется
        generic default-обработчик (``TextEditorHandler``).
        """
        path = Path(path)
        request_id = int(self.current_file_request_id() or 0)
        owner = str(self.current_file_owner() or PLATFORM_OWNER)

        def present(metadata, text):
            return bool(
                self.show_raw_text(
                    text,
                    metadata.title,
                    source_path=path,
                    tab_id=metadata.tab_id,
                    readonly=metadata.readonly,
                    notice=metadata.notice or None,
                    line_number=line,
                    request_id=request_id or None,
                    owner=owner,
                )
            )

        def work(_log):
            metadata = self.router.raw_metadata(
                path,
                self,
                context=context,
            )
            if metadata is None:
                return None
            return metadata, self.read_effective_text(path).text

        def failed(error):
            self.notify_file_open_failed(
                path,
                reason=str(error),
                request_id=request_id or None,
            )
            if not quiet:
                self.show_error(
                    "Не удалось прочитать %s: %s" % (path.name, error)
                )

        def not_presented(metadata):
            self.notify_file_open_failed(
                path,
                reason="Файл не показан в raw-представлении",
                request_id=request_id or None,
            )
            if not quiet:
                self.show_error(
                    "Не удалось показать %s: %s"
                    % (path.name, metadata.title)
                )

        def done(result, error):
            if error is not None:
                failed(error)
                return
            if result is None:
                fallback = self._make_file_request_context(
                    request_id,
                    owner=owner,
                    path=path,
                )
                try:
                    self._run_file_request_context(
                        fallback,
                        lambda: self.router.open_default(
                            path,
                            self,
                            context=context,
                        ),
                    )
                except Exception as exc:
                    failed(exc)
                return
            metadata, text = result
            if not present(metadata, text):
                not_presented(metadata)

        tasks = self.tasks
        if tasks is None:
            metadata = self.router.raw_metadata(
                path,
                self,
                context=context,
            )
            if metadata is None:
                return bool(
                    self.router.open_default(path, self, context=context)
                )
            text = self.read_effective_text(path).text
            return present(metadata, text)

        tasks.run(
            work,
            on_done=done,
            operation_key="ui.open_raw:%s" % self._path_key(path),
            title="Открытие исходного файла: %s" % path.name,
            owner=owner,
        )
        return True

    # -------------------------------------------------- регистрации (SDK)
    def register_open_handler(self, handler, context=None, owner=None):
        """Модуль регистрирует своего обработчика открытия файла."""
        return self.router.register(handler, context=context, owner=owner)

    # -------------------------------------------------- окна и доки по spec
    @staticmethod
    def _spec_owner(spec_owner, owner):
        spec_owner = str(spec_owner or "")
        owner = str(owner or "")
        if spec_owner and owner and spec_owner != owner:
            return None
        return owner or spec_owner

    def open_window(self, spec, widget, owner=None):
        """Открыть окно/док/вкладку по WindowSpec."""
        if not isinstance(spec, WindowSpec):
            self.log("open_window: ожидался WindowSpec")
            return False
        owner_value = self._spec_owner(spec.owner, owner)
        if owner_value is None:
            self.log(
                "open_window: owner %s не совпадает с %s"
                % (spec.owner, owner)
            )
            return False
        if spec.kind == "dock":
            return self.open_dock(
                DockSpec(
                    key=spec.key,
                    title=spec.title,
                    area=spec.area or "right",
                    owner=owner_value,
                    size=spec.size,
                    closable=spec.closable,
                    state_key=spec.state_key,
                ),
                widget,
                owner=owner_value,
            )
        if spec.kind in ("document_tab", "tool_tab"):
            return self.open_tab(
                TabSpec(
                    id=spec.key,
                    title=spec.title,
                    owner=owner_value,
                    kind=spec.kind,
                    source_path=None,
                ),
                widget,
                owner=owner_value,
            )
        if spec.title and hasattr(widget, "setWindowTitle"):
            widget.setWindowTitle(spec.title)
        flags = widget.windowFlags()
        is_modal_dialog = spec.kind == "dialog" and isinstance(widget, QDialog)
        if spec.kind == "dialog":
            flags |= Qt.Dialog
            try:
                widget.setWindowModality(
                    Qt.ApplicationModal if is_modal_dialog else Qt.NonModal
                )
            except AttributeError:
                pass
        if not spec.closable:
            flags &= ~Qt.WindowCloseButtonHint
        widget.setWindowFlags(flags)
        if spec.size:
            try:
                widget.resize(*spec.size)
            except (TypeError, ValueError):
                pass
        if spec.min_size:
            try:
                widget.setMinimumSize(*spec.min_size)
            except (TypeError, ValueError):
                pass
        if is_modal_dialog:
            if widget.parent() is None and self.window is not None:
                widget.setParent(self.window)
            shown = self._window_manager.exec_dialog(
                spec.key,
                widget,
                owner=owner_value,
                state_key=spec.state_key,
            )
        else:
            shown = self._window_manager.show(
                spec.key,
                widget,
                owner=owner_value,
                state_key=spec.state_key,
            )
        if shown:
            self.events.publish(Events.UI_WINDOW_SHOWN, spec.key)
        return bool(shown)

    def open_tab(self, spec, widget, owner=None):
        """Открыть вкладку редактора по TabSpec."""
        if not isinstance(spec, TabSpec):
            self.log("open_tab: ожидался TabSpec")
            return False
        if self.window is None:
            self.log("[open_tab до окна] %s" % spec.id)
            return False
        owner_value = self._spec_owner(spec.owner, owner)
        if owner_value is None:
            self.log(
                "open_tab: owner %s не совпадает с %s"
                % (spec.owner, owner)
            )
            return False
        if not owner_value:
            owner_value = PLATFORM_OWNER
        if spec.request_id is not None:
            request_id = int(spec.request_id)
        else:
            request_id = self._resolve_file_request_id(
                spec.source_path,
                claim=spec.source_path is not None,
            )
        opened = self.window.editor.open_tab(
            spec.id,
            spec.title or spec.id,
            widget,
            source_path=spec.source_path,
            request_id=request_id,
            owner=owner_value,
        )
        if not opened:
            return False
        if spec.dirty:
            self.window.editor.set_tab_dirty(spec.id, True)
        if spec.busy:
            self.window.editor.set_tab_busy(spec.id, True)
        self.window.editor.set_tab_close_policy(
            spec.id,
            spec.close_policy,
        )
        if spec.icon is not None:
            self.window.editor.set_tab_icon(spec.id, spec.icon)
        return True

    def open_dock(self, spec, widget, owner=None):
        """Открыть док-панель модуля по DockSpec."""
        if not isinstance(spec, DockSpec):
            self.log("open_dock: ожидался DockSpec")
            return False
        if self.window is None:
            return False
        owner_value = self._spec_owner(spec.owner, owner)
        if owner_value is None:
            return False
        key = str(spec.key or "")
        if not key:
            return False
        existing = self._docks.get(key)
        if existing is not None:
            dock, dock_owner = existing
            if not _is_platform_owner_value(owner_value):
                if dock_owner != owner_value:
                    return False
            dock.setWidget(widget)
            spec_entry = self._dock_specs.setdefault(key, {})
            if spec.area and not dock.isFloating():
                area = {
                    "left": Qt.LeftDockWidgetArea,
                    "right": Qt.RightDockWidgetArea,
                    "bottom": Qt.BottomDockWidgetArea,
                    "center": Qt.RightDockWidgetArea,
                }.get(spec.area, Qt.RightDockWidgetArea)
                self.window.addDockWidget(area, dock)
                spec_entry["area"] = spec.area
            if spec.closable:
                dock.setFeatures(
                    QDockWidget.DockWidgetClosable
                    | QDockWidget.DockWidgetMovable
                    | QDockWidget.DockWidgetFloatable
                )
            else:
                dock.setFeatures(
                    QDockWidget.DockWidgetMovable
                    | QDockWidget.DockWidgetFloatable
                )
            spec_entry["closable"] = bool(spec.closable)
            if spec.state_key:
                spec_entry["state_key"] = str(spec.state_key)
            if spec.size:
                try:
                    dock.resize(*spec.size)
                except (TypeError, ValueError):
                    pass
            widget.show()
            dock.show()
            dock.raise_()
            self._persist_dock(key, visible=True)
            self.events.publish(Events.UI_WINDOW_SHOWN, key)
            return True

        saved = (
            self.window_service.load_dock(key)
            if self.window_service is not None
            else {}
        )
        spec_area = str(saved.get("area") or spec.area or "right")
        if spec_area not in ("left", "right", "bottom", "center"):
            spec_area = "right"
        size = saved.get("size")
        if not isinstance(size, (list, tuple)) or len(size) != 2:
            size = spec.size
        floating = bool(saved.get("floating"))
        closable = bool(saved.get("closable", spec.closable))
        visible = bool(saved.get("visible", spec.visible))
        state_key = str(saved.get("state_key") or spec.state_key or "")

        dock = QDockWidget(spec.title or key, self.window)
        dock.setObjectName(key)
        dock.setWidget(widget)
        if not closable:
            dock.setFeatures(
                QDockWidget.DockWidgetMovable
                | QDockWidget.DockWidgetFloatable
            )
        area = {
            "left": Qt.LeftDockWidgetArea,
            "right": Qt.RightDockWidgetArea,
            "bottom": Qt.BottomDockWidgetArea,
            "center": Qt.RightDockWidgetArea,
        }.get(spec_area, Qt.RightDockWidgetArea)
        self.window.addDockWidget(area, dock)
        if floating:
            dock.setFloating(True)
        if size:
            try:
                dock.resize(int(size[0]), int(size[1]))
            except (TypeError, ValueError):
                pass
        self._docks[key] = (dock, owner_value)
        self._dock_specs[key] = {
            "area": spec_area,
            "closable": closable,
            "state_key": state_key,
        }
        dock.topLevelChanged.connect(
            lambda _floating, dock_key=key: self._persist_dock(dock_key)
        )
        dock.dockLocationChanged.connect(
            lambda _area, dock_key=key: self._persist_dock(dock_key)
        )
        dock.visibilityChanged.connect(
            lambda _visible, dock_key=key: self._persist_dock(dock_key)
        )
        widget.show()
        if visible:
            dock.show()
        else:
            dock.hide()
        self._persist_dock(key, visible=visible)
        self.events.publish(Events.UI_WINDOW_SHOWN, key)
        return True

    def _persist_dock(self, key, visible=None):
        key = str(key or "")
        existing = self._docks.get(key)
        if existing is None or self.window is None:
            return False
        dock, owner = existing
        spec = self._dock_specs.get(key, {})
        area = spec.get("area", "right")
        if not dock.isFloating():
            area = _dock_area_name(self.window, dock) or area
            spec["area"] = area
        if visible is None:
            visible = dock.isVisible()
        if self.window_service is not None:
            self.window_service.save_dock(
                key,
                owner,
                area,
                (dock.width(), dock.height()),
                floating=dock.isFloating(),
                closable=bool(spec.get("closable", True)),
                visible=bool(visible),
                state_key=spec.get("state_key", ""),
            )
        return True

    def save_state(self, state_key, state):
        if self.window_service is not None:
            return self.window_service.save_state(state_key, state)
        key = str(state_key or "")
        if not key or not isinstance(state, dict):
            return False
        self._window_states[key] = dict(state)
        return True

    def load_state(self, state_key):
        if self.window_service is not None:
            return self.window_service.load_state(state_key)
        return dict(self._window_states.get(str(state_key or ""), {}))

    # -------------------------------------------------- окна модулей
    def show_module_window(self, key, window, owner=None):
        """Показать окно, созданное модулем."""
        shown = self._window_manager.show(key, window, owner=owner)
        if not shown:
            self.log(
                "Окно %s принадлежит другому владельцу" % (key,)
            )
            return False
        self.events.publish(Events.UI_WINDOW_SHOWN, key)
        return True

    def close_module_window(self, key, owner=None):
        """Закрыть окно или док модуля по ключу."""
        key = str(key or "")
        existing = self._docks.get(key)
        if existing is not None:
            dock, dock_owner = existing
            if (
                not _is_platform_owner_value(owner)
                and dock_owner != str(owner)
            ):
                return False
            self._persist_dock(key)
            self._docks.pop(key, None)
            self._dock_specs.pop(key, None)
            self.window.removeDockWidget(dock)
            dock.deleteLater()
            self.events.publish(Events.UI_WINDOW_CLOSED, key)
            return True

        closed = self._window_manager.close(key, owner=owner)
        if not closed:
            self.log(
                "Нельзя закрыть окно %s: другой владелец" % (key,)
            )
            return False
        self.events.publish(Events.UI_WINDOW_CLOSED, key)
        return True

    def close_module_windows(self, owner=None):
        """Закрыть окна и доки модулей (все или владельца)."""
        closed = 0
        for key, (dock, dock_owner) in list(self._docks.items()):
            if owner is not None and not _is_platform_owner_value(owner):
                if dock_owner != str(owner):
                    continue
            self._persist_dock(key)
            self._docks.pop(key, None)
            self._dock_specs.pop(key, None)
            self.window.removeDockWidget(dock)
            dock.deleteLater()
            self.events.publish(Events.UI_WINDOW_CLOSED, key)
            closed += 1
        if owner is None:
            self.close_patch_preview_dialog()
            self._window_manager.close_all()
            return closed
        return closed + self._window_manager.close_owner(owner)

    # -------------------------------------------------- вкладки редактора
    def open_editor_tab(self, tab_id, title, widget, owner=None):
        """Открыть вкладку, созданную модулем.

        Возвращает ``False`` для зарезервированного ``ui.editor`` или если
        вкладка принадлежит другому владельцу; исключение не пересекает
        границу SDK.
        """
        if self.window is None:
            self.log("[open_editor_tab до окна] %s" % tab_id)
            return False
        opened = self.window.editor.open_tab(
            tab_id,
            title,
            widget,
            owner=owner,
        )
        if not opened:
            self.log("Нельзя открыть вкладку %s" % (tab_id,))
        return bool(opened)

    def close_editor_tab(self, tab_id, owner=None):
        """Закрыть вкладку модуля."""
        if self.window is None:
            return False
        closed = self.window.editor.close_tab(tab_id, owner=owner)
        if not closed:
            self.log(
                "Нельзя закрыть вкладку %s: другой владелец" % (tab_id,)
            )
        return bool(closed)
    def close_module_tabs(self, owner):
        """Закрыть все вкладки, принадлежащие модулю."""
        if self.window is None:
            return 0
        closer = getattr(self.window.editor, "close_owner_tabs", None)
        if not callable(closer):
            return 0
        return closer(owner)

    # -------------------------------------------------- ui-сервисы
    def show_raw_text(
        self,
        text,
        label,
        *,
        source_path=None,
        tab_id=None,
        readonly=True,
        notice=None,
        line_number=None,
        request_id=None,
        owner=None,
    ):
        """Единственный платформенный raw-presenter текста."""
        if self.window is not None:
            editor = self.window.editor
            if not editor.can_manage_tab(tab_id, owner):
                self.log(
                    "Нельзя изменить чужую вкладку %s (owner=%s)"
                    % (tab_id or "ui.editor", owner)
                )
                return False
            # Показ текста может завершать отложенный запрос открытия:
            # событие FILE_OPENED должно нести его request_id.
            resolved_id = self._resolve_file_request_id(
                source_path,
                request_id,
                claim=source_path is not None,
            )
            # Карту изменений даёт app, а не тот, кто показывает текст:
            # raw-вью и восстановленная вкладка получают одни и те же
            # «насечки» без отдельной ветки. UI diff не считает.
            baseline_text = None
            change_ranges = None
            if source_path is not None:
                baseline_text = self.document_original_text(source_path)
                change_ranges = self.document_change_ranges(source_path)
            return bool(editor.show_text(
                text,
                label,
                readonly=readonly,
                source_path=source_path,
                line_number=line_number,
                syntax=True,
                notice=notice,
                request_id=resolved_id,
                tab_id=tab_id,
                owner=owner,
                baseline_text=baseline_text,
                change_ranges=change_ranges,
            ))
        self._log_buffer.append("[show_raw_text до окна] %s" % label)
        return False

    def notify_file_open_failed(self, path, reason="", request_id=None):
        """Опубликовать факт неудачного открытия от имени платформы."""
        path = Path(path)
        path_key = self._path_key(path)
        for context in reversed(self._active_file_contexts):
            if (
                context.get("path_key") in (None, path_key)
                and context.get("request_id") in (
                    None,
                    0,
                    request_id,
                    self._active_file_request_id(),
                )
            ):
                context["failed"] = True
                break
        resolved_id = self._resolve_file_request_id(
            path,
            request_id,
            claim=request_id is None,
        )
        self.events.publish(
            Events.FILE_OPEN_FAILED,
            FileOpenFailed(
                path=path,
                request_id=resolved_id,
                reason=str(reason or ""),
            ),
        )

    def request_editor_undo(self):
        if self.window is not None:
            self.window.editor.undo()

    def request_editor_redo(self):
        if self.window is not None:
            self.window.editor.redo()

    def request_editor_find(self):
        if self.window is not None:
            self.window.editor.show_find()

    def sort_file_tree_by_files_desc(self):
        """Платформенное действие над деревом, без знания SDK о виджете."""
        if self.window is None:
            return False
        tree = getattr(self.window, "file_tree", None)
        fn = getattr(tree, "sort_by_files_desc", None)
        if callable(fn):
            fn()
            return True
        return False

    def ask_text(self, prompt: str, initial: str = "") -> str:
        """Запросить текст у пользователя через диалог."""
        from PyQt5.QtWidgets import QInputDialog
        
        text, ok = QInputDialog.getText(
            self.window,
            "Ввод",
            prompt,
            text=initial,
        )
        return text if ok and text else ""

    # -------------------------------------------------- факты открытия
    def _on_file_opened(self, opened):
        """Событие FILE_OPENED: навигация для открытого файла."""
        if not isinstance(opened, FileOpened):
            self.log(
                "[open] FILE_OPENED должен содержать FileOpened, получено: %r"
                % type(opened).__name__
            )
            return
        path = opened.path
        tab_id = str(opened.tab_id or "")
        if path is None or not tab_id or self.window is None:
            return

        self._complete_reassigned_tabs(path, tab_id)
        self._complete_restored_tab(path, tab_id)
        key = self._path_key(path)
        request_id = int(opened.request_id or 0)
        pending = None

        if request_id:
            record = self._pending_file_actions.get(request_id)
            if record is None:
                # Запрос уже отменён или устарел: чужую навигацию не
                # подставляем даже при совпадении пути.
                return
            if record[0] != key:
                self.log(
                    "[open] request_id=%s относится к другому пути: %s"
                    % (request_id, path)
                )
                return
            self._discard_file_request(request_id)
            pending = (record[1], record[2])
        else:
            oldest = self._pop_oldest_file_request(path)
            if oldest is None:
                return
            request_id, kind, value = oldest
            pending = (kind, value)

        kind, value = pending
        widget = self.window.editor.get_tab(tab_id)

        if kind == "search":
            if widget is not None and hasattr(widget, "find_first"):
                if value and not widget.find_first(value):
                    self.set_status(
                        "Владелец открыт, но строка не найдена: %s" % value,
                        8000,
                    )
            else:
                self.log(
                    "[open_document] активная вкладка не поддерживает "
                    "поиск: %s" % type(widget).__name__
                )
        elif kind == "line":
            if widget is not None and hasattr(widget, "goto_line"):
                widget.goto_line(value)
            else:
                self.log(
                    "[open_document] активная вкладка не поддерживает "
                    "переход к строке: %s" % type(widget).__name__
                )

    def _on_file_open_failed(self, failed):
        """Файл не открылся: отложенная навигация больше не нужна."""
        if not isinstance(failed, FileOpenFailed):
            self.log(
                "[open] FILE_OPEN_FAILED должен содержать FileOpenFailed, "
                "получено: %r" % type(failed).__name__
            )
            return
        self._complete_reassigned_tabs(failed.path)
        self._complete_restored_tab(failed.path)
        request_id = int(failed.request_id or 0)
        if request_id:
            record = self._pending_file_actions.get(request_id)
            if record is not None and record[0] != self._path_key(failed.path):
                self.log(
                    "[open] request_id=%s относится к другому пути: %s"
                    % (request_id, failed.path)
                )
                return
            removed = self._discard_file_request(request_id)
        else:
            removed = self._pop_oldest_file_request(failed.path) is not None
        if removed:
            self.log(
                "[open] навигация отменена, файл не открыт: %s"
                % failed.path
            )

    def _log_slow_view(
        self,
        kind,
        title,
        resolve_elapsed,
        content_elapsed,
        tab_elapsed,
    ):
        """Диагностика: показать, сколько заняла отрисовка вкладки."""
        total = content_elapsed + tab_elapsed
        if total >= 0.5:
            self.log(
                "[%s] отрисовка %.2f s (контент %.2f, вкладка %.2f), "
                "резолв %.2f s: %s"
                % (
                    kind,
                    total,
                    content_elapsed,
                    tab_elapsed,
                    resolve_elapsed,
                    title,
                )
            )

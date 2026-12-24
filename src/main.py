# -*- coding: utf-8 -*-
"""
Композиционный корень приложения.

Порядок запуска по архитектуре (8.1):
1. QApplication и тема;
2. сервисы ядра;
3. шины, фоновые задачи, platform api;
4. загрузка и регистрация модулей;
5. построение главного окна;
6. активация модулей;
7. событие APP_STARTED.
"""

import ctypes
import os
import sys
import time
import traceback
from pathlib import Path

# Открытый файл диагностики держим на уровне модуля: faulthandler не
# копирует дескриптор и должен иметь живой объект.
_CRASH_LOG = None


def _install_crash_log(generated_dir):
    """Писать необработанные исключения и аварийные стеки в файл.

    PyQt5 при исключении в слоте вызывает qFatal() — процесс падает без
    внятного сообщения, а stderr под Mod Organizer не виден. Этот лог
    сохраняет traceback до аварийного завершения.
    """
    global _CRASH_LOG

    log_path = Path(generated_dir) / "crash.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return

    def hook(exc_type, exc, tb):
        try:
            with log_path.open("a", encoding="utf-8") as stream:
                stream.write(
                    "\n=== %s ===\n"
                    % time.strftime("%Y-%m-%d %H:%M:%S")
                )
                stream.write("".join(
                    traceback.format_exception(exc_type, exc, tb)
                ))
        except Exception:
            pass
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook

    try:
        import faulthandler

        _CRASH_LOG = log_path.open("a", encoding="utf-8")
        faulthandler.enable(file=_CRASH_LOG, all_threads=True)
    except Exception:
        _CRASH_LOG = None


def _dpi():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _register_platform_actions(
    api,
    commands,
    workspace_actions,
    common_actions,
    vfs_search,
):
    """Зарегистрировать меню, действия и команды платформы.

    У каждого действия один обработчик: меню, контекстное действие и
    команда ссылаются на один и тот же метод, а не на разные обёртки.
    """
    api.register_menu(
        "Файл", "Открыть папку...",
        workspace_actions.choose_directory, "Ctrl+O",
    )
    api.register_menu(
        "Файл", "Пересобрать VFS",
        workspace_actions.run, "Ctrl+Shift+R",
    )
    api.register_menu(
        "Вид", "Сортировать по убыванию (Файлов в дереве)",
        api.sort_file_tree_by_files_desc,
    )
    api.register_menu("Правка", "Отменить", api.request_editor_undo)
    api.register_menu("Правка", "Повторить", api.request_editor_redo)
    api.register_menu("Правка", "Найти в файле", api.request_editor_find)
    api.register_menu(
        "Инструменты",
        "Поиск по файловой системе",
        vfs_search.show,
        "Ctrl+Shift+F",
    )
    api.register_tree_context_action(
        "Открыть исходный файл",
        common_actions.open_raw,
    )
    api.register_tree_context_action(
        "Открыть в Notepad++",
        common_actions.open_in_external_editor,
    )
    api.register_tree_context_action(
        "Копировать относительный путь",
        common_actions.copy_relative_path,
    )
    api.register_file_action(
        "Открыть исходный файл",
        common_actions.open_raw,
    )
    api.register_file_action(
        "Открыть в Notepad++",
        common_actions.open_in_external_editor,
    )
    commands.register(
        "workspace.choose_dir",
        workspace_actions.choose_directory,
    )
    commands.register("workspace.rebuild", workspace_actions.run)
    commands.register("platform.open_raw", common_actions.open_raw)
    commands.register(
        "platform.open_notepad",
        common_actions.open_in_external_editor,
    )
    commands.register(
        "platform.assemble_open",
        common_actions.assemble_and_open,
    )
    commands.register(
        "platform.copy_relative_path",
        common_actions.copy_relative_path,
    )
    commands.register(
        "platform.sort_tree_files_desc",
        api.sort_file_tree_by_files_desc,
    )
    commands.register(vfs_search.COMMAND, vfs_search.show)


class ApplicationContext:
    """????????? ??????????: ???, ??? ??????? composition root.

    ``bootstrap`` ?????????? ????????, ?? ???????? ``app.exec_()`` ? ??
    ??????? ``sys.exit``. ??? ????????? smoke/?????????????? ??????
    ????????? ????????? ?????? ?????????? ?? ????????? ``app_root``,
    ???????????? event loop ? ???????????????? ????????? ?? ?????
    :meth:`shutdown`.
    """

    def __init__(
        self,
        *,
        app,
        window,
        api,
        services,
        events,
        commands,
        operations,
        tasks,
        loader,
        hints,
        gc_scheduler,
        window_service,
        process_executor,
        settings,
        app_dir,
        app_root,
        generated_dir,
        projects_dir,
        paths,
        snapshot_service,
        cache_service,
        workspace_actions,
        common_actions,
        vfs_search,
    ):
        self.app = app
        self.window = window
        self.api = api
        self.services = services
        self.events = events
        self.commands = commands
        self.operations = operations
        self.tasks = tasks
        self.loader = loader
        self.hints = hints
        self.gc_scheduler = gc_scheduler
        self.window_service = window_service
        self.process_executor = process_executor
        self.settings = settings
        self.app_dir = Path(app_dir)
        self.app_root = Path(app_root)
        self.generated_dir = Path(generated_dir)
        self.projects_dir = Path(projects_dir)
        self.paths = paths
        self.snapshot_service = snapshot_service
        self.cache_service = cache_service
        self.workspace_actions = workspace_actions
        self.common_actions = common_actions
        self.vfs_search = vfs_search
        self.exit_code = 0
        self._shutdown_done = False

    def shutdown(self):
        """?????????? ??????? ??????? ? ??????? production-??????????."""
        if self._shutdown_done:
            return True
        self._shutdown_done = True
        self.services.prebuild.stop()
        self.hints.close()
        self.loader.deactivate_all(log=self.api.log)
        finished = self.tasks.shutdown()
        if not finished:
            self.api.log(
                "?? ??? ??????? ?????? ??????????? ?? ?????????? ?????"
            )
        self.process_executor.shutdown()
        if self.gc_scheduler is not None:
            self.gc_scheduler.close()
        return bool(finished)


def bootstrap(
    app_dir=None,
    app_root=None,
    argv=None,
    *,
    config_dir=None,
    install_crash_log=True,
    strict_ui_thread=None,
):
    """??????? ?????????? ?? ????? ???????????, ?? ???????? event loop.

    ``app_dir`` ? ??????? ? ?????/???????? (?? ????????? ``src/`` ????? ?
    ``main.py``), ``app_root`` ? portable-?????? ??? ``config/``,
    ``projects/`` ? ``generated/``. ? production ``app_root`` ???????????
    ?? ``app_dir``; ????? ???????? ????????? ???????. ``config_dir``
    ????????? ????? ?????? ??????? VFS (????? ?? ????????????
    ??????????? ??? ????????????? ? ???????????? ??? ``APP_STARTED``).
    """
    import multiprocessing as mp

    mp.freeze_support()

    from PyQt5.QtCore import QThread
    from PyQt5.QtWidgets import QApplication

    from app.patching.audit import PatchAuditLog
    from app.paths import PathsAdapter, application_root
    from app.processes import ProcessExecutor
    from app.search import VfsSearchService
    from app.settings import AppSettings
    from app.workspace import SnapshotService
    from core.api import localization as localization_ops
    from core.api.graph_jobs import build_section_graph_job
    from core.api.parallel import ProcessBudget
    from core.composition import CoreComposition
    from core.cache.service import CacheService
    from core.tools.cache import (
        CACHE_FORMAT_VERSION,
    )
    from core.tree.builder import TreeBuilder
    from core.tree.query import TreeQueryService
    from core.tree.graph import ReferenceGraphBuilder
    from core.resolver.service import ResolverService
    from core.resolver.assembly import AssemblyService
    from core.xml.service import XmlResolveService

    from sdk import SDK_VERSION, AppPaths
    from ui.module_loader import ModuleLoader
    from ui.platform.common_actions import CommonActions
    from ui.platform.module_config import ModuleConfigStore
    from ui.platform.module_trust import (
        REQUIRED_MODULE_IDS,
        SHIPPED_MODULE_IDS,
    )
    from ui.platform.workspace_actions import WorkspaceActions
    from ui.controllers.vfs_search_actions import VfsSearchAction
    from ui.platform.sdk_bridge import build_module_context
    from sdk.contracts.events import Events
    from ui.bus import CommandBus, EventBus
    from ui.hints.controller import create_controller
    from ui.platform.gc_scheduler import MainThreadGcScheduler
    from ui.platform.hints import HintService
    from ui.platform.hints.providers import (
        ColorTagProvider,
        DirectiveProvider,
        IncludePathProvider,
        KeyProvider,
        LocalizationKeyProvider,
        ParentNameProvider,
        ParentProvider,
        SectionProvider,
    )
    from ui.main_window import MainWindow
    from ui.platform.operations import OperationRegistry
    from ui.platform.tasks import TaskService
    from ui.platform_api import PlatformApi
    from ui.platform.theme import apply_theme, configure_cache_dir
    from ui.platform.window_service import WindowService

    if app_dir is None:
        app_dir = Path(__file__).resolve().parent
    app_dir = Path(app_dir).resolve()
    if app_root is None:
        app_root = application_root(app_dir)
    app_root = Path(app_root).resolve()
    if argv is None:
        argv = sys.argv

    generated_dir = app_root / "generated"
    projects_dir = app_root / "projects"
    settings = AppSettings(app_root / "config" / "app.json")
    process_budget = ProcessBudget(settings.process_workers())
    process_executor = ProcessExecutor(
        settings=settings,
        budget=process_budget,
    )
    generated_dir.mkdir(parents=True, exist_ok=True)

    from core.tools.vfs import configure_materialize_root

    configure_materialize_root(generated_dir / "assets")
    configure_cache_dir(generated_dir / "theme_icons")

    app = QApplication.instance()
    if app is None:
        app = QApplication(list(argv or []))
    app.setApplicationName("Aderom Config Editor")
    app.setApplicationVersion("0.4.0")
    # Автоматический циклический GC может сработать в фоновом потоке
    # TaskService и финализировать PyQt-циклы не в UI-потоке (access
    # violation). Собираем поколения только таймером главного потока.
    gc_scheduler = MainThreadGcScheduler(app)

    # ??????? ???????? ?? ?????? ??????????? ? UI-??????: ? strict-??????
    # ????? ?????? ?????, ????? ??????? ??????????????. ?????????? ???
    # ???????: ACE_STRICT_UI_THREAD=0.
    from runtime_guard import configure_heavy_guard

    if strict_ui_thread is None:
        strict_ui_thread = os.environ.get("ACE_STRICT_UI_THREAD", "1") != "0"
    configure_heavy_guard(
        lambda: QThread.currentThread() is app.thread(),
        strict=bool(strict_ui_thread),
    )
    apply_theme(app)

    if install_crash_log:
        _install_crash_log(generated_dir)

    # 1) ??????? ????.
    # --------------------------------------------------
    # 1) ??????? ???? (?????????????? ?????? ??????? ?? ?????)
    # --------------------------------------------------

    # ????? ???: CacheService ? ???????????? ???????? ??????, resolved ?
    # ?????????????????? namespace-????????.
    snapshot_service = SnapshotService()
    cache_service = CacheService(
        cache_dir=generated_dir / "cache-v2" / "resolved",
        resolved_max_entries=128,
        resolved_max_chars=256_000_000,
        # ???? ???? ???? ? ??? ???? ??????/XML. ??????? ????? ????????
        # VFS ????? ???? ?????? ????? ??????, ??????? ???????????? ??
        # ??????????, ? ????? ????? (? ???????; ???????? ??? ? ??????? ??).
        resolved_max_disk_bytes=1_000_000_000,
        format_version=CACHE_FORMAT_VERSION,
    )
    from core.patching.targets import (
        configure_cache_service as configure_patch_names_cache,
    )
    from core.tools.vfs import (
        configure_cache_service as configure_vfs_cache,
    )

    configure_vfs_cache(cache_service)
    configure_patch_names_cache(cache_service)
    tree_builder = TreeBuilder(
        cache_service=cache_service,
    )
    tree_query = TreeQueryService()

    # ???? ??????: file/result cache ????? ????? CacheService.
    graph_builder = ReferenceGraphBuilder(cache_service=cache_service)

    # ???????? ? ??????
    resolver_service = ResolverService(
        cache_service=cache_service,
        process_executor=process_executor,
    )
    xml_resolve_service = XmlResolveService(
        cache_service=cache_service,
    )
    assembly_service = AssemblyService(
        resolver_service=resolver_service,
        generated_dir=generated_dir,
    )

    # ????? (??????, ?????? ?????????? ???????)
    services = CoreComposition(
        tree_builder=tree_builder,
        tree_query=tree_query,
        graph_builder=graph_builder,
        resolver_service=resolver_service,
        assembly_service=assembly_service,
        generated_dir=generated_dir,
        xml_resolve_service=xml_resolve_service,
        cache_service=cache_service,
        snapshot_service=snapshot_service,
        process_budget=process_budget,
    )
    services.patch.patch_commit.audit = PatchAuditLog.for_session(
        generated_dir,
    )

    # 2) ??????? ?????????.
    events = EventBus()
    commands = CommandBus()
    operations = OperationRegistry()
    tasks = TaskService(operations=operations)
    window_service = WindowService(app_root / "config" / "layout.json")
    app_paths = AppPaths(
        app_dir=app_dir,
        generated_dir=generated_dir,
        projects_dir=projects_dir,
    )
    paths = PathsAdapter(app_paths)

    api = PlatformApi(
        events,
        commands,
        tasks,
        services,
        paths,
        snapshot_service=snapshot_service,
        operations=operations,
        window_service=window_service,
        app_settings=settings,
        process_executor=process_executor,
    )
    # ??????? ???????? ?????? ????????? ????? ?????? ??? ??????.
    services.resolve.set_project_active(api.can_edit_documents)

    # ?????? ?????????: ?????????? ?????????????? ? composition root,
    # ?????? ?????? ?????????? ??? ? ????? ????????? ????? ????? SDK.
    hints = HintService(
        services=services,
        events=events,
        tasks=tasks,
        # ?????????? ????? ????? ???: ??? ???????? ?????? ?????????,
        # ? ?? ????? ????????? SDK-????????.
        forest_getter=lambda: api.workspace.forest,
        overlay_getter=api.project_overlay,
        log_fn=api.log,
        controller_factory=create_controller,
    )
    for provider_type in (
        IncludePathProvider,
        ColorTagProvider,
        LocalizationKeyProvider,
        SectionProvider,
        ParentProvider,
        ParentNameProvider,
        KeyProvider,
        DirectiveProvider,
    ):
        # LTX-?????????? ?????????????? ??????, ?? ???????? ?????????
        # ?????? LTX_HINTS_ENABLED (ui/hints/providers/flags.py).
        hints.register(provider_type(hints.catalogs))
    api.hints = hints

    # 2.1) ????????????? workspace ? ????? ???????? (ADR-33).
    workspace_actions = WorkspaceActions(api, services, tasks, events)
    if config_dir is not None:
        workspace_actions.config_dir = Path(config_dir)
    else:
        workspace_actions.config_dir = workspace_actions.detect_config_dir()
    if workspace_actions.config_dir:
        api.log(
            "??????? ???????? (VFS ????): %s"
            % workspace_actions.config_dir
        )
    else:
        api.log(
            "??????? ???????? ?? ?????? ? ????? ???????? ??? ???????."
        )

    common_actions = CommonActions(api, services, tasks)
    vfs_search = VfsSearchAction(
        api,
        services,
        tasks,
        search_service=VfsSearchService(process_executor),
    )
    _register_platform_actions(
        api,
        commands,
        workspace_actions,
        common_actions,
        vfs_search,
    )

    # 3) ???????? ??????? (?? ?????????? ????, ????? ??????????? ?????? ? ????).
    def make_context(manifest):
        return build_module_context(
            manifest,
            sdk_version=SDK_VERSION,
            events=events,
            commands=commands,
            ui=api,
            tasks=tasks,
            services=services,
            paths=paths,
            cache=services.cache_service,
            assets=services.tree,
            localization=services.data.localization,
            localization_index=services.data.localization_index,
            localization_ops=localization_ops,
            textures=services.graphics,
            cache_root=generated_dir / "cache-v2",
            process_executor=process_executor,
            graph_worker=build_section_graph_job,
        )

    loader = ModuleLoader(
        make_context,
        trusted_ids=SHIPPED_MODULE_IDS,
        required_ids=REQUIRED_MODULE_IDS,
        config=ModuleConfigStore(
            app_root / "config" / "modules.json",
            log=api.log,
        ),
    )
    api.bind_module_loader(loader)
    loader.discover_and_load(log=api.log)
    for module_id, info in sorted(loader.describe().items()):
        details = info["state"]
        if info["phase"]:
            details += " (%s)" % info["phase"]
        if info["error"]:
            details += ": %s" % info["error"]
        elif info["skipped"]:
            details += ": %s" % ", ".join(info["skipped"])
        api.log("?????? %s: %s" % (module_id, details))

    # 4) ??????? ????. ????? ?????????????: ??????? ????? ??????????
    # ?? ??????? ????? (?????? + ???????? + ???????????).
    window = MainWindow(api)
    if window.layout_restored:
        window.show()
    else:
        window.showMaximized()

    # 5) ????????? ??????? ? ?????.
    loader.activate_all(log=api.log)
    events.publish(Events.APP_STARTED)

    return ApplicationContext(
        app=app,
        window=window,
        api=api,
        services=services,
        events=events,
        commands=commands,
        operations=operations,
        tasks=tasks,
        loader=loader,
        hints=hints,
        gc_scheduler=gc_scheduler,
        window_service=window_service,
        process_executor=process_executor,
        settings=settings,
        app_dir=app_dir,
        app_root=app_root,
        generated_dir=generated_dir,
        projects_dir=projects_dir,
        paths=paths,
        snapshot_service=snapshot_service,
        cache_service=cache_service,
        workspace_actions=workspace_actions,
        common_actions=common_actions,
        vfs_search=vfs_search,
    )


def main():
    """Python-????? ?????: DPI, event loop, ??????? ??????????."""
    _dpi()
    context = bootstrap(
        app_dir=Path(__file__).resolve().parent,
    )
    context.exit_code = int(context.app.exec_())
    context.shutdown()
    sys.exit(context.exit_code)


if __name__ == "__main__":
    main()

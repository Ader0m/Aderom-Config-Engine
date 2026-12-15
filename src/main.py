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
import shutil
import sys
import time
import traceback
from pathlib import Path

# Открытый файл диагностики держим на уровне модуля: faulthandler не
# копирует дескриптор и должен иметь живой объект.
_CRASH_LOG = None


def _migrate_generated_dir(old_dir, new_dir):
    """Один раз перенести старый ``src/generated`` в portable-корень."""
    old_dir = Path(old_dir)
    new_dir = Path(new_dir)
    if old_dir == new_dir or not old_dir.is_dir() or new_dir.exists():
        return
    try:
        new_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_dir), str(new_dir))
    except OSError:
        pass


def _remove_legacy_caches(generated_dir):
    """Удалить кэши старого формата: миграции нет, только пересборка."""
    removed = []
    for name in ("resolved_cache", "item_cache"):
        path = Path(generated_dir) / name
        if not path.exists():
            continue
        try:
            shutil.rmtree(str(path))
            removed.append(name)
        except OSError:
            pass
    return removed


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
        "Правка",
        "Найти в файлах VFS…",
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


def main():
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

    from app.features.items import ItemFeatureService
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

    # Portable-раскладка: код может лежать в src/, но все данные
    # приложения — generated/projects — находятся рядом с приложением.
    app_dir = Path(__file__).resolve().parent
    app_root = application_root(app_dir)
    generated_dir = app_root / "generated"
    projects_dir = app_root / "projects"
    settings = AppSettings(app_root / "config" / "app.json")
    process_budget = ProcessBudget(settings.process_workers())
    process_executor = ProcessExecutor(
        settings=settings,
        budget=process_budget,
    )
    _migrate_generated_dir(app_dir / "generated", generated_dir)
    generated_dir.mkdir(parents=True, exist_ok=True)
    removed_caches = _remove_legacy_caches(generated_dir)

    from core.tools.vfs import configure_materialize_root

    configure_materialize_root(generated_dir / "assets")
    configure_cache_dir(generated_dir / "theme_icons")

    app = QApplication(sys.argv)
    app.setApplicationName("Aderom Config Editor")
    app.setApplicationVersion("0.4.0")

    # Тяжёлые операции не должны выполняться в UI-потоке: в strict-режиме
    # вызов падает сразу, иначе пишется предупреждение. Отключение для
    # отладки: ACE_STRICT_UI_THREAD=0.
    from runtime_guard import configure_heavy_guard

    configure_heavy_guard(
        lambda: QThread.currentThread() is app.thread(),
        strict=os.environ.get("ACE_STRICT_UI_THREAD", "1") != "0",
    )
    apply_theme(app)

    _install_crash_log(generated_dir)

    # 1) Сервисы ядра.
     # --------------------------------------------------
    # 1) Сервисы ядра (Композиционный корень создаёт их здесь)
    # --------------------------------------------------

    # Общий кэш: CacheService — единственный владелец памяти, resolved и
    # зарегистрированных namespace-бэкендов. Отдельные FileCacheSystem и
    # ResolvedCache в composition root больше не создаются.
    snapshot_service = SnapshotService()
    cache_service = CacheService(
        cache_dir=generated_dir / "cache-v2" / "resolved",
        resolved_max_entries=128,
        resolved_max_chars=256_000_000,
        # Один файл кэша — это один корень/XML. Рабочий набор большого
        # VFS может быть больше тысяч файлов, поэтому ограничиваем не
        # количество, а общий объём (с запасом; типичный кэш — десятки МБ).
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

    # Граф связей: file/result cache через общий CacheService.
    graph_builder = ReferenceGraphBuilder(cache_service=cache_service)

    # Резолвер и сборка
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

    # Фасад (тонкий, только агрегирует сервисы)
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
    item_features = ItemFeatureService(
        cache_service=services.cache_service,
        generated_dir=services.generated_dir,
        localization=services.data.localization,
        localization_index=services.data.localization_index,
        resolver=services.resolve.resolver,
        process_executor=process_executor,
    )

    # 2) Сервисы платформы.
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
        items=item_features,
        app_settings=settings,
        process_executor=process_executor,
    )
    if removed_caches:
        api.log(
            "Кэш старого формата удалён: %s (пересборка при первом обращении)"
            % ", ".join(removed_caches)
        )
    # Внешний редактор всегда открывает файлы только для чтения.
    services.resolve.set_project_active(api.can_edit_documents)

    # Движок подсказок: провайдеры регистрируются в composition root,
    # модули только подключают его к своим текстовым полям через SDK.
    hints = HintService(
        services=services,
        events=events,
        tasks=tasks,
        # Подсказкам нужен сырой лес: они работают внутри платформы,
        # а не через публичный SDK-контракт.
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
        # LTX-провайдеры регистрируются всегда, но временно отключены
        # флагом LTX_HINTS_ENABLED (ui/hints/providers/flags.py).
        hints.register(provider_type(hints.catalogs))
    api.hints = hints

    # 2.1) Платформенные workspace и общие действия (ADR-33).
    workspace_actions = WorkspaceActions(api, services, tasks, events)
    workspace_actions.config_dir = workspace_actions.detect_config_dir()
    if workspace_actions.config_dir:
        api.log(
            "Каталог конфигов (VFS игры): %s"
            % workspace_actions.config_dir
        )
    else:
        api.log(
            "Каталог конфигов не найден — будет запрошен при запуске."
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

    # 3) Загрузка модулей (до построения окна, чтобы регистрации попали в меню).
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
            items=item_features,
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
    loader.discover_and_load(log=api.log)
    for module_id, info in sorted(loader.describe().items()):
        details = info["state"]
        if info["phase"]:
            details += " (%s)" % info["phase"]
        if info["error"]:
            details += ": %s" % info["error"]
        elif info["skipped"]:
            details += ": %s" % ", ".join(info["skipped"])
        api.log("Модуль %s: %s" % (module_id, details))

    # 4) Главное окно. Сразу разворачиваем: рабочая среда рассчитана
    # на широкий экран (дерево + редактор + диагностика).
    window = MainWindow(api)
    if window.layout_restored:
        window.show()
    else:
        window.showMaximized()

    # 5) Активация модулей и старт.
    loader.activate_all(log=api.log)
    events.publish(Events.APP_STARTED)

    code = app.exec_()

    services.prebuild.stop()
    hints.close()
    loader.deactivate_all(log=api.log)
    if not tasks.shutdown():
        api.log(
            "Не все фоновые задачи завершились за отведённое время"
        )
    process_executor.shutdown()
    sys.exit(code)


if __name__ == "__main__":
    _dpi()
    main()
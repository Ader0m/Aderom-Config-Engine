# -*- coding: utf-8 -*-
"""Subprocess-раннер интеграционных сценариев ACE.

Запускается не pytest-ом, а тестом через ``subprocess``. Внутри:
- настоящий ``main.bootstrap`` с реальными сервисами, модулями и VFS;
- offscreen Qt и strict-проверка тяжести операций в UI-потоке;
- модальные диалоги заменены только в точках пользовательского ввода
  (создание/загрузка проекта, выбор каталога для patch-мода), чтобы
  сценарий не мог зависнуть на нативном диалоге.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(ROOT), str(ROOT / "src")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QEventLoop, QTimer  # noqa: E402
from PyQt5.QtWidgets import (  # noqa: E402
    QFileDialog,
    QInputDialog,
    QMessageBox,
)

import main as app_main  # noqa: E402
from sdk.contracts.events import Events  # noqa: E402


class _Recorder:
    def __init__(self):
        self.errors = []
        self.qt_errors = []
        self.infos = []
        self.directory_calls = []
        self.directory_result = ""

    def exception_hook(self, exc_type, exc, tb):
        self.errors.append(
            "".join(traceback.format_exception(exc_type, exc, tb))
        )
        sys.__excepthook__(exc_type, exc, tb)

    def thread_hook(self, args):
        self.errors.append(
            "thread %s: %r"
            % (getattr(args.thread, "name", "?"), args.exc_value)
        )


class _ErrorLogHandler(logging.Handler):
    def __init__(self, rec):
        super().__init__(level=logging.ERROR)
        self._rec = rec

    def emit(self, record):
        try:
            self._rec.errors.append(
                "log %s: %s" % (record.name, record.getMessage())
            )
        except Exception:
            pass


def wait_until(predicate, timeout_ms=10000):
    app = app_main_app()
    deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
    while time.monotonic() < deadline:
        if app is not None:
            app.processEvents(QEventLoop.AllEvents, 50)
        if predicate():
            return True
        loop = QEventLoop()
        QTimer.singleShot(10, loop.quit)
        loop.exec_()
    if app is not None:
        app.processEvents(QEventLoop.AllEvents, 50)
    return bool(predicate())


def app_main_app():
    from PyQt5.QtWidgets import QApplication

    return QApplication.instance()


def wait_tree_ready(ctx, rec, timeout_ms=25000):
    ok = wait_until(
        lambda: ctx.api.has_forest()
        and not ctx.operations.is_active("vfs.rebuild")
        and not ctx.operations.is_active("vfs.prebuild"),
        timeout_ms,
    )
    if not ok:
        raise AssertionError(
            "VFS не готов: forest=%s active=%s errors=%s"
            % (
                ctx.api.has_forest(),
                ctx.operations.is_active("vfs.rebuild"),
                rec.errors,
            )
        )
    forest = ctx.api.workspace_forest()
    return forest


def active_module_states(ctx):
    return {
        module_id: info.get("state")
        for module_id, info in ctx.loader.describe().items()
    }


def open_document(ctx, path, rec):
    opened = []
    failed = []
    subs = [
        ctx.events.subscribe(Events.FILE_OPENED, opened.append),
        ctx.events.subscribe(Events.FILE_OPEN_FAILED, failed.append),
    ]
    try:
        started = ctx.api.open_document(Path(path), context="view")
        if not started:
            raise AssertionError("open_document вернул False для %s" % path)
        ok = wait_until(lambda: bool(opened or failed), 20000)
        if not ok:
            raise AssertionError(
                "нет FILE_OPENED/FAILED для %s: errors=%s"
                % (path, rec.errors)
            )
        if failed:
            raise AssertionError("FILE_OPEN_FAILED: %r" % (failed,))
    finally:
        for sub in subs:
            sub.unsubscribe()

    path = Path(path).resolve()

    def find_tab():
        for tab_id, widget in ctx.window.editor.resolved_tabs():
            root_path = getattr(widget, "root_path", None)
            if root_path is not None and Path(root_path).resolve() == path:
                return tab_id, widget
        return None

    if not wait_until(lambda: find_tab() is not None, 15000):
        raise AssertionError("resolved-вкладка не появилась для %s" % path)
    return find_tab()


def edit_field(ctx, tab_id, section, key, value):
    results = []
    ctx.api.apply_resolved_field_edit_async(
        tab_id,
        section,
        key,
        value,
        on_done=lambda ok, error: results.append(
            (bool(ok), "" if error is None else str(error))
        ),
    )
    if not wait_until(lambda: bool(results), 15000):
        raise AssertionError(
            "нет результата правки %s.%s=%s" % (section, key, value)
        )
    if results != [(True, "")]:
        raise AssertionError(
            "правка %s.%s=%s отклонена: %r"
            % (section, key, value, results)
        )


def save_project(ctx):
    ctx.api.save_project_now()

    def saved():
        return (
            not ctx.api.project_has_dirty()
            and not ctx.api.project_is_saving()
            and not ctx.api.project_has_pending_edits()
        )

    if not wait_until(saved, 25000):
        raise AssertionError(
            "проект не сохранился: dirty=%s saving=%s pending=%s"
            % (
                ctx.api.project_has_dirty(),
                ctx.api.project_is_saving(),
                ctx.api.project_has_pending_edits(),
            )
        )


def close_application(ctx, rec, timeout_ms=20000):
    ctx.window.close()
    if ctx.window.isVisible():
        wait_until(lambda: not ctx.window.isVisible(), timeout_ms)
    if ctx.window.isVisible():
        raise AssertionError("главное окно не закрылось за отведённое время")
    ctx.shutdown()


class _FakeCreateDialog:
    def __init__(self, *_args, **_kwargs):
        pass

    def exec_(self):
        return True

    def project_name(self):
        return "Integration"

    def project_directory(self):
        return ""

    def save_mode(self):
        return "root"

    def xml_patch_mode(self):
        return "xml"

    def module_setting_values(self):
        return {}


class _FakeLoadDialog:
    selected = ""

    def __init__(self, *_args, **_kwargs):
        pass

    def exec_(self):
        return True

    def selected_id(self):
        return type(self).selected


def make_dialog_patches(rec):
    def critical(_parent, _title, text, *_args, **_kwargs):
        rec.qt_errors.append("critical: %s" % text)
        return QMessageBox.Ok

    def warning(_parent, _title, text, *_args, **_kwargs):
        rec.qt_errors.append("warning: %s" % text)
        return QMessageBox.Ok

    def information(_parent, _title, text, *_args, **_kwargs):
        rec.infos.append(str(text))
        return QMessageBox.Ok

    def question(_parent, _title, text, *_args, **_kwargs):
        rec.qt_errors.append("question: %s" % text)
        return QMessageBox.No

    def get_existing_directory(*_args, **_kwargs):
        rec.directory_calls.append("getExistingDirectory")
        return rec.directory_result

    def get_item(*_args, **_kwargs):
        rec.directory_calls.append("getItem")
        return ("", False)

    def get_text(*_args, **_kwargs):
        rec.directory_calls.append("getText")
        return ("", False)

    return [
        patch.object(QMessageBox, "critical", staticmethod(critical)),
        patch.object(QMessageBox, "warning", staticmethod(warning)),
        patch.object(QMessageBox, "information", staticmethod(information)),
        patch.object(QMessageBox, "question", staticmethod(question)),
        patch.object(
            QFileDialog,
            "getExistingDirectory",
            staticmethod(get_existing_directory),
        ),
        patch.object(QInputDialog, "getItem", staticmethod(get_item)),
        patch.object(QInputDialog, "getText", staticmethod(get_text)),
    ]


def run_bootstrap(app_root, config_dir, rec):
    return app_main.bootstrap(
        app_dir=ROOT / "src",
        app_root=Path(app_root),
        argv=[],
        config_dir=Path(config_dir),
        install_crash_log=False,
        strict_ui_thread=True,
    )


def scenario_startup(ctx, app_root, config_dir, extras, rec):
    forest = wait_tree_ready(ctx, rec)
    module_states = active_module_states(ctx)
    if any(state != "active" for state in module_states.values()):
        raise AssertionError("модули не активны: %r" % module_states)
    if not ctx.window.isVisible():
        raise AssertionError("главное окно не показано")

    game_path = Path(config_dir) / "game.ltx"
    tab_id, widget = open_document(ctx, game_path, rec)
    text = widget.text()
    if "cost = 100" not in text or "start = 1" not in text:
        raise AssertionError("неожиданный resolved-текст game.ltx: %r" % text)

    shown = []
    sub = ctx.events.subscribe(Events.UI_WINDOW_SHOWN, shown.append)
    try:
        ctx.commands.execute("ogg_editor.window")
        if not wait_until(
            lambda: "ogg_editor.window" in shown,
            10000,
        ):
            raise AssertionError(
                "окно ogg_editor не открылось: shown=%r errors=%s"
                % (shown, rec.errors)
            )
        manager = getattr(ctx.api, "_window_manager", None)
        module_window = None
        if manager is not None:
            module_window = manager._windows.get("ogg_editor.window")
        if module_window is None or not module_window.isVisible():
            raise AssertionError("окно ogg_editor не видно после команды")
    finally:
        sub.unsubscribe()

    record = {
        "modules": module_states,
        "forest_files": len(getattr(forest, "files", ()) or ()),
        "resolved_tab": tab_id,
        "resolved_text": text,
        "window_shown": list(shown),
    }
    close_application(ctx, rec)
    return record


def scenario_edit_preview(ctx, app_root, config_dir, extras, rec):
    patch_output = Path(extras[0]) if extras else Path(app_root) / "patch_out"
    patch_output.mkdir(parents=True, exist_ok=True)
    game_path = Path(config_dir) / "game.ltx"
    extra_path = Path(config_dir) / "extra.ltx"
    game_before = game_path.read_bytes()
    extra_before = extra_path.read_bytes()

    forest = wait_tree_ready(ctx, rec)

    with patch(
        "ui.controllers.project_controller.ProjectCreateDialog",
        _FakeCreateDialog,
    ):
        ctx.api.create_project()
        if not wait_until(
            lambda: ctx.api.project.is_active
            and not ctx.operations.is_active("project.create"),
            20000,
        ):
            raise AssertionError(
                "проект не создан: active=%s errors=%s"
                % (ctx.api.project.is_active, rec.errors)
            )
    project = ctx.api.project.active
    project_id = project.id

    game_tab, game_widget = open_document(ctx, game_path, rec)
    extra_tab, extra_widget = open_document(ctx, extra_path, rec)

    edit_field(ctx, game_tab, "item_a", "cost", "111")
    edit_field(ctx, game_tab, "item_b", "cost", "222")
    edit_field(ctx, game_tab, "game", "start", "2")
    edit_field(ctx, extra_tab, "extra", "value", "11")
    edit_field(ctx, extra_tab, "extra_second", "value", "21")

    game_text = ctx.api.resolved_document(game_tab).current_text
    extra_text = ctx.api.resolved_document(extra_tab).current_text
    for needle in ("cost = 111", "cost = 222", "start = 2"):
        if needle not in game_text:
            raise AssertionError("game.ltx без %r: %r" % (needle, game_text))
    for needle in ("value = 11", "value = 21"):
        if needle not in extra_text:
            raise AssertionError("extra.ltx без %r: %r" % (needle, extra_text))

    save_project(ctx)
    if not ctx.api.project.has_changes():
        raise AssertionError("после сохранения нет изменений проекта")

    ctx.api.build_patch_preview()
    ready = wait_until(
        lambda: ctx.api._patch_preview_ready
        and ctx.api._patch_preview_dialog is not None
        and getattr(ctx.api._patch_preview_dialog, "preview", None)
        is not None,
        30000,
    )
    if not ready:
        raise AssertionError(
            "preview не готов: reconnect=%s errors=%s qt=%s"
            % (
                ctx.api._patch_preview_ready,
                rec.errors,
                rec.qt_errors,
            )
        )
    preview = ctx.api._patch_preview_dialog.preview
    items = [
        {
            "title": item.title,
            "ok": bool(item.ok),
            "is_patch": bool(item.is_patch),
            "excluded": bool(item.excluded),
            "generated": item.generated is not None,
            "files": (
                [
                    str(patch_file.relative_path)
                    for patch_file in item.generated.files
                ]
                if item.generated is not None
                else []
            ),
        }
        for item in preview.items
    ]
    if not any(item["ok"] and item["generated"] for item in items):
        raise AssertionError("в preview нет валидных патчей: %r" % items)

    rec.directory_result = str(patch_output)
    started = ctx.api.write_preview(preview)
    if not started:
        raise AssertionError(
            "write_preview не стартовал: qt=%s" % rec.qt_errors
        )

    def write_done():
        if ctx.api._patch_write_active():
            return False
        return bool(list(patch_output.rglob("*")))

    if not wait_until(write_done, 30000):
        raise AssertionError(
            "patch-мод не записан: active=%s errors=%s qt=%s"
            % (
                ctx.api._patch_write_active(),
                rec.errors,
                rec.qt_errors,
            )
        )
    written_files = sorted(
        str(path.relative_to(patch_output))
        for path in patch_output.rglob("*")
        if path.is_file()
    )
    if not written_files:
        raise AssertionError("каталог patch-мода пуст")
    try:
        ctx.api.close_patch_preview_dialog()
    except Exception:
        pass

    if game_path.read_bytes() != game_before:
        raise AssertionError("оригинал game.ltx изменён")
    if extra_path.read_bytes() != extra_before:
        raise AssertionError("оригинал extra.ltx изменён")

    save_project(ctx)
    close_application(ctx, rec)
    return {
        "project_id": project_id,
        "preview_items": items,
        "written_files": written_files,
        "forest_files": len(getattr(forest, "files", ()) or ()),
        "game_text": game_text,
        "extra_text": extra_text,
        "dialog_calls": list(rec.directory_calls),
    }


def scenario_reopen(ctx, app_root, config_dir, extras, rec):
    project_id = extras[0] if extras else ""
    game_path = Path(config_dir) / "game.ltx"
    extra_path = Path(config_dir) / "extra.ltx"
    wait_tree_ready(ctx, rec)

    _FakeLoadDialog.selected = project_id
    with patch(
        "ui.controllers.project_controller.ProjectLoadDialog",
        _FakeLoadDialog,
    ):
        ctx.api.load_project()
        if not wait_until(
            lambda: ctx.api.project.is_active
            and ctx.api.project.active.id == project_id
            and not ctx.operations.is_active("project.load"),
            25000,
        ):
            raise AssertionError(
                "проект не загружен: active=%s id=%s errors=%s qt=%s"
                % (
                    ctx.api.project.is_active,
                    getattr(ctx.api.project.active, "id", ""),
                    rec.errors,
                    rec.qt_errors,
                )
            )

    def restored_texts():
        texts = {}
        for tab_id, widget in ctx.window.editor.resolved_tabs():
            root_path = getattr(widget, "root_path", None)
            if root_path is None:
                continue
            path = Path(root_path).resolve()
            if path == game_path.resolve() or path == extra_path.resolve():
                texts[str(path)] = widget.text()
        return texts

    if not wait_until(
        lambda: len(restored_texts()) >= 2
        and "cost = 111" in restored_texts().get(str(game_path.resolve()), "")
        and "value = 11" in restored_texts().get(str(extra_path.resolve()), ""),
        25000,
    ):
        raise AssertionError(
            "вкладки/правки не восстановлены: %r errors=%s qt=%s"
            % (restored_texts(), rec.errors, rec.qt_errors)
        )
    texts = restored_texts()
    game_text = texts.get(str(game_path.resolve()), "")
    extra_text = texts.get(str(extra_path.resolve()), "")
    for needle in ("cost = 111", "cost = 222", "start = 2"):
        if needle not in game_text:
            raise AssertionError("после reopen game.ltx без %r: %r" % (needle, game_text))
    for needle in ("value = 11", "value = 21"):
        if needle not in extra_text:
            raise AssertionError("после reopen extra.ltx без %r: %r" % (needle, extra_text))

    close_application(ctx, rec)
    return {
        "project_id": project_id,
        "game_text": game_text,
        "extra_text": extra_text,
        "dialog_calls": list(rec.directory_calls),
    }


SCENARIOS = {
    "startup": scenario_startup,
    "edit_preview": scenario_edit_preview,
    "reopen": scenario_reopen,
}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 4:
        print("usage: app_integration_runner.py scenario app_root config_dir result_json [extras]")
        return 2
    scenario = argv[0]
    app_root = Path(argv[1])
    config_dir = Path(argv[2])
    result_path = Path(argv[3])
    extras = argv[4:]

    rec = _Recorder()
    sys.excepthook = rec.exception_hook
    threading.excepthook = rec.thread_hook
    handler = _ErrorLogHandler(rec)
    logging.getLogger().addHandler(handler)

    patches = make_dialog_patches(rec)
    for item in patches:
        item.start()

    result = {"scenario": scenario, "ok": False}
    exit_code = 0
    ctx = None
    try:
        ctx = run_bootstrap(app_root, config_dir, rec)
        sys.excepthook = rec.exception_hook
        threading.excepthook = rec.thread_hook
        runner = SCENARIOS[scenario]
        payload = runner(ctx, app_root, config_dir, extras, rec)
        result.update(payload)
        if rec.errors:
            raise AssertionError("необработанные ошибки: %r" % rec.errors)
        if rec.qt_errors:
            raise AssertionError("ошибочные диалоги: %r" % rec.qt_errors)
        result["ok"] = True
    except Exception:
        result["traceback"] = traceback.format_exc()
        result["errors"] = list(rec.errors)
        result["qt_errors"] = list(rec.qt_errors)
        exit_code = 1
        if ctx is not None:
            try:
                if ctx.window.isVisible():
                    ctx.window.close()
                ctx.shutdown()
            except Exception:
                result["shutdown_traceback"] = traceback.format_exc()
    finally:
        result["errors"] = list(rec.errors)
        result["qt_errors"] = list(rec.qt_errors)
        result["infos"] = list(rec.infos)
        for item in reversed(patches):
            item.stop()
        logging.getLogger().removeHandler(handler)
        try:
            result_path.write_text(
                json.dumps(result, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

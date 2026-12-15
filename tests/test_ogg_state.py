# -*- coding: utf-8 -*-
"""P2-07: единое состояние OGG-вкладки и revision-aware PROJECT_SAVED."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.qt_support import qapp
from tests.support import SRC  # noqa: F401

from sdk.contracts.events import Events
from sdk.features.documents import EffectiveBytes, EffectiveText
from sdk.features.projects import (
    AssetDraftInfo,
    ProjectChanged,
    SavedDraft,
)
from app.paths import PathsAdapter
from sdk.contracts.paths import AppPaths
from ui.platform.theme import theme_service
from tests.test_ogg_comment import _make_file

from modules.ogg_editor import editor_tab as editor_tab_module
from modules.ogg_editor.editor_tab import OggEditorTab
from modules.ogg_editor.module import OggEditorModule
from modules.ogg_editor.ogg import (
    XraySoundComment,
    build_comment_packet,
    build_xray_comment,
)

_app = qapp()


def _ogg_bytes(max_dist: float) -> bytes:
    comments = build_comment_packet(
        "enc",
        (
            build_xray_comment(
                XraySoundComment(min_dist=2.0, max_dist=max_dist)
            ),
        ),
    )
    return _make_file(comments)


class _Sub:
    def unsubscribe(self):
        pass


class _Events:
    def __init__(self):
        self.subscriptions = []

    def subscribe(self, name, callback):
        self.subscriptions.append((name, callback))
        return _Sub()


class _Draft:
    def __init__(self, path, original, saved, revision=0):
        self.path = Path(path)
        self.original_bytes = bytes(original)
        self.current_bytes = bytes(saved)
        self.saved_bytes = bytes(saved)
        self.revision = int(revision)
        self.is_new = False

    @property
    def dirty(self):
        return self.current_bytes != self.saved_bytes

    @property
    def changed(self):
        return self.current_bytes != self.original_bytes

    @property
    def size(self):
        return len(self.current_bytes)


class _Projects:
    def __init__(self, key_fn):
        self.key_fn = key_fn
        self.project_id = "p1"
        self._by_project = {"p1": {}}

    def set_project(self, project_id):
        self.project_id = str(project_id)
        self._by_project.setdefault(self.project_id, {})

    def _drafts(self):
        return self._by_project.setdefault(self.project_id, {})

    def record(self, path):
        return self._drafts().get(self.key_fn(path))

    def seed_draft(self, path, data, *, saved=None):
        data = bytes(data)
        saved = data if saved is None else bytes(saved)
        original = bytes(saved)
        draft = _Draft(path, original, data)
        draft.saved_bytes = saved
        self._drafts()[self.key_fn(path)] = draft
        return draft

    def update_project_asset(self, path, data):
        key = self.key_fn(path)
        data = bytes(data)
        draft = self._drafts().get(key)
        if draft is None:
            original = (
                Path(path).read_bytes() if Path(path).is_file() else b""
            )
            draft = _Draft(path, original, data)
            draft.current_bytes = data
            self._drafts()[key] = draft
            return True
        if draft.current_bytes != data:
            draft.current_bytes = data
            draft.revision += 1
        return True

    def save_project_asset(self, path, data=None, *, on_done=None):
        if data is not None:
            self.update_project_asset(path, data)
        draft = self.record(path)
        if draft is None:
            if on_done is not None:
                on_done(False, "нет черновика")
            return False
        draft.saved_bytes = draft.current_bytes
        if on_done is not None:
            on_done(True, None)
        return True

    def mark_saved(self, path):
        draft = self.record(path)
        if draft is None:
            raise AssertionError("черновик не создан: %s" % path)
        draft.saved_bytes = draft.current_bytes
        return SavedDraft(
            kind="asset",
            key=self.key_fn(path),
            path=draft.path,
            revision=int(draft.revision),
            size=len(draft.saved_bytes),
        )

    def project_asset_drafts(self):
        return tuple(
            AssetDraftInfo(
                path=draft.path,
                is_new=bool(draft.is_new),
                changed=bool(draft.changed),
                dirty=bool(draft.dirty),
                size=int(draft.size),
            )
            for draft in self._drafts().values()
        )


class _Ui:
    def __init__(self, projects, key_fn):
        self.projects = projects
        self.key_fn = key_fn
        self.active = True
        self.dirty_calls = []
        self.logs = []
        self.status = ""

    def is_project_active(self):
        return self.active

    def project_overlay(self):
        return None

    def workspace_forest(self):
        return None

    def theme_color(self, name, fallback=None):
        return theme_service().token(name, fallback)

    def open_window(self, _spec, _window):
        return True

    def read_effective_text(self, path):
        target = Path(path)
        if target.is_file():
            return EffectiveText(
                text=target.read_text(encoding="utf-8", errors="replace"),
                has_draft=False,
                exists=True,
            )
        return EffectiveText(text="", has_draft=False, exists=False)

    def read_effective_bytes(self, path):
        draft = self.projects.record(path)
        if draft is not None:
            return EffectiveBytes(
                data=bytes(draft.current_bytes),
                has_draft=True,
                exists=True,
            )
        target = Path(path)
        if target.is_file():
            return EffectiveBytes(
                data=target.read_bytes(),
                has_draft=False,
                exists=True,
            )
        return EffectiveBytes(data=b"", has_draft=False, exists=False)

    def set_editor_tab_dirty(self, tab_id, dirty):
        self.dirty_calls.append((tab_id, bool(dirty)))

    def set_status(self, message, _timeout=0):
        self.status = str(message)

    def log(self, message):
        self.logs.append(str(message))

    def log_status(self, key, message):
        self.logs.append("%s: %s" % (key, message))

    def show_error(self, text):
        self.logs.append("error: %s" % text)

    def save_project_now(self):
        return 0


class _SyncTasks:
    def __init__(self):
        self.calls = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.calls.append(kwargs)
        result = fn(lambda _message: None)
        if on_done is not None:
            on_done(result, None)
        return None


class _Handle:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class _DeferredTasks:
    def __init__(self):
        self.jobs = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        handle = _Handle()
        self.jobs.append(
            {
                "fn": fn,
                "on_done": on_done,
                "kwargs": kwargs,
                "handle": handle,
            }
        )
        return handle

    def result(self, index):
        job = self.jobs[index]
        return job["fn"](lambda _message: None)

    def complete(self, index):
        job = self.jobs[index]
        result = job["fn"](lambda _message: None)
        job["on_done"](result, None)

    def deliver(self, index, result, error=None):
        self.jobs[index]["on_done"](result, error)


class _Ctx:
    def __init__(self, tasks=None):
        root = Path(__file__).resolve().parent
        self.paths = PathsAdapter(
            AppPaths(
                app_dir=root,
                generated_dir=root / "generated",
                projects_dir=root / "projects",
            )
        )
        self.projects = _Projects(self.paths.key)
        self.ui = _Ui(self.projects, self.paths.key)
        self.documents = self.ui
        self.events = _Events()
        self.tasks = tasks if tasks is not None else _SyncTasks()
        self.services = None
        self.items = None

    def log(self, message):
        self.ui.log(message)


class _Window:
    def __init__(self):
        self.reloads = 0

    def reload(self):
        self.reloads += 1


class OggStateTest(unittest.TestCase):
    def setUp(self):
        self._player = editor_tab_module.QMediaPlayer
        self._content = editor_tab_module.QMediaContent
        editor_tab_module.QMediaPlayer = None
        editor_tab_module.QMediaContent = None

    def tearDown(self):
        editor_tab_module.QMediaPlayer = self._player
        editor_tab_module.QMediaContent = self._content

    def _make_tab(self, ctx, path, tab_id="ogg_editor.test"):
        return OggEditorTab(ctx, tab_id, path)

    def test_tab_has_no_saved_state_or_duplicate_subscription(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.ogg"
            path.write_bytes(_ogg_bytes(30.0))
            ctx = _Ctx()
            module = OggEditorModule()
            module.init(ctx)
            tab = self._make_tab(ctx, path)
            try:
                self.assertFalse(hasattr(tab, "_saved_data"))
                self.assertFalse(hasattr(tab, "_saved_text"))
                self.assertFalse(hasattr(tab, "_on_project_saved"))
                self.assertFalse(hasattr(tab, "_parse_external_data"))
                saved_subs = [
                    item
                    for item in ctx.events.subscriptions
                    if item[0] == Events.PROJECT_SAVED
                ]
                self.assertEqual(len(saved_subs), 1)
            finally:
                tab.dispose()

    def test_source_has_one_parse_payload_helper(self):
        source = (
            SRC / "modules" / "ogg_editor" / "editor_tab.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("_saved_data", source)
        self.assertNotIn("_saved_text", source)
        self.assertNotIn("_parse_external_data", source)
        self.assertNotIn("Events.PROJECT_SAVED", source)
        self.assertNotIn(".subscribe(", source)
        self.assertEqual(source.count("def _parse_payload("), 1)
        module_source = (
            SRC / "modules" / "ogg_editor" / "module.py"
        ).read_text(encoding="utf-8")
        self.assertEqual(module_source.count("def _on_project_saved("), 1)
        self.assertEqual(module_source.count("Events.PROJECT_SAVED"), 1)

    def test_load_and_external_apply_use_one_parse_payload_helper(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.ogg"
            data = _ogg_bytes(30.0)
            path.write_bytes(data)
            ctx = _Ctx()
            tab = self._make_tab(ctx, path)
            try:
                calls = []
                original = editor_tab_module._parse_payload

                def spy(payload):
                    calls.append(bytes(payload))
                    return original(payload)

                with patch.object(
                    editor_tab_module,
                    "_parse_payload",
                    side_effect=spy,
                ):
                    tab._read_payload()
                    tab.apply_external_data(data)
                self.assertEqual(calls, [data, data])
            finally:
                tab.dispose()

    def test_matching_and_stale_project_saved_events(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.ogg"
            original = _ogg_bytes(30.0)
            path.write_bytes(original)
            # Важно: у вкладки уже есть черновик проекта.
            ctx = _Ctx()
            ctx.projects.seed_draft(path, original)
            module = OggEditorModule()
            module.init(ctx)
            tab = self._make_tab(ctx, path)
            module._tabs = {tab.tab_id: tab}
            module._window = None
            module._suspend_refresh = False
            try:
                self.assertFalse(tab.is_dirty())

                # Правка пользователя обновляет черновик проекта.
                tab.editor.setPlainText(
                    tab.editor.toPlainText().replace(
                        "max_dist = 30",
                        "max_dist = 55",
                    )
                )
                draft = ctx.projects.record(path)
                self.assertTrue(draft.dirty)
                self.assertTrue(tab.is_dirty())

                # Устаревшее событие, пока черновик новее сохранённого.
                stale = SavedDraft(
                    kind="asset",
                    key=ctx.paths.key(path),
                    path=path,
                    revision=int(draft.revision),
                    size=len(original),
                )
                module._on_project_saved(stale)
                self.assertTrue(tab.is_dirty())
                self.assertIn("max_dist = 55", tab.editor.toPlainText())

                # Совпадающая ревизия снимает dirty и перечитывает данные.
                event = ctx.projects.mark_saved(path)
                module._on_project_saved(event)
                self.assertFalse(tab.is_dirty())
                self.assertEqual(tab._saved_revision, event.revision)
                self.assertEqual(module._saved_revisions[ctx.paths.key(path)],
                                 event.revision)
                self.assertEqual(ctx.ui.dirty_calls[-1][1], False)

                # Внешнее сохранение новой версии применяется к чистой вкладке.
                new_data = _ogg_bytes(77.0)
                ctx.projects.update_project_asset(path, new_data)
                event2 = ctx.projects.mark_saved(path)
                self.assertGreater(event2.revision, event.revision)
                module._on_project_saved(event2)
                self.assertIn("max_dist = 77", tab.editor.toPlainText())
                self.assertFalse(tab.is_dirty())

                # Повторная/устаревшая ревизия не запускает применение.
                calls_before = len(ctx.tasks.calls)
                module._on_project_saved(event)
                module._on_project_saved(event2)
                self.assertEqual(len(ctx.tasks.calls), calls_before)

                # Новая несохранённая правка защищена от старого события.
                tab.editor.setPlainText(
                    tab.editor.toPlainText().replace(
                        "max_dist = 77",
                        "max_dist = 99",
                    )
                )
                self.assertTrue(tab.is_dirty())
                module._on_project_saved(event2)
                self.assertIn("max_dist = 99", tab.editor.toPlainText())
                self.assertTrue(tab.is_dirty())
            finally:
                tab.dispose()

    def test_project_change_reloads_tab_and_discards_stale_load(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.ogg"
            first = _ogg_bytes(30.0)
            second = _ogg_bytes(66.0)
            path.write_bytes(first)
            tasks = _DeferredTasks()
            ctx = _Ctx(tasks)
            module = OggEditorModule()
            module.init(ctx)
            tab = self._make_tab(ctx, path)
            module._tabs = {tab.tab_id: tab}
            module._window = None
            try:
                self.assertEqual(len(tasks.jobs), 1)
                old_result = tasks.result(0)
                tab._saved_revision = 5

                ctx.projects.set_project("p2")
                ctx.projects.seed_draft(path, second)
                module._on_project_changed(
                    ProjectChanged(
                        project_id="p2",
                        name="Второй",
                        active=True,
                    )
                )

                self.assertEqual(len(tasks.jobs), 2)
                self.assertTrue(tasks.jobs[0]["handle"].cancelled)
                self.assertIn("project:p2", tasks.jobs[1]["kwargs"]["operation_key"])
                self.assertEqual(tab._saved_revision, -1)
                self.assertEqual(module._saved_revisions, {})

                # Старый результат прежнего проекта не применяется.
                tasks.deliver(0, old_result)
                self.assertNotIn("max_dist = 30", tab.editor.toPlainText())

                tasks.complete(1)
                self.assertIn("max_dist = 66", tab.editor.toPlainText())
                self.assertFalse(tab.is_dirty())
            finally:
                tab.dispose()

    def test_unsaved_invalid_text_survives_current_saved_event(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.ogg"
            data = _ogg_bytes(30.0)
            path.write_bytes(data)
            ctx = _Ctx()
            ctx.projects.seed_draft(path, data)
            module = OggEditorModule()
            module.init(ctx)
            tab = self._make_tab(ctx, path)
            module._tabs = {tab.tab_id: tab}
            module._window = None
            try:
                tab.editor.setPlainText("не корректный комментарий")
                self.assertTrue(tab.is_dirty())
                event = SavedDraft(
                    kind="asset",
                    key=ctx.paths.key(path),
                    path=path,
                    revision=0,
                    size=len(data),
                )
                module._on_project_saved(event)
                self.assertEqual(
                    tab.editor.toPlainText(),
                    "не корректный комментарий",
                )
                self.assertTrue(tab.is_dirty())
            finally:
                tab.dispose()

    def test_project_saved_handler_updates_explorer_with_revision(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.ogg"
            data = _ogg_bytes(30.0)
            path.write_bytes(data)
            ctx = _Ctx()
            ctx.projects.seed_draft(path, data)
            module = OggEditorModule()
            module.init(ctx)
            window = _Window()
            module._window = window
            module._tabs = {}
            module._suspend_refresh = False
            try:
                event = SavedDraft(
                    kind="asset",
                    key=ctx.paths.key(path),
                    path=path,
                    revision=0,
                    size=len(data),
                )
                module._on_project_saved(event)
                self.assertEqual(window.reloads, 1)

                # Та же/устаревшая ревизия не перезагружает окно.
                module._on_project_saved(event)
                self.assertEqual(window.reloads, 1)

                # Чужой тип события игнорируется.
                module._on_project_saved(
                    SavedDraft(
                        kind="file",
                        key=ctx.paths.key(path),
                        path=path,
                        revision=2,
                        size=len(data),
                    )
                )
                self.assertEqual(window.reloads, 1)

                # Смена проекта сбрасывает ревизии и обновляет окно.
                module._on_project_changed(
                    ProjectChanged(
                        project_id="p2",
                        name="Второй",
                        active=True,
                    )
                )
                self.assertEqual(window.reloads, 2)
                self.assertEqual(module._saved_revisions, {})
            finally:
                pass


if __name__ == "__main__":
    unittest.main()

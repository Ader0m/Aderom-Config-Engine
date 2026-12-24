# -*- coding: utf-8 -*-
"""P0-07: единый путь сохранения asset-черновиков и инвалидация."""

import ast
import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.qt_support import qapp
from tests.support import ROOT, SRC  # noqa: F401
from tests.test_ogg_comment import _make_file

from sdk.contracts.events import Events
from sdk.contracts.paths import AppPaths
from sdk.features.documents import EffectiveBytes, EffectiveText
from sdk.features.projects import SavedDraft
from app.paths import PathsAdapter
from app.projects import ProjectService
from ui.bus import EventBus
from ui.platform.theme import theme_service
from ui.platform_api import PlatformApi

from modules.ogg_editor import editor_tab as editor_tab_module
from modules.ogg_editor.editor_tab import OggEditorTab
from modules.ogg_editor.module import OggEditorModule
from modules.ogg_editor.ogg import (
    XraySoundComment,
    build_comment_packet,
    build_xray_comment,
    parse_xray_comment,
    read_comments,
)

_app = qapp()


class _StatusBar:
    def showMessage(self, *_args, **_kwargs):
        pass


class _Window:
    def __init__(self):
        self.logs = []
        self.project_status = ""

    def log(self, message):
        self.logs.append(str(message))

    def log_status(self, *_args, **_kwargs):
        pass

    def statusBar(self):
        return _StatusBar()

    def setWindowTitle(self, *_args):
        pass

    def set_project_status(self, text):
        self.project_status = str(text)

    def _update_project_menu(self):
        pass

    def refresh_project_actions(self):
        pass

    def close(self):
        pass


class _Services:
    def __init__(self):
        self.cache_control = self
        self.tree = self
        self.resolve = self
        self.invalidated_paths = []
        self.full_invalidations = 0

    def invalidate_paths(self, roots):
        self.invalidated_paths.append(set(roots))

    def invalidate_resolver_cache(self):
        self.full_invalidations += 1


class _DeferredTasks:
    def __init__(self):
        self.calls = []
        self.kwargs = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.calls.append((fn, on_done))
        self.kwargs.append(dict(kwargs))
        return object()

    def cancel_owner(self, owner):
        return 0

    def complete_next(self):
        fn, on_done = self.calls.pop(0)
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
        else:
            if on_done is not None:
                on_done(result, None)


class AssetSaveServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.service = ProjectService(self.root / "projects")
        self.project = self.service.create("assets")
        self.sounds = self.root / "gamedata" / "sounds"
        self.sounds.mkdir(parents=True)
        self.asset = self.sounds / "a.ogg"
        self.asset.write_bytes(b"ORIGINAL")

    def _asset_payloads(self):
        folder = self.project.root_dir / "assets"
        return list(folder.glob("*.json"))

    def test_one_call_updates_and_writes_asset_without_prior_update(self):
        draft = self.service.save_asset_draft(self.asset, b"NEW-OGG")

        self.assertEqual(draft.current_bytes, b"NEW-OGG")
        self.assertEqual(draft.saved_bytes, b"NEW-OGG")
        self.assertFalse(draft.is_dirty)
        self.assertGreater(draft.saved_at, 0.0)
        files = self._asset_payloads()
        self.assertEqual(len(files), 1)
        payload = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(
            base64.b64decode(payload["current_b64"]),
            b"NEW-OGG",
        )
        self.assertEqual(self.asset.read_bytes(), b"ORIGINAL")

    def test_save_existing_asset_without_data_writes_current_bytes(self):
        self.service.update_asset_draft(self.asset, b"UPDATED")
        draft = self.service.save_asset_draft(self.asset)

        self.assertEqual(draft.saved_bytes, b"UPDATED")
        self.assertFalse(draft.is_dirty)
        files = self._asset_payloads()
        self.assertEqual(len(files), 1)
        payload = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(
            base64.b64decode(payload["current_b64"]),
            b"UPDATED",
        )

    def test_save_without_data_missing_draft_raises(self):
        with self.assertRaises(Exception):
            self.service.save_asset_draft(self.asset)

    def test_stale_asset_snapshot_does_not_overwrite_newer_edit(self):
        self.service.update_asset_draft(self.asset, b"FIRST")
        original = self.service.draft_store.build_asset_payload
        triggered = []

        def racing_build(draft, **kwargs):
            if not triggered:
                triggered.append(True)
                self.service.update_asset_draft(self.asset, b"SECOND")
            return original(draft, **kwargs)

        with patch.object(
            self.service.draft_store,
            "build_asset_payload",
            side_effect=racing_build,
        ):
            self.service.save_asset_draft(self.asset, b"FIRST")

        draft = self.service.get_asset_draft(self.asset)
        self.assertEqual(draft.current_bytes, b"SECOND")
        self.assertEqual(draft.saved_bytes, b"ORIGINAL")
        self.assertTrue(draft.is_dirty)
        self.assertEqual(self._asset_payloads(), [])

    def test_autosave_asset_event_has_revision_and_size(self):
        self.service.update_asset_draft(self.asset, b"ONE")
        self.service.update_asset_draft(self.asset, b"TWO")
        draft = self.service.get_asset_draft(self.asset)
        self.assertEqual(int(draft.revision), 1)

        saved = self.service.autosave()

        self.assertEqual(len(saved), 1)
        event = saved[0]
        self.assertEqual(event.kind, "asset")
        self.assertEqual(event.revision, int(draft.revision))
        self.assertEqual(event.size, len(b"TWO"))
        self.assertEqual(event.path, self.asset)

    def test_changed_paths_includes_asset_draft(self):
        self.service.update_asset_draft(self.asset, b"CHANGED")
        self.assertIn(self.asset, self.service.changed_paths())


class AssetSaveQueueTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.tasks = _DeferredTasks()
        self.services = _Services()
        self.bus = EventBus()
        self.api = PlatformApi(
            self.bus,
            SimpleNamespace(register=lambda *a, **k: None),
            self.tasks,
            self.services,
            SimpleNamespace(
                projects_dir=self.root / "projects",
                app_dir=self.root,
            ),
        )
        self.window = _Window()
        self.api.window = self.window
        self.project = self.api.project.create("assets", save_mode="root")
        self.api.workspace.set_forest(None)
        self.sounds = self.root / "gamedata" / "sounds"
        self.sounds.mkdir(parents=True)
        self.asset = self.sounds / "a.ogg"
        self.asset.write_bytes(b"ORIGINAL")
        self.events = []
        self.bus.subscribe(
            Events.PROJECT_SAVED,
            self.events.append,
        )

    def _write_calls(self):
        original = self.api.project.draft_store.write_payload
        calls = []

        def spy(target, payload):
            calls.append(Path(target))
            return original(target, payload)

        self.api.project.draft_store.write_payload = spy
        self.addCleanup(
            setattr,
            self.api.project.draft_store,
            "write_payload",
            original,
        )
        return calls

    def test_save_asset_updates_and_queues_background_write(self):
        write_calls = self._write_calls()
        self.assertTrue(
            self.api.save_project_asset(self.asset, b"NEW-OGG")
        )

        draft = self.api.project.get_asset_draft(self.asset)
        self.assertIsNotNone(draft)
        self.assertEqual(draft.current_bytes, b"NEW-OGG")
        self.assertTrue(draft.is_dirty)
        # JSON в UI-потоке не пишется: запись уходит в общую очередь.
        self.assertEqual(write_calls, [])
        self.assertEqual(
            list((self.project.root_dir / "assets").glob("*.json")),
            [],
        )
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertEqual(
            self.tasks.kwargs[0].get("operation_key"),
            "project.autosave:%s" % self.project.id,
        )

        with patch.object(
            self.api,
            "_invalidate_paths",
            wraps=self.api._invalidate_paths,
        ) as invalidate:
            self.tasks.complete_next()

        self.assertEqual(len(write_calls), 1)
        files = list((self.project.root_dir / "assets").glob("*.json"))
        self.assertEqual(len(files), 1)
        payload = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(base64.b64decode(payload["current_b64"]), b"NEW-OGG")
        self.assertEqual(draft.saved_bytes, b"NEW-OGG")
        self.assertFalse(draft.is_dirty)

        self.assertEqual(len(self.events), 1)
        event = self.events[0]
        self.assertEqual(event.kind, "asset")
        self.assertEqual(event.path, self.asset)
        self.assertEqual(event.revision, int(draft.revision))
        self.assertEqual(event.size, len(b"NEW-OGG"))
        invalidate.assert_called()
        invalidated = [
            Path(path)
            for call in invalidate.call_args_list
            for path in (call.args[0] or ())
            if path is not None
        ]
        self.assertIn(self.asset, invalidated)
        self.assertFalse(
            invalidate.call_args.kwargs.get("mark_preview_stale", True)
        )

    def test_repeated_save_event_tracks_new_revision_and_size(self):
        self.assertTrue(self.api.save_project_asset(self.asset, b"ONE"))
        self.tasks.complete_next()
        self.assertTrue(self.api.save_project_asset(self.asset, b"SECOND"))
        draft = self.api.project.get_asset_draft(self.asset)
        self.assertEqual(int(draft.revision), 1)

        self.tasks.complete_next()

        self.assertEqual(len(self.events), 2)
        event = self.events[-1]
        self.assertEqual(event.kind, "asset")
        self.assertEqual(event.revision, int(draft.revision))
        self.assertEqual(event.size, len(b"SECOND"))
        self.assertEqual(draft.saved_bytes, b"SECOND")
        self.assertFalse(draft.is_dirty)

    def test_asset_event_invalidates_saved_paths(self):
        with patch.object(
            self.api,
            "_invalidate_saved_paths",
        ) as invalidate:
            self.api._invalidate_saved(
                [
                    SavedDraft(
                        kind="asset",
                        key="asset",
                        path=self.asset,
                        revision=2,
                        size=3,
                    )
                ]
            )

        invalidate.assert_called_once()
        paths = [
            Path(path)
            for path in (invalidate.call_args.args[0] or ())
            if path is not None
        ]
        self.assertEqual(paths, [self.asset])

    def test_project_changed_paths_includes_asset_draft(self):
        self.api.project.update_asset_draft(self.asset, b"CHANGED")
        self.assertIn(
            self.asset,
            self.api.project_changed_paths(),
        )


class _RecordingProjects:
    def __init__(self):
        self.calls = []
        self.stored = {}

    def update_project_asset(self, path, data):
        self.calls.append(("update_project_asset", Path(path), bytes(data)))
        self.stored[str(path)] = data
        return True

    def save_project_asset(self, path, data=None, *, on_done=None):
        self.calls.append(("save_project_asset", Path(path), bytes(data)))
        self.stored[str(path)] = data
        if on_done is not None:
            on_done(True, None)
        return True

    def project_asset_drafts(self):
        return ()


class _Sub:
    def unsubscribe(self):
        pass


class _Events:
    def subscribe(self, _name, _callback):
        return _Sub()

    def publish(self, *_args, **_kwargs):
        pass


class _OggUi:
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
        target = Path(path)
        if target.is_file():
            return EffectiveBytes(
                data=target.read_bytes(),
                has_draft=False,
                exists=True,
            )
        return EffectiveBytes(data=b"", has_draft=False, exists=False)

    def is_project_active(self):
        return True

    def workspace_forest(self):
        return None

    def project_overlay(self):
        return None

    def theme_color(self, name, fallback=None):
        return theme_service().token(name, fallback)

    def open_window(self, _spec, _window):
        return True

    def set_editor_tab_dirty(self, _tab_id, _dirty):
        pass

    def set_status(self, _message, _timeout=0):
        pass

    def show_error(self, _text):
        pass

    def log(self, _message):
        pass

    def log_status(self, _key, _message):
        pass

    def save_project_now(self):
        return 0


class _SyncTasks:
    def run(self, fn, on_done=None, on_log=None, **kwargs):
        result = fn(lambda _message: None)
        if on_done is not None:
            on_done(result, None)
        return None


class _OggCtx:
    def __init__(self):
        root = Path(__file__).resolve().parent
        self.ui = _OggUi()
        self.events = _Events()
        self.tasks = _SyncTasks()
        self.services = None
        self.documents = self.ui
        self.items = self.services
        self.projects = _RecordingProjects()
        self.paths = PathsAdapter(
            AppPaths(
                app_dir=root,
                generated_dir=root / "generated",
                projects_dir=root / "projects",
            )
        )

    def log(self, _message):
        pass


class OggAssetSaveTest(unittest.TestCase):
    @staticmethod
    def _call_names(function_node):
        names = set()
        for node in ast.walk(function_node):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute):
                names.add(func.attr)
            elif isinstance(func, ast.Name):
                names.add(func.id)
        return names

    def test_ogg_does_not_call_update_and_save_in_one_operation(self):
        module_root = ROOT / "src" / "modules" / "ogg_editor"
        for path in sorted(module_root.glob("*.py")):
            tree = ast.parse(
                path.read_text(encoding="utf-8"),
                filename=str(path),
            )
            for node in ast.walk(tree):
                if not isinstance(
                    node,
                    (ast.FunctionDef, ast.AsyncFunctionDef),
                ):
                    continue
                names = self._call_names(node)
                self.assertFalse(
                    {
                        "update_project_asset",
                        "save_project_asset",
                    }
                    <= names,
                    "%s:%d %s делает update + save"
                    % (path.name, node.lineno, node.name),
                )

    def test_tab_save_uses_single_save_call(self):
        editor_tab_module.QMediaPlayer = None
        editor_tab_module.QMediaContent = None
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.ogg"
            comments = build_comment_packet(
                "enc",
                (
                    build_xray_comment(
                        XraySoundComment(min_dist=2.0, max_dist=30.0)
                    ),
                ),
            )
            path.write_bytes(_make_file(comments))
            ctx = _OggCtx()
            tab = OggEditorTab(ctx, "ogg_editor.test", path)
            try:
                tab.editor.setPlainText(
                    tab.editor.toPlainText().replace(
                        "max_dist = 30",
                        "max_dist = 55",
                    )
                )
                self.assertEqual(
                    [call[0] for call in ctx.projects.calls],
                    ["update_project_asset"],
                )

                ctx.projects.calls.clear()
                tab.save()

                self.assertEqual(
                    [call[0] for call in ctx.projects.calls],
                    ["save_project_asset"],
                )
                saved = ctx.projects.stored[str(path)]
                parsed = parse_xray_comment(
                    read_comments(saved).engine_comment
                )
                self.assertAlmostEqual(parsed.max_dist, 55.0)
            finally:
                tab.dispose()

    def test_edit_file_params_uses_single_save_call(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.ogg"
            comments = build_comment_packet(
                "enc",
                (build_xray_comment(XraySoundComment(max_dist=30.0)),),
            )
            path.write_bytes(_make_file(comments))
            ctx = _OggCtx()
            module = OggEditorModule()
            module.ctx = ctx
            module._tabs = {}
            module._window = None
            module._suspend_refresh = False

            ok, error = module.edit_file_params(
                path,
                XraySoundComment(
                    version=3,
                    min_dist=3.0,
                    max_dist=55.0,
                    game_type=0x80200000,
                ),
            )

            self.assertTrue(ok, error)
            self.assertEqual(
                [call[0] for call in ctx.projects.calls],
                ["save_project_asset"],
            )


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""P1-05: единый write API (ADR-55, SDK 0.23.0)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401
from tests.qt_support import qapp

from sdk.contracts.events import Events
from sdk.features.documents import (
    DocumentApi,
    ResolvedSection,
    ResolvedSectionValue,
)
from sdk.features.projects import (
    ProjectApi,
    ProjectAssetsApi,
    SavedDraft,
)
from sdk.kernel import SDK_VERSION
from ui.bus import EventBus
from ui.editor_tabs import EditorTabs
from ui.platform.sdk_bridge import DocumentApiAdapter, ProjectApiAdapter
from ui.platform_api import PlatformApi

_app = qapp()


class _StatusBar:
    def showMessage(self, *_args, **_kwargs):
        pass


class _Window:
    def __init__(self, events):
        self.editor = EditorTabs(events=events)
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


class _Services:
    def __init__(self):
        self.cache_control = self
        self.tree = self
        self.resolve = self
        self.invalidated_paths = []

    def invalidate_paths(self, paths):
        self.invalidated_paths.append(set(paths))

    def invalidate_resolver_cache(self):
        pass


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


class _InlineTasks(_DeferredTasks):
    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.calls.append((fn, on_done))
        self.kwargs.append(dict(kwargs))
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return None


class _ApiCase(unittest.TestCase):
    tasks_factory = _DeferredTasks

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.tasks = self.tasks_factory()
        self.services = _Services()
        self.events = EventBus()
        self.api = PlatformApi(
            self.events,
            SimpleNamespace(register=lambda *a, **k: None),
            self.tasks,
            self.services,
            SimpleNamespace(
                projects_dir=self.root / "projects",
                app_dir=self.root,
            ),
        )
        self.window = _Window(self.events)
        self.api.window = self.window
        self.project = self.api.project.create("write", save_mode="root")
        self.api.workspace.set_forest(object())
        self.saved_events = []
        self.events.subscribe(Events.PROJECT_SAVED, self.saved_events.append)

    def tearDown(self):
        self.window.editor.close()


class PublicWriteContractTest(unittest.TestCase):
    def test_document_api_has_only_canonical_text_writer(self):
        for name in (
            "write_project_text",
            "write_project_text_async",
            "write_project_texts_async",
        ):
            self.assertFalse(hasattr(DocumentApi, name), name)
            self.assertFalse(hasattr(DocumentApiAdapter, name), name)
            self.assertFalse(hasattr(PlatformApi, name), name)
        self.assertTrue(hasattr(DocumentApi, "save_text_draft"))
        self.assertTrue(hasattr(DocumentApiAdapter, "save_text_draft"))
        self.assertTrue(hasattr(PlatformApi, "save_text_draft"))

    def test_asset_save_has_async_completion_in_both_protocols(self):
        for protocol in (ProjectApi, ProjectAssetsApi):
            self.assertTrue(hasattr(protocol, "save_project_asset"))
        self.assertTrue(
            hasattr(ProjectApiAdapter, "save_project_asset")
        )
        self.assertEqual(SDK_VERSION, "0.32.0")

    def test_modules_have_no_local_save_queues_or_old_writers(self):
        forbidden_text = (
            "write_project_text",
            "write_project_text_async",
            "write_project_texts_async",
            "_text_save_jobs",
            "_field_jobs",
            "_call_async_text_save",
        )
        offenders = []
        for path in sorted((SRC / "modules").rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            for marker in forbidden_text:
                if marker in source:
                    offenders.append(
                        "%s: %s" % (path.relative_to(SRC), marker)
                    )
        self.assertEqual(offenders, [])

    def test_builtin_modules_require_current_sdk(self):
        for name in ("base", "death_loot", "item_browser", "ogg_editor"):
            manifest = json.loads(
                (SRC / "modules" / name / "module.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                manifest["sdk"]["min"],
                "0.32.0",
                name,
            )


class SaveTextDraftContractTest(_ApiCase):
    def setUp(self):
        super().setUp()
        self.first = self.root / "configs" / "a.ltx"
        self.second = self.root / "configs" / "b.ltx"
        self.first.parent.mkdir(parents=True)
        self.first.write_text("[a]\nx = 0\n", encoding="cp1251")
        self.second.write_text("[b]\ny = 0\n", encoding="cp1251")

    def test_adapter_forwards_single_and_batch_forms(self):
        self.api.tasks = _InlineTasks()
        adapter = DocumentApiAdapter(self.api)
        single_done = []
        batch_done = []
        with patch.object(
            self.api,
            "save_text_draft",
            wraps=self.api.save_text_draft,
        ) as save:
            self.assertTrue(
                adapter.save_text_draft(
                    self.first,
                    "[a]\nx = 1\n",
                    on_done=lambda ok, err: single_done.append((ok, err)),
                    original_text="[a]\nx = 0\n",
                )
            )
            self.assertTrue(
                adapter.save_text_draft(
                    (
                        (self.first, "[a]\nx = 2\n"),
                        (self.second, "[b]\ny = 2\n"),
                    ),
                    on_done=lambda ok, err: batch_done.append((ok, err)),
                )
            )
        self.assertEqual(save.call_count, 2)
        self.assertEqual(single_done, [(True, None)])
        self.assertEqual(batch_done, [(True, None)])

    def test_single_save_event_revision_and_size(self):
        done = []
        self.assertTrue(
            self.api.save_text_draft(
                self.first,
                "[a]\nx = 1\n",
                on_done=lambda ok, err: done.append((ok, err)),
            )
        )
        draft = self.api.project.get_draft(self.first)
        revision = int(draft.revision)
        self.assertTrue(draft.is_dirty)
        self.assertEqual(len(self.tasks.calls), 1)
        kwargs = self.tasks.kwargs[0]
        self.assertEqual(kwargs["owner"], self.project.id)
        self.assertEqual(kwargs["title"], "Сохранение текста: a.ltx")
        self.assertEqual(
            kwargs["operation_key"],
            "project.text-save:%s"
            % self.api.project.path_key(self.first),
        )

        self.tasks.complete_next()
        self.assertEqual(done, [(True, None)])
        self.assertFalse(draft.is_dirty)
        self.assertEqual(
            self.saved_events,
            [
                SavedDraft(
                    kind="file",
                    key=self.api.project.path_key(self.first),
                    path=self.first,
                    revision=revision,
                    size=len("[a]\nx = 1\n"),
                    sections=("a",),
                    full=False,
                )
            ],
        )

    def test_noop_save_keeps_revision(self):
        self.api.save_text_draft(self.first, "[a]\nx = 1\n")
        self.tasks.complete_next()
        draft = self.api.project.get_draft(self.first)
        revision = int(draft.revision)

        done = []
        self.api.save_text_draft(
            self.first,
            "[a]\nx = 1\n",
            on_done=lambda ok, err: done.append((ok, err)),
        )
        self.tasks.complete_next()
        self.assertEqual(int(draft.revision), revision)
        self.assertEqual(done, [(True, None)])

    def test_batch_save_emits_events_and_is_atomic_on_failure(self):
        done = []
        self.assertTrue(
            self.api.save_text_draft(
                (
                    (self.first, "[a]\nx = 1\n"),
                    (self.second, "[b]\ny = 1\n"),
                ),
                on_done=lambda ok, err: done.append((ok, err)),
            )
        )
        self.assertEqual(len(self.tasks.calls), 1)
        self.tasks.complete_next()
        self.assertEqual(done, [(True, None)])
        self.assertEqual(
            [(event.kind, event.path) for event in self.saved_events],
            [("file", self.first), ("file", self.second)],
        )
        self.assertTrue(
            all(event.revision == 0 for event in self.saved_events)
        )

    def test_invalid_batch_arguments_are_rejected(self):
        done = []
        self.assertFalse(
            self.api.save_text_draft(
                ((self.first, "x"),),
                original_text="old",
                on_done=lambda ok, err: done.append((ok, err)),
            )
        )
        self.assertEqual(done[0][0], False)
        self.assertIsNotNone(done[0][1])


class ResolvedWriterQueueTest(_ApiCase):
    def setUp(self):
        super().setUp()
        root_path = self.root / "configs" / "system.ltx"
        root_path.parent.mkdir(parents=True, exist_ok=True)
        self.tab_id = "base.resolved:system.ltx"
        self.root_path = root_path
        self.assertTrue(
            self.api.open_resolved_tab(
                self.tab_id,
                "[Res]system.ltx",
                "[a]\nx = 1\n",
                (None, None, None),
                root_path,
                sections=(
                    ResolvedSection(
                        "a",
                        (),
                        (
                            ResolvedSectionValue(
                                "x", "1", "a", "", ("a",)
                            ),
                        ),
                    ),
                ),
            )
        )
        self.document = self.api.resolved_document(self.tab_id)
        self.assertTrue(
            self.api.apply_resolved_line_edit(
                self.tab_id,
                "insert",
                2,
                "; note",
            )
        )
        self.edited_text = self.document.current_text

    def test_session_and_platform_save_use_single_queued_writer(self):
        with patch.object(
            self.api.project,
            "save_resolved_draft",
            side_effect=AssertionError("direct resolved write forbidden"),
        ) as direct:
            self.assertTrue(self.document.save())
            self.assertTrue(self.api.save_resolved_document(self.tab_id))
        direct.assert_not_called()
        # Повторный запрос не создаёт второй проход: это одна очередь.
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertEqual(
            self.tasks.kwargs[0]["operation_key"],
            "project.autosave:%s" % self.project.id,
        )

        self.tasks.complete_next()
        folder = self.project.root_dir / "resolved"
        self.assertTrue(list(folder.glob("*.json")))
        draft = self.api.project.get_resolved_draft(self.tab_id)
        self.assertFalse(draft.is_dirty)
        resolved_events = [
            event
            for event in self.saved_events
            if event.kind == "resolved"
        ]
        self.assertEqual(len(resolved_events), 1)
        self.assertEqual(
            resolved_events[0].revision,
            int(draft.revision),
        )
        self.assertEqual(
            resolved_events[0].size,
            len(self.edited_text),
        )


class SaveProjectAssetAsyncTest(_ApiCase):
    def setUp(self):
        super().setUp()
        self.asset = self.root / "gamedata" / "sounds" / "a.ogg"
        self.asset.parent.mkdir(parents=True)
        self.asset.write_bytes(b"ORIGINAL")

    def _asset_files(self):
        return list((self.project.root_dir / "assets").glob("*.json"))

    def test_save_asset_event_revision_size_and_callback(self):
        done = []
        self.assertTrue(
            self.api.save_project_asset(
                self.asset,
                b"NEW-OGG",
                on_done=lambda ok, err: done.append((ok, err)),
            )
        )
        draft = self.api.project.get_asset_draft(self.asset)
        revision = int(draft.revision)
        self.assertEqual(self._asset_files(), [])
        self.assertEqual(done, [])
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertEqual(
            self.tasks.kwargs[0]["operation_key"],
            "project.autosave:%s" % self.project.id,
        )

        self.tasks.complete_next()
        self.assertEqual(done, [(True, None)])
        self.assertFalse(draft.is_dirty)
        self.assertEqual(len(self.saved_events), 1)
        event = self.saved_events[0]
        self.assertEqual(event.kind, "asset")
        self.assertEqual(event.path, self.asset)
        self.assertEqual(event.revision, revision)
        self.assertEqual(event.size, len(b"NEW-OGG"))

    def test_asset_save_error_is_reported_and_keeps_dirty(self):
        done = []

        def fail(target, payload):
            raise OSError("disk full")

        with patch.object(
            self.api.project.draft_store,
            "write_payload",
            side_effect=fail,
        ):
            self.assertTrue(
                self.api.save_project_asset(
                    self.asset,
                    b"NEW-OGG",
                    on_done=lambda ok, err: done.append((ok, err)),
                )
            )
            self.tasks.complete_next()

        self.assertEqual(done[0][0], False)
        self.assertIn("disk full", done[0][1])
        self.assertTrue(
            self.api.project.get_asset_draft(self.asset).is_dirty
        )
        self.assertEqual(self.saved_events, [])

    def test_noop_asset_save_keeps_revision_and_reports_success(self):
        self.api.save_project_asset(self.asset, b"NEW-OGG")
        self.tasks.complete_next()
        draft = self.api.project.get_asset_draft(self.asset)
        revision = int(draft.revision)

        done = []
        self.api.save_project_asset(
            self.asset,
            b"NEW-OGG",
            on_done=lambda ok, err: done.append((ok, err)),
        )
        self.assertEqual(int(draft.revision), revision)
        self.assertEqual(done, [(True, None)])

    def test_adapter_forwards_asset_on_done(self):
        adapter = ProjectApiAdapter(self.api)
        done = []
        self.assertTrue(
            adapter.save_project_asset(
                self.asset,
                b"ADAPTER",
                on_done=lambda ok, err: done.append((ok, err)),
            )
        )
        self.tasks.complete_next()
        self.assertEqual(done, [(True, None)])


if __name__ == "__main__":
    unittest.main()

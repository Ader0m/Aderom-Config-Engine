# -*- coding: utf-8 -*-
"""P0-06: единый путь сохранения текста, гонки single/batch и инвалидация."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from app.projects import ProjectService
from ui.bus import EventBus
from ui.editor_tabs import EditorTabs
from ui.platform_api import PlatformApi

_app = qapp()


class _StatusBar:
    def showMessage(self, *_args, **_kwargs):
        pass


class _Window:
    def __init__(self):
        self.editor = EditorTabs(events=EventBus())
        self.logs = []
        self.project_status = ""
        self.closed = 0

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
        self.closed += 1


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


class _InlineTasks:
    def __init__(self):
        self.count = 0
        self.kwargs = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.count += 1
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

    def cancel_owner(self, owner):
        return 0


class _ApiCase(unittest.TestCase):
    tasks_factory = _DeferredTasks

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.tasks = self.tasks_factory()
        self.services = _Services()
        self.api = PlatformApi(
            EventBus(),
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
        self.project = self.api.project.create("text", save_mode="root")
        self.first = self.root / "configs" / "a.ltx"
        self.second = self.root / "configs" / "b.ltx"
        self.first.parent.mkdir(parents=True)
        self.first.write_text("[a]\nx = 0\n", encoding="cp1251")
        self.second.write_text("[b]\ny = 0\n", encoding="cp1251")
        self.api.workspace.set_forest(object())

    def tearDown(self):
        self.window.editor.close()


class TextSaveCanonicalPathTest(_ApiCase):
    def test_sync_write_goes_through_shared_text_queue(self):
        with patch.object(
            self.api.project,
            "save_draft",
            side_effect=AssertionError(
                "прямая синхронная запись текста запрещена"
            ),
        ) as direct:
            self.assertTrue(
                self.api.save_text_draft(self.first, "[a]\nx = 1\n")
            )

        direct.assert_not_called()
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertEqual(
            self.tasks.kwargs[0].get("operation_key"),
            "project.text-save:%s"
            % self.api.project.path_key(self.first),
        )
        draft = self.api.project.get_draft(self.first)
        self.assertEqual(draft.current_text, "[a]\nx = 1\n")
        self.assertTrue(draft.is_dirty)

        self.tasks.complete_next()
        self.assertEqual(draft.saved_text, "[a]\nx = 1\n")
        self.assertFalse(draft.is_dirty)

    def test_single_while_batch_queues_pending_without_second_worker(self):
        batch_done = []
        single_done = []
        self.assertTrue(
            self.api.save_text_draft(
                ((self.first, "[a]\nx = 1\n"),),
                on_done=lambda ok, error: batch_done.append((ok, error)),
            )
        )
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertEqual(
            self.api.project.get_draft(self.first).current_text,
            "[a]\nx = 1\n",
        )

        self.assertTrue(
            self.api.save_text_draft(
                self.first,
                "[a]\nx = 2\n",
                on_done=lambda ok, error: single_done.append((ok, error)),
            )
        )
        # Второй воркер для того же файла не запускается: текст ждёт
        # окончания batch-записи.
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertEqual(
            self.api.project.get_draft(self.first).current_text,
            "[a]\nx = 1\n",
        )

        self.tasks.complete_next()
        self.assertEqual(batch_done, [(True, None)])
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertEqual(
            self.api.project.get_draft(self.first).current_text,
            "[a]\nx = 2\n",
        )

        self.tasks.complete_next()
        self.assertEqual(single_done, [(True, None)])
        draft = self.api.project.get_draft(self.first)
        self.assertEqual(draft.current_text, "[a]\nx = 2\n")
        self.assertEqual(draft.saved_text, "[a]\nx = 2\n")
        self.assertFalse(draft.is_dirty)
        self.assertEqual(self.api._save_queue.jobs, {})
        self.assertEqual(self.api._save_queue.pending, {})

    def test_batch_is_rejected_while_single_is_running(self):
        done = []
        self.assertTrue(
            self.api.save_text_draft(
                self.first,
                "[a]\nx = 1\n",
            )
        )
        self.assertFalse(
            self.api.save_text_draft(
                ((self.first, "[a]\nx = 2\n"),),
                on_done=lambda ok, error: done.append((ok, error)),
            )
        )
        self.assertEqual(
            done,
            [(False, "Файл уже сохраняется: a.ltx")],
        )
        self.assertEqual(len(self.tasks.calls), 1)
        self.tasks.complete_next()
        self.assertEqual(
            self.api.project.get_draft(self.first).saved_text,
            "[a]\nx = 1\n",
        )

    def test_pending_replacement_from_callback_keeps_one_active_worker(self):
        calls = []

        def first_done(ok, error):
            calls.append(("first", ok, error))
            # Повторный вызов из callback не должен запустить второй
            # воркер поверх ещё не начатого pending.
            self.assertTrue(
                self.api.save_text_draft(
                    self.first,
                    "[a]\nx = 3\n",
                    on_done=lambda ok2, err2: calls.append(
                        ("third", ok2, err2)
                    ),
                )
            )

        self.assertTrue(
            self.api.save_text_draft(
                self.first,
                "[a]\nx = 1\n",
                on_done=first_done,
            )
        )
        self.assertTrue(
            self.api.save_text_draft(
                self.first,
                "[a]\nx = 2\n",
                on_done=lambda ok, error: calls.append(("second", ok, error)),
            )
        )
        self.assertEqual(len(self.tasks.calls), 1)

        self.tasks.complete_next()
        self.assertEqual(calls, [("first", True, None)])
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertEqual(
            self.api.project.get_draft(self.first).current_text,
            "[a]\nx = 3\n",
        )

        self.tasks.complete_next()
        self.assertEqual(
            self.api.project.get_draft(self.first).saved_text,
            "[a]\nx = 3\n",
        )
        self.assertIn(("third", True, None), calls)
        self.assertEqual(self.api._save_queue.jobs, {})
        self.assertEqual(self.api._save_queue.pending, {})


class TextSaveRaceTest(_ApiCase):
    def test_batch_rollback_does_not_clobber_newer_edit(self):
        done = []
        self.assertTrue(
            self.api.save_text_draft(
                (
                    (self.first, "[a]\nx = 1\n"),
                    (self.second, "[b]\ny = 1\n"),
                ),
                on_done=lambda ok, error: done.append((ok, error)),
            )
        )
        # Пользователь успел изменить первый файл до записи пачки.
        self.api.project.update_draft(self.first, "[a]\nx = 9\n")

        self.tasks.complete_next()

        self.assertEqual(done[0][0], False)
        self.assertIsNotNone(done[0][1])
        draft = self.api.project.get_draft(self.first)
        self.assertEqual(draft.current_text, "[a]\nx = 9\n")
        self.assertTrue(draft.is_dirty)
        # Второй черновик, не имевший более новых правок, откатан.
        self.assertIsNone(self.api.project.get_draft(self.second))

    def test_manual_save_defers_until_text_save_finishes(self):
        self.assertTrue(
            self.api.save_text_draft(
                self.first,
                "[a]\nx = 1\n",
            )
        )
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertGreater(self.api.save_project_now(), 0)
        # Общий проход не стартует одновременно с текстовым воркером.
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertTrue(self.api._autosave_pending)

        self.tasks.complete_next()
        self.assertEqual(len(self.tasks.calls), 0)
        self.assertFalse(self.api._autosave_pending)
        draft = self.api.project.get_draft(self.first)
        self.assertEqual(draft.saved_text, "[a]\nx = 1\n")
        self.assertFalse(draft.is_dirty)

    def test_deferred_manual_save_picks_up_newer_edit(self):
        self.assertTrue(
            self.api.save_text_draft(
                self.first,
                "[a]\nx = 1\n",
            )
        )
        self.api.save_project_now()
        self.api.project.update_draft(self.first, "[a]\nx = 2\n")
        self.assertEqual(len(self.tasks.calls), 1)

        self.tasks.complete_next()
        # Отложенный ручной проход сохранения запустился после воркера.
        self.assertEqual(len(self.tasks.calls), 1)
        self.assertEqual(
            self.tasks.kwargs[-1].get("operation_key"),
            "project.autosave:%s" % self.project.id,
        )
        self.tasks.complete_next()
        draft = self.api.project.get_draft(self.first)
        self.assertEqual(draft.current_text, "[a]\nx = 2\n")
        self.assertEqual(draft.saved_text, "[a]\nx = 2\n")
        self.assertFalse(draft.is_dirty)

    def test_app_close_flushes_pending_text_replacement(self):
        self.assertTrue(
            self.api.save_text_draft(
                self.first,
                "[a]\nx = 1\n",
            )
        )
        self.assertTrue(
            self.api.save_text_draft(
                self.first,
                "[a]\nx = 2\n",
            )
        )
        self.assertFalse(self.api.on_app_close())
        self.assertEqual(
            self.api.project.get_draft(self.first).current_text,
            "[a]\nx = 2\n",
        )
        # Завершаем фоновые задачи (текстовую и close flush).
        while self.tasks.calls:
            self.tasks.complete_next()
        draft = self.api.project.get_draft(self.first)
        self.assertEqual(draft.saved_text, "[a]\nx = 2\n")
        self.assertFalse(draft.is_dirty)
        self.assertTrue(self.window.closed)


class TextSaveInvalidationTest(_ApiCase):
    tasks_factory = _InlineTasks

    def test_all_save_paths_share_preview_stale_policy(self):
        stale_calls = []
        self.api._patch_preview_dialog = SimpleNamespace(
            set_stale=lambda *args: stale_calls.append(args),
        )
        self.api._patch_preview_stale = False
        self.api._patch_preview_token = "TOKEN"
        self.api._patch_preview_content_revision = 5
        self.api._patch_preview_epoch = 3
        self.api._project_prebuild_roots = None

        self.api.project.update_draft(self.first, "[a]\nx = 1\n")
        with patch.object(
            self.api,
            "_invalidate_saved_paths",
            wraps=self.api._invalidate_saved_paths,
        ) as invalidate:
            self.assertTrue(
                self.api.save_text_draft(self.first, "[a]\nx = 1\n")
            )
            self.assertTrue(
                self.api.save_text_draft(
                    self.first,
                    "[a]\nx = 2\n",
                )
            )
            self.assertTrue(
                self.api.save_text_draft(
                    (
                        (self.first, "[a]\nx = 3\n"),
                        (self.second, "[b]\ny = 3\n"),
                    )
                )
            )
            self.api.project.update_draft(
                self.second,
                "[b]\ny = 4\n",
            )
            self.api.save_project_now()

        self.assertGreaterEqual(invalidate.call_count, 4)
        self.assertFalse(self.api._patch_preview_stale)
        self.assertEqual(self.api._patch_preview_token, "TOKEN")
        self.assertEqual(self.api._patch_preview_content_revision, 5)
        self.assertEqual(self.api._patch_preview_epoch, 3)
        self.assertEqual(stale_calls, [])


class TextSaveServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.service = ProjectService(self.root / "projects")
        self.project = self.service.create("service")
        self.path = self.root / "configs" / "a.ltx"
        self.path.parent.mkdir(parents=True)
        self.path.write_text("[a]\nx = 0\n", encoding="cp1251")

    def test_noop_save_does_not_increase_revision(self):
        draft = self.service.update_draft(self.path, "[a]\nx = 1\n")
        revision = int(draft.revision)
        self.service.save_draft(self.path, "[a]\nx = 1\n")
        self.service.save_draft(self.path, "[a]\nx = 1\n")
        self.assertEqual(int(draft.revision), revision)
        self.assertFalse(draft.is_dirty)

    def test_stale_save_draft_does_not_overwrite_newer_text(self):
        self.service.update_draft(self.path, "[a]\nx = 1\n")
        original = self.service.draft_store.build_text_payload
        triggered = []

        def racing_build(draft, **kwargs):
            if not triggered:
                triggered.append(True)
                self.service.update_draft(self.path, "[a]\nx = 2\n")
            return original(draft, **kwargs)

        with patch.object(
            self.service.draft_store,
            "build_text_payload",
            side_effect=racing_build,
        ):
            self.service.save_draft(self.path, "[a]\nx = 1\n")

        draft = self.service.get_draft(self.path)
        self.assertEqual(draft.current_text, "[a]\nx = 2\n")
        self.assertEqual(draft.saved_text, draft.original_text)
        self.assertTrue(draft.is_dirty)

    def test_rollback_skips_changed_draft(self):
        draft = self.service.update_draft(self.path, "[a]\nx = 1\n")
        snapshot = self.service.get_draft(self.path)
        staged_revision = int(draft.revision)
        self.service.update_draft(self.path, "[a]\nx = 2\n")
        # Снимок старого состояния не затирает более новую правку.
        self.assertFalse(
            self.service.rollback_text_draft(
                self.path,
                snapshot,
                staged_revision,
                expected_project=self.project,
            )
        )
        self.assertEqual(
            self.service.get_text(self.path),
            "[a]\nx = 2\n",
        )


if __name__ == "__main__":
    unittest.main()

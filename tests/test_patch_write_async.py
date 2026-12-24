# -*- coding: utf-8 -*-
"""Асинхронная запись патч-мода через TaskService."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PyQt5.QtWidgets import QMessageBox

from tests.qt_support import qapp
from tests.support import SRC  # noqa: F401

from app.patching.models import (
    PreviewItem,
    PreviewStaleError,
    ProjectPatchPreview,
)
from app.settings import AppSettings
from app.patching.preview import apply_roundtrip_reports
from app.projects import Project
from core.patching.models import (
    GeneratedPatch,
    PatchFile,
    PatchPlan,
    PatchTarget,
    VerificationResult,
)
from ui.controllers.project_controller import ProjectControllerMixin
from ui.platform.operations import DONE, FAILED, RUNNING, OperationRegistry

_app = qapp()


def _preview(project):
    source = Path("gamedata") / "configs" / "a.ltx"
    plan = PatchPlan(
        source_path=source,
        target=PatchTarget(
            source_path=source,
            root_path=Path("gamedata") / "configs" / "system.ltx",
        ),
        patch_mod="ACE Patch",
        patch_file_rel=Path("mod_ace.ltx"),
        snapshot_id="SNAP",
    )
    generated = GeneratedPatch(
        plan=plan,
        files=(
            PatchFile(
                relative_path=Path("gamedata/configs/mod_ace.ltx"),
                text="[a]\n",
            ),
        ),
        text="[a]\n",
        verification=VerificationResult(ok=True),
    )
    item = PreviewItem(
        title="a.ltx",
        source_path=source,
        plan=plan,
        generated=generated,
        kind="file",
        rollback_paths=(source,),
    )
    return ProjectPatchPreview(
        project=project,
        items=(item,),
        revision_token="TOKEN",
    )


class _Tasks:
    def __init__(self):
        self.calls = []
        self.cancelled = []
        self.operations = OperationRegistry()

    def run(self, fn, on_done=None, on_log=None, owner=None, **kwargs):
        key = kwargs.get("operation_key")
        title = kwargs.get("title") or ""
        if key:
            self.operations.upsert_external(
                key,
                owner=owner or "",
                title=title,
                state=RUNNING,
            )

        def finish(result, error):
            if key:
                self.operations.upsert_external(
                    key,
                    owner=owner or "",
                    title=title,
                    state=FAILED if error is not None else DONE,
                    error="" if error is None else str(error),
                )
            if on_done is not None:
                on_done(result, error)

        self.calls.append(
            {
                "fn": fn,
                "on_done": finish if on_done is not None else None,
                "on_log": on_log,
                "owner": owner,
            }
        )
        return object()

    def cancel_owner(self, owner):
        self.cancelled.append(owner)
        return 1


class _AssetTypes:
    def patch_rules(self):
        return ()


class _Controller(ProjectControllerMixin):
    def __init__(self, tasks, services, project, forest):
        self.tasks = tasks
        self.operations = tasks.operations
        self.services = services
        self.window = None
        self.project = SimpleNamespace(active=project)
        self.workspace = SimpleNamespace(snapshot_id="SNAP", forest=forest)
        self.asset_types = _AssetTypes()
        self.app_settings = AppSettings()
        self._patch_preview_stale = False
        self._patch_preview_token = "TOKEN"
        self._patch_preview_dialog = None
        self.errors = []
        self.statuses = []
        self.logs = []

    def show_error(self, message):
        self.errors.append(message)

    def set_status(self, message, timeout=0):
        self.statuses.append(message)

    def log(self, message):
        self.logs.append(message)


class PatchWriteAsyncTest(unittest.TestCase):
    def _controller(self, d):
        project = Project(id="p1", name="Demo", root_dir=Path(d))
        forest = SimpleNamespace(
            scan_dir=str(Path(d) / "gamedata" / "configs"),
            cache_id="SNAP",
        )
        services = Mock()
        services.patch.patch_commit.risk_keys.return_value = ()
        tasks = _Tasks()
        return (
            project,
            forest,
            services,
            _Controller(tasks, services, project, forest),
        )

    def test_write_starts_task_and_finishes_on_ui_callback(self):
        with tempfile.TemporaryDirectory() as d:
            project, forest, _services, controller = self._controller(d)
            preview = _preview(project)
            result = SimpleNamespace(
                mod_dir=Path(d) / "ACE Patch - Demo",
                written=(Path(d) / "ACE Patch - Demo" / "a.ltx",),
                skipped=(),
                excluded_count=0,
                audit=(),
            )

            with patch(
                "ui.controllers.project_controller.patch_write_enabled",
                return_value=True,
            ), patch(
                "ui.controllers.project_controller.QFileDialog.getExistingDirectory",
                return_value=d,
            ), patch(
                "ui.controllers.project_controller.write_preview_use_case",
                return_value=result,
            ) as use_case, patch(
                "ui.controllers.project_controller.QMessageBox.information",
            ):
                started = controller.write_preview(preview)

                self.assertTrue(started)
                self.assertTrue(controller._patch_write_active())
                self.assertEqual(use_case.call_count, 0)
                self.assertEqual(len(controller.tasks.calls), 1)
                call = controller.tasks.calls[0]
                self.assertEqual(call["owner"], "p1")

                background = call["fn"](lambda _message: None)
                use_case.assert_called_once()
                call["on_done"](background, None)

            self.assertFalse(controller._patch_write_active())
            self.assertTrue(controller._patch_preview_stale)
            self.assertEqual(controller._patch_preview_token, "")
            self.assertTrue(controller.statuses)
            self.assertIn("Патч-мод создан", controller.statuses[-1])

    def test_preview_stale_error_from_task_marks_dialog_stale(self):
        with tempfile.TemporaryDirectory() as d:
            project, _forest, _services, controller = self._controller(d)
            stale_calls = []
            finish_calls = []
            controller._patch_preview_dialog = SimpleNamespace(
                set_stale=lambda stale, reason="": stale_calls.append(
                    (stale, reason)
                ),
                finish_write=lambda result, error: finish_calls.append(
                    (result, error)
                ),
                set_log_lines=lambda _lines: None,
                append_log=lambda _message: None,
            )

            with patch(
                "ui.controllers.project_controller.patch_write_enabled",
                return_value=True,
            ), patch(
                "ui.controllers.project_controller."
                "QFileDialog.getExistingDirectory",
                return_value=d,
            ), patch(
                "ui.controllers.project_controller.write_preview_use_case",
                side_effect=PreviewStaleError("Проект изменился"),
            ):
                started = controller.write_preview(_preview(project))
                self.assertTrue(started)
                call = controller.tasks.calls[-1]
                with self.assertRaises(PreviewStaleError) as ctx:
                    call["fn"](lambda _message: None)
                call["on_done"](None, ctx.exception)

            self.assertFalse(controller._patch_write_active())
            self.assertTrue(controller._patch_preview_stale)
            self.assertEqual(controller._patch_preview_token, "")
            self.assertTrue(finish_calls)
            self.assertTrue(stale_calls)
            self.assertTrue(controller.errors)

    def test_stale_preview_is_rejected_before_write(self):
        with tempfile.TemporaryDirectory() as d:
            project, _forest, _services, controller = self._controller(d)
            controller._patch_preview_stale = True

            with patch(
                "ui.controllers.project_controller.patch_write_enabled",
                return_value=True,
            ):
                started = controller.write_preview(_preview(project))

            self.assertFalse(started)
            self.assertTrue(controller.errors)
            self.assertIn("устарел", controller.errors[0])

    def test_preview_token_mismatch_marks_preview_stale(self):
        with tempfile.TemporaryDirectory() as d:
            project, _forest, _services, controller = self._controller(d)
            controller._patch_preview_token = "OTHER"

            with patch(
                "ui.controllers.project_controller.patch_write_enabled",
                return_value=True,
            ):
                started = controller.write_preview(_preview(project))

            self.assertFalse(started)
            self.assertTrue(controller._patch_preview_stale)
            self.assertEqual(controller._patch_preview_token, "")
            self.assertTrue(controller.errors)
            self.assertIn("устарел", controller.errors[0])

    def test_direct_project_change_marks_preview_stale_before_write(self):
        with tempfile.TemporaryDirectory() as d:
            project, _forest, _services, controller = self._controller(d)
            controller.project.content_revision = 2
            preview = replace(_preview(project), content_revision=1)

            with patch(
                "ui.controllers.project_controller.patch_write_enabled",
                return_value=True,
            ):
                started = controller.write_preview(preview)

            self.assertFalse(started)
            self.assertTrue(controller._patch_preview_stale)
            self.assertTrue(controller.errors)
            self.assertIn("устарел", controller.errors[0])

    def test_write_is_bound_to_forest_snapshot_not_overlay_revision(self):
        with tempfile.TemporaryDirectory() as d:
            project, forest, _services, controller = self._controller(d)
            # Overlay проекта ушёл вперёд после правки черновика:
            # workspace видит новую ревизию, а план предпросмотра собран
            # для снимка леса (forest.cache_id).
            controller.workspace = SimpleNamespace(
                snapshot_id="OVERLAY-REVISION",
                forest=forest,
            )
            result = SimpleNamespace(
                mod_dir=Path(d) / "ACE Patch - Demo",
                written=(),
                skipped=(),
                excluded_count=0,
                audit=(),
            )

            with patch(
                "ui.controllers.project_controller.patch_write_enabled",
                return_value=True,
            ), patch(
                "ui.controllers.project_controller."
                "QFileDialog.getExistingDirectory",
                return_value=d,
            ), patch(
                "ui.controllers.project_controller.write_preview_use_case",
                return_value=result,
            ) as use_case:
                started = controller.write_preview(_preview(project))
                self.assertTrue(started)
                call = controller.tasks.calls[-1]
                call["fn"](lambda _message: None)

            provider = use_case.call_args.kwargs["snapshot_provider"]
            self.assertEqual(provider(), forest.cache_id)
            # Пересборка VFS во время записи видна провайдеру: он читает
            # текущий лес, а не тот объект, что собран в предпросмотре.
            controller.workspace.forest = SimpleNamespace(
                scan_dir=forest.scan_dir,
                cache_id="SNAP-REBUILT",
            )
            self.assertEqual(provider(), "SNAP-REBUILT")

    def test_risky_preview_without_confirmation_is_blocked(self):
        with tempfile.TemporaryDirectory() as d:
            project, _forest, services, controller = self._controller(d)
            services.patch.patch_commit.risk_keys.return_value = ("danger",)
            controller._patch_preview_dialog = SimpleNamespace(
                confirmed_risks=lambda: (),
            )

            with patch(
                "ui.controllers.project_controller.patch_write_enabled",
                return_value=True,
            ):
                started = controller.write_preview(_preview(project))

            self.assertFalse(started)
            self.assertTrue(controller.errors)
            self.assertIn("не подтверждены", controller.errors[-1])

    def test_risky_preview_is_confirmed_by_preview_window(self):
        with tempfile.TemporaryDirectory() as d:
            project, _forest, services, controller = self._controller(d)
            services.patch.patch_commit.risk_keys.return_value = ("danger",)
            controller._patch_preview_dialog = SimpleNamespace(
                confirmed_risks=lambda: ("danger",),
            )

            with patch(
                "ui.controllers.project_controller.patch_write_enabled",
                return_value=True,
            ), patch(
                "ui.controllers.project_controller."
                "QFileDialog.getExistingDirectory",
                return_value=d,
            ):
                started = controller.write_preview(_preview(project))

            self.assertTrue(started)
            self.assertEqual(len(controller.tasks.calls), 1)

    def _mark_patch_write_running(self, controller):
        project = controller.project.active
        controller.operations.upsert_external(
            "project.patch_write:%s" % project.id,
            owner=project.id,
            title="Запись патча",
            state=RUNNING,
        )

    def test_second_write_is_rejected_while_running(self):
        with tempfile.TemporaryDirectory() as d:
            project, _forest, _services, controller = self._controller(d)
            self._mark_patch_write_running(controller)

            with patch(
                "ui.controllers.project_controller.patch_write_enabled",
                return_value=True,
            ):
                started = controller.write_preview(_preview(project))

            self.assertFalse(started)
            self.assertTrue(controller.errors)
            self.assertIn("уже выполняется", controller.errors[0])

    def test_cancel_action_requests_owner_cancellation(self):
        with tempfile.TemporaryDirectory() as d:
            _project, _forest, _services, controller = self._controller(d)
            self._mark_patch_write_running(controller)

            started = controller.cancel_patch_write()

            self.assertTrue(started)
            self.assertEqual(controller.tasks.cancelled, ["p1"])
            self.assertTrue(controller.statuses)
            self.assertIn("Отмена", controller.statuses[-1])

    def test_roundtrip_reports_are_attached_to_preview(self):
        with tempfile.TemporaryDirectory() as d:
            project, forest, services, controller = self._controller(d)
            preview = _preview(project)
            report = VerificationResult(ok=True)
            reports = [(preview.items[0], report)]
            updated = apply_roundtrip_reports(preview, reports)
            controller._show_preview_dialog = Mock()

            controller._on_roundtrip_done(
                preview,
                (reports, updated, updated.view),
                None,
                project,
                forest,
            )

            shown = controller._show_preview_dialog.call_args[0][0]
            self.assertIs(shown.items[0].roundtrip, report)

    def test_roundtrip_result_from_old_epoch_is_not_shown(self):
        with tempfile.TemporaryDirectory() as d:
            project, forest, _services, controller = self._controller(d)
            controller._patch_preview_epoch = 2
            controller._patch_preview_stale = True
            controller._show_preview_dialog = Mock()

            controller._on_roundtrip_done(
                _preview(project),
                ([], None, None),
                None,
                project,
                forest,
                preview_epoch=1,
            )

            controller._show_preview_dialog.assert_not_called()
            self.assertTrue(controller._patch_preview_stale)

    def test_task_error_resets_running_state(self):
        with tempfile.TemporaryDirectory() as d:
            project, _forest, _services, controller = self._controller(d)
            with patch(
                "ui.controllers.project_controller.patch_write_enabled",
                return_value=True,
            ), patch(
                "ui.controllers.project_controller."
                "QFileDialog.getExistingDirectory",
                return_value=d,
            ):
                self.assertTrue(
                    controller.write_preview(_preview(project))
                )
                call = controller.tasks.calls[-1]
                self.assertTrue(controller._patch_write_active())
                call["on_done"](None, RuntimeError("disk"))

            self.assertFalse(controller._patch_write_active())
            self.assertTrue(controller.errors)
            self.assertIn("disk", controller.errors[0])


if __name__ == "__main__":
    unittest.main()

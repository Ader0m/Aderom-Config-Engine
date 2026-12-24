# -*- coding: utf-8 -*-
"""Окно предпросмотра патча: VFS-дерево, QScintilla и ленивое обновление."""

import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.qt_support import qapp
from tests.support import SRC, TEST_PATHS  # noqa: F401

from app.patching.models import PreviewItem, ProjectPatchPreview
from app.projects import (
    Project,
    ProjectDraft,
    ProjectResolvedDraft,
)
from core.models import LineSource
from core.patching.models import (
    GeneratedPatch,
    PatchFile,
    PatchPlan,
    PatchTarget,
    VerificationResult,
)
from ui.editor import _CHANGE_MARKER
from ui.patch_preview import ProjectPreviewDialog
from ui.controllers.project_controller import ProjectControllerMixin
from ui.platform_api import PlatformApi

_app = qapp()


def _preview(paths):
    project = Project(id="p1", name="Demo", root_dir=Path("."))
    items = []
    for relative, text in paths:
        source = Path("gamedata") / relative
        plan = PatchPlan(
            source_path=source,
            target=PatchTarget(
                source_path=source,
                root_path=Path("gamedata/configs/system.ltx"),
            ),
            patch_mod="ACE Patch",
            patch_file_rel=relative,
        )
        generated = GeneratedPatch(
            plan=plan,
            files=(
                PatchFile(
                    relative_path=Path("gamedata") / relative,
                    text=text,
                ),
            ),
            text=text,
            verification=VerificationResult(ok=True),
        )
        items.append(
            PreviewItem(
                title=Path(relative).name,
                source_path=source,
                plan=plan,
                generated=generated,
                kind="file",
                rollback_paths=(source,),
            )
        )
    return ProjectPatchPreview(
        project=project,
        items=tuple(items),
        revision_token="TOKEN",
    )


class PatchPreviewTreeTest(unittest.TestCase):
    def test_tree_contains_only_affected_vfs_paths(self):
        preview = _preview(
            (
                (
                    Path("configs/wpo/weapons/importer.ltx"),
                    "[importer]\nkind = i_food\n",
                ),
                (
                    Path("configs/items/medkit.ltx"),
                    "[medkit]\nkind = i_med\n",
                ),
            )
        )
        dialog = ProjectPreviewDialog(preview, paths=TEST_PATHS)
        try:
            file_item = dialog.tree.item_for_path(
                Path("configs/wpo/weapons/importer.ltx")
            )
            self.assertIsNotNone(file_item)
            self.assertEqual(file_item.text(0), "importer.ltx")

            weapons = file_item.parent()
            wpo = weapons.parent()
            configs = wpo.parent()
            self.assertEqual(weapons.text(0), "weapons")
            self.assertEqual(wpo.text(0), "wpo")
            self.assertEqual(configs.text(0), "configs")

            self.assertEqual(
                dialog.patch_paths(),
                (
                    Path("configs/wpo/weapons/importer.ltx"),
                    Path("configs/items/medkit.ltx"),
                ),
            )
            self.assertIsNone(dialog.tree.forest)
            self.assertIsNotNone(dialog.tree._projection)
        finally:
            dialog.force_close()

    def test_selected_file_is_shown_read_only(self):
        text = "[importer]\nkind = i_food\ncost = 10\n"
        preview = _preview(
            ((Path("configs/wpo/weapons/importer.ltx"), text),)
        )
        dialog = ProjectPreviewDialog(
            preview,
            log_lines=("Патч: подготовка",),
            paths=TEST_PATHS,
        )
        try:
            path = Path("configs/wpo/weapons/importer.ltx")
            self.assertTrue(dialog.select_patch_path(path))

            self.assertEqual(dialog.code.text(), text)
            self.assertTrue(dialog.code.editor.isReadOnly())
            self.assertEqual(
                Path(dialog.code.current_file),
                path,
            )

            log_text = dialog.log_view.toPlainText()
            self.assertIn("Патч: подготовка", log_text)
            self.assertIn("Лог файла: gamedata", log_text)
            self.assertIn("Статус: OK", log_text)
        finally:
            dialog.force_close()

    def test_preview_shows_draft_change_markers(self):
        relative = Path("configs/creatures/monster.ltx")
        current = "[monster]\nkind = i_food\n"
        source = Path("gamedata") / relative
        plan = PatchPlan(
            source_path=source,
            target=PatchTarget(
                source_path=source,
                root_path=Path("gamedata/configs/system.ltx"),
            ),
            patch_mod="ACE Patch",
            patch_file_rel=relative,
        )
        generated = GeneratedPatch(
            plan=plan,
            files=(
                PatchFile(
                    relative_path=Path("gamedata") / relative,
                    text=current,
                ),
            ),
            text=current,
            verification=VerificationResult(ok=True),
        )
        draft = ProjectDraft(
            path=source,
            original_text="[monster]\nkind = i_med\n",
            current_text=current,
            saved_text=current,
            change_ranges=((1, 2),),
        )
        item = PreviewItem(
            title="monster.ltx",
            source_path=source,
            plan=plan,
            generated=generated,
            kind="file",
            draft=draft,
        )
        preview = ProjectPatchPreview(
            project=Project(id="p1", name="Demo", root_dir=Path(".")),
            items=(item,),
        )
        dialog = ProjectPreviewDialog(preview, paths=TEST_PATHS)
        try:
            self.assertTrue(dialog.select_patch_path(relative))
            self.assertTrue(
                dialog.code.editor.markersAtLine(1)
                & (1 << _CHANGE_MARKER)
            )
            self.assertFalse(
                dialog.code.editor.markersAtLine(0)
                & (1 << _CHANGE_MARKER)
            )
        finally:
            dialog.force_close()

    def test_preview_maps_resolved_changes_to_winner_file_lines(self):
        relative = Path("configs/defines.ltx")
        source = Path("gamedata") / relative
        full_text = "\n".join(
            "line %d = %d" % (index, index)
            for index in range(1, 301)
        ) + "\n"
        plan = PatchPlan(
            source_path=source,
            target=PatchTarget(
                source_path=source,
                root_path=Path("gamedata/configs/system.ltx"),
            ),
            patch_mod="ACE Patch",
            patch_file_rel=relative,
        )
        generated = GeneratedPatch(
            plan=plan,
            files=(
                PatchFile(
                    relative_path=Path("gamedata") / relative,
                    text=full_text,
                ),
            ),
            text=full_text,
            verification=VerificationResult(ok=True),
        )
        resolved = ProjectResolvedDraft(
            root_path=Path("gamedata/configs/system.ltx"),
            title="[Res]system.ltx",
            original_text="[system]\nallow_repair = false\n",
            current_text="[system]\nallow_repair = true\n",
            saved_text="[system]\nallow_repair = true\n",
            line_sources=(
                None,
                LineSource(
                    kind="file",
                    display="GAME\\defines.ltx",
                    path=Path("gamedata/configs/defines.ltx"),
                    line=226,
                ),
            ),
            change_ranges=((1, 2),),
        )
        item = PreviewItem(
            title="defines.ltx",
            source_path=source,
            plan=plan,
            generated=generated,
            kind="resolved",
            resolved=resolved,
        )
        preview = ProjectPatchPreview(
            project=Project(id="p1", name="Demo", root_dir=Path(".")),
            items=(item,),
        )
        dialog = ProjectPreviewDialog(preview, paths=TEST_PATHS)
        try:
            self.assertTrue(dialog.select_patch_path(relative))
            self.assertTrue(
                dialog.code.editor.markersAtLine(225)
                & (1 << _CHANGE_MARKER)
            )
            self.assertFalse(
                dialog.code.editor.markersAtLine(224)
                & (1 << _CHANGE_MARKER)
            )
        finally:
            dialog.force_close()

    def test_select_patch_path_accepts_path_forms(self):
        preview = _preview(((Path("configs/a.ltx"), "[a]\n"),))
        dialog = ProjectPreviewDialog(preview, paths=TEST_PATHS)
        try:
            path = Path("configs/a.ltx")
            forms = (
                Path(str(path).replace("/", "\\")),
                Path(str(path).upper()),
                path.parent / "sub" / ".." / path.name,
            )
            for form in forms:
                self.assertTrue(dialog.select_patch_path(form))
        finally:
            dialog.force_close()

    def test_close_is_visual_and_keeps_instance(self):
        preview = _preview(
            ((Path("configs/a.ltx"), "[a]\nx = 1\n"),)
        )
        dialog = ProjectPreviewDialog(preview, paths=TEST_PATHS)
        try:
            dialog.show()
            self.assertTrue(dialog.isVisible())

            dialog.close()
            self.assertFalse(dialog.isVisible())
            self.assertFalse(dialog._allow_close)

            dialog.show()
            self.assertTrue(dialog.isVisible())
        finally:
            dialog.force_close()


class PatchPreviewStaleTest(unittest.TestCase):
    def test_stale_preview_blocks_write_and_shows_reason(self):
        calls = []
        dialog = ProjectPreviewDialog(
            _preview(((Path("configs/a.ltx"), "[a]\n"),)),
            on_write=calls.append,
            write_enabled=True,
            paths=TEST_PATHS,
        )
        try:
            self.assertTrue(dialog.write_button.isEnabled())

            dialog.set_stale(True, "Проект изменился")

            self.assertFalse(dialog.write_button.isEnabled())
            self.assertEqual(dialog.stale_label.text(), "Проект изменился")
            self.assertFalse(dialog.stale_label.isHidden())
            dialog._write()
            self.assertEqual(calls, [])
        finally:
            dialog.force_close()

    def test_new_preview_clears_stale_state(self):
        preview = _preview(((Path("configs/a.ltx"), "[a]\n"),))
        dialog = ProjectPreviewDialog(
            preview,
            on_write=lambda _preview: True,
            write_enabled=True,
            paths=TEST_PATHS,
        )
        try:
            dialog.set_stale(True, "Проект изменился")
            self.assertFalse(dialog.write_button.isEnabled())

            dialog.set_preview(preview)

            self.assertTrue(dialog.write_button.isEnabled())
            self.assertTrue(dialog.stale_label.isHidden())
        finally:
            dialog.force_close()


class PatchPreviewWriteStyleTest(unittest.TestCase):
    def test_write_button_uses_primary_role(self):
        preview = _preview(((Path("configs/a.ltx"), "[a]\n"),))
        dialog = ProjectPreviewDialog(preview, paths=TEST_PATHS)
        try:
            self.assertEqual(
                dialog.write_button.property("role"),
                "primary",
            )
        finally:
            dialog.force_close()


class PatchPreviewManagedWindowTest(unittest.TestCase):
    class _Controller(ProjectControllerMixin):
        def __init__(self, dialog, events=None):
            self._patch_preview_dialog = dialog
            self._patch_preview_theme_sub = None
            self.events = events
            self.opened = []

        def open_window(self, spec, widget, owner=None):
            self.opened.append((spec, widget, owner))
            return True

    def test_present_uses_platform_window_spec(self):
        dialog = SimpleNamespace(
            windowTitle=lambda: "Предпросмотр патча — Demo",
        )
        controller = self._Controller(dialog)

        self.assertTrue(controller._present_patch_preview())

        spec, widget, owner = controller.opened[0]
        self.assertEqual(
            spec.key,
            ProjectControllerMixin.PATCH_PREVIEW_WINDOW_KEY,
        )
        self.assertEqual(spec.kind, "floating")
        self.assertEqual(spec.state_key, spec.key)
        self.assertEqual(spec.owner, "<platform>")
        self.assertEqual(owner, "<platform>")
        self.assertIs(widget, dialog)

    def test_theme_event_refreshes_dialog(self):
        calls = []
        handlers = {}

        class _Events:
            def subscribe(self, name, handler, **_kwargs):
                handlers[name] = handler
                return SimpleNamespace(unsubscribe=lambda: None)

        dialog = SimpleNamespace(
            refresh_theme=lambda: calls.append(True),
        )
        controller = self._Controller(dialog, events=_Events())

        controller._ensure_patch_preview_theme_subscription()
        handlers["ui.theme_changed"](None)

        self.assertEqual(calls, [True])


class _ReuseController(ProjectControllerMixin):
    def __init__(self, project, forest, dialog):
        self.window = object()
        self.project = SimpleNamespace(
            active=project,
            has_changes=lambda: True,
            has_dirty=lambda: False,
            is_active=True,
            update_draft=lambda _path, _text: None,
        )
        from ui.controllers.project_save_queue import ProjectSaveQueue

        self._save_queue = ProjectSaveQueue()
        self._resolved_edit_active = set()
        self._resolved_edit_queues = {}
        self.workspace = SimpleNamespace(forest=forest)
        self._patch_preview_dialog = dialog
        self._patch_preview_stale = False
        self._patch_preview_snapshot = "SNAP"
        self._patch_preview_token = "TOKEN"
        self._patch_preview_epoch = 0
        self.operations = SimpleNamespace(is_active=lambda _key: False)
        self.presented = []
        self.autosaved = False

    def has_forest(self):
        return self.workspace.forest is not None

    def _present_patch_preview(self):
        self.presented.append(True)
        return True

    def autosave_project(self):
        self.autosaved = True

    def set_status(self, *_args, **_kwargs):
        pass

    def log(self, _message):
        pass

    def _update_project_status(self):
        pass


class PatchPreviewReuseTest(unittest.TestCase):
    def test_reopen_without_invalidation_reuses_window(self):
        preview = _preview(((Path("configs/a.ltx"), "[a]\n"),))
        dialog = SimpleNamespace(preview=preview)
        forest = SimpleNamespace(cache_id="SNAP")
        controller = _ReuseController(preview.project, forest, dialog)

        controller.build_patch_preview()

        self.assertEqual(controller.presented, [True])
        self.assertFalse(controller.autosaved)

    def test_document_change_marks_live_preview_stale(self):
        preview = _preview(((Path("configs/a.ltx"), "[a]\n"),))
        stale_calls = []
        dialog = SimpleNamespace(
            preview=preview,
            set_stale=lambda stale, reason="": stale_calls.append(
                (stale, reason)
            ),
        )
        controller = _ReuseController(
            preview.project,
            SimpleNamespace(cache_id="SNAP"),
            dialog,
        )

        controller.on_document_changed(
            Path("configs/a.ltx"),
            "[a]\nx = 1\n",
        )

        self.assertTrue(controller._patch_preview_stale)
        self.assertEqual(controller._patch_preview_token, "")
        self.assertTrue(stale_calls)
        self.assertTrue(stale_calls[0][0])

    def test_saved_paths_do_not_mark_preview_stale(self):
        api = object.__new__(PlatformApi)
        stale_calls = []
        api._patch_preview_dialog = SimpleNamespace(
            set_stale=lambda *args: stale_calls.append(args),
        )
        api._patch_preview_stale = False
        api._patch_preview_token = "TOKEN"
        api._patch_preview_content_revision = 5
        api._patch_preview_epoch = 3
        api._project_prebuild_roots = None
        api.workspace = SimpleNamespace(
            roots_for=lambda _paths: {Path("configs")}
        )
        api.services = SimpleNamespace(
            cache_control=SimpleNamespace(
                invalidate_paths=lambda _roots: None,
                invalidate_resolver_cache=lambda: None,
            )
        )
        api.log = lambda _message: None

        api._invalidate_saved_paths([Path("configs/a.ltx")])
        api.workspace = SimpleNamespace(roots_for=lambda _paths: set())
        api._invalidate_saved_paths([Path("external/a.ltx")])

        self.assertFalse(api._patch_preview_stale)
        self.assertEqual(api._patch_preview_token, "TOKEN")
        self.assertEqual(api._patch_preview_content_revision, 5)
        self.assertEqual(api._patch_preview_epoch, 3)
        self.assertEqual(stale_calls, [])

    def test_invalidation_marks_live_preview_stale(self):
        api = object.__new__(PlatformApi)
        api._patch_preview_dialog = SimpleNamespace(
            set_stale=lambda *_args: None,
        )
        api._patch_preview_stale = False
        api._patch_preview_token = "TOKEN"
        api._project_prebuild_roots = None
        api.workspace = SimpleNamespace(
            roots_for=lambda _paths: {Path("configs")}
        )
        api.services = SimpleNamespace(
            cache_control=SimpleNamespace(
                invalidate_paths=lambda _roots: None,
            )
        )
        api.log = lambda _message: None

        api._invalidate_paths([Path("configs/a.ltx")])

        self.assertTrue(api._patch_preview_stale)


if __name__ == "__main__":
    unittest.main()

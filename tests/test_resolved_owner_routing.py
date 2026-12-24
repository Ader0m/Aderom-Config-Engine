# -*- coding: utf-8 -*-
"""Правки resolved-полей попадают в черновики физических файлов-владельцев."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from app.patching.preview import verify_preview_roundtrip
from app.resolved_owners import PreparedDraftUpdate
from core.cache.service import CacheService
from core.composition import CoreComposition
from core.resolver.assembly import AssemblyService
from core.resolver.service import ResolverService
from core.tree.builder import TreeBuilder
from core.tree.graph import ReferenceGraphBuilder
from core.tree.query import TreeQueryService
from core.xml.service import XmlResolveService
from sdk.features.documents import (
    INHERITANCE_MODE_ASK,
    INHERITANCE_MODE_PROPAGATE,
    ResolvedFieldEdit,
)
from ui.bus import EventBus
from ui.controllers.resolved import INHERITANCE_POLICY_SETTING_KEY
from ui.editor import _CHANGE_MARKER
from ui.editor_tabs import EditorTabs
from ui.platform_api import PlatformApi

_app = qapp()


class _StatusBar:
    def showMessage(self, *_args, **_kwargs):
        pass


class _Window:
    def __init__(self, events, can_edit=None):
        self.editor = EditorTabs(events=events, can_edit=can_edit)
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


class _InlineTasks:
    def run(self, fn, on_done=None, on_log=None, **kwargs):
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return None


class _DeferredTasks:
    """Задачи ждут явного выполнения, чтобы проверить промежуточный UI."""

    def __init__(self):
        self.jobs = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.jobs.append((fn, on_done))
        return None

    def run_next(self, error=None):
        return self.run_at(0, error)

    def run_at(self, index, error=None):
        fn, on_done = self.jobs.pop(int(index))
        if error is not None:
            if on_done is not None:
                on_done(None, error)
            return None
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return result

    def finish_all(self):
        while self.jobs:
            self.run_next()


def _line_value(text, section, key):
    current = None
    wanted = "%s = " % key
    for raw in str(text or "").split("\n"):
        line = raw.strip()
        if line.startswith("[") and "]" in line:
            current = line[1:line.find("]")].strip().lower()
            continue
        if current == section.lower() and line.startswith(wanted):
            return line[len(wanted):].strip()
    return None


class _Harness:
    def __init__(self, case, files, root_name, tasks=None, save_mode="root"):
        self.case = case
        self._tmp = tempfile.TemporaryDirectory()
        case.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_dir = self.root / "gamedata" / "configs"
        self.config_dir.mkdir(parents=True)
        for name, text in files.items():
            path = self.config_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.replace("\n", "\r\n").encode("cp1251"))
        self.cache = CacheService(cache_dir=self.root / "cache")
        case.addCleanup(self.cache.clear)
        self.tree_builder = TreeBuilder(cache_service=self.cache)
        self.forest = self.tree_builder.build(
            self.config_dir,
            self.config_dir / root_name,
            use_cache=False,
        )
        self.resolver = ResolverService(cache_service=self.cache)
        generated = self.root / "generated"
        self.services = CoreComposition(
            tree_builder=self.tree_builder,
            tree_query=TreeQueryService(),
            graph_builder=ReferenceGraphBuilder(
                cache_service=self.cache,
            ),
            resolver_service=self.resolver,
            assembly_service=AssemblyService(
                self.resolver,
                generated,
            ),
            generated_dir=generated,
            xml_resolve_service=XmlResolveService(
                cache_service=self.cache,
            ),
            cache_service=self.cache,
        )
        self.events = EventBus()
        self.tasks = tasks or _InlineTasks()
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
        self.window = _Window(
            self.events,
            can_edit=self.api.can_edit_documents,
        )
        self.api.window = self.window
        self.window.editor.document_changed.connect(
            self.api.on_document_changed
        )
        self.window.editor.save_requested.connect(
            self.api.save_current_document
        )
        case.addCleanup(self.window.editor.close)
        self.api.project.create("owner", save_mode=save_mode)
        self.api.workspace.set_forest(self.forest, self.config_dir)

    def path(self, name):
        return self.config_dir / name

    def assemble(self, root_name, overlay=True):
        return self.resolver.assemble_resolved(
            self.path(root_name),
            self.forest,
            self.config_dir,
            overlay=self.api.project_overlay() if overlay else None,
            include_sections=True,
        )

    def open_resolved(self, tab_id, root_name, overlay=True):
        result = self.assemble(root_name, overlay=overlay)
        self.case.assertTrue(
            self.api.open_resolved_tab(
                tab_id,
                "[Res]%s" % root_name,
                result.text,
                result.line_sources,
                self.path(root_name),
                sections=result.sections,
            )
        )
        return self.api.resolved_document(tab_id)

    def edit(self, tab_id, section, key, value, **kwargs):
        done = []
        handle = self.api.apply_resolved_field_edit_async(
            tab_id,
            section,
            key,
            value,
            on_done=lambda ok, error: done.append((ok, error)),
            **kwargs,
        )
        self.case.assertIsNotNone(handle)
        self.case.assertEqual(done, [(True, None)], self.window.logs)
        return done[0]

    def edit_batch(self, tab_id, edits, **kwargs):
        done = []
        handle = self.api.apply_resolved_edits_async(
            tab_id,
            tuple(edits),
            on_done=lambda ok, error: done.append((ok, error)),
            **kwargs,
        )
        self.case.assertIsNotNone(handle)
        return done

    def set_policy(self, value):
        self.case.assertTrue(
            self.api.set_project_setting(
                INHERITANCE_POLICY_SETTING_KEY,
                value,
            )
        )


class ResolvedOwnerRoutingIntegrationTest(unittest.TestCase):
    def _include_harness(self, tasks=None):
        return _Harness(
            self,
            {
                "game_levels_music.ltx": (
                    "[agroprom_musics]\n"
                    "music = 40\n"
                ),
                "game.ltx": (
                    '#include "game_levels_music.ltx"\n'
                    "[game]\n"
                    "start = 1\n"
                ),
            },
            "game.ltx",
            tasks=tasks,
        )

    def test_owner_route_failure_reports_error_without_resolved_fallback(self):
        harness = self._include_harness()
        tab_id = "orphan.resolved"
        root_path = harness.path("game_levels_music.ltx")
        result = harness.assemble("game_levels_music.ltx")
        self.assertTrue(
            harness.api.open_resolved_tab(
                tab_id,
                "[Res]game_levels_music.ltx",
                result.text,
                (None,) * (result.text.count("\n") + 1),
                root_path,
                sections=result.sections,
            )
        )
        document = harness.api.resolved_document(tab_id)
        before = document.current_text
        music_line = next(
            index
            for index, line in enumerate(before.split("\n"), 1)
            if line.strip().startswith("music = ")
        )

        # Синхронный полевой вход при недоступном владельце — явная
        # ошибка без записи в документ/проект и без resolved-fallback.
        self.assertFalse(
            harness.api.apply_resolved_field_edit(
                tab_id,
                "agroprom_musics",
                "music",
                "41",
            )
        )
        self.assertFalse(
            harness.api.rename_resolved_field(
                tab_id,
                "agroprom_musics",
                "music",
                "sound",
                "41",
            )
        )
        self.assertFalse(
            harness.api.apply_resolved_line_edit(
                tab_id,
                "replace",
                music_line,
                "music = 41",
            )
        )

        field_done = []
        self.assertIsNotNone(
            harness.api.apply_resolved_field_edit_async(
                tab_id,
                "agroprom_musics",
                "music",
                "42",
                on_done=lambda ok, error: field_done.append((ok, error)),
            )
        )
        self.assertEqual(len(field_done), 1)
        self.assertFalse(field_done[0][0])
        self.assertTrue(field_done[0][1])

        rename_done = []
        self.assertIsNotNone(
            harness.api.rename_resolved_field_async(
                tab_id,
                "agroprom_musics",
                "music",
                "sound",
                "42",
                on_done=lambda ok, error: rename_done.append((ok, error)),
            )
        )
        self.assertEqual(len(rename_done), 1)
        self.assertFalse(rename_done[0][0])
        self.assertTrue(rename_done[0][1])

        line_done = []
        self.assertTrue(
            harness.api.apply_resolved_line_edit_async(
                tab_id,
                "replace",
                music_line,
                "music = 43",
                on_done=lambda ok, error: line_done.append((ok, error)),
            )
        )
        self.assertEqual(len(line_done), 1)
        self.assertFalse(line_done[0][0])
        self.assertTrue(line_done[0][1])

        text_done_text = before.replace("music = 40", "music = 45", 1)
        self.assertTrue(
            harness.api.apply_resolved_text_edit(tab_id, text_done_text)
        )
        self.assertEqual(document.current_text, before)

        batch_done = []
        self.assertIsNotNone(
            harness.api.apply_resolved_edits_async(
                tab_id,
                (
                    ResolvedFieldEdit(
                        "agroprom_musics",
                        "music",
                        "set",
                        "44",
                    ),
                ),
                on_done=lambda ok, error: batch_done.append((ok, error)),
            )
        )
        self.assertEqual(len(batch_done), 1)
        self.assertFalse(batch_done[0][0])
        self.assertTrue(batch_done[0][1])

        self.assertEqual(document.current_text, before)
        self.assertEqual(harness.api.project.active.resolved_drafts, {})
        overlay = harness.api.project_overlay()
        self.assertEqual(dict(overlay.resolved_edits), {})
        self.assertEqual(list(overlay.source_files), [])
        self.assertTrue(
            any("владелец" in message for message in harness.window.logs),
            harness.window.logs,
        )

    def test_parent_and_child_edit_same_owner_and_preview_has_one_change(self):
        harness = self._include_harness()
        child = harness.open_resolved(
            "child.resolved",
            "game_levels_music.ltx",
        )
        parent = harness.open_resolved("parent.resolved", "game.ltx")
        owner_path = harness.path("game_levels_music.ltx")

        harness.edit(
            "child.resolved",
            "agroprom_musics",
            "music",
            "41",
        )
        self.assertEqual(
            _line_value(child.current_text, "agroprom_musics", "music"),
            "41",
        )
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "41",
        )
        draft = harness.api.project.get_draft(owner_path)
        self.assertIsNotNone(draft)
        self.assertEqual(
            _line_value(draft.original_text, "agroprom_musics", "music"),
            "40",
        )
        self.assertEqual(
            _line_value(draft.current_text, "agroprom_musics", "music"),
            "41",
        )

        harness.edit(
            "parent.resolved",
            "agroprom_musics",
            "music",
            "42",
        )
        draft = harness.api.project.get_draft(owner_path)
        self.assertEqual(
            _line_value(draft.original_text, "agroprom_musics", "music"),
            "40",
        )
        self.assertEqual(
            _line_value(draft.current_text, "agroprom_musics", "music"),
            "42",
        )
        self.assertIsNone(
            harness.api.project.get_draft(harness.path("game.ltx"))
        )
        self.assertEqual(
            harness.api.project.active.resolved_drafts,
            {},
        )
        self.assertEqual(
            _line_value(child.current_text, "agroprom_musics", "music"),
            "42",
        )
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "42",
        )
        overlay = harness.api.project_overlay()
        self.assertEqual(
            list(overlay.source_files),
            [owner_path],
        )
        self.assertEqual(dict(overlay.resolved_edits), {})
        self.assertEqual(
            _line_value(
                overlay.source_files[owner_path],
                "agroprom_musics",
                "music",
            ),
            "42",
        )
        for root_name in ("game.ltx", "game_levels_music.ltx"):
            result = harness.assemble(root_name)
            self.assertEqual(
                _line_value(
                    result.text,
                    "agroprom_musics",
                    "music",
                ),
                "42",
            )

        preview = harness.api.project.build_preview(
            harness.services.patch,
            harness.forest,
        )
        root_items = [
            item for item in preview.items if item.kind == "root"
        ]
        self.assertEqual(len(root_items), 1, preview.items)
        item = root_items[0]
        self.assertTrue(item.ok, item.error)
        changes = [
            change
            for change in item.plan.changes
            if change.section == "agroprom_musics"
            and change.key == "music"
        ]
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].kind, "set_key")
        self.assertEqual(changes[0].new_value, "42")
        self.assertFalse(
            any(
                warning.code == "merge_key_conflict"
                and warning.section == "agroprom_musics"
                and warning.key == "music"
                for warning in item.plan.warnings
            )
        )
        self.assertIn("music = 42", item.generated.text)
        reports = verify_preview_roundtrip(
            preview,
            harness.services.patch.patch_roundtrip,
        )
        self.assertTrue(reports)
        self.assertTrue(reports[0][1].ok, reports[0][1].issues)

    def test_owner_draft_saved_and_projection_clean(self):
        harness = self._include_harness()
        child = harness.open_resolved(
            "child.resolved",
            "game_levels_music.ltx",
        )
        harness.edit(
            "child.resolved",
            "agroprom_musics",
            "music",
            "41",
        )
        owner_path = harness.path("game_levels_music.ltx")
        self.assertTrue(child.is_dirty)
        self.assertTrue(child.owner_projected)
        saved = harness.api.project.autosave()
        self.assertTrue(saved)
        harness.api._apply_autosave(
            harness.api.project.active,
            saved,
            "manual",
        )
        self.assertFalse(harness.api.project.get_draft(owner_path).is_dirty)
        self.assertFalse(child.is_dirty)
        self.assertEqual(
            _line_value(child.current_text, "agroprom_musics", "music"),
            "41",
        )
        # Ctrl+S resolved-вкладки не создаёт конкурирующий resolved-черновик.
        harness.api.save_resolved_document("child.resolved")
        self.assertEqual(harness.api.project.active.resolved_drafts, {})
        self.assertFalse(harness.api.project.has_dirty())

    def test_open_dependent_resolved_tab_after_owner_edit_marks_changed_line(self):
        harness = self._include_harness()
        harness.open_resolved("parent.resolved", "game.ltx")
        harness.edit(
            "parent.resolved",
            "agroprom_musics",
            "music",
            "41",
        )

        child = harness.open_resolved(
            "child.resolved",
            "game_levels_music.ltx",
        )
        view = harness.window.editor.get_tab("child.resolved")
        self.assertIsNotNone(view)
        self.assertEqual(
            _line_value(child.original_text, "agroprom_musics", "music"),
            "40",
        )
        self.assertEqual(
            _line_value(child.current_text, "agroprom_musics", "music"),
            "41",
        )
        line_index = next(
            index
            for index, line in enumerate(child.current_text.split("\n"))
            if line.strip().startswith("music =")
        )
        self.assertTrue(
            view.editor.markersAtLine(line_index)
            & (1 << _CHANGE_MARKER)
        )

    def test_open_parent_resolved_after_child_edit_marks_changed_line(self):
        harness = self._include_harness()
        harness.open_resolved("child.resolved", "game_levels_music.ltx")
        harness.edit(
            "child.resolved",
            "agroprom_musics",
            "music",
            "41",
        )

        parent = harness.open_resolved("parent.resolved", "game.ltx")
        view = harness.window.editor.get_tab("parent.resolved")
        self.assertIsNotNone(view)
        self.assertEqual(
            _line_value(parent.original_text, "agroprom_musics", "music"),
            "40",
        )
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "41",
        )
        line_index = next(
            index
            for index, line in enumerate(parent.current_text.split("\n"))
            if line.strip().startswith("music =")
        )
        self.assertTrue(
            view.editor.markersAtLine(line_index)
            & (1 << _CHANGE_MARKER)
        )

    def _inheritance_harness(self):
        return _Harness(
            self,
            {
                "system.ltx": (
                    '#include "base.ltx"\n'
                    '#include "child.ltx"\n'
                    '#include "leaf.ltx"\n'
                ),
                "base.ltx": "[base]\nk = 1\n",
                "child.ltx": "[child]:base\n",
                "leaf.ltx": "[leaf]:child\n",
            },
            "system.ltx",
        )

    def test_typed_field_edit_in_resolved_view_routes_to_owners(self):
        harness = self._inheritance_harness()
        document = harness.open_resolved("system.resolved", "system.ltx")
        view = harness.window.editor.get_tab("system.resolved")
        self.assertIsNotNone(view)
        view.set_editable(True)
        new_text = document.current_text.replace(
            "[base]\nk = 1\n",
            "[base]\nk = 2\n",
            1,
        )
        self.assertNotEqual(new_text, document.current_text)
        view.editor.setText(new_text)
        self.assertTrue(view.flush_pending())
        self.assertEqual(
            _line_value(document.current_text, "base", "k"),
            "2",
        )
        self.assertEqual(
            _line_value(document.current_text, "child", "k"),
            "1",
        )
        self.assertEqual(
            _line_value(
                harness.api.project.get_draft(
                    harness.path("base.ltx")
                ).current_text,
                "base",
                "k",
            ),
            "2",
        )
        self.assertEqual(
            _line_value(
                harness.api.project.get_draft(
                    harness.path("child.ltx")
                ).current_text,
                "child",
                "k",
            ),
            "1",
        )
        self.assertEqual(harness.api.project.active.resolved_drafts, {})

    def test_preserve_children_routes_parent_and_child_owner_files(self):
        harness = self._inheritance_harness()
        document = harness.open_resolved("system.resolved", "system.ltx")
        harness.edit("system.resolved", "base", "k", "2")

        base_path = harness.path("base.ltx")
        child_path = harness.path("child.ltx")
        leaf_path = harness.path("leaf.ltx")
        self.assertEqual(
            _line_value(
                harness.api.project.get_draft(base_path).current_text,
                "base",
                "k",
            ),
            "2",
        )
        self.assertEqual(
            _line_value(
                harness.api.project.get_draft(child_path).current_text,
                "child",
                "k",
            ),
            "1",
        )
        self.assertEqual(
            _line_value(
                harness.api.project.get_draft(leaf_path).current_text,
                "leaf",
                "k",
            ),
            "1",
        )
        self.assertEqual(harness.api.project.active.resolved_drafts, {})
        self.assertEqual(
            _line_value(document.current_text, "base", "k"),
            "2",
        )
        self.assertEqual(
            _line_value(document.current_text, "child", "k"),
            "1",
        )
        # Итоговый резолв сохраняет прежнее значение у наследников.
        resolved = harness.assemble("system.ltx")
        self.assertEqual(_line_value(resolved.text, "base", "k"), "2")
        self.assertEqual(_line_value(resolved.text, "child", "k"), "1")
        self.assertEqual(_line_value(resolved.text, "leaf", "k"), "1")

    def test_inherited_key_edit_changes_child_owner_only(self):
        harness = self._inheritance_harness()
        owner_base = harness.path("base.ltx")
        owner_child = harness.path("child.ltx")
        harness.open_resolved("system.resolved", "system.ltx")
        harness.edit("system.resolved", "child", "k", "5")

        self.assertIsNone(harness.api.project.get_draft(owner_base))
        draft = harness.api.project.get_draft(owner_child)
        self.assertIsNotNone(draft)
        self.assertEqual(
            _line_value(draft.current_text, "child", "k"),
            "5",
        )
        resolved = harness.assemble("system.ltx")
        self.assertEqual(_line_value(resolved.text, "base", "k"), "1")
        self.assertEqual(_line_value(resolved.text, "child", "k"), "5")
        # Наследник child сохраняет прежнее значение (preserve_children)
        # локальным override в собственном owner-файле.
        leaf_draft = harness.api.project.get_draft(harness.path("leaf.ltx"))
        self.assertIsNotNone(leaf_draft)
        self.assertEqual(
            _line_value(leaf_draft.current_text, "leaf", "k"),
            "1",
        )
        self.assertEqual(_line_value(resolved.text, "leaf", "k"), "1")

    def test_propagate_and_ask_route_generated_edits_to_owners(self):
        harness = self._inheritance_harness()
        harness.open_resolved("system.resolved", "system.ltx")
        harness.set_policy(INHERITANCE_MODE_PROPAGATE)
        harness.edit("system.resolved", "base", "k", "2")

        base_path = harness.path("base.ltx")
        child_path = harness.path("child.ltx")
        leaf_path = harness.path("leaf.ltx")
        for path, section in (
            (base_path, "base"),
            (child_path, "child"),
            (leaf_path, "leaf"),
        ):
            draft = harness.api.project.get_draft(path)
            self.assertIsNotNone(draft, path)
            self.assertEqual(
                _line_value(draft.current_text, section, "k"),
                "2",
            )
        resolved = harness.assemble("system.ltx")
        self.assertEqual(_line_value(resolved.text, "child", "k"), "2")
        self.assertEqual(_line_value(resolved.text, "leaf", "k"), "2")

        # Решения ask для каждого наследника раскладываются по владельцам.
        harness2 = self._inheritance_harness()
        harness2.open_resolved("system.resolved", "system.ltx")
        harness2.set_policy(INHERITANCE_MODE_ASK)
        contexts = []

        def prompt(context):
            contexts.append(context)
            return {
                ("child", "k"): "7",
                ("leaf", "k"): "8",
            }

        harness2.api._prompt_resolved_inheritance = prompt
        done = harness2.edit_batch(
            "system.resolved",
            (
                ResolvedFieldEdit(
                    "base",
                    "k",
                    "set",
                    "3",
                    inheritance_mode=INHERITANCE_MODE_ASK,
                ),
            ),
        )
        self.assertEqual(done, [(True, None)], harness2.window.logs)
        self.assertEqual(len(contexts), 1)
        self.assertEqual(
            _line_value(
                harness2.api.project.get_draft(
                    harness2.path("base.ltx")
                ).current_text,
                "base",
                "k",
            ),
            "3",
        )
        self.assertEqual(
            _line_value(
                harness2.api.project.get_draft(
                    harness2.path("child.ltx")
                ).current_text,
                "child",
                "k",
            ),
            "7",
        )
        leaf_draft = harness2.api.project.get_draft(
            harness2.path("leaf.ltx")
        )
        self.assertIsNotNone(leaf_draft)
        self.assertEqual(
            _line_value(leaf_draft.current_text, "leaf", "k"),
            "8",
        )
        self.assertEqual(harness2.api.project.active.resolved_drafts, {})

    def test_owner_update_batch_atomic_and_preserves_existing_draft(self):
        harness = self._inheritance_harness()
        base_path = harness.path("base.ltx")
        child_path = harness.path("child.ltx")
        base_draft = harness.api.project.update_draft(
            base_path,
            "[base]\nk = 9\n",
        )
        original = base_draft.original_text
        harness.api.project.update_draft(
            child_path,
            "[child]:base\nk = 7\n",
        )
        updates = (
            PreparedDraftUpdate(
                path=base_path,
                expected_text="[base]\nk = 9\n",
                new_text="[base]\nk = 10\n",
                original_text=original,
            ),
            PreparedDraftUpdate(
                path=child_path,
                expected_text="stale text",
                new_text="[child]:base\nk = 1\n",
                original_text="[child]:base\n",
            ),
        )
        self.assertFalse(
            harness.api.project.apply_owner_draft_updates(updates)
        )
        draft = harness.api.project.get_draft(base_path)
        self.assertEqual(draft.current_text, "[base]\nk = 9\n")
        self.assertEqual(draft.original_text, original)
        self.assertEqual(
            harness.api.project.get_draft(child_path).current_text,
            "[child]:base\nk = 7\n",
        )

        good = (
            PreparedDraftUpdate(
                path=base_path,
                expected_text="[base]\nk = 9\n",
                new_text="[base]\nk = 10\n",
                original_text=original,
            ),
            PreparedDraftUpdate(
                path=child_path,
                expected_text="[child]:base\nk = 7\n",
                new_text="[child]:base\nk = 1\n",
                original_text="[child]:base\n",
            ),
        )
        self.assertTrue(harness.api.project.apply_owner_draft_updates(good))
        self.assertEqual(
            harness.api.project.get_draft(base_path).original_text,
            original,
        )
        self.assertEqual(
            harness.api.project.get_draft(child_path).current_text,
            "[child]:base\nk = 1\n",
        )

    def test_deferred_owner_refresh_blocks_dependent_tab_and_restores(self):
        tasks = _DeferredTasks()
        harness = _Harness(
            self,
            {
                "game_levels_music.ltx": (
                    "[agroprom_musics]\n"
                    "music = 40\n"
                ),
                "game.ltx": (
                    '#include "game_levels_music.ltx"\n'
                    "[game]\n"
                    "start = 1\n"
                ),
            },
            "game.ltx",
            tasks=tasks,
        )
        child = harness.open_resolved(
            "child.resolved",
            "game_levels_music.ltx",
        )
        parent = harness.open_resolved("parent.resolved", "game.ltx")
        parent_view = harness.window.editor.get_tab("parent.resolved")
        self.assertIsNotNone(parent_view)

        done = []
        harness.api.apply_resolved_field_edit_async(
            "child.resolved",
            "agroprom_musics",
            "music",
            "41",
            on_done=lambda ok, error: done.append((ok, error)),
        )
        self.assertEqual(len(tasks.jobs), 1)
        tasks.run_next()
        self.assertEqual(done, [(True, None)], harness.window.logs)
        self.assertEqual(
            _line_value(child.current_text, "agroprom_musics", "music"),
            "41",
        )
        # Задача пересборки зависимой родительской вкладки ещё не выполнена.
        self.assertEqual(len(tasks.jobs), 1)
        self.assertTrue(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        self.assertTrue(harness.window.editor.is_tab_busy("parent.resolved"))
        self.assertTrue(parent_view.editor.isReadOnly())
        self.assertEqual(
            harness.window.editor.tabText(
                harness.window.editor.indexOf(parent_view)
            ),
            "[read-only] [Res]game.ltx",
        )
        self.assertIn(
            "файла-владельца",
            harness.window.editor.tabToolTip(
                harness.window.editor.indexOf(parent_view)
            ),
        )
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "40",
        )

        tasks.run_next()

        self.assertFalse(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        self.assertFalse(
            harness.window.editor.is_tab_busy("parent.resolved")
        )
        self.assertFalse(parent_view.editor.isReadOnly())
        self.assertEqual(
            harness.window.editor.tabText(
                harness.window.editor.indexOf(parent_view)
            ),
            "* [Res]game.ltx",
        )
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "41",
        )
        self.assertTrue(parent.is_dirty)
        self.assertTrue(parent.owner_projected)
        self.assertEqual(
            _line_value(parent.original_text, "agroprom_musics", "music"),
            "40",
        )
        self.assertEqual(
            _line_value(parent.saved_text, "agroprom_musics", "music"),
            "40",
        )
        line_index = next(
            index
            for index, line in enumerate(parent.current_text.split("\n"))
            if line.strip().startswith("music =")
        )
        self.assertTrue(
            parent_view.editor.markersAtLine(line_index)
            & (1 << _CHANGE_MARKER)
        )

    def test_deferred_owner_refresh_error_restores_dependent_tab(self):
        tasks = _DeferredTasks()
        harness = _Harness(
            self,
            {
                "game_levels_music.ltx": (
                    "[agroprom_musics]\n"
                    "music = 40\n"
                ),
                "game.ltx": (
                    '#include "game_levels_music.ltx"\n'
                    "[game]\n"
                    "start = 1\n"
                ),
            },
            "game.ltx",
            tasks=tasks,
        )
        harness.open_resolved(
            "child.resolved",
            "game_levels_music.ltx",
        )
        parent = harness.open_resolved("parent.resolved", "game.ltx")
        parent_view = harness.window.editor.get_tab("parent.resolved")

        def fail_assemble(*_args, **_kwargs):
            raise RuntimeError("assemble failed")

        harness.services.resolve.assemble_resolved = fail_assemble
        done = []
        harness.api.apply_resolved_field_edit_async(
            "child.resolved",
            "agroprom_musics",
            "music",
            "41",
            on_done=lambda ok, error: done.append((ok, error)),
        )
        tasks.run_next()
        self.assertEqual(done, [(True, None)], harness.window.logs)
        self.assertEqual(len(tasks.jobs), 1)
        self.assertTrue(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        self.assertTrue(
            harness.window.editor.is_tab_busy("parent.resolved")
        )
        self.assertTrue(parent_view.editor.isReadOnly())

        tasks.run_next()

        self.assertFalse(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        self.assertFalse(
            harness.window.editor.is_tab_busy("parent.resolved")
        )
        self.assertFalse(parent_view.editor.isReadOnly())
        self.assertEqual(
            harness.window.editor.tabText(
                harness.window.editor.indexOf(parent_view)
            ),
            "[Res]game.ltx",
        )
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "40",
        )
        self.assertFalse(parent.is_dirty)
        self.assertFalse(parent.owner_projected)

    def test_deferred_owner_refresh_does_not_overwrite_newer_edit(self):
        tasks = _DeferredTasks()
        harness = _Harness(
            self,
            {
                "game_levels_music.ltx": (
                    "[agroprom_musics]\n"
                    "music = 40\n"
                ),
                "game.ltx": (
                    '#include "game_levels_music.ltx"\n'
                    "[game]\n"
                    "start = 1\n"
                ),
            },
            "game.ltx",
            tasks=tasks,
        )
        harness.open_resolved(
            "child.resolved",
            "game_levels_music.ltx",
        )
        parent = harness.open_resolved("parent.resolved", "game.ltx")
        parent_view = harness.window.editor.get_tab("parent.resolved")

        harness.api.apply_resolved_field_edit_async(
            "child.resolved",
            "agroprom_musics",
            "music",
            "41",
        )
        tasks.run_next()
        self.assertEqual(len(tasks.jobs), 1)
        self.assertTrue(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        # Пока фоновая пересборка не завершена, в старую проекцию
        # программно вносится пользовательская правка.
        self.assertTrue(
            harness.api.apply_resolved_line_edit(
                "parent.resolved",
                "insert",
                1,
                "; user edit",
            )
        )
        edited_text = parent.current_text
        self.assertIn("; user edit", edited_text)
        self.assertEqual(len(tasks.jobs), 1)

        tasks.run_next()

        self.assertEqual(parent.current_text, edited_text)
        self.assertFalse(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        self.assertFalse(
            harness.window.editor.is_tab_busy("parent.resolved")
        )
        self.assertFalse(parent_view.editor.isReadOnly())
        self.assertEqual(
            harness.window.editor.tabText(
                harness.window.editor.indexOf(parent_view)
            ),
            "* [Res]game.ltx",
        )

    def _open_rapid_edit_harness(self):
        tasks = _DeferredTasks()
        harness = self._include_harness(tasks=tasks)
        child = harness.open_resolved(
            "child.resolved",
            "game_levels_music.ltx",
        )
        parent = harness.open_resolved("parent.resolved", "game.ltx")
        parent_view = harness.window.editor.get_tab("parent.resolved")
        return tasks, harness, child, parent, parent_view

    def _start_two_rapid_owner_edits(self, tasks, harness, child):
        done = []
        harness.api.apply_resolved_field_edit_async(
            "child.resolved",
            "agroprom_musics",
            "music",
            "41",
            on_done=lambda ok, error: done.append((ok, error)),
        )
        tasks.run_next()
        self.assertEqual(done, [(True, None)], harness.window.logs)
        self.assertEqual(len(tasks.jobs), 1)
        owner_path = harness.path("game_levels_music.ltx")
        # Повторный запрос той же ревизии не создаёт дубль задачи.
        harness.api._refresh_owner_affected_resolved_documents(
            [owner_path],
            exclude_tab_id="child.resolved",
        )
        self.assertEqual(len(tasks.jobs), 1)
        # Вторая быстрая правка владельца, пока пересборка ещё не выполнена.
        self.assertTrue(
            harness.api.apply_resolved_field_edit(
                "child.resolved",
                "agroprom_musics",
                "music",
                "42",
            )
        )
        self.assertEqual(
            _line_value(child.current_text, "agroprom_musics", "music"),
            "42",
        )
        self.assertEqual(
            _line_value(
                harness.api.project.get_draft(owner_path).current_text,
                "agroprom_musics",
                "music",
            ),
            "42",
        )
        self.assertEqual(len(tasks.jobs), 2)

    def test_rapid_owner_edits_old_refresh_finishes_first_keeps_latest(self):
        tasks, harness, child, parent, parent_view = (
            self._open_rapid_edit_harness()
        )
        self._start_two_rapid_owner_edits(tasks, harness, child)
        self.assertTrue(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        self.assertTrue(
            harness.window.editor.is_tab_busy("parent.resolved")
        )
        self.assertTrue(parent_view.editor.isReadOnly())
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "40",
        )

        # Старая задача (снимок 41) завершается первой: результат
        # отбрасывается, защита остаётся за актуальной задачей.
        tasks.run_at(0)
        self.assertEqual(len(tasks.jobs), 1)
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "40",
        )
        self.assertTrue(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        self.assertTrue(
            harness.window.editor.is_tab_busy("parent.resolved")
        )
        self.assertTrue(parent_view.editor.isReadOnly())

        tasks.run_next()
        self.assertEqual(tasks.jobs, [])
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "42",
        )
        self.assertEqual(
            _line_value(
                harness.api.project.get_draft(
                    harness.path("game_levels_music.ltx")
                ).current_text,
                "agroprom_musics",
                "music",
            ),
            "42",
        )
        self.assertEqual(harness.api.project.active.resolved_drafts, {})
        self.assertFalse(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        self.assertFalse(
            harness.window.editor.is_tab_busy("parent.resolved")
        )
        self.assertFalse(parent_view.editor.isReadOnly())
        self.assertEqual(
            harness.window.editor.tabText(
                harness.window.editor.indexOf(parent_view)
            ),
            "* [Res]game.ltx",
        )
        self.assertTrue(parent.is_dirty)
        self.assertTrue(parent.owner_projected)
        self.assertEqual(
            _line_value(parent.original_text, "agroprom_musics", "music"),
            "40",
        )
        line_index = next(
            index
            for index, line in enumerate(parent.current_text.split("\n"))
            if line.strip().startswith("music =")
        )
        self.assertTrue(
            parent_view.editor.markersAtLine(line_index)
            & (1 << _CHANGE_MARKER)
        )

    def test_rapid_owner_edits_new_refresh_finishes_first_old_is_ignored(self):
        tasks, harness, child, parent, parent_view = (
            self._open_rapid_edit_harness()
        )
        self._start_two_rapid_owner_edits(tasks, harness, child)

        # Новая задача (снимок 42) завершается первой и применяет
        # актуальный результат.
        tasks.run_at(1)
        self.assertEqual(len(tasks.jobs), 1)
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "42",
        )
        self.assertFalse(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        self.assertFalse(
            harness.window.editor.is_tab_busy("parent.resolved")
        )
        self.assertFalse(parent_view.editor.isReadOnly())
        self.assertEqual(
            harness.window.editor.tabText(
                harness.window.editor.indexOf(parent_view)
            ),
            "* [Res]game.ltx",
        )

        # Старая задача завершается после новой и не перезаписывает её.
        tasks.run_next()
        self.assertEqual(tasks.jobs, [])
        self.assertEqual(
            _line_value(parent.current_text, "agroprom_musics", "music"),
            "42",
        )
        self.assertFalse(
            harness.window.editor.is_tab_invalidated("parent.resolved")
        )
        self.assertFalse(
            harness.window.editor.is_tab_busy("parent.resolved")
        )
        self.assertFalse(parent_view.editor.isReadOnly())
        self.assertEqual(
            harness.window.editor.tabText(
                harness.window.editor.indexOf(parent_view)
            ),
            "* [Res]game.ltx",
        )
        self.assertTrue(parent.is_dirty)
        self.assertTrue(parent.owner_projected)

    def test_existing_resolved_draft_is_migrated_without_competition(self):
        harness = self._include_harness()
        child_path = harness.path("game_levels_music.ltx")
        initial = harness.assemble("game_levels_music.ltx", overlay=False)
        edited = initial.text.replace("music = 40", "music = 41")
        harness.api.project.update_resolved_draft(
            "legacy.resolved",
            child_path,
            "[Res]game_levels_music.ltx",
            initial.text,
            edited,
            line_sources=initial.line_sources,
            sections=initial.sections,
        )
        self.assertIn(
            child_path,
            set(harness.api.project_overlay().resolved_edits),
        )
        harness.open_resolved("parent.resolved", "game.ltx")
        self.assertEqual(
            _line_value(
                harness.api.resolved_document(
                    "parent.resolved"
                ).current_text,
                "agroprom_musics",
                "music",
            ),
            "41",
        )
        harness.edit(
            "parent.resolved",
            "agroprom_musics",
            "music",
            "42",
        )
        draft = harness.api.project.get_draft(child_path)
        self.assertEqual(
            _line_value(draft.current_text, "agroprom_musics", "music"),
            "42",
        )
        self.assertEqual(
            _line_value(draft.original_text, "agroprom_musics", "music"),
            "40",
        )
        self.assertEqual(harness.api.project.active.resolved_drafts, {})
        overlay = harness.api.project_overlay()
        self.assertEqual(dict(overlay.resolved_edits), {})
        self.assertEqual(list(overlay.source_files), [child_path])


class RawLtxProjectEditIntegrationTest(unittest.TestCase):
    """Интеграция raw LTX с черновиками, Resolver4 и resolved-вкладками."""

    def _harness(self, save_mode="root"):
        return _Harness(
            self,
            {
                "game_levels_music.ltx": (
                    "[agroprom_musics]\n"
                    "music = 40\n"
                    "second = 1\n"
                ),
                "game.ltx": (
                    '#include "game_levels_music.ltx"\n'
                    "[game]\n"
                    "start = 1\n"
                ),
            },
            "game.ltx",
            save_mode=save_mode,
        )

    def _register_raw_opener(self, harness):
        from modules.base.ltx_open import (
            LtxFileOpener,
            ResolvedLtxHandler,
        )

        ctx = SimpleNamespace(
            ui=harness.api,
            services=harness.services,
            documents=harness.api,
            paths=harness.api.paths,
            tasks=harness.tasks,
        )
        session = SimpleNamespace(
            has_tree=True,
            forest=harness.forest,
            config_dir=harness.config_dir,
        )
        harness.api.router.register(
            ResolvedLtxHandler(LtxFileOpener(ctx, session)),
            owner="base",
        )

    def _open_raw(self, harness, name):
        self._register_raw_opener(harness)
        path = harness.path(name)
        self.assertTrue(
            harness.api.open_document(path, context="edit", raw=True)
        )
        tab_id = "base.raw:%s" % name
        raw = harness.window.editor.get_tab(tab_id)
        self.assertIsNotNone(raw, harness.window.logs)
        return path, tab_id, raw

    def test_raw_ltx_edit_creates_file_draft_resolves_parent_and_preview(self):
        harness = self._harness()
        path, tab_id, raw = self._open_raw(
            harness,
            "game_levels_music.ltx",
        )
        self.assertFalse(raw.editor.isReadOnly())
        self.assertEqual(
            harness.window.editor.tabText(
                harness.window.editor.indexOf(raw)
            ),
            "[Raw]game_levels_music.ltx",
        )
        self.assertIn(
            "СЫРОЙ ФАЙЛ (РЕДАКТИРУЕМЫЙ)",
            raw.notice_label.text(),
        )
        self.assertNotIn("Только чтение:", raw.notice_label.text())
        self.assertIn("двойным кликом", raw.notice_label.text())

        new_text = raw.text().replace("music = 40", "music = 41")
        self.assertNotEqual(new_text, raw.text())
        raw.editor.setText(new_text)
        self.assertTrue(raw.flush_pending())

        draft = harness.api.project.get_draft(path)
        self.assertIsNotNone(draft)
        self.assertEqual(draft.current_text, new_text)
        self.assertIn("music = 40", draft.original_text)
        self.assertFalse(draft.is_new)
        self.assertTrue(draft.is_dirty)
        self.assertEqual(harness.api.project.active.resolved_drafts, {})
        overlay = harness.api.project_overlay()
        self.assertEqual(overlay.source_files[path], new_text)
        self.assertEqual(dict(overlay.resolved_edits), {})

        resolved = harness.assemble("game.ltx")
        self.assertIn("music = 41", resolved.text)
        self.assertNotIn("music = 40", resolved.text)

        preview = harness.api.project.build_preview(
            harness.services.patch,
            harness.forest,
        )
        root_items = [
            item for item in preview.items if item.kind == "root"
        ]
        self.assertEqual(len(root_items), 1, preview.items)
        item = root_items[0]
        self.assertTrue(item.ok, item.error)
        self.assertIn("music = 41", item.generated.text)

    def test_raw_ltx_edit_plans_by_project_save_mode(self):
        for mode in ("root", "on_file", "override"):
            with self.subTest(mode=mode):
                harness = self._harness(save_mode=mode)
                path, tab_id, raw = self._open_raw(
                    harness,
                    "game_levels_music.ltx",
                )
                new_text = raw.text().replace("music = 40", "music = 42")
                raw.editor.setText(new_text)
                self.assertTrue(raw.flush_pending())
                self.assertEqual(
                    harness.api.project.get_draft(path).current_text,
                    new_text,
                )
                # Резолв родителя наполняет baseline Resolver4 для проверки.
                harness.assemble("game.ltx")

                preview = harness.api.project.build_preview(
                    harness.services.patch,
                    harness.forest,
                )
                self.assertTrue(preview.items)
                for item in preview.items:
                    self.assertTrue(item.ok, item.error)
                generated = [
                    item.generated.text
                    for item in preview.items
                    if item.generated is not None
                ]
                self.assertTrue(
                    any("music = 42" in text for text in generated),
                    generated,
                )

    def test_raw_save_rebuilds_same_file_and_parent_resolved_views(self):
        harness = self._harness()
        child = harness.path("game_levels_music.ltx")
        raw_path, raw_tab_id, raw = self._open_raw(
            harness,
            "game_levels_music.ltx",
        )
        child_doc = harness.open_resolved(
            "child.resolved",
            "game_levels_music.ltx",
        )
        parent_doc = harness.open_resolved(
            "parent.resolved",
            "game.ltx",
        )

        new_text = raw.text().replace("music = 40", "music = 41")
        raw.editor.setText(new_text)
        self.assertTrue(raw.flush_pending())
        self.assertIn("music = 41", child_doc.current_text)
        self.assertIn("music = 41", parent_doc.current_text)

        harness.api.save_current_document(child)

        draft = harness.api.project.get_draft(child)
        self.assertEqual(draft.current_text, new_text)
        self.assertEqual(draft.saved_text, new_text)
        self.assertFalse(draft.is_dirty)
        child_view = harness.window.editor.get_tab("child.resolved")
        parent_view = harness.window.editor.get_tab("parent.resolved")
        for view in (child_view, parent_view):
            self.assertIsNotNone(view)
            self.assertIn("music = 41", view.text())
            self.assertNotIn("music = 40", view.text())
            self.assertFalse(view.editor.isReadOnly())
        self.assertFalse(raw.editor.isReadOnly())
        self.assertIn("music = 41", raw.text())
        self.assertEqual(harness.api.project.active.resolved_drafts, {})

    def test_owner_routing_updates_open_raw_tab_without_overwriting_owner(self):
        harness = self._harness()
        child = harness.path("game_levels_music.ltx")
        _raw_path, _raw_tab_id, raw = self._open_raw(
            harness,
            "game_levels_music.ltx",
        )
        notice = raw.notice_label.text()
        label = raw.file_label.text()
        harness.open_resolved(
            "child.resolved",
            "game_levels_music.ltx",
        )
        harness.window.editor.set_current_tab("child.resolved")

        harness.edit(
            "child.resolved",
            "agroprom_musics",
            "music",
            "41",
        )

        self.assertIn("music = 41", raw.text())
        self.assertNotIn("music = 40", raw.text())
        self.assertEqual(raw.notice_label.text(), notice)
        self.assertEqual(raw.file_label.text(), label)
        self.assertFalse(raw.editor.isReadOnly())
        self.assertEqual(
            harness.window.editor.tabText(
                harness.window.editor.indexOf(raw)
            ),
            "[Raw]game_levels_music.ltx",
        )

        updated = raw.text().replace("second = 1", "second = 2")
        self.assertNotEqual(updated, raw.text())
        raw.editor.setText(updated)
        self.assertTrue(raw.flush_pending())

        draft = harness.api.project.get_draft(child)
        self.assertIn("music = 41", draft.current_text)
        self.assertIn("second = 2", draft.current_text)
        self.assertNotIn("music = 40", draft.current_text)


if __name__ == "__main__":
    unittest.main()

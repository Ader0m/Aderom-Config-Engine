# -*- coding: utf-8 -*-
"""Интеграция item_browser с каноническим impact-конвейером правок.

Проверяет, что одиночные и пакетные правки полей из item_browser идут
семантическими входами ``ctx.documents``, а наследование и режим проекта
(``preserve_children``/``propagate_children``) применяет платформа.
"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from sdk.contracts import ProjectOverlay
from sdk.features.documents import (
    INHERITANCE_MODE_PRESERVE,
    INHERITANCE_MODE_PROPAGATE,
    ResolvedFieldEdit,
    ResolvedLtxResult,
    ResolvedSection,
    ResolvedSectionValue,
)
from sdk.features.items import ItemEntry, ItemField
from tests.item_domain_support import SimplePaths
from ui.bus import EventBus
from ui.controllers.resolved import INHERITANCE_POLICY_SETTING_KEY
from ui.editor_tabs import EditorTabs
from ui.platform.sdk_bridge import DocumentApiAdapter
from ui.platform_api import PlatformApi
from modules.item_browser.item_viewer import ItemViewerFeature
from modules.item_browser.multi_edit import MultiEditPending, build_batch_edits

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

    def invalidate_resolver_cache(self):
        return None

    def invalidate_paths(self, _paths):
        return None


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

    def run_process(self, fn, *args, on_done=None, on_log=None, **kwargs):
        try:
            result = fn(*args)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return None

    def operation_active(self, _key):
        return False


class _FeatureUi:
    def __init__(self):
        self.errors = []
        self.logs = []
        self.statuses = []
        self.busy = []

    def is_project_active(self):
        return True

    def project_overlay(self):
        return ProjectOverlay()

    def workspace_forest(self):
        return None

    def workspace_generation(self):
        return 0

    def show_error(self, message):
        self.errors.append(str(message))

    def log(self, message):
        self.logs.append(str(message))

    def set_status(self, message, timeout=0):
        self.statuses.append((str(message), timeout))

    def set_editor_tab_busy(self, tab_id, busy):
        self.busy.append((str(tab_id), bool(busy)))

    def register_action_handler(self, action, handler, priority=0):
        return SimpleNamespace(unsubscribe=lambda: None)

    def open_window(self, spec, window):
        return True

    def close_module_window(self, key):
        return True


class _AssemblyServices:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def assemble_resolved(
        self,
        root_path,
        forest,
        config_dir,
        log=None,
        overlay=None,
        include_sections=False,
    ):
        self.calls.append(
            {
                "root_path": Path(root_path),
                "include_sections": bool(include_sections),
                "overlay": overlay,
            }
        )
        return self.result


class _Domain:
    """Минимальный домен: проверяем документ и платформу, не разбор карточки."""

    def item_entry(self, tab_id, section):
        return None

    def build_item_entry(
        self,
        forest,
        text,
        section,
        log=None,
        overlay=None,
    ):
        return None

    def build_item_entry_from_block(
        self,
        forest,
        block_text,
        section,
        offset=0,
        log=None,
        overlay=None,
    ):
        return None


class _BatchDialog:
    def __init__(self):
        self.busy = []
        self.progress = []
        self.finished = []
        self.errors = []
        self.accepted = False

    def set_busy(self, busy, message=""):
        self.busy.append((bool(busy), str(message)))

    def set_progress(self, done, total, message=""):
        self.progress.append((done, total, str(message)))

    def set_error(self, message):
        self.errors.append(str(message))

    def finish_apply(self, ok, error=None):
        self.finished.append((bool(ok), error))

    def accept(self):
        self.accepted = True


def _sv(key, value, source, parent="", chain=None):
    return ResolvedSectionValue(
        key=key,
        value=value,
        source_section=source,
        parent=parent,
        chain=tuple(chain or (source,)),
    )


def _tree_sections():
    base = ResolvedSection(
        "base",
        (),
        (_sv("k", "1", "base"),),
    )
    child = ResolvedSection(
        "child",
        ("base",),
        (_sv("k", "1", "base", "base", ("base", "child")),),
    )
    leaf = ResolvedSection(
        "leaf",
        ("child",),
        (_sv("k", "1", "base", "child", ("base", "child", "leaf")),),
    )
    override = ResolvedSection(
        "override",
        ("base",),
        (_sv("k", "9", "override", "base", ("override",)),),
    )
    return (base, child, leaf, override)


TREE_TEXT = (
    "[base]\n"
    "k = 1\n"
    "\n"
    "[child]\n"
    "k = 1\n"
    "\n"
    "[leaf]\n"
    "k = 1\n"
    "\n"
    "[override]\n"
    "k = 9\n"
)


def line_value(text, section, key):
    """Значение поля секции в resolved-тексте или ``None``."""
    current = None
    wanted = "%s = " % key
    for raw in str(text or "").split("\n"):
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].lower()
            continue
        if current == section.lower() and line.startswith(wanted):
            return line[len(wanted):].strip()
    return None


class ItemBrowserImpactIntegrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.events = EventBus()
        self.commands = SimpleNamespace(register=lambda *a, **k: None)
        self.api = PlatformApi(
            self.events,
            self.commands,
            _InlineTasks(),
            _Services(),
            SimpleNamespace(
                projects_dir=self.root / "projects",
                app_dir=self.root,
            ),
        )
        self.window = _Window(self.events)
        self.api.window = self.window
        self.api.project.create("impact", save_mode="root")
        self.api.workspace.set_forest(object())
        self.api._prompt_resolved_inheritance = lambda _context: None
        self.calls = {
            "field": [],
            "rename": [],
            "batch": [],
            "line": [],
        }
        self._owner_paths = {}
        self._spy_platform_calls()

    def _owner_sources(self, text):
        """Создать файлы-владельцы секций и карту источников resolved-текста."""
        current = ""
        groups = {}
        order = []
        for line in str(text or "").split("\n"):
            stripped = line.strip()
            if stripped.startswith("[") and "]" in stripped:
                name = stripped[1:stripped.find("]")].split(":", 1)[0]
                current = name.strip().lower()
                if current and current not in groups:
                    groups[current] = [stripped, []]
                    order.append(current)
                elif current:
                    groups[current][0] = stripped
                continue
            if current and current in groups:
                groups[current][1].append(line)
        for name in order:
            header, lines = groups[name]
            while lines and not lines[-1].strip():
                lines.pop()
            body = "\n".join([header] + lines).rstrip("\n") + "\n"
            path = self.root / ("%s.ltx" % name)
            path.write_bytes(
                body.replace("\n", "\r\n").encode("cp1251")
            )
            self._owner_paths[name] = path
        sources = []
        current = ""
        for line in str(text or "").split("\n"):
            stripped = line.strip()
            if stripped.startswith("[") and "]" in stripped:
                name = stripped[1:stripped.find("]")].split(":", 1)[0]
                current = name.strip().lower()
            path = self._owner_paths.get(current)
            sources.append(
                SimpleNamespace(path=path) if path is not None else None
            )
        return tuple(sources)

    def tearDown(self):
        self.window.editor.close()

    def _spy_platform_calls(self):
        methods = (
            ("apply_resolved_field_edit_async", "field"),
            ("rename_resolved_field_async", "rename"),
            ("apply_resolved_edits_async", "batch"),
            ("apply_resolved_line_edit_async", "line"),
        )
        for method_name, key in methods:
            original = getattr(self.api, method_name)

            def wrapper(*args, _key=key, _original=original, **kwargs):
                self.calls[_key].append((args, dict(kwargs)))
                return _original(*args, **kwargs)

            setattr(self.api, method_name, wrapper)

    def open_tab(self, tab_id, text=TREE_TEXT, sections=None):
        self.api.open_resolved_tab(
            tab_id,
            "[Res]system.ltx",
            text,
            self._owner_sources(text),
            self.root / "system.ltx",
            sections=_tree_sections() if sections is None else sections,
        )
        return self.api.resolved_document(tab_id)

    def make_feature(self, tab_id, *, services=None, forest=None):
        ui = _FeatureUi()
        adapter = DocumentApiAdapter(self.api)
        adapter.bind_owner("item_browser")
        ctx = SimpleNamespace(
            events=self.events,
            ui=ui,
            documents=adapter,
            tasks=_InlineTasks(),
            paths=SimplePaths(),
            services=services or SimpleNamespace(),
            projects=ui,
            items=None,
        )
        feature = ItemViewerFeature(
            ctx,
            SimpleNamespace(forest=forest),
            domain=_Domain(),
        )
        feature._tab_id = tab_id
        feature._root_path = self.root / "system.ltx"

        def cleanup():
            feature.close()
            timer = getattr(feature, "_refresh_timer", None)
            if timer is not None:
                timer.stop()

        self.addCleanup(cleanup)
        return feature, ui

    def set_policy(self, value):
        self.assertTrue(
            self.api.set_project_setting(
                INHERITANCE_POLICY_SETTING_KEY,
                value,
            )
        )

    def assert_semantic_call(self, key, tab_id, section):
        calls = self.calls[key]
        self.assertEqual(len(calls), 1)
        args, kwargs = calls[0]
        self.assertEqual(
            tuple(str(value) for value in args[:2]),
            (tab_id, section),
        )
        self.assertIsNone(kwargs.get("inheritance_mode"))
        self.assertEqual(str(kwargs.get("blocking_value", "") or ""), "")
        self.assertEqual(self.calls["line"], [])

    def test_async_field_edit_uses_project_default_preserve(self):
        tab_id = "base.resolved:preserve.ltx"
        document = self.open_tab(tab_id)
        self.assertEqual(
            self.api.project_setting(INHERITANCE_POLICY_SETTING_KEY),
            INHERITANCE_MODE_PRESERVE,
        )
        feature, ui = self.make_feature(tab_id)

        self.assertTrue(feature._apply_field(tab_id, "base", "k", "2"))

        self.assert_semantic_call("field", tab_id, "base")
        self.assertEqual(line_value(document.current_text, "base", "k"), "2")
        self.assertEqual(line_value(document.current_text, "child", "k"), "1")
        self.assertEqual(line_value(document.current_text, "leaf", "k"), "1")
        self.assertEqual(
            line_value(document.current_text, "override", "k"),
            "9",
        )
        self.assertEqual(ui.errors, [])

    def test_async_field_edit_uses_project_default_propagate(self):
        tab_id = "base.resolved:propagate.ltx"
        document = self.open_tab(tab_id)
        self.set_policy(INHERITANCE_MODE_PROPAGATE)
        feature, ui = self.make_feature(tab_id)

        self.assertTrue(feature._apply_field(tab_id, "base", "k", "2"))

        self.assert_semantic_call("field", tab_id, "base")
        self.assertEqual(line_value(document.current_text, "base", "k"), "2")
        self.assertEqual(line_value(document.current_text, "child", "k"), "2")
        self.assertEqual(line_value(document.current_text, "leaf", "k"), "2")
        self.assertEqual(
            line_value(document.current_text, "override", "k"),
            "9",
        )
        self.assertEqual(ui.errors, [])

    def test_async_rename_uses_canonical_rename_entry(self):
        tab_id = "base.resolved:rename.ltx"
        document = self.open_tab(tab_id)
        self.set_policy(INHERITANCE_MODE_PROPAGATE)
        feature, ui = self.make_feature(tab_id)

        self.assertTrue(
            feature._rename_field(
                tab_id,
                "base",
                "k",
                "renamed",
                "4",
            )
        )

        self.assert_semantic_call("rename", tab_id, "base")
        self.assertIsNone(line_value(document.current_text, "base", "k"))
        self.assertEqual(
            line_value(document.current_text, "base", "renamed"),
            "4",
        )
        self.assertEqual(
            line_value(document.current_text, "child", "renamed"),
            "4",
        )
        self.assertEqual(
            line_value(document.current_text, "leaf", "renamed"),
            "4",
        )
        self.assertEqual(
            line_value(document.current_text, "override", "renamed"),
            "4",
        )
        self.assertEqual(ui.errors, [])

    def test_batch_edit_uses_canonical_batch_and_propagates_setting(self):
        entries = (
            ItemEntry(
                section="base",
                fields=(ItemField("k", "1", 2),),
            ),
        )
        edits = build_batch_edits(
            entries,
            (MultiEditPending("k", "set", "7"),),
        )
        self.assertEqual(
            edits,
            (ResolvedFieldEdit("base", "k", "set", "7"),),
        )
        self.assertIsNone(edits[0].inheritance_mode)
        self.assertEqual(edits[0].blocking_value, "")

        tab_id = "base.resolved:batch.ltx"
        document = self.open_tab(tab_id)
        self.set_policy(INHERITANCE_MODE_PROPAGATE)
        feature, ui = self.make_feature(tab_id)
        dialog = _BatchDialog()
        feature._multi_edit_dialog = dialog

        self.assertTrue(feature._apply_multi_edit_dialog(dialog, edits))

        self.assertEqual(len(self.calls["batch"]), 1)
        self.assertEqual(self.calls["line"], [])
        self.assertEqual(dialog.finished, [(True, None)])
        self.assertTrue(dialog.accepted)
        self.assertEqual(dialog.errors, [])
        self.assertEqual(line_value(document.current_text, "base", "k"), "7")
        self.assertEqual(line_value(document.current_text, "child", "k"), "7")
        self.assertEqual(line_value(document.current_text, "leaf", "k"), "7")
        self.assertEqual(
            line_value(document.current_text, "override", "k"),
            "9",
        )
        self.assertEqual(ui.errors, [])

    def test_batch_edit_respects_builtin_preserve_default(self):
        edits = (ResolvedFieldEdit("base", "k", "set", "8"),)
        tab_id = "base.resolved:batch-preserve.ltx"
        document = self.open_tab(tab_id)
        feature, ui = self.make_feature(tab_id)
        dialog = _BatchDialog()
        feature._multi_edit_dialog = dialog

        self.assertTrue(feature._apply_multi_edit_dialog(dialog, edits))

        self.assertEqual(len(self.calls["batch"]), 1)
        self.assertEqual(self.calls["line"], [])
        self.assertEqual(line_value(document.current_text, "base", "k"), "8")
        self.assertEqual(line_value(document.current_text, "child", "k"), "1")
        self.assertEqual(line_value(document.current_text, "leaf", "k"), "1")
        self.assertEqual(
            line_value(document.current_text, "override", "k"),
            "9",
        )
        self.assertEqual(ui.errors, [])

    def test_root_snapshot_persists_sections_for_restored_draft(self):
        tab_id = "base.resolved:system.ltx"
        root_path = self.root / "system.ltx"
        sections = _tree_sections()
        sources = self._owner_sources(TREE_TEXT)
        services = _AssemblyServices(
            ResolvedLtxResult(
                text=TREE_TEXT,
                line_sources=sources,
                sections=sections,
            )
        )
        feature, ui = self.make_feature(
            tab_id,
            services=services,
            forest=object(),
        )
        feature._root_path = root_path
        feature._title = "[Res]system.ltx"

        feature._reload_root_document(None)

        self.assertEqual(len(services.calls), 1)
        self.assertEqual(services.calls[0]["root_path"], root_path)
        self.assertTrue(services.calls[0]["include_sections"])
        self.assertEqual(self.api.resolved_draft(tab_id).sections, sections)
        document = self.api.resolved_document(tab_id)
        self.assertIsNotNone(document)
        self.assertTrue(document.provenance_sections())

        # Семантическая правка идёт владельцу файла, а не в патч
        # resolved-черновика; живая проекция строится из impact-плана.
        self.assertTrue(feature._apply_field(tab_id, "base", "k", "2"))
        self.assertEqual(line_value(document.current_text, "base", "k"), "2")
        self.assertEqual(line_value(document.current_text, "child", "k"), "1")
        self.assertEqual(self.api.project.active.resolved_drafts, {})
        owner_base = self.api.project.get_draft(
            self._owner_paths["base"]
        )
        self.assertEqual(line_value(owner_base.current_text, "base", "k"), "2")
        self.assertEqual(ui.errors, [])

        # Корневой снимок без живого документа сохраняется в
        # ProjectResolvedDraft с provenance (ADR-72).
        self.api.project.update_resolved_draft(
            tab_id,
            root_path,
            "[Res]system.ltx",
            TREE_TEXT,
            TREE_TEXT,
            line_sources=sources,
            sections=sections,
        )
        # После выгрузки живого документа он восстанавливается из
        # черновика проекта вместе с provenance и продолжает жить своей
        # проекцией: последующая полевая правка снова уходит владельцам.
        self.api._resolved_documents.clear()
        self.assertTrue(self.api.retain_resolved_document(tab_id))
        restored = self.api.resolved_document(tab_id)
        self.assertIsNotNone(restored)
        self.assertTrue(restored.provenance_sections())
        self.assertTrue(self.api.project.remove_resolved_draft(tab_id))
        self.set_policy(INHERITANCE_MODE_PROPAGATE)
        self.assertTrue(feature._apply_field(tab_id, "base", "m", "7"))
        restored = self.api.resolved_document(tab_id)
        self.assertIsNotNone(restored)
        self.assertTrue(restored.provenance_sections())
        self.assertEqual(line_value(restored.current_text, "base", "m"), "7")
        self.assertEqual(line_value(restored.current_text, "child", "m"), "7")
        self.assertEqual(line_value(restored.current_text, "leaf", "m"), "7")
        self.assertEqual(
            line_value(restored.current_text, "override", "m"),
            "7",
        )
        for name in ("base", "child", "leaf", "override"):
            draft = self.api.project.get_draft(self._owner_paths[name])
            self.assertIsNotNone(draft, name)
            self.assertEqual(
                line_value(draft.current_text, name, "m"),
                "7",
                name,
            )
        self.assertEqual(self.api.project.active.resolved_drafts, {})
        self.assertEqual(ui.errors, [])

    def test_root_snapshot_keeps_draft_or_assembled_sections(self):
        feature, _ui = self.make_feature("base.resolved:system.ltx")
        sections = _tree_sections()
        draft = SimpleNamespace(
            text=TREE_TEXT,
            line_sources=tuple([None] * (TREE_TEXT.count("\n") + 1)),
            original_text=TREE_TEXT,
            saved_text=TREE_TEXT,
            sections=sections,
        )
        snapshot = feature._root_snapshot(
            draft,
            "",
            (),
            ProjectOverlay(),
            resolved=False,
        )
        self.assertEqual(snapshot["sections"], sections)

        snapshot = feature._root_snapshot(
            None,
            TREE_TEXT,
            tuple([None] * (TREE_TEXT.count("\n") + 1)),
            ProjectOverlay(),
            resolved=True,
            sections=sections,
        )
        self.assertEqual(snapshot["sections"], sections)

        no_section_draft = SimpleNamespace(
            text=TREE_TEXT,
            line_sources=(),
            original_text=TREE_TEXT,
            saved_text=TREE_TEXT,
            sections=(),
        )
        snapshot = feature._root_snapshot(
            no_section_draft,
            TREE_TEXT,
            (),
            ProjectOverlay(),
            resolved=True,
            sections=sections,
        )
        self.assertEqual(snapshot["sections"], sections)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Платформенный impact-конвейер правок resolved-полей (без реального окна)."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from app.documents import (
    BatchFieldEditIntent,
    RedoIntent,
    ReplaceTextIntent,
    ResetIntent,
    ResolvedDocumentSession,
    UndoIntent,
    prepare_impact_batch_target,
    prepared_field_batch_from_target,
    sections_from_sdk,
)
from core.api.impact import ImpactUnavailableError
from sdk.features.documents import (
    INHERITANCE_MODE_ASK,
    INHERITANCE_MODE_PRESERVE,
    INHERITANCE_MODE_PROPAGATE,
    ResolvedFieldEdit,
    ResolvedSection,
    ResolvedSectionValue,
)
from ui.bus import EventBus
from ui.controllers.resolved import INHERITANCE_POLICY_SETTING_KEY
from ui.editor_tabs import EditorTabs
from ui.platform.sdk_bridge import DocumentApiAdapter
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


def _line(text, section, key):
    """Значение поля секции в resolved-тексте или ``None``."""
    current = None
    wanted = "%s = " % key
    for raw in text.split("\n"):
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].lower()
            continue
        if current == section.lower() and line.startswith(wanted):
            return line[len(wanted):].strip()
    return None


class _PlatformBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.events = EventBus()
        self.commands = SimpleNamespace(register=lambda *a, **k: None)
        self.tasks = _InlineTasks()
        self.api = PlatformApi(
            self.events,
            self.commands,
            self.tasks,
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
        self.prompts = []
        self._owner_paths = {}

    def _owner_sources_for_text(self, text):
        """Создать физические файлы-владельцы секций и карту источников."""
        groups = {}
        order = []
        current = ""
        for line in str(text or "").split("\n"):
            stripped = line.strip()
            if stripped.startswith("[") and "]" in stripped:
                name = stripped[1:stripped.find("]")].split(":", 1)[0]
                current = name.strip().lower()
                if current:
                    if current not in groups:
                        groups[current] = [stripped, []]
                        order.append(current)
                    else:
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
            path.write_bytes(body.replace("\n", "\r\n").encode("cp1251"))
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

    def open_tab(self, tab_id="base.resolved:system.ltx", text=TREE_TEXT,
                 sections=None):
        self.api.open_resolved_tab(
            tab_id,
            "[Res]system.ltx",
            text,
            self._owner_sources_for_text(text),
            self.root / "system.ltx",
            sections=_tree_sections() if sections is None else sections,
        )
        return self.api.resolved_document(tab_id)

    def apply_field(self, *args, **kwargs):
        done = []
        self.api.apply_resolved_field_edit_async(
            self.tab_id,
            *args,
            on_done=lambda ok, error: done.append((ok, error)),
            **kwargs,
        )
        return done

    def set_policy(self, value):
        self.assertTrue(
            self.api.set_project_setting(
                INHERITANCE_POLICY_SETTING_KEY,
                value,
            )
        )


class ProjectSettingImpactTest(_PlatformBase):
    def test_builtin_project_setting_registered(self):
        setting = self.api.project_setting_registry.get(
            INHERITANCE_POLICY_SETTING_KEY
        )
        self.assertIsNotNone(setting)
        self.assertEqual(setting.label, "Изменение родителей")
        self.assertEqual(setting.default, INHERITANCE_MODE_PRESERVE)
        self.assertEqual(
            {choice.value: choice.label for choice in setting.choices},
            {
                INHERITANCE_MODE_PRESERVE: "Сохранять значения наследников",
                INHERITANCE_MODE_PROPAGATE: "Применять значение к наследникам",
                INHERITANCE_MODE_ASK: "Ручной контроль",
            },
        )
        self.assertEqual(
            self.api.project_setting(INHERITANCE_POLICY_SETTING_KEY),
            INHERITANCE_MODE_PRESERVE,
        )
        definitions = {
            item.key for item in self.api.project_setting_definitions()
        }
        self.assertIn(INHERITANCE_POLICY_SETTING_KEY, definitions)
        self.assertEqual(
            self.api.project_setting_registry.owner(
                INHERITANCE_POLICY_SETTING_KEY
            ),
            "platform",
        )


class ImpactPipelineTest(_PlatformBase):
    def setUp(self):
        super().setUp()
        self.tab_id = "base.resolved:system.ltx"
        self.document = self.open_tab()

    def test_preserve_children_default_keeps_inheritors_and_override(self):
        result = self.apply_field("base", "k", "2")
        self.assertEqual(result, [(True, None)])
        text = self.document.current_text
        self.assertEqual(_line(text, "base", "k"), "2")
        self.assertEqual(_line(text, "child", "k"), "1")
        self.assertEqual(_line(text, "leaf", "k"), "1")
        self.assertEqual(_line(text, "override", "k"), "9")
        snapshot = self.api.resolved_draft(self.tab_id)
        child = next(s for s in snapshot.sections if s.name == "child")
        value = next(v for v in child.values if v.key == "k")
        self.assertEqual(value.value, "1")

    def test_sync_field_edit_uses_project_default_and_explicit_mode(self):
        self.set_policy(INHERITANCE_MODE_PROPAGATE)
        self.assertTrue(
            self.api.apply_resolved_field_edit(
                self.tab_id,
                "base",
                "k",
                "2",
            )
        )
        self.assertEqual(_line(self.document.current_text, "child", "k"), "2")
        self.assertTrue(
            self.api.apply_resolved_field_edit(
                self.tab_id,
                "base",
                "k",
                "3",
                inheritance_mode=INHERITANCE_MODE_PRESERVE,
            )
        )
        text = self.document.current_text
        self.assertEqual(_line(text, "base", "k"), "3")
        self.assertEqual(_line(text, "child", "k"), "2")
        self.assertEqual(_line(text, "leaf", "k"), "2")

    def test_ask_without_window_fails_without_partial_apply(self):
        self.api.window = None
        result = self.apply_field(
            "base",
            "k",
            "2",
            inheritance_mode=INHERITANCE_MODE_ASK,
        )
        self.assertFalse(result[0][0])
        self.assertIn("Нет окна", str(result[0][1]))
        self.assertEqual(self.document.current_text, TREE_TEXT)

    def test_explicit_propagate_overrides_project_setting(self):
        self.set_policy(INHERITANCE_MODE_PRESERVE)
        result = self.apply_field(
            "base",
            "k",
            "2",
            inheritance_mode=INHERITANCE_MODE_PROPAGATE,
        )
        self.assertEqual(result, [(True, None)])
        text = self.document.current_text
        self.assertEqual(_line(text, "base", "k"), "2")
        self.assertEqual(_line(text, "child", "k"), "2")
        self.assertEqual(_line(text, "leaf", "k"), "2")
        self.assertEqual(_line(text, "override", "k"), "9")

    def test_omitted_mode_uses_project_setting_propagate(self):
        self.set_policy(INHERITANCE_MODE_PROPAGATE)
        result = self.apply_field("base", "k", "2")
        self.assertEqual(result, [(True, None)])
        self.assertEqual(_line(self.document.current_text, "child", "k"), "2")

    def test_project_setting_ask_prompts_with_context_and_decisions(self):
        self.set_policy(INHERITANCE_MODE_ASK)

        def prompt(context):
            self.prompts.append(context)
            entries = {
                (entry.section.lower(), entry.key.lower()): entry
                for entry in context["entries"]
            }
            self.assertEqual(
                set(entries),
                {("child", "k"), ("leaf", "k")},
            )
            self.assertTrue(
                all(entry.needs_decision for entry in entries.values())
            )
            self.assertEqual(context["targets"][0]["section"], "base")
            self.assertEqual(context["targets"][0]["key"], "k")
            return {
                ("child", "k"): "5",
                ("leaf", "k"): "6",
            }

        self.api._prompt_resolved_inheritance = prompt
        result = self.apply_field("base", "k", "2")
        self.assertEqual(result, [(True, None)])
        text = self.document.current_text
        self.assertEqual(_line(text, "base", "k"), "2")
        self.assertEqual(_line(text, "child", "k"), "5")
        self.assertEqual(_line(text, "leaf", "k"), "6")
        self.assertEqual(_line(text, "override", "k"), "9")
        self.assertEqual(len(self.prompts), 1)

    def test_ask_cancel_leaves_document_unchanged(self):
        self.api._prompt_resolved_inheritance = lambda context: None
        result = self.apply_field(
            "base",
            "k",
            "2",
            inheritance_mode=INHERITANCE_MODE_ASK,
        )
        self.assertFalse(result[0][0])
        self.assertEqual(result[0][1], "Отменено")
        self.assertEqual(self.document.current_text, TREE_TEXT)
        self.assertEqual(self.document.revision, 0)

    def test_new_key_blocking_value(self):
        result = self.apply_field(
            "base",
            "newkey",
            "5",
            blocking_value="0.0",
        )
        self.assertEqual(result, [(True, None)])
        text = self.document.current_text
        self.assertEqual(_line(text, "base", "newkey"), "5")
        self.assertEqual(_line(text, "child", "newkey"), "0.0")
        self.assertEqual(_line(text, "leaf", "newkey"), "0.0")
        self.assertEqual(_line(text, "override", "newkey"), "0.0")

    def test_new_key_preserve_missing_blocking_asks_decision(self):
        self.api._prompt_resolved_inheritance = lambda context: {
            (entry.section.lower(), entry.key.lower()): "0.0"
            for entry in context["entries"]
        }
        result = self.apply_field("base", "newkey", "5")
        self.assertEqual(result, [(True, None)])
        text = self.document.current_text
        self.assertEqual(_line(text, "base", "newkey"), "5")
        self.assertEqual(_line(text, "child", "newkey"), "0.0")

    def test_new_key_not_apply_preserves_absence_without_empty_lines(self):
        self.api._prompt_resolved_inheritance = lambda context: {
            (entry.section.lower(), entry.key.lower()): None
            for entry in context["entries"]
        }
        result = self.apply_field("base", "newkey", "5")
        self.assertEqual(result, [(True, None)])
        text = self.document.current_text
        self.assertEqual(_line(text, "base", "newkey"), "5")
        for section in ("child", "leaf", "override"):
            self.assertIsNone(
                _line(text, section, "newkey"),
                section,
            )
            self.assertNotIn("newkey =", text.split(
                "[%s]" % section, 1
            )[1].split("[", 1)[0])
        snapshot = self.api.resolved_draft(self.tab_id)
        child = next(s for s in snapshot.sections if s.name == "child")
        self.assertNotIn(
            "newkey",
            {value.key.lower() for value in child.values},
        )

    def test_batch_per_step_ask_decisions_atomic_apply(self):
        self.tab_id = "base.resolved:batch.ltx"
        base = ResolvedSection(
            "base",
            (),
            (
                _sv("k", "1", "base"),
                _sv("m", "10", "base"),
            ),
        )
        child = ResolvedSection(
            "child",
            ("base",),
            (
                _sv("k", "1", "base", "base", ("base", "child")),
                _sv("m", "10", "base", "base", ("base", "child")),
            ),
        )
        text = (
            "[base]\n"
            "k = 1\n"
            "m = 10\n"
            "\n"
            "[child]\n"
            "k = 1\n"
            "m = 10\n"
        )
        document = self.open_tab(
            self.tab_id,
            text,
            sections=(base, child),
        )
        contexts = []

        def prompt(context):
            contexts.append(context)
            return {
                ("child", "k"): "1",
                ("child", "m"): "10",
            }

        self.api._prompt_resolved_inheritance = prompt
        done = []
        handle = self.api.apply_resolved_edits_async(
            self.tab_id,
            (
                ResolvedFieldEdit(
                    "base",
                    "k",
                    "set",
                    "2",
                    inheritance_mode=INHERITANCE_MODE_ASK,
                ),
                ResolvedFieldEdit(
                    "base",
                    "m",
                    "set",
                    "20",
                    inheritance_mode=INHERITANCE_MODE_ASK,
                ),
            ),
            on_done=lambda ok, error: done.append((ok, error)),
        )
        self.assertIsNotNone(handle)
        self.assertEqual(done, [(True, None)])
        self.assertEqual(len(contexts), 1)
        entries = {
            (entry.section.lower(), entry.key.lower())
            for entry in contexts[0]["entries"]
        }
        self.assertEqual(entries, {("child", "k"), ("child", "m")})
        text = document.current_text
        self.assertEqual(_line(text, "base", "k"), "2")
        self.assertEqual(_line(text, "base", "m"), "20")
        self.assertEqual(_line(text, "child", "k"), "1")
        self.assertEqual(_line(text, "child", "m"), "10")

    def test_batch_cancel_any_step_cancels_whole_package(self):
        self.api._prompt_resolved_inheritance = lambda context: None
        done = []
        handle = self.api.apply_resolved_edits_async(
            self.tab_id,
            (
                ResolvedFieldEdit(
                    "base",
                    "k",
                    "set",
                    "2",
                    inheritance_mode=INHERITANCE_MODE_ASK,
                ),
                ResolvedFieldEdit("override", "k", "set", "7"),
            ),
            on_done=lambda ok, error: done.append((ok, error)),
        )
        self.assertIsNotNone(handle)
        self.assertFalse(done[0][0])
        self.assertEqual(self.document.current_text, TREE_TEXT)
        self.assertEqual(_line(self.document.current_text, "override", "k"), "9")

    def test_raw_line_field_edit_uses_project_default(self):
        self.set_policy(INHERITANCE_MODE_PROPAGATE)
        done = []
        self.assertTrue(
            self.api.apply_resolved_line_edit_async(
                self.tab_id,
                "replace",
                2,
                "k = 2",
                section="base",
                on_done=lambda ok, error: done.append((ok, error)),
            )
        )
        self.assertEqual(done, [(True, None)])
        text = self.document.current_text
        self.assertEqual(_line(text, "base", "k"), "2")
        self.assertEqual(_line(text, "child", "k"), "2")
        self.assertEqual(_line(text, "leaf", "k"), "2")
        self.assertEqual(_line(text, "override", "k"), "9")

    def test_raw_non_field_edit_no_cascade(self):
        self.set_policy(INHERITANCE_MODE_PROPAGATE)
        done = []
        self.assertTrue(
            self.api.apply_resolved_line_edit_async(
                self.tab_id,
                "insert",
                0,
                "; header comment",
                on_done=lambda ok, error: done.append((ok, error)),
            )
        )
        self.assertEqual(done, [(True, None)])
        text = self.document.current_text
        self.assertTrue(text.startswith("; header comment\n"))
        self.assertEqual(_line(text, "child", "k"), "1")
        self.assertEqual(_line(text, "leaf", "k"), "1")
        snap = self.api.resolved_draft(self.tab_id)
        self.assertTrue(snap.sections)

    def test_header_change_clears_provenance_without_crash(self):
        done = []
        self.assertTrue(
            self.api.apply_resolved_line_edit_async(
                self.tab_id,
                "replace",
                1,
                "[renamed]",
                section="base",
                on_done=lambda ok, error: done.append((ok, error)),
            )
        )
        self.assertEqual(done, [(True, None)])
        self.assertIn("[renamed]", self.document.current_text)
        self.assertEqual(
            self.api.resolved_draft(self.tab_id).sections,
            (),
        )
        self.assertEqual(
            self.api.project.get_resolved_draft(self.tab_id).sections,
            (),
        )
        # После смены заголовка provenance очищен: полевая правка
        # отклоняется без обходного прямого применения.
        before = self.document.current_text
        result = self.apply_field("override", "k", "8")
        self.assertFalse(result[0][0])
        self.assertTrue(result[0][1])
        self.assertEqual(self.document.current_text, before)

    def test_no_provenance_semantic_edits_fail_without_apply(self):
        tab_id = "base.resolved:legacy.ltx"
        document = self.open_tab(tab_id, TREE_TEXT, sections=())
        self.assertEqual(self.api.resolved_draft(tab_id).sections, ())
        done = []
        self.assertTrue(
            self.api.apply_resolved_field_edit_async(
                tab_id,
                "base",
                "k",
                "2",
                on_done=lambda ok, error: done.append((ok, error)),
            )
        )
        self.assertFalse(done[0][0])
        self.assertTrue(done[0][1])
        self.assertEqual(document.current_text, TREE_TEXT)
        self.assertFalse(
            self.api.apply_resolved_field_edit(tab_id, "base", "k", "2")
        )
        self.assertFalse(
            self.api.rename_resolved_field(
                tab_id, "base", "k", "new_k", "2"
            )
        )
        batch_done = []
        self.assertIsNotNone(
            self.api.apply_resolved_edits_async(
                tab_id,
                (ResolvedFieldEdit("base", "k", "set", "2"),),
                on_done=lambda ok, error: batch_done.append((ok, error)),
            )
        )
        self.assertFalse(batch_done[0][0])
        self.assertTrue(batch_done[0][1])
        raw_done = []
        self.assertTrue(
            self.api.apply_resolved_line_edit_async(
                tab_id,
                "replace",
                2,
                "k = 2",
                section="base",
                on_done=lambda ok, error: raw_done.append((ok, error)),
            )
        )
        self.assertFalse(raw_done[0][0])
        self.assertTrue(raw_done[0][1])
        self.assertFalse(
            self.api.apply_resolved_line_edit(
                tab_id, "replace", 2, "k = 2"
            )
        )
        self.assertEqual(document.current_text, TREE_TEXT)
        # Комментарий без provenance — не-полевая raw-правка, применяется.
        self.assertTrue(
            self.api.apply_resolved_line_edit(
                tab_id,
                "insert",
                0,
                "; comment",
            )
        )
        self.assertTrue(document.current_text.startswith("; comment\n"))

    def test_resolved_draft_persists_sections_and_restores_impact(self):
        root = self.root / "system.ltx"
        sources = self._owner_sources_for_text(TREE_TEXT)
        sections = _tree_sections()
        draft = self.api.project.update_resolved_draft(
            self.tab_id,
            root,
            "[Res]system.ltx",
            TREE_TEXT,
            TREE_TEXT,
            line_sources=sources,
            sections=sections,
        )
        self.assertEqual(draft.sections, sections)

        # Черновик без живого документа отдаёт сохранённые секции.
        self.api._resolved_documents.clear()
        snapshot = self.api.resolved_draft(self.tab_id)
        self.assertEqual(snapshot.sections, sections)

        # Восстановленный из черновика документ снова проходит impact:
        # propagate меняет наследников, а правка уходит владельцам файлов.
        self.assertTrue(self.api.retain_resolved_document(self.tab_id))
        restored = self.api.resolved_document(self.tab_id)
        self.assertTrue(restored.provenance_sections())
        self.assertTrue(self.api.project.remove_resolved_draft(self.tab_id))
        self.set_policy(INHERITANCE_MODE_PROPAGATE)
        result = self.apply_field("base", "k", "2")
        self.assertEqual(result, [(True, None)])
        self.assertEqual(_line(restored.current_text, "base", "k"), "2")
        self.assertEqual(_line(restored.current_text, "child", "k"), "2")
        self.assertEqual(self.api.project.active.resolved_drafts, {})
        base_draft = self.api.project.get_draft(
            self._owner_paths["base"]
        )
        child_draft = self.api.project.get_draft(
            self._owner_paths["child"]
        )
        self.assertEqual(_line(base_draft.current_text, "base", "k"), "2")
        self.assertEqual(_line(child_draft.current_text, "child", "k"), "2")
        self.assertEqual(
            dict(self.api.project_overlay().resolved_edits), {}
        )

    def test_analyze_resolved_edits_is_read_only(self):
        done = []
        self.assertTrue(
            self.api.analyze_resolved_edits_async(
                self.tab_id,
                (ResolvedFieldEdit("base", "k", "set", "2"),),
                on_done=lambda report, error: done.append((report, error)),
            )
        )
        self.assertEqual(len(done), 1)
        report, error = done[0]
        self.assertIsNone(error)
        self.assertEqual(report.tab_id, self.tab_id)
        self.assertEqual(report.mode, INHERITANCE_MODE_PRESERVE)
        self.assertFalse(report.needs_decision)
        self.assertEqual(report.error, "")
        target = next(entry for entry in report.entries if entry.target)
        self.assertEqual(target.kind, "direct")
        self.assertEqual((target.old_value, target.new_value), ("1", "2"))
        self.assertEqual(self.document.current_text, TREE_TEXT)
        self.assertEqual(self.document.revision, 0)

        ask_done = []
        self.assertTrue(
            self.api.analyze_resolved_edits_async(
                self.tab_id,
                (
                    ResolvedFieldEdit(
                        "base",
                        "k",
                        "set",
                        "2",
                        inheritance_mode=INHERITANCE_MODE_ASK,
                    ),
                ),
                on_done=lambda report, error: ask_done.append((report, error)),
            )
        )
        ask_report, ask_error = ask_done[0]
        self.assertIsNone(ask_error)
        self.assertEqual(ask_report.mode, INHERITANCE_MODE_ASK)
        self.assertTrue(ask_report.needs_decision)
        self.assertTrue(
            any(entry.needs_decision for entry in ask_report.entries)
        )

    def test_analyze_without_provenance_returns_report_error(self):
        tab_id = "base.resolved:noprov.ltx"
        self.open_tab(tab_id, TREE_TEXT, sections=())
        done = []
        self.assertTrue(
            self.api.analyze_resolved_edits_async(
                tab_id,
                (ResolvedFieldEdit("base", "k", "set", "2"),),
                on_done=lambda report, error: done.append((report, error)),
            )
        )
        report, error = done[0]
        self.assertIsNone(error)
        self.assertIsNotNone(report)
        self.assertTrue(report.error)
        self.assertEqual(report.entries, ())


class TextViewTypingImpactTest(_PlatformBase):
    def setUp(self):
        super().setUp()
        self.tab_id = "base.resolved:system.ltx"
        self.document = self.open_tab()
        self.view = self.window.editor.get_tab(self.tab_id)
        self.assertIsNotNone(self.view)
        self.view.set_editable(True)

    def test_typed_field_edit_uses_impact_and_ask_dialog(self):
        self.set_policy(INHERITANCE_MODE_ASK)
        contexts = []

        def prompt(context):
            contexts.append(context)
            return {
                ("child", "k"): "1",
                ("leaf", "k"): "1",
            }

        self.api._prompt_resolved_inheritance = prompt
        new_text = TREE_TEXT.replace("k = 1", "k = 2", 1)
        self.view.editor.setText(new_text)
        self.assertTrue(self.view.flush_pending())

        self.assertEqual(len(contexts), 1)
        self.assertEqual(
            {
                (entry.section.lower(), entry.key.lower())
                for entry in contexts[0]["entries"]
            },
            {("child", "k"), ("leaf", "k")},
        )
        self.assertEqual(_line(self.document.current_text, "base", "k"), "2")
        self.assertEqual(_line(self.document.current_text, "child", "k"), "1")
        self.assertEqual(_line(self.document.current_text, "leaf", "k"), "1")
        self.assertEqual(_line(self.document.current_text, "override", "k"), "9")
        self.assertEqual(self.view.text(), self.document.current_text)
        snapshot = self.api.resolved_draft(self.tab_id)
        self.assertTrue(snapshot.sections)
        base_draft = self.api.project.get_draft(
            self._owner_paths["base"]
        )
        self.assertIsNotNone(base_draft)
        self.assertEqual(_line(base_draft.current_text, "base", "k"), "2")
        self.assertEqual(self.api.project.active.resolved_drafts, {})

    def test_typed_new_parent_key_asks_for_new_inheritors(self):
        self.set_policy(INHERITANCE_MODE_ASK)
        contexts = []

        def prompt(context):
            contexts.append(context)
            return {
                (entry.section.lower(), entry.key.lower()): "0.0"
                for entry in context["entries"]
            }

        self.api._prompt_resolved_inheritance = prompt
        self.view.editor.setText(
            TREE_TEXT.replace(
                "[base]\nk = 1\n",
                "[base]\nk = 1\nnewkey = 5\n",
                1,
            )
        )
        self.assertTrue(self.view.flush_pending())

        self.assertEqual(len(contexts), 1)
        entries = {
            (entry.section.lower(), entry.key.lower())
            for entry in contexts[0]["entries"]
        }
        self.assertIn(("child", "newkey"), entries)
        self.assertIn(("leaf", "newkey"), entries)
        self.assertEqual(_line(self.document.current_text, "base", "newkey"), "5")
        self.assertEqual(_line(self.document.current_text, "child", "newkey"), "0.0")
        self.assertEqual(_line(self.document.current_text, "leaf", "newkey"), "0.0")

    def test_typed_raw_comment_preserves_provenance_without_prompt(self):
        self.set_policy(INHERITANCE_MODE_ASK)

        def prompt(_context):
            raise AssertionError("не-полевая правка не должна спрашивать")

        self.api._prompt_resolved_inheritance = prompt
        self.view.editor.setText(
            TREE_TEXT.replace("[base]\nk = 1\n", "[base]\n; note\nk = 1\n", 1)
        )
        self.assertTrue(self.view.flush_pending())

        self.assertIn("; note", self.document.current_text)
        self.assertEqual(_line(self.document.current_text, "base", "k"), "1")
        snapshot = self.api.resolved_draft(self.tab_id)
        self.assertTrue(snapshot.sections)
        self.assertTrue(
            self.api.project.get_resolved_draft(self.tab_id).sections
        )

    def test_typed_field_cancel_reverts_view_and_document(self):
        self.set_policy(INHERITANCE_MODE_ASK)
        self.api._prompt_resolved_inheritance = lambda _context: None
        self.view.editor.setText(
            TREE_TEXT.replace("k = 1", "k = 2", 1)
        )
        self.view.flush_pending()

        self.assertEqual(self.document.current_text, TREE_TEXT)
        self.assertEqual(self.view.text(), TREE_TEXT)
        self.assertFalse(self.document.has_changes)


class DeleteFallbackImpactTest(_PlatformBase):
    def test_delete_local_override_falls_back_to_parent(self):
        base = ResolvedSection(
            "base",
            (),
            (_sv("k", "1", "base"),),
        )
        alt = ResolvedSection(
            "alt",
            (),
            (_sv("k", "3", "alt"),),
        )
        child = ResolvedSection(
            "child",
            ("base", "alt"),
            (_sv("k", "5", "child", "alt", ("child",)),),
        )
        text = (
            "[base]\n"
            "k = 1\n"
            "\n"
            "[alt]\n"
            "k = 3\n"
            "\n"
            "[child]\n"
            "k = 5\n"
        )
        tab_id = "base.resolved:fallback.ltx"
        document = self.open_tab(
            tab_id,
            text,
            sections=(base, alt, child),
        )
        done = []
        handle = self.api.apply_resolved_edits_async(
            tab_id,
            (ResolvedFieldEdit("child", "k", "delete", ""),),
            on_done=lambda ok, error: done.append((ok, error)),
        )
        self.assertIsNotNone(handle)
        self.assertEqual(done, [(True, None)])
        self.assertEqual(_line(document.current_text, "child", "k"), "3")
        snapshot = self.api.resolved_draft(tab_id)
        child_section = next(
            section for section in snapshot.sections
            if section.name == "child"
        )
        child_value = next(
            value for value in child_section.values
            if value.key == "k"
        )
        self.assertEqual(child_value.value, "3")


class ProvenanceLifecycleTest(unittest.TestCase):
    def test_prepare_impact_batch_target_requires_provenance(self):
        with self.assertRaises(ImpactUnavailableError):
            prepare_impact_batch_target(
                TREE_TEXT,
                (),
                (("base", "k", "set", "2"),),
            )
        with self.assertRaises(ImpactUnavailableError):
            prepare_impact_batch_target(
                "[renamed]\nk = 1\n",
                sections_from_sdk(_tree_sections()),
                (("base", "k", "set", "2"),),
            )

    def test_snapshot_sections_batch_undo_redo_reset_and_replace(self):
        sources = tuple([None] * (TREE_TEXT.count("\n") + 1))
        document = ResolvedDocumentSession(
            "tab",
            Path("system.ltx"),
            "[Res]system.ltx",
            TREE_TEXT,
            line_sources=sources,
            sections=_tree_sections(),
        )
        self.assertEqual(len(document.snapshot().sections), 4)
        core_sections = sections_from_sdk(_tree_sections())
        target = prepare_impact_batch_target(
            TREE_TEXT,
            core_sections,
            (("base", "k", "set", "2", None, ""),),
            default_mode=INHERITANCE_MODE_PROPAGATE,
        )
        prepared = prepared_field_batch_from_target(
            target,
            TREE_TEXT,
            sources,
        )
        self.assertTrue(document.apply(BatchFieldEditIntent(prepared)))
        self.assertEqual(_line(document.current_text, "child", "k"), "2")
        snapshot = document.snapshot()
        base = next(s for s in snapshot.sections if s.name == "base")
        self.assertEqual(
            next(v for v in base.values if v.key == "k").value,
            "2",
        )

        self.assertTrue(document.apply(UndoIntent()))
        self.assertEqual(document.current_text, TREE_TEXT)
        snapshot = document.snapshot()
        base = next(s for s in snapshot.sections if s.name == "base")
        self.assertEqual(
            next(v for v in base.values if v.key == "k").value,
            "1",
        )

        self.assertTrue(document.apply(RedoIntent()))
        self.assertEqual(_line(document.current_text, "child", "k"), "2")

        self.assertTrue(
            document.apply(
                ResetIntent(TREE_TEXT, persist=False, semantic_sections=())
            )
        )
        self.assertEqual(document.snapshot().sections, ())

        document.apply(
            ReplaceTextIntent(
                TREE_TEXT,
                persist=False,
                semantic_sections=_tree_sections(),
            )
        )
        self.assertEqual(len(document.snapshot().sections), 4)


class AdapterImpactContractTest(unittest.TestCase):
    def test_adapter_delegates_new_api_params(self):
        calls = []

        class _Platform:
            def apply_resolved_field_edit(self, tab_id, section, key, value,
                                          owner=None, *, inheritance_mode=None,
                                          blocking_value=""):
                calls.append(("sync", owner, inheritance_mode, blocking_value))
                return True

            def rename_resolved_field(self, tab_id, section, old_key, new_key,
                                      value, owner=None, *,
                                      inheritance_mode=None,
                                      blocking_value=""):
                calls.append(("rename", owner, inheritance_mode, blocking_value))
                return True

            def apply_resolved_field_edit_async(
                self, tab_id, section, key, value, on_done=None, owner=None,
                *, inheritance_mode=None, blocking_value=""
            ):
                calls.append(("async", owner, inheritance_mode, blocking_value))
                return True

            def rename_resolved_field_async(
                self, tab_id, section, old_key, new_key, value,
                on_done=None, owner=None, *, inheritance_mode=None,
                blocking_value=""
            ):
                calls.append(("rename_async", owner, inheritance_mode,
                              blocking_value))
                return True

            def analyze_resolved_edits_async(self, tab_id, edits, *,
                                              on_done=None, owner=None):
                calls.append(("analyze", owner, tuple(edits), on_done))
                return True

            def update_resolved_draft(
                self, tab_id, root_path, title, original_text, current_text,
                line_sources=(), line_edit=None, owner=None, sections=()
            ):
                calls.append(("update", owner, tuple(sections)))
                return True

            def open_resolved_tab(
                self, tab_id, title, text, line_sources, root_path,
                line_number=None, request_id=None, document_format=None,
                owner=None, sections=()
            ):
                calls.append(("open", owner, tuple(sections)))
                return True

        adapter = DocumentApiAdapter(_Platform())
        adapter.bind_owner("item_browser")
        self.assertTrue(adapter.apply_resolved_field_edit(
            "tab", "sec", "key", "val",
            inheritance_mode="ask",
            blocking_value="0.0",
        ))
        self.assertTrue(adapter.rename_resolved_field(
            "tab", "sec", "old", "new", "val",
            inheritance_mode="propagate_children",
            blocking_value="0.0",
        ))
        self.assertTrue(adapter.apply_resolved_field_edit_async(
            "tab", "sec", "key", "val",
            on_done=lambda *_args: None,
            inheritance_mode="ask",
            blocking_value="0.0",
        ))
        self.assertTrue(adapter.rename_resolved_field_async(
            "tab", "sec", "old", "new", "val",
            on_done=lambda *_args: None,
            inheritance_mode="ask",
            blocking_value="0.0",
        ))
        edits = (ResolvedFieldEdit("sec", "key", "set", "val"),)
        self.assertTrue(adapter.analyze_resolved_edits_async(
            "tab",
            edits,
            on_done=lambda *_args: None,
        ))
        section = _tree_sections()[0]
        self.assertTrue(adapter.update_resolved_draft(
            "tab",
            Path("system.ltx"),
            "Title",
            "old",
            "new",
            sections=(section,),
        ))
        self.assertTrue(adapter.open_resolved_tab(
            "tab",
            "Title",
            "text",
            (),
            Path("system.ltx"),
            sections=(section,),
        ))
        self.assertEqual(calls[0], ("sync", "item_browser", "ask", "0.0"))
        self.assertEqual(
            calls[1],
            ("rename", "item_browser", "propagate_children", "0.0"),
        )
        self.assertEqual(calls[2], ("async", "item_browser", "ask", "0.0"))
        self.assertEqual(
            calls[3],
            ("rename_async", "item_browser", "ask", "0.0"),
        )
        self.assertEqual(calls[4][0], "analyze")
        self.assertEqual(calls[4][1], "item_browser")
        self.assertEqual(calls[4][2], edits)
        self.assertEqual(calls[5], ("update", "item_browser", (section,)))
        self.assertEqual(calls[6], ("open", "item_browser", (section,)))


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Правки death_loot: пакет, диалог родителя, удаление и добавление."""

import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from sdk.features.documents import (
    ResolvedLtxResult,
    ResolvedSection,
    ResolvedSectionValue,
)
from modules.death_loot.domain import build_loot_model
from modules.death_loot.feature import DeathLootFeature
from modules.death_loot.window import PickerItem


class _Sub:
    def unsubscribe(self):
        pass


class _Events:
    def __init__(self):
        self.handlers = {}

    def subscribe(self, name, handler, priority=0):
        self.handlers[name] = handler
        return _Sub()


class _Ui:
    def __init__(self):
        self.active = True
        self.errors = []
        self.logs = []
        self.status = []
        self.window = None

    def project_name(self):
        return "test"

    def is_project_active(self):
        return self.active

    def workspace_forest(self):
        return None

    def project_overlay(self):
        return None

    def workspace_generation(self):
        return 1

    def show_error(self, text):
        self.errors.append(str(text))

    def log(self, text):
        self.logs.append(str(text))

    def set_status(self, text, timeout=0):
        self.status.append(str(text))

    def open_window(self, spec, widget):
        return True

    def close_module_window(self, key):
        return None


class _Documents:
    def __init__(self):
        self.calls = []
        self.update_calls = []
        self.analyze_calls = []
        self.analyze_done = None
        self.has_doc = True
        self.retained = []

    def has_resolved_document(self, tab_id):
        return self.has_doc

    def update_resolved_draft(
        self,
        tab_id,
        root_path,
        title,
        original_text,
        current_text,
        line_sources=(),
        line_edit=None,
        sections=(),
    ):
        self.update_calls.append(
            {
                "tab_id": tab_id,
                "root_path": root_path,
                "title": title,
                "original_text": original_text,
                "current_text": current_text,
                "line_sources": tuple(line_sources),
                "sections": tuple(sections),
            }
        )
        return True

    def apply_resolved_edits_async(
        self,
        tab_id,
        edits,
        *,
        on_done=None,
        on_progress=None,
    ):
        self.calls.append((tab_id, tuple(edits)))
        return object()

    def analyze_resolved_edits_async(
        self,
        tab_id,
        edits,
        *,
        on_done=None,
    ):
        self.analyze_calls.append((tab_id, tuple(edits)))
        if self.analyze_done is not None and on_done is not None:
            on_done(*self.analyze_done)
        return True

    def retain_resolved_document(self, tab_id):
        self.retained.append(tab_id)
        return True

    def release_resolved_document(self, tab_id):
        return True


class _Tasks:
    def __init__(self):
        self.process_calls = []

    def operation_active(self, key):
        return False

    def run(self, *args, **kwargs):
        return True

    def run_process(self, fn, *args, on_done=None, **kwargs):
        self.process_calls.append(
            (fn.__name__, kwargs.get("operation_key"))
        )
        result = fn(*args)
        if on_done is not None:
            on_done(result, None)
        return True


class _Capability:
    pass


class _Capabilities:
    def require(self, name, version=""):
        return _Capability()


class _FakeWindow:
    def __init__(self):
        self.refreshed = 0
        self.search_loading = []
        self.search_results = []

    def refresh_current_section(self):
        self.refreshed += 1

    def selected_section_name(self):
        return "parent"

    def set_search_loading(self, query):
        self.search_loading.append(query)

    def set_search_results(self, query, results, error=None):
        self.search_results.append((query, tuple(results), error))


def _model():
    return build_loot_model(
        (
            ResolvedSection(
                name="item_count",
                values=(
                    ResolvedSectionValue("item", "1, 1", "item_count"),
                ),
            ),
            ResolvedSection(
                name="clean_body",
                values=(),
            ),
            ResolvedSection(
                name="parent",
                values=(
                    ResolvedSectionValue(
                        "item",
                        "0.1",
                        "parent",
                        "",
                        ("parent",),
                    ),
                ),
            ),
            ResolvedSection(
                name="child",
                parents=("parent",),
                values=(
                    ResolvedSectionValue(
                        "item",
                        "0.1",
                        "parent",
                        "parent",
                        ("parent",),
                    ),
                ),
            ),
            ResolvedSection(
                name="other",
                parents=("parent",),
                values=(
                    ResolvedSectionValue(
                        "item",
                        "0.3",
                        "other",
                        "parent",
                        ("parent", "other"),
                    ),
                ),
            ),
        )
    )


def _feature():
    ctx = SimpleNamespace(
        capabilities=_Capabilities(),
        ui=_Ui(),
        events=_Events(),
        documents=_Documents(),
        tasks=_Tasks(),
        services=SimpleNamespace(),
    )
    feature = DeathLootFeature(ctx)
    feature._model = _model()
    feature._window = _FakeWindow()
    feature._tab_id = "resolved:death_generic.ltx"
    return feature


class DeathLootFeatureEditTest(unittest.TestCase):
    def test_edit_chance_uses_platform_ask_mode_single_edit(self):
        feature = _feature()
        feature._edit_chance("parent", "item", "0.7")
        tab_id, edits = feature.ctx.documents.calls[-1]
        self.assertEqual(tab_id, "resolved:death_generic.ltx")
        self.assertEqual(len(edits), 1)
        edit = edits[0]
        self.assertEqual(
            (edit.section, edit.key, edit.action, edit.value),
            ("parent", "item", "set", "0.7"),
        )
        self.assertEqual(edit.inheritance_mode, "ask")
        self.assertEqual(edit.blocking_value, "")
        # Наследники вычисляются платформой, а не модулем.
        self.assertEqual(
            [item.section for item in edits],
            ["parent"],
        )

    def test_invalid_chance_is_rejected(self):
        feature = _feature()
        feature._edit_chance("parent", "item", "1.5")
        self.assertEqual(feature.ctx.documents.calls, [])
        self.assertTrue(feature.ctx.ui.errors)

    def test_delete_sets_local_zero_with_default_mode(self):
        feature = _feature()
        feature._delete_item("child", "item")
        _tab_id, edits = feature.ctx.documents.calls[-1]
        self.assertEqual(
            [(edit.section, edit.key, edit.value) for edit in edits],
            [("child", "item", "0.0")],
        )
        self.assertIsNone(edits[0].inheritance_mode)
        self.assertEqual(edits[0].blocking_value, "")

    def test_add_item_defaults_and_tables(self):
        feature = _feature()
        feature._add_item("child", "new_item")
        _tab_id, edits = feature.ctx.documents.calls[-1]
        self.assertEqual(
            [
                (
                    edit.section,
                    edit.key,
                    edit.value,
                    edit.inheritance_mode,
                    edit.blocking_value,
                )
                for edit in edits
            ],
            [
                ("child", "new_item", "1.0", "propagate_children", "0.0"),
                ("item_count", "new_item", "1, 1", "preserve_children", "0.0"),
                ("clean_body", "new_item", "0.0", "preserve_children", "0.0"),
            ],
        )

    def test_uses_edit_modes_and_no_manual_child_edit(self):
        feature = _feature()
        feature._item_meta = {
            "drug_coagulant": PickerItem(
                "drug_coagulant",
                "Коагулант",
                "i_medical",
                max_uses=5,
            )
        }
        feature._model = build_loot_model(
            (
                ResolvedSection(
                    name="item_count",
                    values=(
                        ResolvedSectionValue(
                            "drug_coagulant__1",
                            "1, 1",
                            "item_count",
                        ),
                    ),
                ),
                ResolvedSection(name="clean_body", values=()),
                ResolvedSection(
                    name="parent",
                    values=(
                        ResolvedSectionValue(
                            "drug_coagulant__1",
                            "0.1",
                            "parent",
                            chain=("parent",),
                        ),
                    ),
                ),
                ResolvedSection(
                    name="child",
                    parents=("parent",),
                    values=(
                        ResolvedSectionValue(
                            "drug_coagulant__1",
                            "0.1",
                            "parent",
                            "parent",
                            ("parent",),
                        ),
                    ),
                ),
            )
        )
        feature._edit_uses("parent", "drug_coagulant__1", "3")
        _tab_id, edits = feature.ctx.documents.calls[-1]
        self.assertEqual(
            [
                (
                    edit.section,
                    edit.key,
                    edit.action,
                    edit.value,
                    edit.inheritance_mode,
                    edit.blocking_value,
                )
                for edit in edits
            ],
            [
                (
                    "parent",
                    "drug_coagulant__1",
                    "delete",
                    "",
                    "preserve_children",
                    "",
                ),
                (
                    "parent",
                    "drug_coagulant__3",
                    "set",
                    "0.1",
                    "preserve_children",
                    "0.0",
                ),
                (
                    "item_count",
                    "drug_coagulant__3",
                    "set",
                    "1, 1",
                    "preserve_children",
                    "0.0",
                ),
                (
                    "clean_body",
                    "drug_coagulant__3",
                    "set",
                    "0.0",
                    "preserve_children",
                    "0.0",
                ),
            ],
        )
        self.assertEqual(
            [
                edit.section
                for edit in edits
                if edit.section == "child"
            ],
            [],
        )

    def test_uses_edit_inherited_old_key_sets_zero_preserve(self):
        feature = _feature()
        feature._item_meta = {
            "drug_coagulant": PickerItem(
                "drug_coagulant",
                "Коагулант",
                "i_medical",
                max_uses=5,
            )
        }
        feature._model = build_loot_model(
            (
                ResolvedSection(name="item_count", values=()),
                ResolvedSection(name="clean_body", values=()),
                ResolvedSection(
                    name="base",
                    values=(
                        ResolvedSectionValue(
                            "drug_coagulant__1",
                            "0.1",
                            "base",
                            chain=("base",),
                        ),
                    ),
                ),
                ResolvedSection(
                    name="child",
                    parents=("base",),
                    values=(
                        ResolvedSectionValue(
                            "drug_coagulant__1",
                            "0.1",
                            "base",
                            "base",
                            ("base",),
                        ),
                    ),
                ),
            )
        )
        feature._edit_uses("child", "drug_coagulant__1", "3")
        _tab_id, edits = feature.ctx.documents.calls[-1]
        old_edit = edits[0]
        self.assertEqual(
            (
                old_edit.section,
                old_edit.key,
                old_edit.action,
                old_edit.value,
            ),
            ("child", "drug_coagulant__1", "set", "0.0"),
        )
        self.assertEqual(old_edit.inheritance_mode, "preserve_children")
        new_edit = edits[1]
        self.assertEqual(
            (
                new_edit.section,
                new_edit.key,
                new_edit.value,
                new_edit.inheritance_mode,
                new_edit.blocking_value,
            ),
            (
                "child",
                "drug_coagulant__3",
                "0.1",
                "preserve_children",
                "0.0",
            ),
        )

    def test_global_search_coalesces_intermediate_queries(self):
        class _DeferredTasks:
            def __init__(self):
                self.calls = []
                self.jobs = []

            def operation_active(self, key):
                return False

            def run(self, *args, **kwargs):
                return True

            def run_process(self, fn, *args, on_done=None, **kwargs):
                self.calls.append(
                    (fn.__name__, kwargs.get("operation_key"))
                )
                self.jobs.append((fn, args, on_done))
                return SimpleNamespace(cancel=lambda: None)

            def finish(self, index):
                fn, args, on_done = self.jobs[index]
                on_done(fn(*args), None)

        feature = _feature()
        tasks = _DeferredTasks()
        feature.ctx.tasks = tasks
        feature._model = _model()
        feature._item_meta = {
            "item": PickerItem(
                "item",
                "Raid item",
                "i_medical",
            )
        }
        feature._known_sections = (
            "base",
            "parent",
            "child",
            "item",
        )
        feature._generation = "1"
        feature._search_global("r", ())
        feature._search_global("ra", ())
        feature._search_global("raid", ())
        # Пока активен первый поиск, промежуточные не запускаются.
        self.assertEqual(len(tasks.calls), 1)
        tasks.finish(0)
        # После завершения старого запускается только последний запрос.
        self.assertEqual(len(tasks.calls), 2)
        self.assertIn("raid", tasks.calls[-1][1])
        tasks.finish(1)
        query, results, error = feature._window.search_results[-1]
        self.assertEqual(query, "raid")
        self.assertIsNone(error)
        self.assertTrue(results)

    def test_global_search_runs_in_process_worker(self):
        feature = _feature()
        feature._model = _model()
        feature._item_meta = {
            "bandage": PickerItem(
                "bandage",
                "Бинт",
                "i_medical",
            )
        }
        feature._known_sections = (
            "base",
            "parent",
            "child",
            "bandage",
        )
        feature._generation = "1"
        feature._search_global("бинт", ("i_medical",))
        self.assertEqual(
            feature.ctx.tasks.process_calls[-1][0],
            "search_loot_model_process_job",
        )
        self.assertEqual(feature._window.search_loading, ["бинт"])
        query, results, error = feature._window.search_results[-1]
        self.assertEqual(query, "бинт")
        self.assertIsNone(error)
        self.assertTrue(
            all(
                result.item_id == "bandage"
                for result in results
            )
        )

    def test_add_item_with_custom_parameters(self):
        feature = _feature()
        feature._add_item(
            "child",
            "new_item",
            "0.5",
            "2, 3",
        )
        _tab_id, edits = feature.ctx.documents.calls[-1]
        self.assertEqual(
            [
                (edit.section, edit.key, edit.value)
                for edit in edits
            ],
            [
                ("child", "new_item", "0.5"),
                ("item_count", "new_item", "2, 3"),
                ("clean_body", "new_item", "0.0"),
            ],
        )
        self.assertEqual(edits[0].inheritance_mode, "propagate_children")
        self.assertEqual(edits[0].blocking_value, "0.0")

    def test_add_item_respects_excluded_sections(self):
        feature = _feature()
        feature._add_item(
            "parent",
            "new_item",
            "0.5",
            "1, 1",
            None,
            ("other",),
        )
        _tab_id, edits = feature.ctx.documents.calls[-1]
        self.assertEqual(
            [
                (edit.section, edit.key, edit.value)
                for edit in edits
            ],
            [
                ("parent", "new_item", "0.5"),
                ("item_count", "new_item", "1, 1"),
                ("clean_body", "new_item", "0.0"),
                ("other", "new_item", "0.0"),
            ],
        )
        self.assertEqual(edits[0].inheritance_mode, "propagate_children")
        self.assertEqual(edits[0].blocking_value, "0.0")
        excluded = edits[-1]
        self.assertEqual(excluded.inheritance_mode, "preserve_children")
        self.assertEqual(excluded.blocking_value, "0.0")
        # Исключение идёт после основной правки, чтобы перекрыть
        # сгенерированную платформой правку наследника.
        self.assertGreater(
            [edit.section for edit in edits].index("other"),
            [edit.section for edit in edits].index("parent"),
        )

    def test_add_item_never_excludes_target(self):
        feature = _feature()
        feature._add_item(
            "parent",
            "new_item",
            "0.5",
            "1, 1",
            None,
            ("parent", "PARENT"),
        )
        _tab_id, edits = feature.ctx.documents.calls[-1]
        self.assertEqual(
            [edit.section for edit in edits],
            ["parent", "item_count", "clean_body"],
        )

    def test_preview_add_item_analyzes_with_platform_propagate(self):
        feature = _feature()
        report = SimpleNamespace(entries=(), error="", mode="propagate_children")
        feature.ctx.documents.analyze_done = (report, None)
        received = []
        feature._preview_add_item(
            "parent",
            "drug_coagulant__3",
            "0.5",
            lambda report, error: received.append((report, error)),
        )
        tab_id, edits = feature.ctx.documents.analyze_calls[-1]
        self.assertEqual(tab_id, "resolved:death_generic.ltx")
        self.assertEqual(len(edits), 1)
        edit = edits[0]
        self.assertEqual(
            (
                edit.section,
                edit.key,
                edit.action,
                edit.value,
                edit.inheritance_mode,
                edit.blocking_value,
            ),
            (
                "parent",
                "drug_coagulant__3",
                "set",
                "0.5",
                "propagate_children",
                "0.0",
            ),
        )
        self.assertEqual(received, [(report, None)])

    def test_ensure_document_passes_sections(self):
        feature = _feature()
        feature.ctx.documents.has_doc = False
        section = ResolvedSection(
            name="base",
            values=(
                ResolvedSectionValue(
                    "bandage",
                    "0.05",
                    "base",
                    chain=("base",),
                ),
            ),
        )
        result = ResolvedLtxResult(
            text="[base]\nbandage = 0.05\n",
            line_sources=(None, None),
            sections=(section,),
        )
        feature._ensure_document(
            {
                "tab_id": "resolved:death_generic.ltx",
                "root": Path("death_generic.ltx"),
                "title": "[Res]death_generic.ltx",
                "result": result,
            }
        )
        call = feature.ctx.documents.update_calls[-1]
        self.assertEqual(call["sections"], (section,))
        self.assertEqual(call["line_sources"], (None, None))
        self.assertEqual(
            feature.ctx.documents.retained,
            ["resolved:death_generic.ltx"],
        )

    def test_count_edit_validated(self):
        feature = _feature()
        feature._edit_count("item", "2, 3")
        _tab_id, edits = feature.ctx.documents.calls[-1]
        self.assertEqual(
            [(edit.section, edit.key, edit.value) for edit in edits],
            [("item_count", "item", "2, 3")],
        )
        feature._edit_count("item", "bad")
        self.assertEqual(len(feature.ctx.documents.calls), 1)


if __name__ == "__main__":
    unittest.main()

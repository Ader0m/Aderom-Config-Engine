# -*- coding: utf-8 -*-
"""P2-02: единый движок правки строк/полей/секций.

Проверяет:
- ядро (`core.patching.ltx.document`) — единственная реализация правки
  строк и полей, а `app.documents` использует её через порт;
- `edit_section_text` в ядре заменён публичным адаптером над движком;
- в карточке `item_browser` нет отдельного `edit_section_text` и inline
  подгонки `fit_sources`;
- разбор/правка сохраняют семантику последнего объявления секции и
  карты `line_sources`.
"""

import ast
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401

from app.documents import (
    BatchFieldEditIntent,
    ResolvedDocumentSession,
    apply_line_edit as app_apply_line_edit,
    fit_sources as app_fit_sources,
    prepare_impact_batch_target,
    prepare_line_edit,
    prepared_field_batch_from_target,
    sections_from_sdk,
)
from sdk.features.documents import ResolvedSection, ResolvedSectionValue
from core.api.documents import (
    apply_line_edit as port_apply_line_edit,
    edit_ltx_field,
    edit_ltx_section_text,
    edit_section_text as port_edit_section_text,
    fit_sources as port_fit_sources,
)
from core.patching.ltx.document import (
    apply_line_edit as core_apply_line_edit,
    edit_ltx_field as core_edit_ltx_field,
)


def _top_level_functions(relative):
    source = (SRC / relative).read_text(encoding="utf-8-sig")
    tree = ast.parse(source)
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _source(relative):
    return (SRC / relative).read_text(encoding="utf-8-sig")


class EditEngineCanonicalEntryTest(unittest.TestCase):
    def test_app_reuses_canonical_core_functions(self):
        self.assertIs(app_apply_line_edit, core_apply_line_edit)
        self.assertIs(app_apply_line_edit, port_apply_line_edit)
        self.assertIs(app_fit_sources, port_fit_sources)

    def test_core_line_edit_all_actions_and_source_map(self):
        text = "[a]\nx = 1\ny = 2\n"
        sources = ("s0", "s1", "s2", "s3")

        updated, updated_sources = core_apply_line_edit(
            text,
            sources,
            "replace",
            2,
            "x = 9",
        )
        self.assertEqual(updated, "[a]\nx = 9\ny = 2\n")
        self.assertIs(updated_sources, sources)

        inserted, inserted_sources = core_apply_line_edit(
            updated,
            updated_sources,
            "insert",
            2,
            "z = 3",
        )
        self.assertEqual(inserted.split("\n")[1], "x = 9")
        self.assertEqual(inserted.split("\n")[2], "z = 3")
        self.assertEqual(len(inserted_sources), 5)
        self.assertIsNone(inserted_sources[2])

        deleted, deleted_sources = core_apply_line_edit(
            inserted,
            inserted_sources,
            "delete",
            3,
        )
        self.assertEqual(deleted, "[a]\nx = 9\ny = 2\n")
        self.assertEqual(len(deleted_sources), 4)

    def test_core_line_edit_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            core_apply_line_edit("[a]\n", (None, None), "replace", 0, "x")
        with self.assertRaises(ValueError):
            core_apply_line_edit("[a]\n", (None, None), "replace", 1, "a\nb")
        with self.assertRaises(ValueError):
            core_apply_line_edit("[a]\n", (None, None), "unknown", 1, "x")

    def test_prepare_line_edit_uses_canonical_replace_path(self):
        prepared = prepare_line_edit(
            "[a]\nkind = i_food\n",
            (),
            "replace",
            2,
            "kind = i_med",
            section="a",
        )
        self.assertEqual(prepared.new_text, "[a]\nkind = i_med\n")
        self.assertEqual(prepared.new_sources, (None, None, None))

    def test_field_engine_last_declaration_and_insert_tail(self):
        text = (
            "[item]\n"
            "kind = first\n"
            "[item]\n"
            "kind = second\n"
            "cost = 1\n"
            "\n"
            "[next]\n"
            "x = 1\n"
        )
        result = edit_ltx_field(
            text,
            (),
            "item",
            "kind",
            "third",
        )
        self.assertEqual(result.action, "replace")
        self.assertEqual(result.line_number, 4)
        self.assertEqual(result.new_text.split("\n")[3], "kind = third")

        missing = edit_ltx_field(
            text,
            (),
            "item",
            "weight",
            "2",
        )
        self.assertEqual(missing.action, "insert")
        self.assertEqual(missing.line_number, 5)
        lines = missing.new_text.split("\n")
        self.assertEqual(lines[5], "weight = 2")
        self.assertEqual(lines[6], "")

    def test_rename_and_delete_use_same_field_engine(self):
        text = "[item]\nkind = i_food\ncost = 10\n"
        renamed = edit_ltx_field(
            text,
            (),
            "item",
            "item_kind",
            "i_med",
            old_key="kind",
        )
        self.assertEqual(
            renamed.new_text,
            "[item]\nitem_kind = i_med\ncost = 10\n",
        )
        deleted = edit_ltx_field(
            renamed.new_text,
            (),
            "item",
            "cost",
            action="delete",
        )
        self.assertEqual(deleted.new_text, "[item]\nitem_kind = i_med\n")
        with self.assertRaises(ValueError):
            edit_ltx_field(
                deleted.new_text,
                (),
                "item",
                "cost",
                action="delete",
            )

    def test_public_section_adapter_delegates_to_canonical_engine(self):
        text = "[item]\r\nkind = i_food\r\n"
        direct = edit_ltx_section_text(
            text,
            "item",
            "kind",
            "replace",
            new_line="kind = i_med",
        )
        adapted = port_edit_section_text(
            text,
            "item",
            "kind",
            "replace",
            new_line="kind = i_med",
        )
        self.assertEqual(adapted, direct)
        self.assertEqual(adapted, "[item]\r\nkind = i_med\r\n")
        self.assertIsNone(
            port_edit_section_text(
                text,
                "item",
                "missing",
                "delete",
            )
        )

    def test_impact_batch_and_document_share_result(self):
        text = "[item]\nkind = i_food\n\n[next]\nx = 1\n"
        sections = sections_from_sdk(
            (
                ResolvedSection(
                    "item",
                    (),
                    (
                        ResolvedSectionValue(
                            "kind",
                            "i_food",
                            "item",
                            "",
                            ("item",),
                        ),
                    ),
                ),
                ResolvedSection(
                    "next",
                    (),
                    (
                        ResolvedSectionValue(
                            "x",
                            "1",
                            "next",
                            "",
                            ("next",),
                        ),
                    ),
                ),
            )
        )
        target = prepare_impact_batch_target(
            text,
            sections,
            (("item", "kind", "set", "i_med"),),
        )
        prepared = prepared_field_batch_from_target(target, text, ())
        direct = core_edit_ltx_field(
            text,
            (),
            "item",
            "kind",
            "i_med",
        )
        self.assertEqual(prepared.new_text, direct.new_text)

        document = ResolvedDocumentSession(
            "tab",
            Path("system.ltx"),
            "[Res]system.ltx",
            text,
        )
        self.assertTrue(document.apply(BatchFieldEditIntent(prepared)))
        self.assertEqual(document.current_text, direct.new_text)
        self.assertEqual(document.line_sources, prepared.new_sources)

        document2 = ResolvedDocumentSession(
            "tab",
            Path("system.ltx"),
            "[Res]system.ltx",
            text,
        )
        target_new = prepare_impact_batch_target(
            text,
            sections,
            (("item", "weight", "set", "3"),),
        )
        prepared_new = prepared_field_batch_from_target(
            target_new,
            text,
            (),
        )
        direct_new = core_edit_ltx_field(
            text,
            (),
            "item",
            "weight",
            "3",
        )
        # Новое поле другой секции не совпадает, но движок impact-плана и
        # документ обязаны вести себя одинаково.
        self.assertEqual(direct_new.action, "insert")
        self.assertIn("weight = 3", prepared_new.new_text)
        self.assertTrue(document2.apply(BatchFieldEditIntent(prepared_new)))
        self.assertEqual(document2.current_text, direct_new.new_text)

    def test_session_fits_line_sources_via_canonical_helper(self):
        document = ResolvedDocumentSession(
            "tab",
            Path("system.ltx"),
            "[Res]system.ltx",
            "[a]\nx = 1\ny = 2\n",
            line_sources=(),
        )
        self.assertEqual(len(document.line_sources), document.line_count)
        self.assertEqual(
            document.snapshot().line_sources,
            (None, None, None, None),
        )

    def test_core_line_edit_field_engine_same_result_object(self):
        result = core_edit_ltx_field(
            "[a]\nx = 1\n",
            (),
            "a",
            "x",
            "2",
        )
        self.assertEqual(result.new_text, "[a]\nx = 2\n")


class EditEngineDuplicateAuditTest(unittest.TestCase):
    def test_card_has_no_edit_section_text_or_inline_fit(self):
        viewer = _source("modules/item_browser/item_viewer.py")
        self.assertNotIn("edit_section_text", viewer)
        self.assertNotIn("fitted_sources", viewer)
        self.assertNotIn("while len(fitted_sources)", viewer)
        self.assertNotIn("from core", viewer)

    def test_core_document_has_single_edit_engine(self):
        names = _top_level_functions("core/patching/ltx/document.py")
        self.assertNotIn("edit_section_text", names)
        for expected in (
            "apply_line_edit",
            "fit_sources",
            "edit_ltx_field",
            "edit_ltx_section_text",
            "prepare_line_edit",
        ):
            self.assertIn(expected, names)

    def test_app_documents_delegates_instead_of_duplicating(self):
        names = _top_level_functions("app/documents.py")
        self.assertNotIn("fit_sources", names)
        self.assertNotIn("apply_line_edit", names)
        self.assertNotIn("_replace_line_text", names)
        self.assertNotIn("prepare_field_edit", names)
        self.assertNotIn("prepare_field_edit_job", names)
        self.assertNotIn("prepare_field_edits_batch", names)
        self.assertIn("prepare_line_edit", names)
        self.assertIn("prepare_impact_batch_target", names)
        self.assertIn("prepared_field_batch_from_target", names)
        self.assertIn("prepare_line_edit_target_job", names)

    def test_resolve_services_uses_canonical_engine(self):
        source = _source("core/services/resolve.py")
        self.assertNotIn("edit_section_text", source)
        self.assertIn("edit_ltx_section_text", source)

    def test_card_snapshot_does_not_fit_sources_inline(self):
        from modules.item_browser.item_viewer import ItemViewerFeature

        feature = object.__new__(ItemViewerFeature)
        snapshot = ItemViewerFeature._root_snapshot(
            feature,
            None,
            "[a]\nx = 1\n",
            (),
            None,
            resolved=True,
        )
        # Подгонка карты источников — ответственность канонического
        # движка/документа, а не модуля.
        self.assertEqual(snapshot["line_sources"], ())
        document = ResolvedDocumentSession(
            "tab",
            Path("system.ltx"),
            "[Res]system.ltx",
            snapshot["text"],
            line_sources=snapshot["line_sources"],
        )
        self.assertEqual(
            document.snapshot().line_sources,
            (None, None, None),
        )


if __name__ == "__main__":
    unittest.main()

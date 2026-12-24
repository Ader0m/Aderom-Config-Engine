# -*- coding: utf-8 -*-
"""P1-06: единый LTX/DLTX-парсер и SDK-проекция.

Проверяет:
- зеркальные функции SDK-проекции и ядрового парсера дают одинаковый
  результат, включая граничные случаи;
- `section_block` через SDK-проекцию совпадает с моделью документа;
- канонический парсер совпадает с зеркальными функциями Resolver4;
- частные парсеры LTX/DLTX/секций удалены, повторный `parse_key_line`
  в ядре отсутствует.
"""

import ast
import importlib.util
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401

from core.patching.ltx.document import (
    parse_key_line as core_parse_key_line,
    parse_ltx_document as core_parse_ltx_document,
    parse_section_header as core_parse_section_header,
    parse_value as core_parse_value,
    split_csv as core_split_csv,
)
from core.tools.fs import strip_comments as core_strip_comments
from sdk.features.documents import (
    declared_sections,
    field_line,
    parse_key_line as sdk_parse_key_line,
    parse_ltx_document as sdk_parse_ltx_document,
    parse_section_header as sdk_parse_section_header,
    parse_value as sdk_parse_value,
    section_at_line,
    section_block,
    section_bounds,
    split_csv as sdk_split_csv,
    strip_comments as sdk_strip_comments,
)


SAMPLES = [
    "",
    "\n; only comment\n",
    "[a]\n",
    "  [SEC] ; comment\nkey = value\n",
    "[base]:p1, p2\n"
    "x = 1 ; tail\n"
    'y = "a ; b"\n'
    "z =\n"
    "w\n"
    "!del = old\n"
    ">list = a\n"
    "<list = b\n\n"
    "[child]:base\n"
    "k = v\n",
    "[A]\nx = 1\n[a]\nx = 2\ny = 3\n",
    "[a]:p, !q\nx = 1\n",
    "[base]\n![override]\n@[safe]\n!![deleted]\n",
    "[a]\nx = 1\n!![b]\ny = 2\n",
    '#include "a.ltx"\n# include b.ltx\n[a]\nx = 1\n',
    '[sec]\ntext = "first\n  second\nthird"   \nnext = 1\n',
    '[sec]\ntext = "unterminated\nstill\n',
    "[item]\nkind = a\n!![item]\nkind = b\n[next]\nkind = c\n",
    "  [Item] ; comment\nx=1\n ![other]:item\n y=2\n @[item]\nz=3\n",
    "[a]\r\nx = 1\r\n[b]:a\r\ny = 2\r\n",
    "[]\n[a]\nx=1\n[]\n[b]\n",
    "[a]\nx = \"a = b\" ; c\n[q]\n>k = 1\n",
    "not a section\nkey = value\n[a]\n=bad\nkey=\n",
]

SECTION_NAMES = [
    "",
    "missing",
    "A",
    "ITEM",
    "item",
    "base",
    "override",
    "safe",
    "deleted",
    "b",
    "child",
    "q",
    " sec ",
]


def _entry_tuple(entry):
    return (
        entry.key,
        entry.value,
        entry.operation,
        entry.line_number,
        entry.raw,
        entry.multiline,
    )


class ParserMirrorParityTest(unittest.TestCase):
    def _assert_document_equal(self, left, right):
        self.assertEqual(left.text, right.text)
        self.assertEqual(left.deleted_sections, right.deleted_sections)
        self.assertEqual(left.includes, right.includes)
        self.assertEqual(left.diagnostics, right.diagnostics)
        self.assertEqual(left.headers, right.headers)
        self.assertEqual(set(left.sections), set(right.sections))
        for name, section in left.sections.items():
            other = right.sections[name]
            self.assertEqual(section.name, other.name)
            self.assertEqual(section.header_kind, other.header_kind)
            self.assertEqual(section.parents, other.parents)
            self.assertEqual(section.line_number, other.line_number)
            self.assertEqual(
                [_entry_tuple(e) for e in section.entries],
                [_entry_tuple(e) for e in other.entries],
            )
            self.assertEqual(
                section.effective_parents(),
                other.effective_parents(),
            )
            view = section.view()
            other_view = other.view()
            self.assertEqual(view.present, other_view.present)
            self.assertEqual(view.deleted, other_view.deleted)
            self.assertEqual(view.list_ops, other_view.list_ops)
            self.assertEqual(view.is_empty, other_view.is_empty)
        for line_number in range(0, left.text.count("\n") + 3):
            self.assertEqual(
                left.section_at_line(line_number),
                right.section_at_line(line_number),
            )
        for name in SECTION_NAMES:
            self.assertEqual(
                left.section_bounds(name),
                right.section_bounds(name),
            )
            self.assertEqual(
                left.section_block(name),
                right.section_block(name),
            )
            self.assertEqual(
                left.field_line(name, "x"),
                right.field_line(name, "x"),
            )
            self.assertEqual(
                left.field_line(name, "kind"),
                right.field_line(name, "kind"),
            )
        self.assertEqual(
            declared_sections(left.text),
            declared_sections(right.text),
        )

    def test_document_model_mirror_matches_core(self):
        for text in SAMPLES:
            with self.subTest(text=text):
                self._assert_document_equal(
                    core_parse_ltx_document(text),
                    sdk_parse_ltx_document(text),
                )

    def test_line_parser_mirrors_match_core(self):
        headers = [
            "[sec]",
            "![sec]",
            "@[sec]",
            "!![sec]",
            "[child]:p1, p2",
            "  [sec] ; tail",
            "[sec]:",
            "[]",
            "[sec",
            "![",
            "not a section",
            "",
        ]
        for line in headers:
            with self.subTest(header=line):
                self.assertEqual(
                    core_parse_section_header(line),
                    sdk_parse_section_header(line),
                )

        keys = [
            "key = value",
            "key= value ; tail",
            "!key = old",
            ">list = a",
            "<list = b",
            "key",
            "key =",
            "= value",
            "",
            "![sec]",
            "!![sec]",
            "@[sec]",
            'key = "a = b"',
            'key = "a b"',
            "spaced key = v",
        ]
        for line in keys:
            with self.subTest(key_line=line):
                self.assertEqual(
                    core_parse_key_line(line),
                    sdk_parse_key_line(line),
                )

        values = [
            "",
            "  a   b  ",
            '"a b"',
            '"a ; b"',
            'a"b c"d',
            'open "quote',
            '"a\n b"',
        ]
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(
                    core_parse_value(value),
                    sdk_parse_value(value),
                )

        csvs = [
            "",
            "a,b",
            "a, b , ",
            '"a,b",c',
            '"a;b", c',
            "a,,b",
        ]
        for value in csvs:
            with self.subTest(csv=value):
                self.assertEqual(
                    core_split_csv(value),
                    sdk_split_csv(value),
                )

        lines = [
            "key = value ; tail",
            'key = "a ; b" // tail',
            "// comment",
            "; comment",
            "x = 'a;b'",
            "no comment",
            "",
        ]
        for line in lines:
            with self.subTest(comment_line=line):
                self.assertEqual(
                    core_strip_comments(line),
                    sdk_strip_comments(line),
                )

    def test_section_block_mirrors_document_model(self):
        for text in SAMPLES:
            document = sdk_parse_ltx_document(text)
            for name in SECTION_NAMES:
                with self.subTest(text=text, section=name):
                    self.assertEqual(
                        section_block(text, name),
                        document.section_block(name),
                    )
                    self.assertEqual(
                        section_bounds(text, name),
                        document.section_bounds(name),
                    )
                    self.assertEqual(
                        field_line(text, name, "x"),
                        document.field_line(name, "x"),
                    )
            for line_number in range(0, text.count("\n") + 3):
                self.assertEqual(
                    section_at_line(text, line_number),
                    document.section_at_line(line_number),
                )

    def test_core_parser_matches_resolver4_value_mirror(self):
        path = SRC / "core" / "resolver" / "Resolver4.py"
        spec = importlib.util.spec_from_file_location(
            "_resolver4_for_parity",
            path,
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        samples = [
            "",
            "  a   b  ",
            '  "a   b"  ',
            '"a ; b"',
            "a\tb",
            'open "quote',
            '"first\nsecond"',
            "  ",
        ]
        for raw in samples:
            with self.subTest(value=raw):
                expected_text, expected_inside = module._parse_value(raw)
                core_text, core_inside = core_parse_value(raw)
                sdk_text, sdk_inside = sdk_parse_value(raw)
                self.assertEqual(core_text or "", expected_text)
                self.assertEqual(core_inside, expected_inside)
                self.assertEqual(sdk_text or "", expected_text)
                self.assertEqual(sdk_inside, expected_inside)


class ModuleParserUnificationTest(unittest.TestCase):
    def _source(self, relative):
        return (SRC / relative).read_text(encoding="utf-8-sig")

    def _top_level_function_names(self, relative):
        tree = ast.parse(self._source(relative))
        return [
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]

    def test_core_has_single_parse_key_line_definition(self):
        names = self._top_level_function_names("core/patching/ltx/document.py")
        self.assertEqual(names.count("parse_key_line"), 1)

    def test_modules_and_catalog_use_sdk_projection(self):
        item_viewer = self._source("modules/item_browser/item_viewer.py")
        self.assertIn("section_block", item_viewer)
        self.assertNotIn("def _section_block", item_viewer)
        self.assertNotIn("from core", item_viewer)

        catalog = self._source("modules/item_browser/domain/catalog.py")
        self.assertIn("from sdk.features.documents import", catalog)
        self.assertNotIn("def _section_block", catalog)
        self.assertNotIn("from core.api.documents import", catalog)
        self.assertNotIn("re.compile(", catalog)

        sections = self._source("modules/ogg_editor/sections.py")
        self.assertIn("from sdk.features.documents import", sections)
        self.assertNotIn("def _parse_document", sections)
        self.assertNotIn("_SECTION_RE", sections)
        self.assertNotIn("_KEY_RE", sections)
        self.assertNotIn("from core", sections)

    def test_graph_uses_canonical_parser(self):
        graph = self._source("core/tree/graph.py")
        self.assertIn("parse_section_header", graph)
        self.assertIn("parse_key_line", graph)
        self.assertNotIn("parents_part.split", graph)
        self.assertNotIn('s.split("=", 1)', graph)


class OggSectionProjectionTest(unittest.TestCase):
    def test_ogg_section_fields_use_canonical_projection(self):
        from modules.ogg_editor.sections import (
            parse_section_field_refs,
            parse_section_fields,
        )

        text = (
            "[base] ; comment\n"
            "snd_shoot = weapon\\shot ; tail\n"
            "snd_reload = weapon\\reload\n"
            "[child]:base\n"
            "snd_shoot = weapon\\child ; override\n"
            "cost = 10\n"
        )
        self.assertEqual(
            parse_section_fields(text, "child"),
            [
                ("snd_shoot", "weapon\\child"),
                ("snd_reload", "weapon\\reload"),
                ("cost", "10"),
            ],
        )
        refs = parse_section_field_refs(text, "CHILD")
        self.assertEqual(
            [(key, value, line) for key, value, line, _raw in refs],
            [
                ("snd_shoot", "weapon\\child", 5),
                ("snd_reload", "weapon\\reload", 3),
                ("cost", "10", 6),
            ],
        )
        self.assertEqual(
            parse_section_fields(text, "missing"),
            [],
        )


if __name__ == "__main__":
    unittest.main()

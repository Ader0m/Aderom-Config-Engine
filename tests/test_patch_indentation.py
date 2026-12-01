# -*- coding: utf-8 -*-
"""Выравнивание отступов в полной копии LTX-патча."""

import tempfile
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401

from core.models import LineSource
from core.patching.ltx.formatting import format_ltx_indentation
from core.patching.ltx.override import LtxOverrideService
from core.patching.models import PatchOptions


class Forest:
    def __init__(self, config_dir, files):
        self.scan_dir = str(config_dir)
        self.files = list(files)
        self.xml_files = []
        self.include_parents = {}
        self.rel_paths = {
            path: str(path.relative_to(config_dir)).replace("/", "\\")
            for path in files
        }


class FormatLtxIndentationTest(unittest.TestCase):
    def test_section_body_uses_existing_indentation(self):
        text = (
            "[item]\n"
            "\tx = 1\n"
            "y = 2\n"
            "\tz = 3\n"
            "\n"
            "[other]\n"
            "a = 1\n"
        )

        formatted = format_ltx_indentation(text)

        self.assertIn("[item]\n\tx = 1\n\ty = 2\n\tz = 3\n", formatted)
        self.assertIn("[other]\n\ta = 1\n", formatted)

    def test_unindented_section_gets_base_tab(self):
        text = "[item]\nx = 1\ny = 2\n"

        self.assertEqual(
            format_ltx_indentation(text),
            "[item]\n\tx = 1\n\ty = 2\n",
        )

    def test_section_without_indent_uses_base_tab(self):
        text = "[item]\nx = 1\n\ty = 2\nz = 3\n"

        self.assertEqual(
            format_ltx_indentation(text),
            "[item]\n\tx = 1\n\ty = 2\n\tz = 3\n",
        )

    def test_alignment_spaces_after_key_are_preserved(self):
        text = (
            "[hud_font_di]\n"
            "shader \t\t\t= hud\\font\n"
            "texture\t\t\t= ui\\ui_font_console_02\n"
        )

        self.assertEqual(
            format_ltx_indentation(text),
            "[hud_font_di]\n"
            "\tshader\t\t\t= hud\\font\n"
            "\ttexture\t\t\t= ui\\ui_font_console_02\n",
        )

    def test_equals_sign_is_aligned_with_surrounding_lines(self):
        text = (
            "[okp2]:scope_base\n"
            "\tvisual                  = dynamics\\scope.ogf\n"
            "\tcost                    = 5280\n"
            "\tinv_name = st_ace_name\n"
            "\tinv_weight              = 0.2\n"
        )

        formatted = format_ltx_indentation(text)
        lines = formatted.splitlines()
        columns = {
            len(line[: line.index("=")].expandtabs(4))
            for line in lines
            if "=" in line
        }

        self.assertEqual(len(columns), 1)
        self.assertIn("\tinv_name", formatted)
        self.assertIn("= st_ace_name", formatted)
        self.assertNotIn("\tinv_name =", formatted)

    def test_comments_and_quoted_values_are_not_reindented(self):
        text = (
            "[item]\n"
            "\tx = 1\n"
            "; comment stays\n"
            "\ty = \"first line\n"
            "second line\"\n"
            "\tz = 2\n"
        )

        formatted = format_ltx_indentation(text)

        self.assertIn("; comment stays\n", formatted)
        self.assertIn("\ty = \"first line\nsecond line\"\n", formatted)
        self.assertIn("\tz = 2\n", formatted)

    def test_crlf_is_preserved(self):
        text = "[item]\r\n\tx = 1\r\ny = 2\r\n\tz = 3\r\n"

        formatted = format_ltx_indentation(text)

        self.assertEqual(
            formatted,
            "[item]\r\n\tx = 1\r\n\ty = 2\r\n\tz = 3\r\n",
        )


class OverrideIndentationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / "configs"
        self.config.mkdir()
        self.source = self.config / "items" / "items.ltx"
        self.source.parent.mkdir()
        self.source.write_bytes(
            b"[item]\n"
            b"\tx = old\n"
            b"y = old\n"
            b"\tz = old\n"
        )
        self.forest = Forest(self.config, [self.source])
        self.service = LtxOverrideService()

    def test_full_copy_normalizes_section_indentation(self):
        result = self.service.plan(
            self.source,
            "[item]\n\tx = old\ny = old\n\tz = old\n",
            "[item]\n\tx = new\ny = old\n\tz = new\n",
            line_sources=(
                LineSource(kind="original", path=self.source, line=1),
                LineSource(kind="original", path=self.source, line=2),
                LineSource(kind="original", path=self.source, line=3),
                LineSource(kind="original", path=self.source, line=4),
            ),
            forest=self.forest,
            options=PatchOptions(),
            resolved=True,
        )

        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(
            result.generated.files[0].text,
            "[item]\n\tx = new\n\ty = old\n\tz = new\n",
        )
        # Исходный файл проекта не изменяется.
        self.assertIn(b"y = old", self.source.read_bytes())


if __name__ == "__main__":
    unittest.main()

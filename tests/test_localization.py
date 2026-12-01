# -*- coding: utf-8 -*-
"""Тесты строковых таблиц игры (configs/text/<lang>/*.xml)."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.helpers import write_text, touch_after
from tests.support import SRC  # noqa: F401

from core.cache.service import CacheService
from core.localization import LocalizationService, clean_text


ENGLISH = """<?xml version="1.0" encoding="windows-1251"?>
<string_table>
    <string id="st_shared"><text>English name</text></string>
    <string id="st_only_eng"><text>Only English</text></string>
</string_table>
"""

RUSSIAN = """<?xml version="1.0" encoding="windows-1251"?>
<string_table>
    <string id="st_shared"><text>Русское имя</text></string>
    <string id="st_rich"><text>Строка\\n%c[ui_gray_3]Характеристики:\\n&lt;b&gt;тест&lt;/b&gt;</text></string>
</string_table>
"""


class LocalizationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.configs = self.root / "gamedata" / "configs"
        (self.configs / "text" / "eng").mkdir(parents=True)
        (self.configs / "text" / "rus").mkdir(parents=True)
        write_text(
            self.configs / "localization.ltx",
            "[string_table]\nlanguage = eng\n",
        )
        write_text(self.configs / "text" / "eng" / "en.xml", ENGLISH)
        write_text(self.configs / "text" / "rus" / "ru.xml", RUSSIAN)

    def tearDown(self):
        self._tmp.cleanup()

    def test_russian_overrides_english_with_fallback(self):
        table = LocalizationService().load(config_dir=self.configs)

        self.assertEqual(table.language, "rus")
        self.assertEqual(table.configured_language, "eng")
        self.assertEqual(table.translate("st_shared"), "Русское имя")
        self.assertEqual(table.translate("st_only_eng"), "Only English")
        self.assertEqual(table.translate("st_missing"), "st_missing")

    def test_text_is_cleaned_for_qt(self):
        table = LocalizationService().load(config_dir=self.configs)
        text = table.translate("st_rich")

        self.assertIn("Строка\n", text)
        self.assertNotIn("%c[", text)
        self.assertNotIn("<b>", text)
        self.assertIn("Характеристики:", text)

    def test_entry_keeps_raw_text_for_editor(self):
        table = LocalizationService().load(config_dir=self.configs)
        entry = table.entry("st_rich")

        self.assertIsNotNone(entry)
        self.assertIn(r"Строка\n%c[ui_gray_3]", entry.raw_text)
        self.assertIn("<b>тест</b>", entry.raw_text)
        self.assertNotIn("&lt;", entry.raw_text)

    def test_include_is_expanded(self):
        write_text(
            self.configs / "text" / "rus" / "extra.xml",
            '<string_table>\n#include "part.xml"\n</string_table>\n',
        )
        write_text(
            self.configs / "text" / "rus" / "part.xml",
            '<string id="st_part"><text>Часть</text></string>\n',
        )

        table = LocalizationService().load(config_dir=self.configs)
        self.assertEqual(table.translate("st_part"), "Часть")

    def test_signature_changes_when_text_file_changes(self):
        service = LocalizationService()
        first = service.signature(config_dir=self.configs)

        path = self.configs / "text" / "rus" / "ru.xml"
        touch_after(path)

        second = service.signature(config_dir=self.configs)
        self.assertNotEqual(first, second)

    def test_load_reflects_changed_text_file(self):
        cache = CacheService()
        service = LocalizationService(cache_service=cache)
        first = service.load(config_dir=self.configs)
        self.assertEqual(first.translate("st_shared"), "Русское имя")

        path = self.configs / "text" / "rus" / "ru.xml"
        write_text(
            path,
            RUSSIAN.replace("Русское имя", "Новое имя"),
        )
        touch_after(path)

        second = service.load(config_dir=self.configs)
        self.assertEqual(second.translate("st_shared"), "Новое имя")
        self.assertIsNot(first, second)

    def test_signature_ignores_unrelated_resolved_edits(self):
        from sdk.contracts import ProjectOverlay

        service = LocalizationService()
        clean = ProjectOverlay()
        edited = ProjectOverlay(
            resolved_edits={
                Path("system.ltx"): (
                    "[item]\nkind = i_food\n",
                    "[item]\nkind = i_med\n",
                    (None, None),
                )
            }
        )

        self.assertEqual(
            service.signature(config_dir=self.configs, overlay=clean),
            service.signature(config_dir=self.configs, overlay=edited),
        )

    def test_signature_changes_when_overlay_xml_changes(self):
        from sdk.contracts import ProjectOverlay

        service = LocalizationService()
        path = self.configs / "text" / "rus" / "ru.xml"
        clean = ProjectOverlay()
        edited = ProjectOverlay(
            source_files={
                path: RUSSIAN.replace("Русское имя", "Новое имя")
            }
        )

        self.assertNotEqual(
            service.signature(config_dir=self.configs, overlay=clean),
            service.signature(config_dir=self.configs, overlay=edited),
        )

    def test_overlay_revision_reuses_unchanged_chunks(self):
        from unittest.mock import patch

        import core.localization as localization_module
        from sdk.contracts import ProjectOverlay

        service = LocalizationService()
        path = self.configs / "text" / "rus" / "ru.xml"
        first = ProjectOverlay(source_files={path: RUSSIAN})
        service.load(config_dir=self.configs, overlay=first)

        calls = []
        original = localization_module._iter_string_entries

        def counted(text):
            calls.append(text)
            return original(text)

        second = ProjectOverlay(
            source_files={
                path: RUSSIAN.replace("Русское имя", "Новое имя")
            }
        )
        with patch.object(
            localization_module,
            "_iter_string_entries",
            side_effect=counted,
        ):
            table = service.load(config_dir=self.configs, overlay=second)

        self.assertEqual(table.translate("st_shared"), "Новое имя")
        # Перепарсен только изменённый overlay-файл, а не вся таблица.
        self.assertEqual(len(calls), 1)

    def test_injected_cache_service_is_used(self):
        cache = CacheService()
        service = LocalizationService(cache_service=cache)

        first = service.load(config_dir=self.configs)
        second = service.load(config_dir=self.configs)

        self.assertIs(first, second)
        stats = cache.stats()["namespaces"]["localization"]
        self.assertEqual(stats["computes"], 1)
        self.assertEqual(stats["hits"], 1)

    def test_clear_memory_recomputes_in_same_cache_service(self):
        cache = CacheService()
        service = LocalizationService(cache_service=cache)

        service.load(config_dir=self.configs)
        service.clear_memory()
        service.load(config_dir=self.configs)

        stats = cache.stats()["namespaces"]["localization"]
        self.assertEqual(stats["computes"], 2)

    def test_clean_text_handles_escapes_and_colors(self):
        self.assertEqual(
            clean_text("A\\n%c[d_blue]B"),
            "A\nB",
        )

    def test_real_xml_newlines_are_ignored(self):
        self.assertEqual(
            clean_text("A\\n\n\t\tB"),
            "A\nB",
        )

    def test_br_is_still_a_line_break(self):
        self.assertEqual(clean_text("A<br>B"), "A\nB")


if __name__ == "__main__":
    unittest.main()

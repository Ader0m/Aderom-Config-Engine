# -*- coding: utf-8 -*-
"""P2-06: единые инфраструктурные helper-ы без локальных дублей."""

import ast
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.support import SRC  # noqa: F401
from tests.helpers import FakeForest, write_text

from app.paths import application_root, config_dir_candidates
from app.patching.commit import _patch_mod_name
from core.services.tree import TreeServices
from sdk.features.localization import LocalizationTable
from core.api.localization import (
    append_localization_strings,
    localization_string_ids,
)
from core.api.vfs import safe_filename_component
from core.catalogs.colors import ColorCatalog, parse_color_definitions
from core.localization import (
    LocalizationService,
    edit_localization_text,
    raw_xml_text,
)
from core.tools.fs import detect_config_dir, forest_config_dir
from core.xml.text import (
    escape_attr,
    escape_text,
    iter_tag_attributes,
    unescape_text,
)
from sdk.features.documents.engine_text import (
    parse_color_definitions as sdk_parse_color_definitions,
)
from ui.platform.hints.helpers import (    DESCRIPTION_DELETED_SECTION,
    DESCRIPTION_LOCAL_SECTION,
    LTX_SURFACES,
    color_hex,
    section_description,
)
from ui.platform.hints.triggers import token_end


def _source(relative):
    return (SRC / relative).read_text(encoding="utf-8-sig")


def _top_level_names(relative):
    tree = ast.parse(_source(relative))
    return [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


class JsonAtomicOwnerTest(unittest.TestCase):
    WRITERS = (
        "app/settings.py",
        "app/projects/repository.py",
        "ui/platform/window_service.py",
        "ui/platform/module_config.py",
        "ui/platform/file_open_preferences.py",
    )

    def test_config_files_use_single_atomic_writer(self):
        for relative in self.WRITERS:
            with self.subTest(path=relative):
                source = _source(relative)
                self.assertIn("from app.json_io import write_json_atomic", source)
                self.assertNotIn("def write_json_atomic", source)
                self.assertNotIn(".tmp", source)

    def test_only_owner_defines_write_json_atomic(self):
        owners = []
        for path in (SRC / "app").rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                if (
                    isinstance(node, ast.FunctionDef)
                    and node.name == "write_json_atomic"
                ):
                    owners.append(path.relative_to(SRC).as_posix())
        self.assertEqual(owners, ["app/json_io.py"])


class XmlTextHelperTest(unittest.TestCase):
    def test_escape_and_unescape_roundtrip(self):
        text = 'a & b < c > d "e" \'f\''
        self.assertEqual(
            escape_text("a & b < c > d"),
            "a &amp; b &lt; c &gt; d",
        )
        self.assertEqual(
            escape_attr('a & "b" <c>'),
            "a &amp; &quot;b&quot; &lt;c&gt;",
        )
        self.assertEqual(
            unescape_text("&lt;&gt;&amp;&quot;&apos;&#65;&#x42;&bad;"),
            "<>&\"'AB&bad;",
        )
        self.assertEqual(
            unescape_text(escape_text(text)),
            text,
        )

    def test_iter_tag_attributes_supports_quotes_and_case(self):
        attrs = list(
            iter_tag_attributes(
                '<COLOR Name="A" r=\'1\' G="2"><color name="B"/></COLOR>',
                "color",
            )
        )
        self.assertEqual(
            attrs,
            [
                {"name": "A", "r": "1", "g": "2"},
                {"name": "B"},
            ],
        )

    def test_localization_uses_core_xml_helpers(self):
        source = _source("core/localization.py")
        self.assertNotIn("import html", source)
        self.assertNotIn("def _xml_escape", source)
        self.assertIn("from core.xml.text import", source)
        self.assertIn("escape_text", source)
        self.assertIn("unescape_text", source)

        updated = edit_localization_text(
            '<string_table><string id="st_a"><text>x</text></string>'
            "</string_table>",
            "st_a",
            "A & <B>",
        )
        self.assertIn(
            "<text>A &amp; &lt;B&gt;</text>",
            updated,
        )
        self.assertEqual(
            raw_xml_text("&lt;b&gt;"),
            "<b>",
        )

    def test_slaxml_uses_core_unescape(self):
        self.assertNotIn("def _unescape", _source("core/xml/slaxml.py"))
        self.assertNotIn("def _esc", _source("core/xml/slaxml.py"))


class ColorDefinitionsHelperTest(unittest.TestCase):
    SAMPLES = (
        "",
        "<colors/>",
        '<color name="ui_gray_3" r="170" g="171" b="172" a="200"/>',
        "<COLOR NAME='D_Blue' r='1' g='2' b='3'/>",
        '<color name="bad" r="x" g="999" b="-1" a=""/>',
        '<color name="dup" r="1" g="2" b="3"/>'
        '<color name="DUP" r="4" g="5" b="6" a="7"/>',
        '<color r="1" g="2" b="3"/><color name="extra" x="9" r="1"/>',
    )

    def test_core_and_sdk_parsers_match_on_edge_cases(self):
        for text in self.SAMPLES:
            with self.subTest(text=text):
                self.assertEqual(
                    parse_color_definitions(text),
                    sdk_parse_color_definitions(text),
                )

    def test_core_catalog_uses_shared_xml_attribute_helper(self):
        source = _source("core/catalogs/colors.py")
        self.assertIn("iter_tag_attributes", source)
        self.assertNotIn("_COLOR_DEF_RE", source)
        self.assertNotIn("_ATTR_RE", source)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "ui").mkdir()
            write_text(
                root / "ui" / "color_defs.xml",
                '<color_defs><color name="name" r="1"/></color_defs>',
            )
            value = ColorCatalog().load(FakeForest(root, []))
            self.assertEqual(value.rgba("name"), (1, 0, 0, 255))


class StringTableHelperTest(unittest.TestCase):
    def test_ids_and_append_use_one_owner(self):
        text = (
            '<?xml version="1.0"?>\n'
            '<string_table>\n'
            '<!-- <string id="ignored"><text></text></string> -->\n'
            '<string id="a"><text>A</text></string>\n'
            "<string id='b&amp;c'><text>B</text></string>\n"
            "</string_table>\n"
        )
        self.assertEqual(localization_string_ids(text), ("a", "b&c"))
        updated = append_localization_strings(
            text,
            (("d", "D"),),
            newline="\r\n",
        )
        self.assertIn(
            '\t<string id="d"><text>D</text></string>\r\n'
            "</string_table>",
            updated,
        )
        self.assertIsNone(
            append_localization_strings("<root/>", (("d", "D"),))
        )

    def test_creation_uses_shared_string_table_helper(self):
        from modules.item_browser.domain import creation as item_creation
        from modules.item_browser.domain.creation import (
            plan_item_creation,
            project_tag,
        )
        from tests.item_domain_support import (
            FakeLocalizationService,
            make_domain_ctx,
        )
        from ui.platform.sdk_bridge import AssetsApiAdapter

        source = _source("modules/item_browser/domain/creation.py")
        self.assertIn("append_localization_strings", source)
        self.assertIn("localization_string_ids", source)
        self.assertNotIn("_xml_string_entries", source)
        self.assertNotIn("re.findall", source)
        assets = AssetsApiAdapter(TreeServices(None, None))
        localization = FakeLocalizationService()
        self.assertIs(
            project_tag,
            item_creation.project_tag,
        )

        plan = plan_item_creation(
            "",
            "",
            (),
            "new_item",
            None,
            (),
            "Мой проект",
            localization=localization,
            assets=assets,
        )
        self.assertIn('id="st_ace_мой_проект_name"', plan.xml_text)
        self.assertIn('id="st_ace_мой_проект_descr"', plan.xml_text)
        self.assertIn('\t<string id="st_ace_мой_проект_name">', plan.xml_text)

        existing = (
            '<string_table>\n'
            '<string id="st_ace_мой_проект_name"><text></text></string>\n'
            '<string id="st_ace_мой_проект_descr"><text></text></string>\n'
            "</string_table>\n"
        )
        second = plan_item_creation(
            "",
            existing,
            (),
            "new_item",
            None,
            (),
            "Мой проект",
            localization=localization,
            assets=assets,
        )
        self.assertEqual(second.name_key, "st_ace_мой_проект_2_name")
        self.assertEqual(plan_item_creation, item_creation.plan_item_creation)

    def test_localization_config_dir_uses_shared_policy(self):
        source = _source("core/localization.py")
        self.assertIn("forest_config_dir", source)
        self.assertIn("forest_config_dir", _source("core/catalogs/colors.py"))
        self.assertIn("forest_config_dir", _source("core/catalogs/includes.py"))
        self.assertIn("forest_config_dir", _source("core/catalogs/sections.py"))
        forest = SimpleNamespace(scan_dir="configs")
        self.assertEqual(
            forest_config_dir(forest),
            Path("configs"),
        )
        self.assertEqual(
            LocalizationService.config_dir(forest),
            Path("configs"),
        )


class SafeFilenamePolicyTest(unittest.TestCase):
    def test_single_policy_for_slugs_and_display_names(self):
        from modules.item_browser.domain.creation import project_tag
        from ui.platform.sdk_bridge import AssetsApiAdapter

        assets = AssetsApiAdapter(TreeServices(None, None))
        self.assertEqual(
            safe_filename_component("Мой проект!"),
            "мой_проект",
        )
        self.assertEqual(
            safe_filename_component("wpn.ak74~ace-x"),
            "wpn.ak74~ace-x",
        )
        self.assertEqual(
            safe_filename_component(" ... ", "project"),
            "project",
        )
        self.assertEqual(
            project_tag("Мой проект!", assets),
            "мой_проект",
        )
        self.assertEqual(
            _patch_mod_name('My: "Fav" / Mod?'),
            "ACE Patch - My_ _Fav_ _ Mod_",
        )
        self.assertEqual(
            safe_filename_component(
                'My: "Fav" / Mod?',
                "ACE Patch",
                allow_spaces=True,
            ),
            'My_ _Fav_ _ Mod_',
        )

    def test_removed_local_safe_name_duplicates(self):
        self.assertNotIn("def sanitize_name", _source("core/patching/targets.py"))
        self.assertNotIn("_SAFE_NAME_RE", _source("core/patching/targets.py"))
        for relative in (
            "modules/item_browser/domain/creation.py",
            "app/projects/service.py",
            "app/patching/commit.py",
        ):
            with self.subTest(path=relative):
                self.assertNotIn("re.sub(", _source(relative))


class AppRootAndConfigDirPolicyTest(unittest.TestCase):
    def test_application_root_and_frozen_layout(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "ACE"
            src = root / "src"
            src.mkdir(parents=True)
            self.assertEqual(application_root(src), root.resolve())
            other = root / "other"
            other.mkdir()
            self.assertEqual(application_root(other), other.resolve())
            with mock.patch.object(sys, "frozen", True, create=True):
                with mock.patch.object(sys, "executable", str(root / "ace.exe")):
                    self.assertEqual(application_root(src), root.resolve())

    def test_app_root_and_candidates_have_single_owner(self):
        main_source = _source("main.py")
        self.assertIn("from app.paths import PathsAdapter, application_root", main_source)
        self.assertNotIn("def _application_root", main_source)
        workspace_source = _source("ui/platform/workspace_actions.py")
        self.assertIn("from app.paths import config_dir_candidates", workspace_source)
        self.assertNotIn("def _app_root", workspace_source)
        self.assertNotIn("def config_dir_candidates", workspace_source)
        self.assertEqual(
            _top_level_names("app/paths.py").count("application_root"),
            1,
        )

    def test_candidates_detect_config_dir(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "ace"
            src = root / "src"
            src.mkdir(parents=True)
            configs = root / "gamedata" / "configs"
            configs.mkdir(parents=True)
            write_text(configs / "system.ltx", "[system]\n")
            candidates = config_dir_candidates(src)
            found = detect_config_dir(candidates)
            self.assertEqual(found, configs.resolve())


class ThemeAndHintHelpersTest(unittest.TestCase):
    def test_hint_helpers(self):
        info = SimpleNamespace(
            is_deleted=False,
            path=Path("configs") / "a.ltx",
            line=12,
        )
        self.assertEqual(section_description(info), "a.ltx:12")
        self.assertEqual(
            section_description(SimpleNamespace(is_deleted=True)),
            DESCRIPTION_DELETED_SECTION,
        )
        self.assertEqual(section_description(None, "локально"), "локально")
        self.assertEqual(color_hex((1, 2, 3, 255)), "#010203")
        self.assertEqual(color_hex((1, 2, 3, 4)), "#04010203")
        self.assertEqual(token_end("abc, def", (",", ";")), 3)
        self.assertEqual(token_end("abc", (",", ";")), 3)
        self.assertIn("SURFACE_RAW", _source("ui/platform/hints/helpers.py"))
        self.assertIn("LTX_SURFACES", _source("ui/platform/hints/providers/keys.py"))

    def test_hint_providers_have_no_duplicate_helpers(self):
        for relative in (
            "ui/platform/hints/providers/colors.py",
            "ui/platform/hints/providers/sections.py",
            "ui/platform/hints/providers/parents.py",
            "ui/platform/hints/providers/includes.py",
            "ui/platform/hints/providers/keys.py",
            "ui/platform/hints/providers/localization.py",
        ):
            with self.subTest(path=relative):
                source = _source(relative)
                self.assertNotIn("def _description", source)
                self.assertNotIn("def _hex", source)
                self.assertNotIn("def _token_after", source)
                self.assertNotIn("_SURFACES = frozenset", source)
        self.assertNotIn(
            "def _palette",
            _source("ui/editor.py"),
        )
        self.assertNotIn(
            "def _palette",
            _source("ui/lexers.py"),
        )


if __name__ == "__main__":
    unittest.main()

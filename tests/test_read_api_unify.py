# -*- coding: utf-8 -*-
"""P1-04: единый API чтения effective-текста/байтов."""

from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC, TEST_PATHS  # noqa: F401

from core.services.tree import TreeServices
from sdk.features.documents import (
    DocumentApi,
    EffectiveBytes,
    EffectiveText,
)
from sdk.features.projects import ProjectApi, ProjectAssetsApi
from sdk.kernel import CoreApi
from ui.bus import CommandBus, EventBus
from ui.platform.sdk_bridge import DocumentApiAdapter
from ui.platform_api import PlatformApi

from modules.base.ltx_open import LtxFileOpener, ResolvedLtxHandler


class _Services:
    def __init__(self):
        self.tree = TreeServices(None, None)

    def invalidate_paths(self, _roots):
        pass

    def invalidate_resolver_cache(self):
        pass


class _Editor:
    def __init__(self):
        self.shown = []

    def can_manage_tab(self, _tab_id, owner=None):
        return True

    def show_text(self, text, label, **kwargs):
        self.shown.append((text, label, kwargs))
        return True


class _Window:
    def __init__(self):
        self.editor = _Editor()

    def log(self, _message):
        pass

    def log_status(self, _key, _message):
        pass


class EffectiveReadApiTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.api = PlatformApi(
            EventBus(),
            CommandBus(),
            None,
            _Services(),
            SimpleNamespace(
                projects_dir=self.root / "projects",
                app_dir=self.root,
            ),
        )
        self.addCleanup(self.api.project.close)
        self.api.project.create("read-api", save_mode="root")
        self.api.paths = TEST_PATHS
        self.api.window = _Window()

    def test_text_without_draft_and_empty_draft_are_distinguished(self):
        path = self.root / "a.ltx"
        path.write_text("ORIGINAL", encoding="utf-8")

        self.assertEqual(
            self.api.read_effective_text(path),
            EffectiveText(text="ORIGINAL", has_draft=False, exists=True),
        )

        self.api.project.update_draft(path, "")
        result = self.api.read_effective_text(path)
        self.assertEqual(result.text, "")
        self.assertTrue(result.has_draft)
        self.assertTrue(result.exists)

    def test_text_missing_file_without_draft_is_not_confused_with_empty_draft(self):
        path = self.root / "missing.ltx"
        result = self.api.read_effective_text(path)
        self.assertEqual(result.text, "")
        self.assertFalse(result.has_draft)
        self.assertFalse(result.exists)

    def test_bytes_without_draft_and_empty_draft_are_distinguished(self):
        path = self.root / "sound.ogg"
        path.write_bytes(b"ORIGINAL")

        self.assertEqual(
            self.api.read_effective_bytes(path),
            EffectiveBytes(data=b"ORIGINAL", has_draft=False, exists=True),
        )

        self.api.project.update_asset_draft(path, b"")
        result = self.api.read_effective_bytes(path)
        self.assertEqual(result.data, b"")
        self.assertTrue(result.has_draft)
        self.assertTrue(result.exists)

        missing = self.api.read_effective_bytes(self.root / "missing.ogg")
        self.assertEqual(missing.data, b"")
        self.assertFalse(missing.has_draft)
        self.assertFalse(missing.exists)

    def test_xml_effective_text_uses_core_decoding(self):
        path = self.root / "items.xml"
        path.write_bytes(
            '<?xml version="1.0"?><root>Текст</root>'.encode(
                "windows-1251"
            )
        )
        result = self.api.read_effective_text(path)
        self.assertIn("Текст", result.text)
        self.assertFalse(result.has_draft)

    def test_public_contract_has_only_canonical_entries(self):
        for name in ("read", "read_project_text"):
            self.assertFalse(hasattr(DocumentApi, name), name)
            self.assertFalse(hasattr(DocumentApiAdapter, name), name)
        self.assertTrue(hasattr(DocumentApi, "read_effective_text"))
        self.assertTrue(hasattr(DocumentApi, "read_effective_bytes"))
        self.assertFalse(hasattr(ProjectApi, "read_project_asset"))
        self.assertFalse(hasattr(ProjectAssetsApi, "read_project_asset"))
        self.assertFalse(hasattr(CoreApi, "read_text"))
        self.assertFalse(hasattr(CoreApi, "read_xml_text"))

    def test_document_adapter_forwards_effective_reads(self):
        adapter = DocumentApiAdapter(self.api)
        path = self.root / "a.ltx"
        path.write_text("ORIGINAL", encoding="utf-8")

        self.assertEqual(
            adapter.read_effective_text(path),
            EffectiveText(text="ORIGINAL", has_draft=False, exists=True),
        )
        self.assertEqual(
            adapter.read_effective_bytes(path),
            EffectiveBytes(
                data=b"ORIGINAL",
                has_draft=False,
                exists=True,
            ),
        )

    def test_ltx_file_opener_has_no_own_raw_reader(self):
        self.assertFalse(hasattr(LtxFileOpener, "open_raw"))
        self.assertFalse(hasattr(LtxFileOpener, "_read_raw"))
        source = (SRC / "modules" / "base" / "ltx_open.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("_read_raw", source)

    def test_raw_open_of_empty_draft_shows_empty_not_original(self):
        path = self.root / "mod_items_fix.ltx"
        path.write_text("[item]\nkind = i_food\n", encoding="utf-8")
        self.api.project.update_draft(path, "")

        services = SimpleNamespace(
            relative_path=lambda _forest, p: Path(p).name,
            patch_target=lambda _forest, _path: None,
        )
        session = SimpleNamespace(
            has_tree=True,
            forest=None,
            config_dir=None,
        )
        opener = LtxFileOpener(
            SimpleNamespace(
                services=services,
                paths=TEST_PATHS,
            ),
            session,
        )
        self.api.router.register(
            ResolvedLtxHandler(opener),
            owner="base",
        )

        self.assertTrue(
            self.api.open_document(path, context="edit", raw=True)
        )
        self.assertEqual(len(self.api.window.editor.shown), 1)
        text, label, _kwargs = self.api.window.editor.shown[0]
        self.assertEqual(text, "")
        self.assertIn("mod_items_fix.ltx", label)


class ModulesReadBoundaryTest(unittest.TestCase):
    def test_modules_have_no_direct_user_file_reads(self):
        forbidden_calls = {
            "read_bytes",
            "read_text",
            "read_xml_text",
            "read_project_text",
            "read_project_asset",
        }
        forbidden_text = (
            "document_text(",
            "services.read_text",
            "services.read_xml_text",
        )
        offenders = []
        for path in sorted((SRC / "modules").rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            for marker in forbidden_text:
                if marker in source:
                    offenders.append(
                        "%s: %s" % (path.relative_to(SRC), marker)
                    )
            tree = ast.parse(source, filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if isinstance(func, ast.Attribute):
                    if func.attr in forbidden_calls:
                        offenders.append(
                            "%s:%d: .%s"
                            % (
                                path.relative_to(SRC),
                                node.lineno,
                                func.attr,
                            )
                        )
                elif (
                    isinstance(func, ast.Name)
                    and func.id == "open"
                    and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value == "rb"
                ):
                    offenders.append(
                        "%s:%d: open(..., 'rb')"
                        % (path.relative_to(SRC), node.lineno)
                    )
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()

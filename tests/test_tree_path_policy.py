# -*- coding: utf-8 -*-
"""Единая политика относительных путей VFS и тонкие фасады ассетов."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from core.api.vfs import (
    path_is_file as core_path_is_file,
    resolve_asset_path as core_resolve_asset_path,
    safe_filename_component as core_safe_filename_component,
)
from core.services.tree import TreeServices
from core.tools.fs import (
    forest_rel_path,
    path_is_file,
    rel_path,
)
from core.tools.text import safe_filename_component
from core.tools.vfs import resolve_asset_path
from core.tree.query import generate_report, node_sort_key
from sdk.contracts.forest import ForestRef
from sdk.features.assets.models import ForestFile
from ui.platform.sdk_bridge import AssetsApiAdapter, CoreApiAdapter


class RelativePathPolicyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.configs = self.root / "configs"
        self.configs.mkdir()
        self.direct = self.configs / "system.ltx"
        self.nested = self.configs / "items" / "items.ltx"
        self.outside = self.root / "outside.ltx"
        self.nested.parent.mkdir(parents=True)
        for path in (self.direct, self.nested, self.outside):
            path.write_text("", encoding="utf-8")

    def test_low_level_rel_path_is_single_primitive(self):
        self.assertEqual(
            rel_path(self.nested, self.configs),
            str(Path("items") / "items.ltx"),
        )
        self.assertEqual(rel_path(self.nested, None), str(self.nested))
        if os.name == "nt":
            foreign = Path("Z:/some/file.ltx")
            self.assertEqual(
                rel_path(foreign, Path("C:/other")),
                str(foreign),
            )

    def test_forest_policy_prefers_map_then_scan_dir_then_name(self):
        forest = SimpleNamespace(
            scan_dir=str(self.configs),
            rel_paths={self.direct: "mapped/system.ltx"},
        )

        self.assertEqual(
            forest_rel_path(forest, self.direct),
            "mapped/system.ltx",
        )
        self.assertEqual(
            forest_rel_path(forest, self.nested),
            rel_path(self.nested, self.configs),
        )
        self.assertEqual(
            forest_rel_path(forest, self.outside),
            "outside.ltx",
        )
        self.assertEqual(
            forest_rel_path(
                SimpleNamespace(scan_dir=None, rel_paths={}),
                self.nested,
            ),
            "items.ltx",
        )
        self.assertEqual(
            forest_rel_path(
                SimpleNamespace(scan_dir=str(self.configs)),
                self.nested,
            ),
            rel_path(self.nested, self.configs),
        )

    def test_tree_services_and_adapters_use_canonical_policy(self):
        forest = SimpleNamespace(
            scan_dir=str(self.configs),
            rel_paths={self.direct: "mapped/system.ltx"},
            files=[self.direct, self.nested, self.outside, self.nested],
        )
        service = TreeServices(None, None)

        self.assertEqual(
            service.rel_path(forest, self.direct),
            "mapped/system.ltx",
        )
        self.assertEqual(
            service.relative_path(forest, self.nested),
            rel_path(self.nested, self.configs),
        )
        self.assertEqual(
            service.rel_path(forest, self.outside),
            "outside.ltx",
        )
        self.assertEqual(
            service.forest_files(forest),
            (
                (self.direct, "mapped/system.ltx"),
                (self.nested, rel_path(self.nested, self.configs)),
                (self.outside, "outside.ltx"),
            ),
        )

        adapter = AssetsApiAdapter(service)
        self.assertEqual(
            adapter.forest_files(ForestRef(forest)),
            (
                ForestFile(self.direct, "mapped/system.ltx"),
                ForestFile(self.nested, rel_path(self.nested, self.configs)),
                ForestFile(self.outside, "outside.ltx"),
            ),
        )

        core_api = CoreApiAdapter(SimpleNamespace(tree=service))
        self.assertEqual(
            core_api.relative_path(ForestRef(forest), self.direct),
            "mapped/system.ltx",
        )
        self.assertEqual(
            core_api.relative_path(ForestRef(forest), self.nested),
            rel_path(self.nested, self.configs),
        )

    def test_tree_query_uses_canonical_relative_path_fallback(self):
        forest = SimpleNamespace(
            scan_dir=str(self.configs),
            rel_paths={},
            files=[self.nested, self.outside],
            xml_files=[],
            roots=[self.nested],
            subtree_counts={self.nested: 1, self.outside: 1},
            display_children={self.nested: [], self.outside: []},
            system_root="",
            resolver_sections=None,
            total_files=2,
            total_xml_files=0,
            system_tree_files=0,
        )

        self.assertEqual(
            node_sort_key(forest, self.nested, "path")[0],
            rel_path(self.nested, self.configs).lower(),
        )
        report = generate_report(forest)
        self.assertIn(rel_path(self.nested, self.configs), report)


class AssetFacadeDelegationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.configs = self.root / "configs"
        self.configs.mkdir()
        self.texture = self.configs / "textures" / "ui" / "icon.dds"
        self.texture.parent.mkdir(parents=True)
        self.texture.write_bytes(b"DDSDATA")
        self.directory = self.configs / "textures"
        self.missing = self.configs / "missing.ltx"
        self.service = TreeServices(None, None)

    def test_tree_services_delegates_to_canonical_tools(self):
        self.assertEqual(
            self.service.resolve_asset_path(
                self.configs,
                "texture",
                "ui\\icon",
            ),
            resolve_asset_path(self.configs, "texture", "ui\\icon"),
        )
        self.assertEqual(
            self.service.resolve_asset_path(
                self.configs,
                "texture",
                "ui\\icon",
            ),
            core_resolve_asset_path(
                self.configs,
                "texture",
                "ui\\icon",
            ),
        )
        for path in (self.texture, self.directory, self.missing, None):
            self.assertEqual(
                self.service.file_exists(path),
                path_is_file(path),
                path,
            )
            self.assertEqual(
                self.service.file_exists(path),
                core_path_is_file(path),
                path,
            )

        for value, fallback, allow_spaces in (
            ("Мой проект!", "project", False),
            (" ... ", "project", False),
            ('My: "Fav" / Mod?', "ACE Patch", True),
        ):
            self.assertEqual(
                self.service.safe_filename_component(
                    value,
                    fallback,
                    allow_spaces=allow_spaces,
                ),
                safe_filename_component(
                    value,
                    fallback,
                    allow_spaces=allow_spaces,
                ),
            )
            self.assertEqual(
                self.service.safe_filename_component(
                    value,
                    fallback,
                    allow_spaces=allow_spaces,
                ),
                core_safe_filename_component(
                    value,
                    fallback,
                    allow_spaces=allow_spaces,
                ),
            )

    def test_tree_services_has_no_core_api_wrapper_layer(self):
        tree_source = (SRC / "core" / "services" / "tree.py").read_text(
            encoding="utf-8-sig"
        )
        self.assertNotIn("from core.api.vfs", tree_source)
        graph_source = (SRC / "core" / "tree" / "graph.py").read_text(
            encoding="utf-8-sig"
        )
        self.assertNotIn("def _resolve_asset_path", graph_source)

    def test_assets_adapter_delegates_to_provider(self):
        adapter = AssetsApiAdapter(self.service)
        self.assertEqual(
            adapter.resolve_asset_path(
                self.configs,
                "texture",
                "ui\\icon",
            ),
            resolve_asset_path(self.configs, "texture", "ui\\icon"),
        )
        self.assertTrue(adapter.file_exists(self.texture))
        self.assertFalse(adapter.file_exists(self.missing))
        self.assertEqual(
            adapter.safe_filename_component("Мой проект!", "project"),
            safe_filename_component("Мой проект!", "project"),
        )


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""P1-09: единый CacheService, снимок/правила, инвалидация, границы кэшей."""

import ast
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.helpers import write_text
from tests.support import ROOT, SRC  # noqa: F401

from app.patching.preview import ProjectPreviewBuilder
from app.projects import ProjectService
from app.projects.assets import ProjectAssetRegistry
from app.projects.readers import ProjectFileReaderRegistry
from core.cache.service import CacheService
from core.localization import (
    LOCALIZATION_CHUNK_NAMESPACE,
    LOCALIZATION_NAMESPACE,
    LOCALIZATION_OVERLAY_NAMESPACE,
    LocalizationService,
)
from core.catalogs.colors import ColorCatalog
from core.catalogs.localization import LocalizationIndex
from core.catalogs.sections import SectionCatalog
from core.patching import targets as patch_targets
from core.resolver import service as resolver_service_module
from core.resolver.service import ResolverService
from core.tools import vfs
from core.tools.paths import path_key
from core.tree.builder import TreeBuilder
from core.tree.graph import (
    GRAPH_FILE_NAMESPACE,
    GRAPH_SECTION_NAMESPACE,
    ReferenceGraphBuilder,
)
from core.xml.resolver import XML_CACHE_VERSION, XmlResolver
from core.xml.service import XmlResolveService
from sdk.contracts import ProjectOverlay


class _Forest:
    def __init__(self, cfg, files, cache_id="snapshot-a"):
        self.scan_dir = str(cfg)
        self.files = list(files)
        self.xml_files = []
        self.roots = list(files)
        self.system_root = str(files[0]) if files else ""
        self.rel_paths = {path: Path(path).name for path in files}
        self.display_children = {}
        self.include_parents = {}
        self.include_children = {}
        self.dltx_attachments = {}
        self.cache_id = cache_id
        self.overlay_revision = ""


class _FakeAdapter:
    resolver_script = Path("Resolver4.py")

    def __init__(self):
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()

    def assemble_resolved(self, *_args, **_kwargs):
        self.calls += 1
        self.entered.set()
        self.release.wait(2.0)
        return ("[test]\nx = 1\n", [None])


class CacheSnapshotAndRulesTest(unittest.TestCase):
    def test_cache_service_isolates_snapshots_and_rule_keys(self):
        cache = CacheService()
        calls = []

        def compute(name):
            def inner():
                calls.append(name)
                return name

            return inner

        first = cache.get_or_compute(
            "rules",
            ("rules-v1", "key"),
            compute("snapshot-a"),
            snapshot_id="snapshot-a",
        )
        same = cache.get_or_compute(
            "rules",
            ("rules-v1", "key"),
            compute("snapshot-a-again"),
            snapshot_id="snapshot-a",
        )
        newer_rules = cache.get_or_compute(
            "rules",
            ("rules-v2", "key"),
            compute("rules-v2"),
            snapshot_id="snapshot-a",
        )
        other_snapshot = cache.get_or_compute(
            "rules",
            ("rules-v1", "key"),
            compute("snapshot-b"),
            snapshot_id="snapshot-b",
        )

        self.assertEqual(first, "snapshot-a")
        self.assertEqual(same, "snapshot-a")
        self.assertEqual(newer_rules, "rules-v2")
        self.assertEqual(other_snapshot, "snapshot-b")
        self.assertEqual(
            calls,
            ["snapshot-a", "rules-v2", "snapshot-b"],
        )

    def test_tree_key_contains_rules_version_and_snapshot(self):
        key_a = TreeBuilder.cache_key("C:/cfg", "C:/cfg/system.ltx", None, "s-a")
        key_b = TreeBuilder.cache_key("C:/cfg", "C:/cfg/system.ltx", None, "s-b")
        self.assertIn(TreeBuilder.TREE_CACHE_VERSION, key_a)
        self.assertIn("s-a", key_a)
        self.assertNotEqual(key_a, key_b)

    def test_xml_service_isolates_snapshot_ids(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = root / "configs"
            scripts = root / "scripts"
            cfg.mkdir()
            scripts.mkdir()
            (scripts / "dxml_core.script").write_text("--", encoding="utf-8")
            main = cfg / "main.xml"
            main.write_text("<root/>\n", encoding="cp1251")
            cache = CacheService()
            service = XmlResolveService(
                cache_service=cache,
                scripts_dir=scripts,
            )

            first = service.resolve_output(main, cfg, snapshot_id="s-a")
            same = service.resolve_output(main, cfg, snapshot_id="s-a")
            other = service.resolve_output(main, cfg, snapshot_id="s-b")

            self.assertEqual(first.text, same.text)
            self.assertEqual(first.text, other.text)
            stats = cache.stats()["namespaces"]["xml"]
            self.assertEqual(stats["computes"], 2)
            self.assertEqual(stats["hits"], 1)
            self.assertEqual(
                service.resolve_output.__name__,
                "resolve_output",
            )
            self.assertIn(
                XML_CACHE_VERSION,
                service.cache_key(main, cfg),
            )

    def test_section_catalog_isolates_snapshot_and_overlay(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            path = write_text(root / "a.ltx", "[base]\nx = 1\n")
            cache = CacheService()
            catalog = SectionCatalog(cache_service=cache)
            first = catalog.build(_Forest(root, [path], cache_id="s-a"))
            second = catalog.build(_Forest(root, [path], cache_id="s-b"))
            overlay = ProjectOverlay(
                source_files={path: "[overlay]\ny = 2\n"}
            )
            changed = catalog.build(
                _Forest(root, [path], cache_id="s-b"),
                overlay=overlay,
            )

            self.assertIn("base", first.names)
            self.assertIn("base", second.names)
            self.assertIn("overlay", changed.names)
            self.assertNotIn("base", changed.names)
            stats = cache.stats()["namespaces"]["catalog.sections"]
            self.assertEqual(stats["computes"], 3)

    def test_color_catalog_invalidates_after_overlay_change(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "ui").mkdir()
            path = root / "ui" / "color_defs.xml"
            text = (
                '<color_defs>'
                '<color name="a" r="1" g="2" b="3" a="4"/>'
                '</color_defs>'
            )
            path.write_text(text, encoding="cp1251")
            cache = CacheService()
            catalog = ColorCatalog(cache_service=cache)
            forest = _Forest(root, [], cache_id="s")
            first = catalog.load(forest)
            overlay = ProjectOverlay(
                source_files={
                    path: text.replace('r="1"', 'r="9"')
                }
            )
            second = catalog.load(forest, overlay=overlay)
            self.assertEqual(first.rgba("a"), (1, 2, 3, 4))
            self.assertEqual(second.rgba("a"), (9, 2, 3, 4))

    def test_localization_index_uses_cache_service(self):
        class Table:
            strings = {"a": "A", "b": "B"}
            entries = {}
            signature = "table-v1"

        cache = CacheService()
        index = LocalizationIndex(cache_service=cache)
        first = index.build(Table())
        second = index.build(Table())
        self.assertIs(first, second)
        self.assertEqual(
            cache.stats()["namespaces"]["catalog.localization"]["computes"],
            1,
        )


class InvalidationCharacterizationTest(unittest.TestCase):
    def test_resolver_invalidate_roots_clears_snapshot_cache(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "configs"
            cfg.mkdir()
            root = write_text(cfg / "system.ltx", "[system]\nx = 1\n")
            forest = _Forest(cfg, [root], cache_id="s")
            cache = CacheService()
            service = ResolverService(cache_service=cache)
            key = service.resolved_key(root, forest, cfg)
            service.store_resolved(
                root,
                forest,
                cfg,
                ("text", ()),
                key=key,
            )
            self.assertTrue(service.has_resolved_key(key))
            service.invalidate_roots([root])
            self.assertFalse(service.has_resolved_key(key))

    def test_preview_cache_invalidates_by_path(self):
        cache = CacheService()
        builder = ProjectPreviewBuilder(
            ProjectAssetRegistry(),
            ProjectFileReaderRegistry(),
            cache_service=cache,
        )
        path = Path("configs/a.ltx")
        other = Path("configs/b.ltx")
        project_key = ("project", "snapshot", "revision")
        key_a = ("draft", project_key, path_key(path), False, 1, 10, 11)
        key_b = ("draft", project_key, path_key(other), False, 1, 10, 11)
        builder._cached_preview_items(key_a, lambda: ("a",))
        builder._cached_preview_items(key_b, lambda: ("b",))
        self.assertEqual(
            builder._cache_service.namespace_entry_count(
                builder.PREVIEW_CACHE_NAMESPACE,
            ),
            2,
        )

        builder.invalidate(path)

        remaining = builder._cache_service.namespace_items(
            builder.PREVIEW_CACHE_NAMESPACE,
        )
        self.assertEqual([item[0] for item in remaining], [key_b])

    def test_project_draft_change_invalidates_preview_cache(self):
        with tempfile.TemporaryDirectory() as d:
            cache = CacheService()
            service = ProjectService(
                Path(d) / "projects",
                cache_service=cache,
            )
            service.create("Preview")
            path = Path(d) / "configs" / "a.ltx"
            path.parent.mkdir(parents=True)
            path.write_text("[a]\n", encoding="cp1251")
            builder = service.preview_builder
            key = (
                "draft",
                ("project",),
                path_key(path),
                False,
                1,
                10,
                11,
            )
            builder._cached_preview_items(key, lambda: ("a",))
            self.assertEqual(
                cache.namespace_entry_count(
                    builder.PREVIEW_CACHE_NAMESPACE
                ),
                1,
            )

            service.update_draft(path, "[a]\nx = 1\n")

            self.assertEqual(
                cache.namespace_entry_count(
                    builder.PREVIEW_CACHE_NAMESPACE
                ),
                0,
            )


class PatchNamesCacheTest(unittest.TestCase):
    def setUp(self):
        patch_targets._PATCH_NAMES_CACHE.clear()

    def tearDown(self):
        patch_targets._PATCH_NAMES_CACHE.clear()

    def test_cache_is_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            limit = patch_targets.PATCH_NAMES_CACHE_MAX_ENTRIES
            for index in range(limit + 32):
                folder = root / ("dir_%03d" % index)
                folder.mkdir()
                (folder / "mod_system_ace.ltx").write_text(
                    "[system]\n",
                    encoding="cp1251",
                )
                patch_targets.existing_patch_names(
                    folder / "system.ltx",
                    snapshot_id="s",
                )
            self.assertLessEqual(
                len(patch_targets._PATCH_NAMES_CACHE),
                limit,
            )
            self.assertLessEqual(
                patch_targets._names_cache()
                .backend_stats()[patch_targets.PATCH_NAMES_NAMESPACE]["entries"],
                limit,
            )

    def test_cache_is_thread_safe(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / "mod_system_ace.ltx").write_text(
                "[system]\n",
                encoding="cp1251",
            )
            root = folder / "system.ltx"
            errors = []
            results = []
            barrier = threading.Barrier(8)

            def worker():
                try:
                    barrier.wait(2.0)
                    results.append(
                        tuple(
                            patch_targets.existing_patch_names(
                                root,
                                snapshot_id="s",
                            )
                        )
                    )
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [
                threading.Thread(target=worker) for _ in range(8)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5.0)

            self.assertEqual(errors, [])
            self.assertEqual(
                set(results),
                {("mod_system_ace.ltx",)},
            )


class LegacySingleFlightAndManualCachesTest(unittest.TestCase):
    SCOPE = (
        "core/catalogs/colors.py",
        "core/catalogs/includes.py",
        "core/catalogs/localization.py",
        "core/catalogs/sections.py",
        "core/xml/service.py",
        "core/xml/resolver.py",
        "core/xml/dxml.py",
        "core/resolver/service.py",
        "core/resolver/ltx.py",
        "core/tools/vfs.py",
        "core/patching/targets.py",
        "app/patching/preview.py",
        "modules/ogg_editor/explorer.py",
        "modules/item_browser/item_viewer.py",
    )
    FORBIDDEN_ATTRS = {
        "_CACHE",
        "_dep_cache",
        "_all_files_cache",
        "_scripts_signature",
        "_preview_cache",
        "_key_cache",
        "_last_keys",
        "_resolved_change_cache",
        "_fields_cache",
        "_entry_blocks",
        "_inflight",
        "_entry_refresh_inflight",
    }

    def test_legacy_single_flight_is_not_in_production_services(self):
        cache = CacheService()
        service = ResolverService(cache_service=cache)
        self.assertFalse(hasattr(service, "_inflight"))
        self.assertFalse(hasattr(service, "_key_cache"))

        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "configs"
            cfg.mkdir()
            root = write_text(cfg / "system.ltx", "[system]\n")
            forest = _Forest(cfg, [root], cache_id="s")
            adapter = _FakeAdapter()
            service._adapter = adapter
            service._adapter_context = None
            service._adapter_signature = None
            results = []
            errors = []

            def worker():
                try:
                    results.append(
                        service.assemble_resolved(root, forest, cfg)
                    )
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            self.assertTrue(adapter.entered.wait(2.0))
            adapter.release.set()
            for thread in threads:
                thread.join(5.0)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 2)
            self.assertEqual(adapter.calls, 1)

        xml_service = XmlResolveService(cache_service=cache)
        self.assertFalse(hasattr(xml_service, "_inflight"))
        self.assertFalse(hasattr(xml_service, "_last_keys"))

    def test_scope_has_no_manual_cache_dicts_or_lru_cache(self):
        offenders = []
        for relative in self.SCOPE:
            path = ROOT / "src" / relative
            tree = ast.parse(
                path.read_text(encoding="utf-8"),
                filename=str(path),
            )
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    module = (
                        node.module
                        if isinstance(node, ast.ImportFrom)
                        else ""
                    )
                    if module == "functools":
                        for alias in node.names:
                            if alias.name == "lru_cache":
                                offenders.append(
                                    "%s:%d lru_cache" % (relative, node.lineno)
                                )
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if alias.name == "functools":
                                offenders.append(
                                    "%s:%d functools" % (relative, node.lineno)
                                )
                if isinstance(node, ast.FunctionDef):
                    for decorator in node.decorator_list:
                        text = ast.unparse(decorator)
                        if "lru_cache" in text or "cache" in text:
                            offenders.append(
                                "%s:%d @%s"
                                % (relative, node.lineno, text)
                            )
                target_names = []
                value = None
                if isinstance(node, ast.Assign):
                    value = node.value
                    target_names = [
                        target.attr
                        if isinstance(target, ast.Attribute)
                        else target.id
                        for target in node.targets
                        if isinstance(target, (ast.Name, ast.Attribute))
                    ]
                elif isinstance(node, ast.AnnAssign):
                    value = node.value
                    target = node.target
                    target_names = [
                        target.attr
                        if isinstance(target, ast.Attribute)
                        else target.id
                    ] if isinstance(target, (ast.Name, ast.Attribute)) else []

                for name in target_names:
                    if name not in self.FORBIDDEN_ATTRS:
                        continue
                    if isinstance(
                        value,
                        (ast.Dict, ast.List, ast.Set, ast.DictComp,
                         ast.ListComp, ast.SetComp),
                    ):
                        offenders.append(
                            "%s:%d manual cache %s"
                            % (relative, node.lineno, name)
                        )
                if isinstance(node, ast.Attribute):
                    if node.attr in self.FORBIDDEN_ATTRS:
                        offenders.append(
                            "%s:%d attr %s"
                            % (relative, node.lineno, node.attr)
                        )

        self.assertEqual(offenders, [])

    def test_vfs_resolve_cache_is_registered_in_cache_service(self):
        with tempfile.TemporaryDirectory() as d:
            asset = write_text(Path(d) / "model.ogf", "mesh", encoding="utf-8")
            cache = CacheService()
            vfs.configure_cache_service(cache)
            try:
                first = vfs.resolve_physical_path(asset, snapshot_id="s-a")
                second = vfs.resolve_physical_path(asset, snapshot_id="s-b")
                self.assertIsNotNone(first)
                self.assertEqual(path_key(first), path_key(asset))
                self.assertEqual(path_key(second), path_key(asset))
                self.assertEqual(
                    cache.namespace_entry_count(vfs.VFS_RESOLVE_NAMESPACE),
                    2,
                )
            finally:
                vfs.clear_cache()
                vfs.configure_cache_service(cache)


class NamespaceConfigurationPolicyTest(unittest.TestCase):
    SERVICE_FILES = (
        "core/localization.py",
        "core/tools/vfs.py",
        "core/tree/graph.py",
        "core/patching/targets.py",
        "app/patching/preview.py",
    )

    def test_services_configure_namespaces_through_cache_service(self):
        for relative in self.SERVICE_FILES:
            source = (ROOT / "src" / relative).read_text(encoding="utf-8")
            with self.subTest(relative=relative):
                self.assertNotIn("ObjectCache", source)
                self.assertNotIn("register_backend", source)
                self.assertIn("configure_namespace", source)

    def test_internal_services_register_canonical_namespaces(self):
        cache = CacheService()
        previous_vfs = vfs._cache_service
        previous_names = patch_targets._names_cache_service
        try:
            vfs.configure_cache_service(cache)
            patch_targets.configure_cache_service(cache)
            LocalizationService(cache_service=cache)
            ReferenceGraphBuilder(cache_service=cache)
            ProjectPreviewBuilder(
                ProjectAssetRegistry(),
                ProjectFileReaderRegistry(),
                cache_service=cache,
            )
            namespaces = {
                vfs.VFS_RESOLVE_NAMESPACE,
                patch_targets.PATCH_NAMES_NAMESPACE,
                LOCALIZATION_NAMESPACE,
                LOCALIZATION_OVERLAY_NAMESPACE,
                LOCALIZATION_CHUNK_NAMESPACE,
                GRAPH_FILE_NAMESPACE,
                GRAPH_SECTION_NAMESPACE,
                ProjectPreviewBuilder.PREVIEW_CACHE_NAMESPACE,
            }
            self.assertTrue(
                namespaces.issubset(cache.backend_stats().keys()),
                namespaces - set(cache.backend_stats()),
            )
        finally:
            vfs.configure_cache_service(previous_vfs)
            patch_targets.configure_cache_service(previous_names)

    def test_localization_namespace_keeps_disk_persistence(self):
        with tempfile.TemporaryDirectory() as d:
            cache_dir = Path(d) / "localization"
            first = CacheService()
            LocalizationService(
                cache_dir=cache_dir,
                cache_service=first,
            )
            first.set(
                LOCALIZATION_NAMESPACE,
                "table-key",
                "table-value",
                snapshot_id="s",
            )

            second = CacheService()
            LocalizationService(
                cache_dir=cache_dir,
                cache_service=second,
            )
            self.assertEqual(
                second.get(
                    LOCALIZATION_NAMESPACE,
                    "table-key",
                    snapshot_id="s",
                ),
                "table-value",
            )


if __name__ == "__main__":
    unittest.main()

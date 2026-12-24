# -*- coding: utf-8 -*-
"""PERF-001/ADR-61: property не тяжёлый, тяжёлое вне UI-потока."""

import ast
import tempfile
import textwrap
import unittest
from pathlib import Path

from tests.support import ROOT, SRC  # noqa: F401

import runtime_guard
import sdk.contracts.heavy as heavy_facade
from sdk.contracts import ProjectOverlay
from sdk.contracts.heavy import (
    HeavyOperationOnUiThread,
    configure_heavy_guard,
    heavy_operation,
)
from tools.arch_rules import (
    Rule,
    check_property_heavy,
    check_rule,
    load_rules,
)


class HeavyOperationGuardTest(unittest.TestCase):
    def tearDown(self):
        configure_heavy_guard(None, strict=False)

    def test_heavy_property_raises_in_ui_thread(self):
        configure_heavy_guard(lambda: True, strict=True)
        overlay = ProjectOverlay(
            source_files={Path("configs/a.ltx"): "[a]\nx = 1\n"},
        )
        with self.assertRaises(HeavyOperationOnUiThread):
            _ = overlay.revision_token

    def test_cached_overlay_token_read_raises_in_ui_thread(self):
        configure_heavy_guard(lambda: False, strict=True)
        overlay = ProjectOverlay(
            source_files={Path("configs/a.ltx"): "[a]\nx = 1\n"},
        )
        token = overlay.revision_token
        self.assertTrue(token)
        configure_heavy_guard(lambda: True, strict=True)
        with self.assertRaises(HeavyOperationOnUiThread):
            _ = overlay.revision_token
        with self.assertRaises(HeavyOperationOnUiThread):
            _ = overlay.revision

    def test_heavy_property_allowed_in_background(self):
        configure_heavy_guard(lambda: False, strict=True)
        overlay = ProjectOverlay(
            source_files={Path("configs/a.ltx"): "[a]\nx = 1\n"},
        )
        self.assertTrue(overlay.revision_token)

    def test_decorated_function_raises_in_ui_thread(self):
        configure_heavy_guard(lambda: True, strict=True)

        @heavy_operation("test.heavy")
        def heavy():
            return 1

        with self.assertRaises(HeavyOperationOnUiThread):
            heavy()

    def test_non_strict_logs_without_raising(self):
        configure_heavy_guard(lambda: True, strict=False)
        overlay = ProjectOverlay(
            source_files={Path("configs/a.ltx"): "[a]\nx = 1\n"},
        )
        with self.assertLogs("runtime_guard", level="WARNING"):
            self.assertTrue(overlay.revision_token)


class RuntimeGuardSingleImplementationTest(unittest.TestCase):
    def test_sdk_facade_only_reexports_runtime_guard(self):
        facade_path = SRC / "sdk" / "contracts" / "heavy.py"
        tree = ast.parse(
            facade_path.read_text(encoding="utf-8"),
            filename=str(facade_path),
        )
        definitions = [
            node
            for node in ast.walk(tree)
            if isinstance(
                node,
                (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
            )
        ]
        self.assertEqual(definitions, [])
        self.assertIs(
            heavy_facade.HeavyOperationOnUiThread,
            runtime_guard.HeavyOperationOnUiThread,
        )
        self.assertIs(
            heavy_facade.assert_heavy_background,
            runtime_guard.assert_heavy_background,
        )
        self.assertIs(
            heavy_facade.configure_heavy_guard,
            runtime_guard.configure_heavy_guard,
        )
        self.assertIs(
            heavy_facade.heavy_operation,
            runtime_guard.heavy_operation,
        )
        self.assertEqual(
            set(heavy_facade.__all__),
            {
                "HeavyOperationOnUiThread",
                "assert_heavy_background",
                "configure_heavy_guard",
                "heavy_operation",
            },
        )

    def test_runtime_guard_is_the_only_implementation(self):
        definitions = []
        for path in (SRC / "core", SRC / "app", SRC / "sdk"):
            for file_path in path.rglob("*.py"):
                if "__pycache__" in file_path.parts:
                    continue
                tree = ast.parse(
                    file_path.read_text(encoding="utf-8-sig"),
                    filename=str(file_path),
                )
                for node in ast.walk(tree):
                    if not isinstance(
                        node,
                        (ast.FunctionDef, ast.ClassDef),
                    ):
                        continue
                    if node.name in (
                        "heavy_operation",
                        "configure_heavy_guard",
                        "assert_heavy_background",
                        "HeavyOperationOnUiThread",
                    ):
                        definitions.append(
                            "%s:%s"
                            % (
                                file_path.relative_to(ROOT).as_posix(),
                                node.name,
                            )
                        )
        self.assertEqual(definitions, [])


class HeavyDecoratorCoverageTest(unittest.TestCase):
    """Регрессия: guard не теряется с методов, уже ушедших в фон."""

    EXPECTED = {
        "src/app/patching/preview.py": {
            "PreviewSnapshot.revision_token",
            "ProjectPreviewBuilder.build",
            "ProjectPreviewBuilder._build_preview_per_file",
            "ProjectPreviewBuilder._preview_items_size",
            "verify_preview_roundtrip",
            "apply_roundtrip_reports",
        },
        "src/app/projects/service.py": {
            "ProjectService.build_preview",
            "ProjectService.preview_revision_token",
            "ProjectService._capture_preview_snapshot",
            "ProjectService.autosave",
            "ProjectService._autosave_pass",
            "ProjectService.refresh_change_map",
            "ProjectService.refresh_resolved_change_map",
        },
        "src/app/patching/commit.py": {"write_preview"},
        "src/modules/item_browser/domain/catalog.py": {
            "ItemCatalogService.build",
            "ItemCatalogService._build_catalog",
            "ItemCatalogService.build_entry_from_block",
            "_collect_parent_names_from_documents",
        },
        "src/modules/item_browser/domain/icons.py": {
            "ItemIconService.load",
            "ItemIconService.read_region",
        },
        "src/core/tools/cache.py": {
            "project_overlay_signature",
            "file_subtree_signature",
        },
        "src/core/tools/text_search.py": {
            "search_text_files",
            "search_text_file_job",
        },
        "src/core/patching/ltx/document.py": {
            "parse_ltx_file",
            "apply_line_edit",
            "prepare_line_edit",
            "edit_ltx_field",
            "plan_ltx_field_batch",
            "edit_ltx_section_text",
        },
        "src/core/patching/ltx/multiline.py": {"analyze_multiline_edit"},
        "src/core/patching/ltx/diff.py": {"diff_texts"},
        "src/core/patching/xml/document.py": {
            "parse_xml_document",
            "parse_xml_file",
        },
        "src/core/patching/xml/diff.py": {"diff_xml_texts"},
        "src/core/resolver/service.py": {
            "ResolverService.assemble_text",
            "ResolverService.assemble_resolved",
        },
        "src/core/services/resolve.py": {
            "ResolveServices.assemble_text",
            "ResolveServices.assemble_resolved",
            "ResolveServices.ltx_section_at_line",
            "ResolveServices.ltx_section_bounds",
            "ResolveServices.ltx_field_line",
            "ResolveServices.ltx_edit_section",
        },
        "src/core/tree/builder.py": {"TreeBuilder.build", "TreeBuilder._build"},
        "src/core/xml/resolver.py": {
            "XmlResolver.resolve",
            "XmlResolver.resolve_file",
            "XmlResolver._all_files",
            "XmlResolver.scripts_signature",
        },
        "src/core/catalogs/colors.py": {"ColorCatalog.load"},
        "src/core/catalogs/includes.py": {"IncludeCatalog.load"},
        "src/core/catalogs/sections.py": {"SectionCatalog.build"},
        "src/core/tree/graph.py": {
            "ReferenceGraphBuilder.build_for_section",
            "ReferenceGraphBuilder._build_graph",
            "ReferenceGraphBuilder._build_for_section",
            "ReferenceGraphBuilder._build_raw",
            "ReferenceGraphBuilder._build_resolved",
            "ReferenceGraphBuilder.build_for_section_vfs",
        },
        "src/core/patching/ltx/override.py": {"LtxOverrideService.plan"},
        "src/core/patching/ltx/planner.py": {
            "LtxPlanner.plan_document_change",
            "LtxPlanner.plan_single_line_edit",
            "LtxPlanner.plan_multiline_edit",
            "LtxPlanner.plan_text_patch",
            "LtxPlanner.plan_property_patch",
        },
        "src/core/patching/ltx/verifier.py": {
            "ModelPatchVerifier.verify",
            "ResolverPatchVerifier.verify",
        },
        "src/core/patching/roundtrip.py": {"generated_fingerprint"},
    }

    @staticmethod
    def _is_heavy_decorator(node):
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            name = ast.unparse(target)
            if name == "heavy_operation" or name.endswith(".heavy_operation"):
                return True
        return False

    def _decorated(self, path):
        tree = ast.parse(
            path.read_text(encoding="utf-8-sig"),
            filename=str(path),
        )
        found = set()

        def visit(body, prefix=""):
            for node in body:
                if isinstance(node, ast.ClassDef):
                    visit(node.body, prefix + node.name + ".")
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if self._is_heavy_decorator(node):
                        found.add(prefix + node.name)

        visit(tree.body)
        return found

    def test_section_two_methods_stay_guarded(self):
        for relative, expected in self.EXPECTED.items():
            with self.subTest(path=relative):
                self.assertEqual(
                    self._decorated(ROOT / relative),
                    expected,
                )

    def test_wrapped_functions_expose_original(self):
        self.assertIn("__wrapped__", vars(runtime_guard.heavy_operation("x")(lambda: 1)))
        self.assertTrue(
            hasattr(heavy_facade.heavy_operation("x")(lambda: 1), "__wrapped__")
        )


class PropertyHeavyRuleTest(unittest.TestCase):
    def test_project_has_no_heavy_properties(self):
        rules = {rule.id: rule for rule in load_rules()}
        self.assertIn("PERF-001", rules)
        self.assertEqual(check_rule(rules["PERF-001"]), [])

    def test_rule_detects_heavy_property(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scope = root / "src" / "app"
            scope.mkdir(parents=True)
            (scope / "bad.py").write_text(
                textwrap.dedent(
                    """
                    import hashlib

                    class Bad:
                        @property
                        def token(self):
                            return hashlib.sha1(b"x").hexdigest()
                    """
                ),
                encoding="utf-8",
            )
            rule = Rule(
                id="PERF-001",
                severity="blocker",
                statement="property не тяжёлый",
                layers=("app",),
                check="property_heavy",
                params={"scopes": ["src/app"]},
                doc="test",
            )
            violations = check_property_heavy(rule, root)
            self.assertEqual(len(violations), 1)
            self.assertIn("token", violations[0].message)


if __name__ == "__main__":
    unittest.main()

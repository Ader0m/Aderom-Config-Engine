# -*- coding: utf-8 -*-
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.support import SRC  # noqa: F401

from core.resolver.assembly import AssemblyService
from core.patching.ltx.diff import diff_texts
from core.patching.ltx.document import parse_ltx_document
from core.patching.ltx.generator import DltxGenerator
from core.composition import CoreComposition
from core.models import LineSource
from core.patching.models import PatchFile, PatchOptions
from core.patching.planner import PatchPlanner
from core.patching.targets import patch_file_name, resolve_patch_target
from core.patching.ltx.verifier import (
    ModelPatchVerifier,
    ResolverPatchVerifier,
    apply_patch_document,
)
from core.patching.writer import PatchWriteError, PatchWriter
from core.tree.graph import ReferenceGraphBuilder
from core.resolver.service import ResolverService
from core.tree.builder import TreeBuilder
from core.tree.query import TreeQueryService
from core.xml.service import XmlResolveService


class _Forest:
    def __init__(self, scan_dir, files, parents=None):
        self.scan_dir = str(scan_dir)
        self.files = [Path(p) for p in files]
        self.include_parents = {
            Path(k): {Path(v) for v in values}
            for k, values in (parents or {}).items()
        }


class PatchTargetTest(unittest.TestCase):
    def test_uses_root_not_immediate_parent(self):
        root = Path("C:/game/gamedata/configs/system.ltx")
        middle = Path("C:/game/gamedata/configs/items/a.ltx")
        leaf = Path("C:/game/gamedata/configs/items/b.ltx")

        forest = _Forest(
            root.parent,
            [root, middle, leaf],
            {
                middle: {root},
                leaf: {middle},
            },
        )

        target = resolve_patch_target(forest, leaf)

        self.assertTrue(target.resolved)
        self.assertEqual(target.root_path, root)

    def test_patch_name_preserves_dots_for_engine_attachment(self):
        self.assertEqual(
            patch_file_name(Path("C:/game/wpn.ak74.ltx"), "ace"),
            "mod_wpn.ak74_~ace.ltx",
        )

    def test_patch_suffix_sorts_after_existing_mods(self):
        from core.patching.targets import choose_load_last_suffix

        root = Path("C:/game/system.ltx")
        self.assertEqual(
            choose_load_last_suffix(
                root,
                ["mod_system_old.ltx", "mod_system_aaa.ltx"],
                "ace",
            ),
            "~ace",
        )
        self.assertEqual(
            choose_load_last_suffix(
                root,
                ["mod_system_~zzz.ltx"],
                "ace",
            ),
            "~zzz~",
        )

    def test_ambiguous_when_multiple_roots(self):
        root1 = Path("C:/game/gamedata/configs/a.ltx")
        root2 = Path("C:/game/gamedata/configs/b.ltx")
        leaf = Path("C:/game/gamedata/configs/c.ltx")

        forest = _Forest(
            root1.parent,
            [root1, root2, leaf],
            {leaf: {root1, root2}},
        )

        target = resolve_patch_target(forest, leaf)

        self.assertFalse(target.resolved)
        self.assertTrue(target.ambiguous)
        self.assertEqual(set(target.candidates), {root1, root2})


class PatchPipelineTest(unittest.TestCase):
    def _forest(self, root, source):
        return _Forest(
            root.parent,
            [root, source],
            {source: {root}},
        )

    def test_apply_patch_does_not_mutate_base_document(self):
        base = parse_ltx_document("[a]\nx = 1\n[b]\ny = 2\n")
        patch = parse_ltx_document("![a]\nx = 3\n")

        result, issues = apply_patch_document(base, patch)

        self.assertFalse(issues)
        self.assertEqual(base.values("a"), {"x": "1"})
        self.assertEqual(base.values("b"), {"y": "2"})
        self.assertEqual(result.values("a"), {"x": "3"})
        self.assertEqual(result.values("b"), {"y": "2"})

    def _verified_patch(self, d, suffix="safe"):
        cfg = Path(d) / "gamedata" / "configs"
        cfg.mkdir(parents=True, exist_ok=True)
        root = cfg / "system.ltx"
        source = cfg / "a.ltx"
        root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
        source.write_text("[a]\nx = 1\n", encoding="cp1251")
        forest = self._forest(root, source)
        plan = PatchPlanner().plan_document_change(
            source,
            "[a]\nx = 1\n",
            "[a]\nx = 2\n",
            forest,
            PatchOptions(
                patch_mod="Test",
                suffix=suffix,
                snapshot_id="SNAP",
            ),
        )
        generated = DltxGenerator().generate(plan)
        return (
            cfg,
            source,
            replace(
                generated,
                verification=ModelPatchVerifier().verify(generated),
            ),
        )

    def test_plan_generate_and_verify_set_key(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text('[weapon]\ncost = 100\n', encoding="cp1251")

            forest = self._forest(root, source)
            plan = PatchPlanner().plan_document_change(
                source,
                '[weapon]\ncost = 100\n',
                '[weapon]\ncost = 150\nnew_key = x\n',
                forest,
                PatchOptions(patch_mod="Test", suffix="test"),
            )

            self.assertFalse(plan.has_errors)
            self.assertEqual(plan.target.root_path, root)
            self.assertEqual(plan.patch_file_rel.name, "mod_system_~test.ltx")
            self.assertIn("![weapon]", plan.preview)
            self.assertIn("cost = 150", plan.preview)
            self.assertIn("new_key = x", plan.preview)

            generated = DltxGenerator().generate(plan)
            verification = ModelPatchVerifier().verify(generated)

            self.assertTrue(verification.ok)
            self.assertEqual(
                generated.files[0].relative_path,
                Path("gamedata") / "configs" / "mod_system_~test.ltx",
            )

    def test_new_section_uses_safe_create(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[weapon]\ncost = 100\n", encoding="cp1251")

            plan = PatchPlanner().plan_document_change(
                source,
                "[weapon]\ncost = 100\n",
                "[weapon]\ncost = 100\n[new_section]:weapon\nfoo = bar\n",
                self._forest(root, source),
                PatchOptions(patch_mod="Test", suffix="new"),
            )

            self.assertIn("@[new_section]:weapon", plan.preview)
            generated = DltxGenerator().generate(plan)
            self.assertTrue(ModelPatchVerifier().verify(generated).ok)

    def test_delete_section_is_blocked_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[a]\nx = 1\n[b]\ny = 2\n", encoding="cp1251")

            plan = PatchPlanner().plan_document_change(
                source,
                "[a]\nx = 1\n[b]\ny = 2\n",
                "[a]\nx = 1\n",
                self._forest(root, source),
                PatchOptions(patch_mod="Test", suffix="del"),
            )

            self.assertTrue(plan.has_errors)
            self.assertIn(
                "delete_section_disabled",
                {issue.code for issue in plan.errors()},
            )

            allowed = PatchPlanner().plan_document_change(
                source,
                "[a]\nx = 1\n[b]\ny = 2\n",
                "[a]\nx = 1\n",
                self._forest(root, source),
                PatchOptions(
                    patch_mod="Test",
                    suffix="del",
                    allow_delete_section=True,
                ),
            )
            self.assertFalse(allowed.has_errors)
            self.assertIn("!![b]", allowed.preview)

    def test_parent_removal_renders_and_verifies(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text(
                "[base]\nx = 1\n[weapon]:base\ny = 2\n",
                encoding="cp1251",
            )

            plan = PatchPlanner().plan_document_change(
                source,
                "[base]\nx = 1\n[weapon]:base\ny = 2\n",
                "[base]\nx = 1\n[weapon]\ny = 2\n",
                self._forest(root, source),
                PatchOptions(patch_mod="Test", suffix="parent"),
            )

            self.assertIn("![weapon]:!base", plan.preview)
            generated = DltxGenerator().generate(plan)
            self.assertTrue(ModelPatchVerifier().verify(generated).ok)

    def test_parent_removal_passes_full_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text(
                '[system]\n#include "a.ltx"\n',
                encoding="cp1251",
            )
            source.write_text(
                "[base]\nx = 1\n[weapon]:base\ny = 2\n",
                encoding="cp1251",
            )
            forest = TreeBuilder().build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService()
            resolver.ensure_adapter(forest, cfg)
            services = CoreComposition(
                tree_builder=TreeBuilder(),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )
            plan = services.patch.plan_document_patch(
                source,
                "[base]\nx = 1\n[weapon]:base\ny = 2\n",
                "[base]\nx = 1\n[weapon]\ny = 2\n",
                forest,
                PatchOptions(
                    patch_mod="Test",
                    suffix="parent",
                    snapshot_id="SNAP",
                ),
            )
            self.assertFalse(plan.has_errors, plan.issues)
            generated = services.patch.generate_patch(plan)

            self.assertTrue(generated.verification.ok)
            report = services.patch.patch_commit.roundtrip.verify(generated)
            self.assertTrue(report.ok, report.issues)
            authorization = services.patch.patch_commit.authorize(
                generated,
                confirmed_risks=services.patch.patch_commit.risk_keys(plan),
            )
            self.assertIsNotNone(authorization)

    def test_intermediate_parent_removal_passes_full_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text(
                '[system]\n#include "a.ltx"\n',
                encoding="cp1251",
            )
            before = (
                "[root]\nx = 1\n"
                "[base]:root\n"
                "[weapon]:base\ny = 2\n"
            )
            after = (
                "[root]\nx = 1\n"
                "[base]\n"
                "[weapon]:base\ny = 2\n"
            )
            source.write_text(before, encoding="cp1251")
            forest = TreeBuilder().build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService()
            resolver.ensure_adapter(forest, cfg)
            services = CoreComposition(
                tree_builder=TreeBuilder(),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )
            plan = services.patch.plan_document_patch(
                source,
                before,
                after,
                forest,
                PatchOptions(
                    patch_mod="Test",
                    suffix="chain",
                    snapshot_id="SNAP",
                ),
            )
            self.assertFalse(plan.has_errors, plan.issues)
            generated = services.patch.generate_patch(plan)

            self.assertTrue(generated.verification.ok)
            report = services.patch.patch_commit.roundtrip.verify(generated)
            self.assertTrue(report.ok, report.issues)
            authorization = services.patch.patch_commit.authorize(
                generated,
                confirmed_risks=services.patch.patch_commit.risk_keys(plan),
            )
            self.assertIsNotNone(authorization)

    def test_inherited_key_removal_passes_full_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text(
                '[system]\n#include "a.ltx"\n',
                encoding="cp1251",
            )
            source.write_text(
                "[base]\nx = 1\nkeep = 2\n[weapon]:base\ny = 2\n",
                encoding="cp1251",
            )
            forest = TreeBuilder().build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService()
            resolver.ensure_adapter(forest, cfg)
            services = CoreComposition(
                tree_builder=TreeBuilder(),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )
            plan = services.patch.plan_document_patch(
                source,
                "[base]\nx = 1\nkeep = 2\n[weapon]:base\ny = 2\n",
                "[base]\nkeep = 2\n[weapon]:base\ny = 2\n",
                forest,
                PatchOptions(
                    patch_mod="Test",
                    suffix="inherit",
                    snapshot_id="SNAP",
                ),
            )
            self.assertFalse(plan.has_errors, plan.issues)
            generated = services.patch.generate_patch(plan)

            self.assertTrue(generated.verification.ok)
            report = services.patch.patch_commit.roundtrip.verify(generated)
            self.assertTrue(report.ok, report.issues)
            authorization = services.patch.patch_commit.authorize(
                generated,
                confirmed_risks=services.patch.patch_commit.risk_keys(plan),
            )
            self.assertIsNotNone(authorization)

    def test_inherited_value_change_passes_override_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text(
                '[system]\n#include "a.ltx"\n',
                encoding="cp1251",
            )
            source.write_text(
                "[decoder]\n"
                "cost = 50\n"
                "[recover_mutant_data_device]:decoder\n"
                "inv_name = recover_mutant_data_device_name\n",
                encoding="cp1251",
            )
            before = (
                "[decoder]\n"
                "cost = 50\n"
                "[recover_mutant_data_device]\n"
                "cost = 50\n"
                "inv_name = recover_mutant_data_device_name\n"
            )
            after = before.replace("cost = 50", "cost = 999", 1)
            forest = TreeBuilder().build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService()
            resolver.ensure_adapter(forest, cfg)
            services = CoreComposition(
                tree_builder=TreeBuilder(),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )
            header_source = LineSource(
                kind="file",
                path=source,
                line=0,
            )
            cost_source = LineSource(
                kind="original",
                path=source,
                line=2,
            )
            line_sources = (
                header_source,
                cost_source,
                header_source,
                cost_source,
                LineSource(kind="original", path=source, line=4),
                None,
            )
            for mode, expected_format in (
                ("override", "ltx_override"),
                ("on_file", "ltx"),
            ):
                with self.subTest(mode=mode):
                    result = services.patch.plan_ltx_patch(
                        source,
                        before,
                        after,
                        mode=mode,
                        line_sources=line_sources,
                        forest=forest,
                        options=PatchOptions(
                            patch_mod="Test",
                            suffix="inherit-value",
                            snapshot_id="SNAP",
                        ),
                        resolved=True,
                    )
                    self.assertFalse(
                        result.plan.has_errors,
                        result.plan.issues,
                    )
                    self.assertEqual(result.plan.format, expected_format)
                    self.assertIsNotNone(result.generated)
                    patch_document = parse_ltx_document(
                        result.generated.files[0].text,
                    )
                    self.assertEqual(
                        patch_document.values("decoder").get("cost"),
                        "999",
                    )
                    self.assertEqual(
                        patch_document.values(
                            "recover_mutant_data_device"
                        ).get("cost"),
                        "50",
                    )
                    report = services.patch.patch_commit.roundtrip.verify(
                        result.generated,
                    )
                    self.assertTrue(report.ok, report.issues)

    def test_include_change_does_not_generate_patch(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "a.ltx"
            source.write_text(
                '#include "a.ltx"\n[a]\nx = 1\n',
                encoding="cp1251",
            )
            forest = _Forest(d, [source])
            baseline = '#include "a.ltx"\n[a]\nx = 1\n'
            edited = '#include "b.ltx"\n[a]\nx = 1\n'

            diff = diff_texts(baseline, edited)
            self.assertTrue(diff.has_blocking_issues)
            self.assertEqual(
                diff.blocking_issues()[0].code,
                "include_changed",
            )

            plan = PatchPlanner().plan_document_change(
                source,
                baseline,
                edited,
                forest,
                PatchOptions(patch_mod="Test", suffix="inc"),
            )
            # Планировщик не должен молча превращать смену include
            # в пустой патч: сейчас он отбрасывает такое изменение,
            # поэтому проверяем отсутствие файлов и текста.
            self.assertEqual(plan.changes, ())
            generated = DltxGenerator().generate(plan)
            self.assertEqual(generated.files, ())
            self.assertEqual(generated.text, "")

    def test_writer_requires_verification_and_rejects_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "base"
            base.mkdir()
            root = base / "system.ltx"
            source = base / "a.ltx"
            root.write_text("[system]\n", encoding="cp1251")
            source.write_text("[a]\nx = 1\n", encoding="cp1251")

            plan = PatchPlanner().plan_document_change(
                source,
                "[a]\nx = 1\n",
                "[a]\nx = 2\n",
                _Forest(base, [root, source], {source: {root}}),
                PatchOptions(
                    patch_mod="Test",
                    suffix="write",
                    snapshot_id="SNAP",
                ),
            )
            generated = DltxGenerator().generate(plan)
            self.assertIsNone(generated.verification)

            writer = PatchWriter(require_verification=True)

            with self.assertRaises(PatchWriteError):
                writer.write(generated, Path(d) / "mods" / "Test Patch")

            verified = type(generated)(
                plan=generated.plan,
                files=generated.files,
                text=generated.text,
                verification=ModelPatchVerifier().verify(generated),
            )

            with self.assertRaises(PatchWriteError):
                writer.write(
                    verified,
                    Path(d) / "overwrite" / "Test Patch",
                )

            strict_writer = PatchWriter(
                require_verification=True,
                require_resolver=True,
            )
            with self.assertRaises(PatchWriteError):
                strict_writer.write(
                    verified,
                    Path(d) / "mods" / "Strict Patch",
                )

            written = writer.write(
                verified,
                Path(d) / "mods" / "Test Patch",
            )
            self.assertEqual(len(written), 1)
            self.assertTrue(written[0].is_file())
            self.assertIn(
                "x = 2",
                written[0].read_text(encoding="windows-1251"),
            )

    def test_generated_patch_is_applied_by_resolver4(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text(
                '[weapon]\ncost = 100\nname = "Old"\n',
                encoding="cp1251",
            )

            forest = TreeBuilder().build(
                cfg,
                root,
                use_cache=False,
            )

            plan = PatchPlanner().plan_document_change(
                source,
                '[weapon]\ncost = 100\nname = "Old"\n',
                '[weapon]\ncost = 150\nname = "New"\n',
                forest,
                PatchOptions(patch_mod="Test", suffix="e2e"),
            )
            generated = DltxGenerator().generate(plan)

            patch_path = cfg / generated.files[0].relative_path.relative_to(
                Path("gamedata") / "configs"
            )
            patch_path.write_text(generated.text, encoding="cp1251")

            service = ResolverService()
            text, sources = service.assemble_resolved(root, forest, cfg)

            self.assertIn("cost = 150", text)
            self.assertIn('name = "New"', text)
            patch_lines = [
                src
                for line, src in zip(text.splitlines(), sources)
                if line.startswith(("cost =", "name ="))
            ]
            self.assertTrue(patch_lines)
            self.assertTrue(
                all(
                    src is not None
                    and src.display.startswith("mod_system_~e2e")
                    for src in patch_lines
                ),
                patch_lines,
            )

    def test_writer_requires_confirmation_for_delete_key(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "base"
            base.mkdir()
            root = base / "system.ltx"
            source = base / "a.ltx"
            root.write_text("[system]\n", encoding="cp1251")
            source.write_text("[a]\nx = 1\ny = 2\n", encoding="cp1251")

            plan = PatchPlanner().plan_document_change(
                source,
                "[a]\nx = 1\ny = 2\n",
                "[a]\nx = 1\n",
                _Forest(base, [root, source], {source: {root}}),
                PatchOptions(
                    patch_mod="Test",
                    suffix="confirm",
                    snapshot_id="SNAP",
                ),
            )
            generated = DltxGenerator().generate(plan)
            verified = replace(
                generated,
                verification=ModelPatchVerifier().verify(generated),
            )
            writer = PatchWriter(require_verification=True)

            with self.assertRaises(PatchWriteError):
                writer.write(verified, Path(d) / "mods" / "Needs Confirm")

            confirmed_plan = replace(plan, confirmed=True)
            confirmed_generated = DltxGenerator().generate(confirmed_plan)
            confirmed = replace(
                confirmed_generated,
                verification=ModelPatchVerifier().verify(
                    confirmed_generated
                ),
            )
            written = writer.write(
                confirmed,
                Path(d) / "mods" / "Confirmed",
            )
            self.assertEqual(len(written), 1)

    def test_single_line_plan_supports_full_dltx_set(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="cp1251")
            forest = _Forest(d, [source])

            cases = [
                (
                    "value",
                    "[a]\nx = 1\n",
                    "[a]\nx = 2\n",
                    "x = 2",
                    {},
                ),
                (
                    "rename",
                    "[a]\nx = 1\n",
                    "[a]\ny = 1\n",
                    "!x",
                    {},
                ),
                (
                    "delete",
                    "[a]\nx = 1\n",
                    "[a]\n\n",
                    "!x",
                    {},
                ),
                (
                    "add",
                    "[a]\n\n",
                    "[a]\nx = 1\n",
                    "x = 1",
                    {},
                ),
                (
                    "list_append",
                    "[a]\nlist = a,b\n\n",
                    "[a]\nlist = a,b\n>list = c\n",
                    ">list = c",
                    {},
                ),
                (
                    "parent",
                    "[a]\nx = 1\n",
                    "[a]:base\nx = 1\n",
                    "![a]:base",
                    {},
                ),
                (
                    "delete_section",
                    "[a]\nx = 1\n",
                    "!![a]\nx = 1\n",
                    "!![a]",
                    {"allow_delete_section": True},
                ),
                (
                    "add_section",
                    "[a]\nx = 1\n\n",
                    "[a]\nx = 1\n[new]\n",
                    "@[new]",
                    {},
                ),
            ]

            for name, baseline, edited, expected, extra in cases:
                with self.subTest(name=name):
                    plan = PatchPlanner().plan_single_line_edit(
                        source,
                        baseline,
                        edited,
                        forest=forest,
                        options=PatchOptions(
                            patch_mod="Test",
                            suffix="line",
                            **extra,
                        ),
                    )
                    self.assertFalse(
                        plan.has_errors,
                        [issue.message for issue in plan.errors()],
                    )
                    self.assertIn(expected, plan.preview)

                    generated = DltxGenerator().generate(plan)
                    verification = ModelPatchVerifier().verify(generated)
                    self.assertTrue(
                        verification.ok,
                        [check.name for check in verification.failed_checks],
                    )

    def test_core_services_pipeline_generates_verified_patch(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[w]\ncost = 100\n", encoding="cp1251")

            forest = TreeBuilder().build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService()
            resolver.ensure_adapter(forest, cfg)

            services = CoreComposition(
                tree_builder=TreeBuilder(),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )

            self.assertIsNotNone(services.patch.patch_commit)
            self.assertFalse(hasattr(services, "write_patch"))

            plan = services.patch.plan_document_patch(
                source,
                "[w]\ncost = 100\n",
                "[w]\ncost = 150\n",
                forest,
                PatchOptions(
                    patch_mod="Test",
                    suffix="facade",
                    snapshot_id="SNAP",
                ),
            )
            generated = services.patch.generate_patch(plan)

            self.assertTrue(generated.verification.ok)
            roundtrip = services.patch.patch_commit.roundtrip.verify(generated)
            self.assertTrue(roundtrip.ok, roundtrip.issues)
            self.assertIn(
                "full_diff",
                [check.name for check in roundtrip.checks],
            )
            authorization = services.patch.patch_commit.authorize(generated)
            written = services.patch.patch_commit.commit(
                generated,
                authorization,
                Path(d) / "mods" / "Test Patch",
                expected_snapshot_id=generated.plan.snapshot_id,
                forbidden_roots=[cfg],
            ).paths
            self.assertEqual(len(written), 1)
            self.assertIn(
                "cost = 150",
                written[0].read_text(encoding="windows-1251"),
            )

    def test_dotted_root_patch_is_seen_by_resolver(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "wpn.ak74.ltx"
            (cfg / "system.ltx").write_text("[system]\n", encoding="cp1251")
            root.write_text(
                "[wpn_ak74]\ncost = 100\n",
                encoding="cp1251",
            )

            forest = TreeBuilder().build(
                cfg,
                cfg / "system.ltx",
                use_cache=False,
            )
            service = ResolverService()
            adapter = service.ensure_adapter(forest, cfg)

            plan = PatchPlanner().plan_document_change(
                root,
                "[wpn_ak74]\ncost = 100\n",
                "[wpn_ak74]\ncost = 150\n",
                forest,
                PatchOptions(patch_mod="Test", suffix="ace"),
            )
            generated = DltxGenerator().generate(plan)

            self.assertEqual(
                plan.patch_file_rel.name,
                "mod_wpn.ak74_~ace.ltx",
            )
            self.assertTrue(
                ResolverPatchVerifier(adapter).verify(generated).ok
            )

    def test_resolver_verifier_sees_virtual_patch(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text(
                '[weapon]\ncost = 100\nname = "Old"\n',
                encoding="cp1251",
            )

            forest = TreeBuilder().build(
                cfg,
                root,
                use_cache=False,
            )
            service = ResolverService()
            adapter = service.ensure_adapter(forest, cfg)

            plan = PatchPlanner().plan_document_change(
                source,
                '[weapon]\ncost = 100\nname = "Old"\n',
                '[weapon]\ncost = 150\nname = "New"\n',
                forest,
                PatchOptions(patch_mod="Test", suffix="resolver"),
            )
            generated = DltxGenerator().generate(plan)

            verification = ResolverPatchVerifier(adapter).verify(generated)

            self.assertTrue(verification.ok, verification.issues)
            self.assertTrue(
                any(
                    check.name == "resolver:weapon:cost" and check.ok
                    for check in verification.checks
                )
            )

            from core.patching.models import PatchFile

            bad_text = generated.text.replace("cost = 150", "cost = 999")
            bad_file = replace(
                generated.files[0],
                text=bad_text,
            )
            bad = replace(
                generated,
                text=bad_text,
                files=(bad_file,),
            )
            bad_verification = ResolverPatchVerifier(adapter).verify(bad)

            self.assertFalse(bad_verification.ok)
            self.assertTrue(bad_verification.failed_checks)
            failed_names = {
                check.name for check in bad_verification.failed_checks
            }
            self.assertIn("resolver:weapon:cost", failed_names)
            mismatch = [
                issue
                for issue in bad_verification.issues
                if issue.code == "resolver_value_mismatch"
            ]
            self.assertTrue(mismatch)
            self.assertIn("cost", mismatch[0].message)


    def test_writer_rejects_forbidden_root_and_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            cfg, _source, verified = self._verified_patch(d, "safe")
            writer = PatchWriter(require_verification=True)

            with self.assertRaises(PatchWriteError):
                writer.write(
                    verified,
                    cfg,
                    forbidden_roots=[cfg],
                )

            with self.assertRaises(PatchWriteError):
                writer.write(
                    verified,
                    base / "overwrite" / "Bad Patch",
                )

            good_root = base / "mods" / "Good Patch"
            writer.write(verified, good_root)
            with self.assertRaises(PatchWriteError):
                writer.write(verified, good_root)

    def test_writer_rejects_escaping_relative_paths(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            _cfg, _source, verified = self._verified_patch(d, "escape")
            writer = PatchWriter(require_verification=True)

            for relative in (
                Path("../evil.ltx"),
                Path("C:/evil.ltx"),
            ):
                with self.subTest(relative=relative):
                    bad_file = PatchFile(
                        relative_path=relative,
                        text="bad",
                    )
                    bad = replace(
                        verified,
                        files=(bad_file,),
                        text="bad",
                    )
                    with self.assertRaises(PatchWriteError):
                        writer.write(bad, base / "mods" / "Bad Patch")

    def test_writer_keeps_original_source_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            _cfg, source, verified = self._verified_patch(d, "untouched")
            before = source.read_bytes()

            writer = PatchWriter(require_verification=True)
            written = writer.write(
                verified,
                base / "mods" / "Untouched",
                forbidden_roots=[base / "gamedata"],
            )

            self.assertTrue(written)
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(
                written[0].read_text(encoding="windows-1251").count(
                    "x = 2"
                ),
                1,
            )


if __name__ == "__main__":
    unittest.main()

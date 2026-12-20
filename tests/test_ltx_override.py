# -*- coding: utf-8 -*-
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.support import SRC  # noqa: F401

from core.models import LineSource
from core.patching.ltx.document import parse_ltx_document
from core.patching.ltx.override import LtxOverrideError, LtxOverrideService
from core.patching.models import PatchOptions
from core.patching.planner import PatchPlanner
from core.patching.writer import PatchWriter
from app.projects import ProjectService


class OverrideServices:
    def __init__(self):
        self.patch = PatchPlanner()
        self.ltx_override = LtxOverrideService()

    def plan_ltx_patch(self, *args, **kwargs):
        from core.patching.ltx.service import LtxPatchService

        return LtxPatchService(self).plan(*args, **kwargs)

    def plan_ltx_override(self, *args, **kwargs):
        return self.ltx_override.plan(*args, **kwargs)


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


class LtxOverrideTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / "configs"
        self.config.mkdir()
        self.source = self.config / "items" / "items.ltx"
        self.source.parent.mkdir()
        self.source.write_bytes(b"[item]\nx = old\n")
        self.forest = Forest(self.config, [self.source])
        self.service = LtxOverrideService()

    def test_raw_ltx_full_copy(self):
        result = self.service.plan(
            self.source,
            "[item]\nx = old\n",
            "[item]\nx = new\n",
            forest=self.forest,
            options=PatchOptions(snapshot_id="SNAP"),
        )
        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(len(result.generated.files), 1)
        self.assertEqual(
            result.generated.files[0].relative_path,
            Path("gamedata") / "configs" / "items" / "items.ltx",
        )
        self.assertIn("x = new", result.generated.files[0].text)
        writer = PatchWriter(
            require_verification=True,
            require_resolver=True,
        )
        paths = writer.write(
            replace(
                result.generated,
                plan=replace(result.generated.plan, confirmed=True),
            ),
            Path(self.temp.name) / "mod",
        )
        self.assertTrue(paths[0].is_file())

    def test_resolved_only_original_lines(self):
        baseline = "[item]\nx = old\n"
        edited = "[item]\nx = new\n"
        result = self.service.plan(
            self.source,
            baseline,
            edited,
            line_sources=(
                LineSource(kind="original", path=self.source, line=1),
                LineSource(kind="original", path=self.source, line=2),
            ),
            forest=self.forest,
            options=PatchOptions(),
            resolved=True,
        )
        self.assertTrue(result.generated.verification.ok)
        self.assertIn("x = new", result.generated.files[0].text)

    def test_project_override_mode(self):
        projects = ProjectService(Path(self.temp.name) / "projects")
        projects.create("override", save_mode="override")
        projects.update_draft(self.source, "[item]\nx = new\n")
        preview = projects.build_preview(OverrideServices(), self.forest)
        self.assertEqual(len(preview.items), 1)
        item = preview.items[0]
        self.assertTrue(item.ok, item.error)
        self.assertEqual(item.plan.format, "ltx_override")
        self.assertIn("x = new", item.generated.files[0].text)

    def test_inherited_insert_records_changed_line(self):
        self.source.write_bytes(b"[item]\nbase = 1\n")
        result = self.service.plan(
            self.source,
            "[item]\nbase = 1\nx = 1\n",
            "[item]\nbase = 1\nx = 2\n",
            line_sources=(
                LineSource(kind="file", path=self.source, line=1),
                LineSource(kind="file", path=self.source, line=2),
                LineSource(kind="file", path=self.source, line=2),
            ),
            forest=self.forest,
            options=PatchOptions(),
            resolved=True,
        )

        patch = result.generated.files[0]
        self.assertEqual(patch.change_lines, (2,))
        self.assertIn("x = 2", patch.text)

    def test_resolved_parent_edit_preserves_inherited_child_value(self):
        self.source.write_bytes(
            b"[decoder]\n"
            b"cost = 50\n"
            b"[recover_mutant_data_device]:decoder\n"
            b"inv_name = recover_name\n"
        )
        baseline = (
            "[decoder]\n"
            "cost = 50\n"
            "[recover_mutant_data_device]\n"
            "cost = 50\n"
            "inv_name = recover_name\n"
        )
        edited = baseline.replace("cost = 50", "cost = 999", 1)
        header_source = LineSource(
            kind="file",
            display="GAME\\items\\items.ltx",
            path=self.source,
            line=0,
        )
        cost_source = LineSource(
            kind="original",
            path=self.source,
            line=2,
        )
        line_sources = (
            header_source,
            cost_source,
            header_source,
            cost_source,
            LineSource(kind="original", path=self.source, line=5),
            None,
        )

        result = self.service.plan(
            self.source,
            baseline,
            edited,
            line_sources=line_sources,
            forest=self.forest,
            options=PatchOptions(),
            resolved=True,
        )

        self.assertTrue(result.generated.verification.ok)
        document = parse_ltx_document(result.generated.files[0].text)
        self.assertEqual(document.values("decoder").get("cost"), "999")
        self.assertEqual(
            document.values("recover_mutant_data_device").get("cost"),
            "50",
        )
        self.assertEqual(len(result.plan.changes), 1)

    def test_inherited_child_header_source_resolves_declaring_file(self):
        parent = self.config / "parent.ltx"
        child = self.config / "child.ltx"
        parent.write_bytes(b"[parent]\ncost = 50\n")
        child.write_bytes(b"[child]:parent\nname = c\n")
        forest = Forest(self.config, [parent, child])
        baseline = (
            "[parent]\n"
            "cost = 50\n"
            "[child]\n"
            "cost = 50\n"
            "name = c\n"
        )
        edited = baseline.replace("cost = 50", "cost = 999", 1)
        parent_header = LineSource(
            kind="file",
            display="GAME\\parent.ltx",
            path=parent,
            line=0,
        )
        parent_cost = LineSource(
            kind="file",
            display="GAME\\parent.ltx",
            path=parent,
            line=2,
        )
        child_name = LineSource(
            kind="file",
            display="GAME\\child.ltx",
            path=child,
            line=2,
        )
        # Заголовок resolved-секции [child] ссылается на файл-предок,
        # который секцию [child] не объявляет (так делает проекция
        # резолвера, выбирая файл первого item).
        line_sources = (
            parent_header,
            parent_cost,
            parent_header,
            parent_cost,
            child_name,
            None,
        )

        result = self.service.plan(
            parent,
            baseline,
            edited,
            line_sources=line_sources,
            forest=forest,
            options=PatchOptions(),
            resolved=True,
        )

        self.assertFalse(result.plan.has_errors, result.plan.issues)
        documents = {
            patch.relative_path: parse_ltx_document(patch.text)
            for patch in result.generated.files
        }
        parent_doc = documents[
            Path("gamedata") / "configs" / "parent.ltx"
        ]
        child_doc = documents[
            Path("gamedata") / "configs" / "child.ltx"
        ]
        self.assertEqual(parent_doc.values("parent").get("cost"), "999")
        self.assertEqual(child_doc.values("child").get("cost"), "50")

    def test_inherited_child_missing_in_winner_reports_issue(self):
        parent = self.config / "parent.ltx"
        parent.write_bytes(b"[parent]\ncost = 50\n")
        forest = Forest(self.config, [parent])
        baseline = (
            "[parent]\n"
            "cost = 50\n"
            "[unknown]\n"
            "cost = 50\n"
            "name = c\n"
        )
        edited = baseline.replace("cost = 50", "cost = 999", 1)
        parent_header = LineSource(
            kind="file",
            display="GAME\\parent.ltx",
            path=parent,
            line=0,
        )
        parent_cost = LineSource(
            kind="file",
            display="GAME\\parent.ltx",
            path=parent,
            line=2,
        )
        line_sources = (
            parent_header,
            parent_cost,
            parent_header,
            parent_cost,
            parent_cost,
            None,
        )

        result = self.service.plan(
            parent,
            baseline,
            edited,
            line_sources=line_sources,
            forest=forest,
            options=PatchOptions(),
            resolved=True,
        )

        self.assertTrue(result.plan.has_errors)
        self.assertIn(
            "ltx_override_inherited_preserve_failed",
            [issue.code for issue in result.plan.issues],
        )

    def test_resolved_child_edit_leaves_parent_unchanged(self):
        self.source.write_bytes(
            b"[decoder]\n"
            b"cost = 50\n"
            b"[recover_mutant_data_device]:decoder\n"
            b"inv_name = recover_name\n"
        )
        baseline = (
            "[decoder]\n"
            "cost = 50\n"
            "[recover_mutant_data_device]\n"
            "cost = 50\n"
            "inv_name = recover_name\n"
        )
        edited = baseline.replace(
            "[recover_mutant_data_device]\ncost = 50",
            "[recover_mutant_data_device]\ncost = 999",
        )
        header_source = LineSource(
            kind="file",
            display="GAME\\items\\items.ltx",
            path=self.source,
            line=0,
        )
        cost_source = LineSource(
            kind="original",
            path=self.source,
            line=2,
        )
        line_sources = (
            header_source,
            cost_source,
            header_source,
            cost_source,
            LineSource(kind="original", path=self.source, line=5),
            None,
        )

        result = self.service.plan(
            self.source,
            baseline,
            edited,
            line_sources=line_sources,
            forest=self.forest,
            options=PatchOptions(),
            resolved=True,
        )

        self.assertTrue(result.generated.verification.ok)
        document = parse_ltx_document(result.generated.files[0].text)
        self.assertEqual(document.values("decoder").get("cost"), "50")
        self.assertEqual(
            document.values("recover_mutant_data_device").get("cost"),
            "999",
        )
        self.assertEqual(len(result.plan.changes), 1)

    def test_insert_above_replacement_shifts_changed_line(self):
        self.source.write_bytes(
            b"[first]\nx = 1\n[second]\na = 1\n"
        )
        result = self.service.plan(
            self.source,
            "[first]\nx = 1\ny = 1\n[second]\na = 1\n",
            "[first]\nx = 1\ny = 2\n[second]\na = 10\n",
            line_sources=(
                LineSource(kind="file", path=self.source, line=1),
                LineSource(kind="file", path=self.source, line=2),
                LineSource(kind="file", path=self.source, line=2),
                LineSource(kind="file", path=self.source, line=3),
                LineSource(kind="file", path=self.source, line=4),
            ),
            forest=self.forest,
            options=PatchOptions(),
            resolved=True,
        )

        patch = result.generated.files[0]
        self.assertEqual(patch.change_lines, (2, 4))

    def test_project_override_resolved_without_sources(self):
        projects = ProjectService(Path(self.temp.name) / "projects")
        projects.create("override", save_mode="override")
        projects.update_resolved_draft(
            "resolved:items",
            self.source,
            "items.ltx (resolved)",
            "[item]\nx = old\n",
            "[item]\nx = new\n",
            line_sources=(),
        )
        preview = projects.build_preview(OverrideServices(), self.forest)
        self.assertEqual(len(preview.items), 1)
        item = preview.items[0]
        self.assertTrue(item.ok, item.error)
        self.assertEqual(item.plan.format, "ltx_override")
        self.assertIn("x = new", item.generated.files[0].text)

    def test_resolved_without_line_sources_uses_opened_file(self):
        result = self.service.plan(
            self.source,
            "[item]\nx = old\n",
            "[item]\nx = new\n",
            line_sources=(),
            forest=self.forest,
            options=PatchOptions(),
            resolved=True,
        )
        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(
            result.generated.files[0].relative_path,
            Path("gamedata") / "configs" / "items" / "items.ltx",
        )
        self.assertIn("x = new", result.generated.files[0].text)

    def test_resolved_file_winner_is_copied(self):
        child = self.config / "items" / "child.ltx"
        child.write_bytes(b"[item]\nx = old\n")
        forest = Forest(self.config, [self.source, child])
        result = self.service.plan(
            self.source,
            "[item]\nx = old\n",
            "[item]\nx = new\n",
            line_sources=(
                LineSource(kind="original", path=self.source, line=1),
                LineSource(
                    kind="file",
                    display="child.ltx",
                    path=child,
                    line=0,
                ),
            ),
            forest=forest,
            options=PatchOptions(),
            resolved=True,
        )
        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(
            result.generated.files[0].relative_path.name,
            "child.ltx",
        )
        self.assertIn("x = new", result.generated.files[0].text)

    def test_project_override_resolved_added_key_builds_patch(self):
        baseline = "[item]\nx = old\n"
        edited = "[item]\nx = old\ny = 2\n"
        header_source = LineSource(
            kind="file",
            display="GAME\\items\\items.ltx",
            path=self.source,
            line=1,
        )
        projects = ProjectService(Path(self.temp.name) / "projects")
        projects.create("override", save_mode="override")
        projects.update_resolved_draft(
            "resolved:items",
            self.source,
            "RESOLVED: items.ltx",
            baseline,
            edited,
            line_sources=(
                header_source,
                LineSource(kind="original", path=self.source, line=2),
                None,
                None,
            ),
        )
        preview = projects.build_preview(OverrideServices(), self.forest)
        self.assertEqual(len(preview.items), 1)
        item = preview.items[0]
        self.assertTrue(item.ok, item.error)
        self.assertEqual(item.plan.format, "ltx_override")
        self.assertIn("y = 2", item.generated.files[0].text)

    def test_resolved_added_key_is_inserted_into_winner_section(self):
        baseline = "[item]\nx = old\n"
        edited = "[item]\nx = old\ny = 2\n"
        header_source = LineSource(
            kind="file",
            display="GAME\\items\\items.ltx",
            path=self.source,
            line=1,
        )
        value_source = LineSource(
            kind="original",
            path=self.source,
            line=2,
        )
        result = self.service.plan(
            self.source,
            baseline,
            edited,
            line_sources=(
                header_source,
                value_source,
                LineSource(
                    kind="file",
                    display="GAME\\items\\items.ltx",
                    path=self.source,
                    line=0,
                ),
                None,
            ),
            forest=self.forest,
            options=PatchOptions(),
            resolved=True,
        )
        self.assertTrue(result.generated.verification.ok)
        document = parse_ltx_document(
            result.generated.files[0].text
        )
        self.assertEqual(document.values("item").get("x"), "old")
        self.assertEqual(document.values("item").get("y"), "2")
        self.assertEqual(
            result.plan.changes[0].kind,
            "add_key",
        )
        self.assertEqual(
            result.generated.files[0].relative_path,
            Path("gamedata") / "configs" / "items" / "items.ltx",
        )

    def test_resolved_added_key_without_winner_section_uses_dltx(self):
        winner = self.config / "items" / "parent.ltx"
        winner.write_bytes(b"[parent]\nx = 1\n")
        forest = Forest(self.config, [self.source, winner])
        baseline = "[child]\nx = 1\n"
        edited = "[child]\nx = 1\ny = 2\n"
        header_source = LineSource(
            kind="file",
            display="GAME\\items\\parent.ltx",
            path=winner,
            line=1,
        )
        result = self.service.plan(
            self.source,
            baseline,
            edited,
            line_sources=(
                header_source,
                LineSource(kind="original", path=self.source, line=2),
                header_source,
                None,
            ),
            forest=forest,
            options=PatchOptions(),
            resolved=True,
        )
        self.assertTrue(result.generated.verification.ok)
        patch_file = result.generated.files[0]
        self.assertEqual(
            patch_file.relative_path,
            Path("gamedata")
            / "configs"
            / "items"
            / "mod_items_~ace.ltx",
        )
        self.assertIn("![child]", patch_file.text)
        self.assertIn("y = 2", patch_file.text)

    def test_resolved_inherited_line_is_inserted_into_winner_section(self):
        winner = self.config / "creatures" / "m_bibliotekar.ltx"
        winner.parent.mkdir()
        winner.write_bytes(
            b"[m_bibliotekar_e]\n"
            b"Morale_Despondent_Threashold\t= 0.5\n"
            b"\n"
            b"[bibliotekar_normal]:m_bibliotekar_e\n"
        )
        forest = Forest(self.config, [self.source, winner])
        baseline = (
            "; Assembled root: test\n"
            "\n"
            "[bibliotekar_normal]\n"
            "Morale_Despondent_Threashold = 0.5\n"
        )
        edited = baseline.replace("= 0.5", "= 0.7")

        result = self.service.plan(
            self.source,
            baseline,
            edited,
            line_sources=(
                None,
                None,
                None,
                LineSource(
                    kind="file",
                    display="GAME\\creatures\\m_bibliotekar.ltx",
                    path=winner,
                    line=0,
                ),
                None,
            ),
            forest=forest,
            options=PatchOptions(),
            resolved=True,
        )

        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(len(result.generated.files), 1)
        patch_file = result.generated.files[0]
        self.assertEqual(
            patch_file.relative_path,
            Path("gamedata") / "configs" / "creatures"
            / "m_bibliotekar.ltx",
        )
        document = parse_ltx_document(patch_file.text)
        self.assertEqual(
            document.values("bibliotekar_normal").get(
                "Morale_Despondent_Threashold"
            ),
            "0.7",
        )
        self.assertEqual(
            document.values("m_bibliotekar_e").get(
                "Morale_Despondent_Threashold"
            ),
            "0.5",
        )
        self.assertTrue(
            any(
                issue.code == "ltx_override_inherited_insert"
                for issue in result.plan.warnings
            )
        )
        self.assertFalse(
            any(
                issue.code == "ltx_override_dltx_fallback"
                for issue in result.plan.warnings
            )
        )

    def test_resolved_inherited_line_without_winner_section_uses_dltx(self):
        winner = self.config / "creatures" / "parent.ltx"
        winner.parent.mkdir()
        winner.write_bytes(
            b"[addon]:booster\n"
            b"remove_after_use = false\n"
        )
        forest = Forest(self.config, [self.source, winner])
        baseline = "[0kp2]\nremove_after_use = false\n"
        edited = "[0kp2]\nremove_after_use = true\n"

        result = self.service.plan(
            self.source,
            baseline,
            edited,
            line_sources=(
                None,
                LineSource(
                    kind="file",
                    display="GAME\\creatures\\parent.ltx",
                    path=winner,
                    line=0,
                ),
                None,
            ),
            forest=forest,
            options=PatchOptions(),
            resolved=True,
        )

        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(len(result.generated.files), 1)
        self.assertEqual(
            result.generated.files[0].relative_path,
            Path("gamedata") / "configs" / "items"
            / "mod_items_~ace.ltx",
        )
        self.assertIn("![0kp2]", result.generated.files[0].text)
        self.assertIn(
            "remove_after_use = true",
            result.generated.files[0].text,
        )
        self.assertNotIn(
            "[addon]",
            result.generated.files[0].text,
        )
        self.assertTrue(
            any(
                issue.code == "ltx_override_dltx_fallback"
                for issue in result.plan.warnings
            )
        )

    def test_resolved_mixed_edit_uses_two_copies(self):
        winner = self.config / "creatures" / "m_bibliotekar.ltx"
        winner.parent.mkdir()
        winner.write_bytes(
            b"[m_bibliotekar_e]\n"
            b"Morale_Despondent_Threashold\t= 0.5\n"
            b"\n"
            b"[bibliotekar_normal]:m_bibliotekar_e\n"
        )
        forest = Forest(self.config, [self.source, winner])
        baseline = (
            "[item]\n"
            "x = old\n"
            "\n"
            "[bibliotekar_normal]\n"
            "Morale_Despondent_Threashold = 0.5\n"
        )
        edited = (
            baseline.replace("x = old", "x = new")
            .replace("= 0.5", "= 0.7")
        )

        result = self.service.plan(
            self.source,
            baseline,
            edited,
            line_sources=(
                LineSource(kind="original", path=self.source, line=1),
                LineSource(kind="original", path=self.source, line=2),
                None,
                LineSource(kind="file", path=winner, line=4),
                LineSource(kind="file", path=winner, line=0),
            ),
            forest=forest,
            options=PatchOptions(),
            resolved=True,
        )

        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(len(result.generated.files), 2)
        paths = [
            file.relative_path for file in result.generated.files
        ]
        self.assertIn(
            Path("gamedata") / "configs" / "items" / "items.ltx",
            paths,
        )
        self.assertIn(
            Path("gamedata") / "configs" / "creatures"
            / "m_bibliotekar.ltx",
            paths,
        )
        copy_text = next(
            file.text
            for file in result.generated.files
            if file.relative_path.name == "items.ltx"
        )
        winner_text = next(
            file.text
            for file in result.generated.files
            if file.relative_path.name == "m_bibliotekar.ltx"
        )
        self.assertIn("x = new", copy_text)
        winner_document = parse_ltx_document(winner_text)
        self.assertEqual(
            winner_document.values("bibliotekar_normal").get(
                "Morale_Despondent_Threashold"
            ),
            "0.7",
        )
        self.assertEqual(
            winner_document.values("m_bibliotekar_e").get(
                "Morale_Despondent_Threashold"
            ),
            "0.5",
        )

    def test_resolved_unknown_owner_without_explicit_line_uses_dltx(self):
        baseline = "[other]\ny = old\n"
        edited = "[other]\ny = new\n"

        result = self.service.plan(
            self.source,
            baseline,
            edited,
            line_sources=(None, None, None),
            forest=self.forest,
            options=PatchOptions(),
            resolved=True,
        )

        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(len(result.generated.files), 1)
        self.assertEqual(
            result.generated.files[0].relative_path,
            Path("gamedata") / "configs" / "items"
            / "mod_items_~ace.ltx",
        )
        self.assertIn("![other]", result.generated.files[0].text)
        self.assertIn("y = new", result.generated.files[0].text)
        self.assertTrue(
            any(
                issue.code == "ltx_override_dltx_fallback"
                for issue in result.plan.warnings
            )
        )


    def test_resolved_line_without_spaces_around_equals(self):
        winner = self.config / "items" / "child.ltx"
        winner.write_bytes(b"[item]\nx=old\n")
        forest = Forest(self.config, [self.source, winner])

        result = self.service.plan(
            self.source,
            "[item]\nx = old\n",
            "[item]\nx = new\n",
            line_sources=(
                LineSource(kind="original", path=self.source, line=1),
                LineSource(
                    kind="file",
                    display="GAME\\items\\child.ltx",
                    path=winner,
                    line=0,
                ),
            ),
            forest=forest,
            options=PatchOptions(),
            resolved=True,
        )

        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(
            result.generated.files[0].relative_path,
            Path("gamedata") / "configs" / "items" / "child.ltx",
        )
        self.assertIn("x = new", result.generated.files[0].text)

    def test_winner_display_path_without_physical_path(self):
        mod_file = (
            Path(self.temp.name)
            / "MO2"
            / "mods"
            / "GRA Bolt"
            / "gamedata"
            / "configs"
            / "items"
            / "trade"
            / "presets"
            / "trade_presets.ltx"
        )
        mod_file.parent.mkdir(parents=True)
        mod_file.write_bytes(b"[ammo]\nammo_vog_25 = 1\n")

        result = self.service.plan(
            self.source,
            "[ammo]\nammo_vog_25 = 1\n",
            "[ammo]\nammo_vog_25 = 2\n",
            line_sources=(
                LineSource(kind="original", path=self.source, line=1),
                LineSource(
                    kind="file",
                    display=(
                        "MO2\\GRA Bolt\\gamedata\\configs\\items\\"
                        "trade\\presets\\trade_presets.ltx"
                    ),
                    path=None,
                    line=0,
                ),
            ),
            forest=self.forest,
            options=PatchOptions(),
            resolved=True,
        )
        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(
            result.generated.files[0].relative_path,
            Path("gamedata") / "configs" / "items" / "trade"
            / "presets" / "trade_presets.ltx",
        )
        self.assertIn("ammo_vog_25 = 2", result.generated.files[0].text)

    def test_resolved_patch_winner_is_overridden(self):
        patch = self.config / "items" / "mod_items_~other.ltx"
        patch.write_bytes(b"[item]\nx = old\n")
        forest = Forest(self.config, [self.source, patch])
        result = self.service.plan(
            self.source,
            "[item]\nx = old\n",
            "[item]\nx = new\n",
            line_sources=(
                LineSource(kind="original", path=self.source, line=1),
                LineSource(
                    kind="patch",
                    display="mod_items_~other.ltx",
                    path=patch,
                    line=0,
                ),
            ),
            forest=forest,
            options=PatchOptions(),
            resolved=True,
        )
        self.assertTrue(result.generated.verification.ok)
        self.assertEqual(
            result.generated.files[0].relative_path.name,
            "mod_items_~other.ltx",
        )
        self.assertIn("x = new", result.generated.files[0].text)
        self.assertTrue(
            any(
                issue.code == "ltx_override_dltx_patch_winner"
                for issue in result.plan.warnings
            )
        )


if __name__ == "__main__":
    unittest.main()

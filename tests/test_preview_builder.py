# -*- coding: utf-8 -*-
"""Предпросмотр как сценарий app: снимок, кэш и идентичность проекта."""

import tempfile
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401

from app.patching.models import PreviewItem
from app.patching.preview import PreviewSnapshot, ProjectPreviewBuilder
from app.projects import (
    Project,
    ProjectAssetDraft,
    ProjectDraft,
    ProjectResolvedDraft,
    ProjectService,
)
from app.projects.assets import ProjectAssetRegistry
from app.projects.readers import ProjectFileReaderRegistry
from core.models import LineSource
from core.patching.ltx.diff import DocumentChange
from core.patching.models import (
    GeneratedPatch,
    PatchFile,
    PatchPlan,
    PatchTarget,
    VerificationResult,
)


class _Services:
    """Заглушка core: для пустого проекта engine не вызывается."""


class _Forest:
    cache_id = "snapshot-1"
    scan_dir = "C:/game/gamedata/configs"
    files = ()
    xml_files = ()


def _project(root: Path) -> Project:
    return Project(
        id="demo",
        name="Demo",
        root_dir=root,
        modules=[],
        save_mode="root",
        xml_patch_mode="xml",
        created_at="2026-01-01T00:00:00",
        module_settings={"test.mode": "merge"},
    )


def _builder() -> ProjectPreviewBuilder:
    return ProjectPreviewBuilder(
        ProjectAssetRegistry(),
        ProjectFileReaderRegistry(),
    )


class PreviewSnapshotTest(unittest.TestCase):
    def test_copies_only_changed_drafts(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            project = _project(root)
            changed = ProjectDraft(
                path=root / "a.ltx",
                original_text="a = 1\n",
                current_text="a = 2\n",
                saved_text="a = 2\n",
            )
            unchanged = ProjectDraft(
                path=root / "b.ltx",
                original_text="b = 1\n",
                current_text="b = 1\n",
                saved_text="b = 1\n",
            )
            project.drafts = {
                "a": changed,
                "b": unchanged,
            }
            project.assets = {
                "c": ProjectAssetDraft(
                    path=root / "c.ogg",
                    original_sha1="",
                    current_bytes=b"data",
                    saved_bytes=b"",
                )
            }
            project.resolved_drafts = {
                "r": ProjectResolvedDraft(
                    root_path=root / "configs",
                    title="root",
                    original_text="x = 1\n",
                    current_text="x = 2\n",
                    saved_text="x = 2\n",
                    tab_id="tab",
                )
            }

            snapshot = PreviewSnapshot.capture(
                project,
                save_mode="root",
                xml_patch_mode="xml",
                module_settings={"test.mode": "merge"},
            )

            self.assertIs(snapshot.project, project)
            self.assertEqual(snapshot.project_id, "demo")
            self.assertEqual(snapshot.project_name, "Demo")
            self.assertEqual(snapshot.save_mode, "root")
            self.assertEqual(snapshot.xml_patch_mode, "xml")
            self.assertEqual(
                snapshot.module_settings,
                {"test.mode": "merge"},
            )
            self.assertEqual(len(snapshot.drafts), 1)
            self.assertIsNot(snapshot.drafts[0], changed)
            self.assertEqual(snapshot.drafts[0].current_text, "a = 2\n")
            self.assertEqual(len(snapshot.assets), 1)
            self.assertEqual(len(snapshot.resolved_drafts), 1)
            self.assertIsNot(
                snapshot.resolved_drafts[0],
                project.resolved_drafts["r"],
            )


class PreviewTokenTest(unittest.TestCase):
    def _capture(
        self,
        project,
        snapshot_id="SNAP-1",
        content_revision=0,
    ):
        return PreviewSnapshot.capture(
            project,
            save_mode=project.save_mode,
            xml_patch_mode=project.xml_patch_mode,
            module_settings=project.module_settings,
            content_revision=content_revision,
        ).revision_token(snapshot_id)

    def test_token_tracks_content_and_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            project = _project(root)
            draft = ProjectDraft(
                path=root / "a.ltx",
                original_text="a = 1\n",
                current_text="a = 2\n",
                saved_text="a = 1\n",
            )
            project.drafts["a"] = draft

            first = self._capture(project)
            self.assertTrue(first)
            self.assertEqual(first, self._capture(project))
            self.assertNotEqual(first, self._capture(project, "SNAP-2"))
            self.assertNotEqual(
                first,
                self._capture(project, content_revision=1),
            )

            draft.current_text = "a = 3\n"
            self.assertNotEqual(first, self._capture(project))

    def test_token_is_stable_for_settings_order(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            first = _project(root)
            first.module_settings = {"a": 1, "b": {"x": 2}}
            second = _project(root)
            second.module_settings = {"b": {"x": 2}, "a": 1}

            self.assertEqual(
                self._capture(first),
                self._capture(second),
            )

    def test_token_ignores_revision_bump_without_content_change(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            project = _project(root)
            draft = ProjectDraft(
                path=root / "a.ltx",
                original_text="a = 1\n",
                current_text="a = 2\n",
                saved_text="a = 2\n",
            )
            project.drafts["a"] = draft

            first = self._capture(project)
            draft.revision += 1
            draft.saved_text = draft.current_text
            draft.saved_at = 1.0

            self.assertEqual(first, self._capture(project))


class ProjectPreviewBuilderTest(unittest.TestCase):
    def test_empty_project_returns_empty_preview(self):
        with tempfile.TemporaryDirectory() as d:
            project = _project(Path(d))
            builder = _builder()

            preview = builder.build(
                _Services(),
                _Forest(),
                PreviewSnapshot.capture(
                    project,
                    save_mode="root",
                    xml_patch_mode="xml",
                    module_settings={},
                ),
            )

            self.assertIs(preview.project, project)
            self.assertEqual(preview.items, ())

    def test_invalidate_clears_cache(self):
        builder = _builder()
        builder._cached_preview_items(("key",), lambda: ("value",))
        self.assertEqual(
            builder._cache_service.namespace_entry_count(
                builder.PREVIEW_CACHE_NAMESPACE,
            ),
            1,
        )

        builder.invalidate()

        self.assertEqual(
            builder._cache_service.namespace_entry_count(
                builder.PREVIEW_CACHE_NAMESPACE,
            ),
            0,
        )


class PreviewItemPlanRangesTest(unittest.TestCase):
    """Маркеры берут изменения из плана, если change_map пуст."""

    def _item(self, patch_path, patch_text, change_lines=()):
        source = Path("gamedata/configs/items/items/items_food.ltx")
        root = Path("gamedata/configs/system.ltx")
        resolved = ProjectResolvedDraft(
            root_path=root,
            title="system.ltx",
            original_text="a\nb\nc\n",
            current_text="a\nB\nc\n",
            saved_text="a\nB\nc\n",
            tab_id="tab",
            line_sources=(
                LineSource(kind="file", path=source, line=10),
                LineSource(kind="file", path=source, line=20),
                LineSource(kind="file", path=source, line=30),
            ),
            change_ranges=(),
        )
        plan = PatchPlan(
            source_path=root,
            target=PatchTarget(source_path=root, root_path=root),
            patch_mod="ACE Patch",
            patch_file_rel=patch_path,
            changes=(
                DocumentChange(
                    kind="set_key",
                    section="item",
                    key="x",
                    line_after=2,
                    line_before=2,
                ),
            ),
        )
        generated = GeneratedPatch(
            plan=plan,
            files=(
                PatchFile(
                    relative_path=Path("gamedata") / patch_path,
                    text=patch_text,
                    change_lines=change_lines,
                ),
            ),
            verification=VerificationResult(ok=True),
        )
        return PreviewItem(
            title="system.ltx",
            source_path=root,
            plan=plan,
            generated=generated,
            kind="resolved",
            resolved=resolved,
        )

    def test_empty_change_map_maps_plan_line_to_source_file(self):
        item = self._item(
            Path("configs/items/items/items_food.ltx"),
            "[item]\nx = 1\n",
        )
        self.assertEqual(
            item.view.patch_files[0].change_ranges,
            ((19, 20),),
        )

    def test_patch_file_change_lines_take_priority(self):
        item = self._item(
            Path("configs/items/items/items_food.ltx"),
            "[item]\nx = 1\n",
            change_lines=(2,),
        )
        self.assertEqual(
            item.view.patch_files[0].change_ranges,
            ((2, 3),),
        )

    def test_root_patch_file_uses_plan_ranges_when_map_empty(self):
        item = self._item(
            Path("configs/system.ltx"),
            "a\nB\nc\n",
        )
        self.assertEqual(
            item.view.patch_files[0].change_ranges,
            ((1, 2),),
        )


class ServicePreviewBuilderTest(unittest.TestCase):
    def test_service_build_preview_keeps_project_identity(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            project = service.create("Empty")

            preview = service.build_preview(_Services(), _Forest())

            self.assertIs(preview.project, project)
            self.assertEqual(preview.items, ())

    def test_service_preview_token_matches_current_state(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("Empty")

            preview = service.build_preview(_Services(), _Forest())

            self.assertTrue(preview.revision_token)
            self.assertEqual(
                preview.revision_token,
                service.preview_revision_token("snapshot-1"),
            )
            self.assertEqual(
                preview.content_revision,
                service.content_revision,
            )

    def test_service_preview_rejects_other_project(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            first = service.create("First")
            service.create("Second")

            preview = service.build_preview(
                _Services(),
                _Forest(),
                expected_project=first,
            )

            self.assertIsNone(preview)

    def test_service_invalidate_preview_cache(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("Empty")
            builder = service.preview_builder
            builder._cached_preview_items(("key",), lambda: ("value",))

            service.invalidate_preview_cache()

            self.assertEqual(
                builder._cache_service.namespace_entry_count(
                    builder.PREVIEW_CACHE_NAMESPACE,
                ),
                0,
            )


if __name__ == "__main__":
    unittest.main()

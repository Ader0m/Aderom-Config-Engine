# -*- coding: utf-8 -*-
"""P1-08: единый канонический токен overlay и снимка предпросмотра."""

import ast
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401
from tests.test_project_use_cases import (
    _Forest,
    _Services,
    _preview_item,
)

from sdk import SDK_VERSION
from sdk.contracts import ProjectOverlay

from app.patching.commit import write_preview
from app.patching.models import PreviewStaleError, ProjectPatchPreview
from app.patching.preview import PreviewSnapshot
from app.projects import (
    ProjectAssetDraft,
    ProjectDraft,
    ProjectResolvedDraft,
    ProjectService,
)
from app.projects.overlay import OverlayBuilder
from core.api.cache import project_overlay_signature
from core.models import LineSource
from core.tools import cache as cache_module
from core.tools.paths import path_key
from sdk.contracts.models import _canonical_path_key


def _overlay(**overrides):
    values = {
        "source_files": {
            Path("configs/a.ltx"): "[a]\nx = 1\n",
        },
        "resolved_edits": {
            Path("configs/system.ltx"): (
                "[a]\nx = 1\n",
                "[a]\nx = 2\n",
                (LineSource(kind="file", display="a.ltx", line=2),),
            ),
        },
        "new_files": frozenset({Path("configs/new.ltx")}),
        "asset_files": {Path("sounds/a.ogg"): b"OGG"},
        "new_assets": frozenset(),
    }
    values.update(overrides)
    return ProjectOverlay(**values)


class OverlayTokenTest(unittest.TestCase):
    def test_public_contract_version(self):
        self.assertEqual(SDK_VERSION, "0.28.0")

    def test_empty_overlay_always_has_nonempty_token(self):
        empty = ProjectOverlay()
        self.assertTrue(empty.revision_token)
        self.assertEqual(empty.revision_token, empty.revision)
        self.assertEqual(empty.revision_token, ProjectOverlay().revision_token)
        self.assertEqual(
            project_overlay_signature(empty),
            empty.revision_token,
        )
        self.assertEqual(project_overlay_signature(None), "")

        built = OverlayBuilder().build(None)
        self.assertTrue(built.revision_token)
        self.assertEqual(built.revision_token, empty.revision_token)

    def test_equal_content_has_equal_token_and_path_forms_match(self):
        root = Path.cwd() / "configs" / "a.ltx"
        forms = [
            root,
            Path(str(root).replace("\\", "/")),
            Path(str(root).upper()),
            root.parent / ".." / root.parent.name / root.name,
        ]
        tokens = {
            ProjectOverlay(
                source_files={form: "[a]\nx = 1\n"},
            ).revision_token
            for form in forms
        }
        self.assertEqual(len(tokens), 1)
        self.assertEqual(
            next(iter(tokens)),
            ProjectOverlay(
                source_files={root: "[a]\nx = 1\n"},
            ).revision_token,
        )

        for form in forms:
            self.assertEqual(_canonical_path_key(form), path_key(form))

        first = _overlay()
        second = _overlay()
        self.assertEqual(first.revision_token, second.revision_token)
        self.assertEqual(first.revision, first.revision_token)

    def test_scoped_overlay_shares_large_source_digest_cache(self):
        sources = tuple(
            LineSource(
                kind="key",
                display="system.ltx:%d" % (index + 1),
                line=index + 1,
            )
            for index in range(1024)
        )
        overlay = ProjectOverlay(
            resolved_edits={
                Path("configs/system.ltx"): (
                    "old",
                    "new",
                    sources,
                ),
            },
        )
        scoped = overlay.scoped(
            resolved_edits={
                Path("configs/system.ltx"): (
                    "old",
                    "new",
                    sources,
                ),
            },
        )
        self.assertIs(
            scoped._source_digest_cache,
            overlay._source_digest_cache,
        )
        token = scoped.revision_token
        self.assertTrue(token)
        self.assertIn(id(sources), overlay._source_digest_cache)
        self.assertEqual(
            scoped.revision_token,
            ProjectOverlay(
                resolved_edits={
                    Path("configs/system.ltx"): (
                        "old",
                        "new",
                        sources,
                    ),
                },
            ).revision_token,
        )

        # Повторная scoped-подпись берёт общий кэш digest.
        fresh_scoped = overlay.scoped(
            resolved_edits={
                Path("configs/system.ltx"): (
                    "old",
                    "new",
                    sources,
                ),
            },
        )
        self.assertEqual(fresh_scoped.revision_token, token)
        self.assertIs(
            fresh_scoped._source_digest_cache,
            overlay._source_digest_cache,
        )

    def test_any_change_changes_token(self):
        base = _overlay()
        variants = [
            _overlay(
                source_files={
                    Path("configs/a.ltx"): "[a]\nx = 2\n",
                },
            ),
            _overlay(
                source_files={
                    Path("configs/b.ltx"): "[a]\nx = 1\n",
                },
            ),
            _overlay(
                resolved_edits={
                    Path("configs/system.ltx"): (
                        "[a]\nx = 0\n",
                        "[a]\nx = 2\n",
                        (
                            LineSource(
                                kind="file",
                                display="a.ltx",
                                line=2,
                            ),
                        ),
                    ),
                },
            ),
            _overlay(
                resolved_edits={
                    Path("configs/system.ltx"): (
                        "[a]\nx = 1\n",
                        "[a]\nx = 3\n",
                        (
                            LineSource(
                                kind="file",
                                display="a.ltx",
                                line=2,
                            ),
                        ),
                    ),
                },
            ),
            _overlay(
                resolved_edits={
                    Path("configs/system.ltx"): (
                        "[a]\nx = 1\n",
                        "[a]\nx = 2\n",
                        (
                            LineSource(
                                kind="file",
                                display="b.ltx",
                                line=2,
                            ),
                        ),
                    ),
                },
            ),
            _overlay(new_files=frozenset({Path("configs/other.ltx")})),
            _overlay(asset_files={Path("sounds/a.ogg"): b"OGX"}),
            _overlay(new_assets=frozenset({Path("sounds/a.ogg")})),
            _overlay(
                asset_files={},
                new_assets=frozenset({Path("sounds/new.ogg")}),
            ),
        ]
        seen = {base.revision_token}
        for variant in variants:
            token = variant.revision_token
            self.assertTrue(token)
            self.assertNotIn(token, seen)
            seen.add(token)

    def test_service_overlay_tracks_asset_only_changes(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("Assets")
            empty_token = service.project_overlay().revision_token
            self.assertTrue(empty_token)

            asset = Path(d) / "gamedata" / "sounds" / "a.ogg"
            asset.parent.mkdir(parents=True)
            asset.write_bytes(b"ORIGINAL")
            service.update_asset_draft(asset, b"N1")
            first = service.project_overlay()
            self.assertTrue(first.revision_token)
            self.assertNotEqual(first.revision_token, empty_token)
            self.assertEqual(first.asset_files[asset], b"N1")

            # no-op правка и сохранение не меняют содержимое overlay.
            service.update_asset_draft(asset, b"N1")
            self.assertEqual(
                service.project_overlay().revision_token,
                first.revision_token,
            )
            service.save_asset_draft(asset)
            self.assertEqual(
                service.project_overlay().revision_token,
                first.revision_token,
            )

            service.update_asset_draft(asset, b"N2")
            second = service.project_overlay().revision_token
            self.assertNotEqual(second, first.revision_token)
            self.assertNotEqual(second, empty_token)

            service.remove_asset_draft(asset)
            self.assertEqual(
                service.project_overlay().revision_token,
                empty_token,
            )

    def test_core_signature_has_no_second_algorithm(self):
        self.assertFalse(hasattr(cache_module, "overlay_content_signature"))
        source = (SRC / "core" / "tools" / "cache.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(source)
        function = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "project_overlay_signature"
        )
        names = {
            node.id
            for node in ast.walk(function)
            if isinstance(node, ast.Name)
        }
        self.assertNotIn("hashlib", names)
        self.assertIn("revision_token", source)

    def test_overlay_builder_does_not_compute_own_token(self):
        source = (SRC / "app" / "projects" / "overlay.py").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("hashlib", source)
        self.assertNotIn("sha1", source)
        self.assertNotIn("_compute_revision", source)
        self.assertNotIn("revision_token", source)

    def test_project_overlay_build_does_not_hash_content_in_ui(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("Large")
            source = Path(d) / "configs" / "big.ltx"
            source.parent.mkdir(parents=True)
            payload = ("[section]\nkey = value\n" * 20000)
            service.update_draft(source, payload)

            with mock.patch.object(
                ProjectOverlay,
                "_compute_revision",
                side_effect=AssertionError(
                    "полный SHA1 overlay не должен считаться в UI"
                ),
            ):
                overlay = service.project_overlay()
            # Полный канонический токен по-прежнему доступен; в UI его
            # не читают, а фоновые задачи могут его посчитать.
            token = overlay.revision_token
            self.assertTrue(token)

            service.update_draft(source, payload + "x = 1\n")
            changed = service.project_overlay().revision_token
            self.assertNotEqual(token, changed)

    def test_ui_controllers_do_not_read_overlay_token(self):
        offenders = []
        patterns = (
            "overlay.revision_token",
            "overlay.revision",
            'getattr(overlay, "revision_token"',
            "getattr(overlay, 'revision_token'",
            'getattr(overlay, "revision"',
            "getattr(overlay, 'revision'",
        )
        for root in (SRC / "ui", SRC / "modules"):
            for path in sorted(root.rglob("*.py")):
                source = path.read_text(encoding="utf-8")
                if any(pattern in source for pattern in patterns):
                    offenders.append(str(path.relative_to(SRC)))
        self.assertEqual(offenders, [])

    def test_single_preview_capture_and_canonical_overlay(self):
        preview_source = (
            SRC / "app" / "patching" / "preview.py"
        ).read_text(encoding="utf-8")
        tree = ast.parse(preview_source)
        captures = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "capture"
        ]
        self.assertEqual(len(captures), 1)
        overlay_calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "ProjectOverlay"
        ]
        self.assertEqual(len(overlay_calls), 1)

        service_source = (
            SRC / "app" / "projects" / "service.py"
        ).read_text(encoding="utf-8")
        service_tree = ast.parse(service_source)
        capture_calls = [
            node
            for node in ast.walk(service_tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "capture"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "PreviewSnapshot"
        ]
        self.assertEqual(len(capture_calls), 1)

        targets_source = (
            SRC / "core" / "patching" / "targets.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("hashlib", targets_source)


class PreviewTokenTest(unittest.TestCase):
    def _snapshot(self, project, content_revision=0):
        return PreviewSnapshot.capture(
            project,
            save_mode=project.save_mode,
            xml_patch_mode=project.xml_patch_mode,
            module_settings=project.module_settings,
            content_revision=content_revision,
        )

    def test_preview_token_is_nonempty_and_matches_service(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            project = service.create("Empty")
            preview = service.build_preview(_Services(), _Forest())
            self.assertTrue(preview.revision_token)
            self.assertEqual(
                preview.revision_token,
                service.preview_revision_token("SNAP-1"),
            )

            asset = root / "gamedata" / "sounds" / "a.ogg"
            asset.parent.mkdir(parents=True)
            asset.write_bytes(b"ORIGINAL")
            service.update_asset_draft(asset, b"N1")
            preview_asset = service.build_preview(_Services(), _Forest())
            self.assertTrue(preview_asset.revision_token)
            self.assertNotEqual(
                preview_asset.revision_token,
                preview.revision_token,
            )
            self.assertEqual(
                preview_asset.revision_token,
                service.preview_revision_token("SNAP-1"),
            )

            service.save_asset_draft(asset, b"N2")
            self.assertNotEqual(
                service.preview_revision_token("SNAP-1"),
                preview_asset.revision_token,
            )

    def test_preview_snapshot_copies_drafts_and_asset_content(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            asset = root / "a.ogg"
            draft = ProjectDraft(
                path=root / "a.ltx",
                original_text="a\n",
                current_text="b\n",
                saved_text="b\n",
            )
            resolved = ProjectResolvedDraft(
                root_path=root / "system.ltx",
                title="ROOT",
                original_text="x = 1\n",
                current_text="x = 2\n",
                saved_text="x = 2\n",
                tab_id="tab",
                line_sources=(None,),
            )
            asset_draft = ProjectAssetDraft(
                path=asset,
                original_sha1="",
                current_bytes=b"N1",
                saved_bytes=b"",
                is_new=True,
            )
            project = SimpleNamespace(
                id="p",
                name="P",
                root_dir=root,
                save_mode="root",
                xml_patch_mode="xml",
                module_settings={},
                drafts={"a": draft},
                resolved_drafts={"tab": resolved},
                assets={"a": asset_draft},
            )
            snapshot = self._snapshot(project)
            self.assertEqual(
                snapshot.overlay.asset_files[asset],
                b"N1",
            )
            self.assertEqual(
                snapshot.overlay.new_assets,
                frozenset({asset}),
            )
            changed = replace(asset_draft, current_bytes=b"N2")
            project.assets = {"a": changed}
            self.assertNotEqual(
                snapshot.revision_token("SNAP-1"),
                self._snapshot(project).revision_token("SNAP-1"),
            )

    def test_asset_change_after_preview_rejects_commit(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            project = service.create("Proj")
            source = root / "configs" / "a.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("[a]\n", encoding="cp1251")
            asset = root / "gamedata" / "sounds" / "a.ogg"
            asset.parent.mkdir(parents=True)
            asset.write_bytes(b"ORIGINAL")
            service.update_asset_draft(asset, b"N1")

            snapshot_id = "SNAP-1"
            token = service.preview_revision_token(snapshot_id=snapshot_id)
            preview = ProjectPatchPreview(
                project=project,
                items=(_preview_item(source, snapshot_id=snapshot_id),),
                revision_token=token,
                content_revision=service.content_revision,
            )
            services = _Services()
            service.save_asset_draft(asset, b"N2")

            with self.assertRaises(PreviewStaleError):
                write_preview(
                    service,
                    services,
                    preview,
                    root,
                    forest=_Forest(),
                    allow_write=True,
                )
            self.assertEqual(services.patch_commit.commits, [])


if __name__ == "__main__":
    unittest.main()

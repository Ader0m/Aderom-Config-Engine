# -*- coding: utf-8 -*-
"""Единая идентичность путей и адаптер ctx.paths."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401
from tests.helpers import FakeForest, write_text

from app.paths import PathsAdapter
from app.patching.preview import PreviewSnapshot, ProjectPreviewBuilder
from app.workspace import WorkspaceSession
from app.projects import Project, ProjectDraft
from app.projects.assets import ProjectAssetRegistry
from app.projects.readers import ProjectFileReaderRegistry
from core.api.paths import path_key, same_path
from core.patching import targets as patch_targets
from core.patching.targets import (
    existing_patch_names,
    root_candidates,
    xml_root_candidates,
)
from core.resolver.ltx import LtxResolverAdapter
from core.semantic.parity import (
    PROPERTY_HEADER,
    compare_property_dumps,
    parse_property_dump,
)
from core.tools import vfs
from core.tools.cache import (
    file_index_signature,
    file_subtree_signature,
    resolver_signature,
)
from core.xml.resolver import XmlResolver
from sdk.contracts import ProjectOverlay
from sdk.contracts.paths import AppPaths


def _path_forms(path, *, relative=False):
    """Один файл в разных формах записи пути."""
    path = Path(path)
    text = str(path)
    forms = [
        path,
        Path(text.replace("\\", "/")),
        Path(text.replace("/", "\\")),
        Path(text.upper()),
        path.parent / ".." / path.parent.name / path.name,
    ]
    if relative:
        try:
            forms.append(
                Path(os.path.relpath(text, str(Path.cwd())))
            )
        except ValueError:
            # Временный каталог может быть на другом диске, чем cwd.
            pass
    return forms


class PathIdentityTest(unittest.TestCase):
    def test_case_and_dot_segments_are_normalized(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            nested = root / "configs" / "sub" / ".." / "system.ltx"
            self.assertEqual(
                path_key(nested),
                path_key(root / "configs" / "system.ltx"),
            )
            self.assertTrue(
                same_path(
                    root / "configs" / "SYSTEM.LTX",
                    root / "configs" / "system.ltx",
                )
            )

    def test_paths_adapter_delegates_to_core(self):
        root = Path.cwd()
        adapter = PathsAdapter(
            AppPaths(
                app_dir=root,
                generated_dir=root / "generated",
                projects_dir=root / "projects",
            )
        )
        self.assertEqual(
            adapter.key(root / "a" / ".." / "b.ltx"),
            path_key(root / "b.ltx"),
        )
        self.assertTrue(
            adapter.same(root / "A.LTX", root / "a.ltx")
        )

    def test_junction_is_not_collapsed_to_target(self):
        if os.name != "nt":
            self.skipTest("junction проверяется только на Windows")

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            target = root / "real"
            target.mkdir()
            link = root / "link"
            result = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                capture_output=True,
                text=True,
            )
            if result.returncode != 0 or not link.exists():
                self.skipTest("не удалось создать junction")

            # Каноническая идентичность VFS не разыменовывает ссылки:
            # иначе путь MO2 подменился бы путём мода.
            self.assertNotEqual(path_key(link), path_key(target))
            self.assertFalse(same_path(link, target))


class PathFormsSweepTest(unittest.TestCase):
    def test_relative_and_absolute_forms_match(self):
        absolute = Path(__file__).resolve()
        relative = Path(
            os.path.relpath(str(absolute), str(Path.cwd()))
        )
        self.assertNotEqual(str(relative), str(absolute))
        self.assertEqual(path_key(relative), path_key(absolute))
        self.assertEqual(
            resolver_signature(relative),
            resolver_signature(absolute),
        )

    def test_cache_signatures_use_canonical_path_identity(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            script = root / "Resolver4.py"
            script.write_text("# resolver\n", encoding="utf-8")
            forms = _path_forms(script, relative=True)

            self.assertEqual(
                {resolver_signature(form) for form in forms},
                {resolver_signature(script)},
            )
            self.assertEqual(
                {
                    file_index_signature(root, paths=[form])
                    for form in forms
                },
                {file_index_signature(root, paths=[script])},
            )
            self.assertEqual(
                {
                    file_index_signature(
                        root,
                        paths=[form],
                        normalized=True,
                    )
                    for form in forms
                },
                {file_index_signature(root, paths=[script])},
            )

    def test_file_subtree_signature_uses_canonical_children_key(self):
        with tempfile.TemporaryDirectory() as d:
            root_dir = Path(d) / "configs"
            root = write_text(root_dir / "system.ltx", "[system]\n")
            child = write_text(root_dir / "child.ltx", "[child]\n")
            forest = FakeForest(root_dir, [root, child])
            forest.display_children = {root: [child]}
            forms = _path_forms(root, relative=True)
            signatures = {
                file_subtree_signature(forest, form)
                for form in forms
            }
            self.assertEqual(
                signatures,
                {file_subtree_signature(forest, root)},
            )

    def test_workspace_root_for_and_roots_for_use_path_key(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "configs"
            root = write_text(cfg / "system.ltx", "[system]\n")
            child = write_text(cfg / "child.ltx", "[child]\n")
            forest = FakeForest(
                cfg,
                [root, child],
                parents={child: [root]},
            )
            forest.roots = [root]
            forest.node_parent = {child: root}
            workspace = WorkspaceSession()
            workspace.set_forest(forest)
            forms = _path_forms(child, relative=True)
            for form in forms:
                self.assertEqual(
                    path_key(workspace.root_for(form)),
                    path_key(root),
                )
                self.assertEqual(
                    {path_key(item) for item in workspace.roots_for([form])},
                    {path_key(root)},
                )

    def test_vfs_cache_uses_canonical_path_identity(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            asset = root / "model.ogf"
            asset.write_bytes(b"mesh")
            forms = _path_forms(asset, relative=True)

            vfs.clear_cache()
            self.addCleanup(vfs.clear_cache)
            results = [
                vfs.resolve_physical_path(form)
                for form in forms
            ]
            self.assertTrue(all(result is not None for result in results))
            self.assertEqual(
                {path_key(result) for result in results},
                {path_key(asset)},
            )
            self.assertEqual(
                vfs._resolve_cache_service().namespace_entry_count(
                    vfs.VFS_RESOLVE_NAMESPACE,
                ),
                1,
            )

    def test_ltx_overlay_accepts_path_forms(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "configs"
            cfg.mkdir()
            root = cfg / "system.ltx"
            root.write_text(
                '[system]\nvalue = 1\n'
                '#include "defines.ltx"\n',
                encoding="utf-8",
            )
            defines = cfg / "defines.ltx"
            defines.write_text(
                "[hud_base]\ncost = 100\n",
                encoding="utf-8",
            )
            adapter = LtxResolverAdapter()
            for root_form in _path_forms(root, relative=True)[::2]:
                for def_form in _path_forms(defines, relative=True)[::2]:
                    sections, _sources, _dups, _parents = (
                        adapter.resolve_with_virtual_files_details(
                            root_form,
                            {
                                def_form: (
                                    "[hud_base]\ncost = 150\n"
                                ),
                            },
                        )
                    )
                    self.assertEqual(
                        sections["hud_base"]["cost"],
                        "150",
                    )

    def test_xml_resolver_cache_and_overlay_use_path_key(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "configs"
            cfg.mkdir()
            main = cfg / "main.xml"
            main.write_text("<root/>\n", encoding="utf-8")
            resolver = XmlResolver(cfg, dxml=False)
            forms = _path_forms(main, relative=True)

            keys = {
                resolver.cache_key(form, dxml=False)
                for form in forms
            }
            self.assertEqual(len(keys), 1)

            overlay_path = forms[3]
            overlay = ProjectOverlay(
                source_files={
                    overlay_path: "<root>overlay</root>\n",
                }
            )
            output = resolver.resolve_output(
                forms[2],
                dxml=False,
                overlay=overlay,
            )
            self.assertIn("overlay", output.text)
            self.assertEqual(
                {
                    resolver.cache_key(
                        form,
                        dxml=False,
                        overlay=overlay,
                    )
                    for form in (main, overlay_path)
                },
                {
                    resolver.cache_key(
                        main,
                        dxml=False,
                        overlay=ProjectOverlay(
                            source_files={
                                main: "<root>overlay</root>\n",
                            }
                        ),
                    ),
                },
            )

    def test_patch_targets_use_canonical_path_identity(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            system = write_text(
                cfg / "system.ltx",
                '[system]\n#include "items\\base.ltx"\n',
            )
            base = write_text(
                cfg / "items" / "base.ltx",
                "[base]\ncost = 1\n",
            )
            forest = FakeForest(
                cfg,
                [system, base],
                parents={base: [system]},
            )
            for form in _path_forms(base, relative=True):
                candidates = root_candidates(forest, form)
                self.assertEqual(
                    [path_key(item) for item in candidates],
                    [path_key(system)],
                )

            write_text(cfg / "mod_system_ace.ltx", "[system]\n")
            key = path_key(cfg)
            saved_cache = dict(patch_targets._PATCH_NAMES_CACHE)
            patch_targets._PATCH_NAMES_CACHE.clear()

            def restore_cache():
                patch_targets._PATCH_NAMES_CACHE.clear()
                patch_targets._PATCH_NAMES_CACHE.update(saved_cache)

            self.addCleanup(restore_cache)
            for form in _path_forms(system, relative=True):
                self.assertEqual(
                    existing_patch_names(form),
                    ["mod_system_ace.ltx"],
                )
            self.assertEqual(list(patch_targets._PATCH_NAMES_CACHE), [key])

            xml_root = write_text(
                cfg / "ui" / "root.xml",
                '<root>\n#include "ui\\child.xml"\n</root>\n',
            )
            xml_child = write_text(
                cfg / "ui" / "child.xml",
                "<child/>\n",
            )
            xml_forest = FakeForest(
                cfg,
                [],
                xml_files=[xml_root, xml_child],
            )
            overlay = ProjectOverlay(
                source_files={
                    _path_forms(xml_root)[3]: (
                        '<root>\n#include "ui\\child.xml"\n</root>\n'
                    ),
                }
            )
            for form in _path_forms(xml_child, relative=True):
                roots = xml_root_candidates(
                    xml_forest,
                    form,
                    overlay=overlay,
                )
                self.assertEqual(
                    [path_key(item) for item in roots],
                    [path_key(xml_root)],
                )

    def test_parity_property_sources_use_canonical_path_identity(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "configs" / "a.ltx"
            variants = [str(form) for form in _path_forms(root)]
            rows = []
            for source in variants:
                rows.append(
                    parse_property_dump(
                        PROPERTY_HEADER
                        + "\n"
                        + "alpha\ta\t1\t%s\t0\tset\texact\n" % source
                    )
                )
            for game in rows[1:]:
                result = compare_property_dumps(rows[0], game)
                self.assertTrue(result.ok)
                self.assertEqual(result.source_differences, ())

    def test_preview_snapshot_and_cache_key_use_path_key(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            project = Project(
                id="demo",
                name="Demo",
                root_dir=root,
                save_mode="root",
                xml_patch_mode="xml",
                module_settings={},
            )
            forms = _path_forms(root / "configs" / "a.ltx")
            tokens = []
            for index, form in enumerate(forms):
                draft = ProjectDraft(
                    path=form,
                    original_text="a = 1\n",
                    current_text="a = 2\n",
                    saved_text="a = 1\n",
                )
                project.drafts = {"a": draft}
                snapshot = PreviewSnapshot.capture(
                    project,
                    save_mode="root",
                    xml_patch_mode="xml",
                    module_settings={},
                )
                tokens.append(snapshot.revision_token("snapshot-1"))
            self.assertEqual(len(set(tokens)), 1)

            builder = ProjectPreviewBuilder(
                ProjectAssetRegistry(),
                ProjectFileReaderRegistry(),
            )
            snapshot = PreviewSnapshot.capture(
                project,
                save_mode="root",
                xml_patch_mode="xml",
                module_settings={},
            )
            keys = set()
            for form in _path_forms(root):
                forest = SimpleNamespace(
                    cache_id="snapshot-1",
                    scan_dir=str(form),
                    files=(),
                    xml_files=(),
                )
                keys.add(
                    tuple(
                        item
                        if not isinstance(item, str)
                        else item
                        for item in builder._preview_project_key(
                            forest,
                            snapshot,
                        )
                    )
                )
            self.assertEqual(len(keys), 1)


if __name__ == "__main__":
    unittest.main()

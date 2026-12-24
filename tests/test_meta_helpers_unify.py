# -*- coding: utf-8 -*-
"""P2-08: единые meta-helper-ы без локальных дублей.

Проверяет:
- один rollback-хелпер метаданных активного проекта (ошибка/частичная
  запись восстанавливает все поля и не двигает ревизию сессии);
- один change-map scheduler для text/resolved (дедупликация по
  operation_key, отбрасывание устаревшего результата, пересчёт после
  правки);
- asset-предпросмотр получает относительный путь только через
  ``asset_registry.relative_for_path``;
- один канонический ``resolved_key`` (path_key, LTX/XML, отсутствие,
  смена проекта) и отсутствие старых дублей.
"""

from __future__ import annotations

import ast
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401
from tests.helpers import FakeForest
from tests.qt_support import qapp

from app.patching.preview import PreviewSnapshot
from app.projects import ProjectService
from app.projects.assets import ProjectAssetRegistry
from app.projects.models import resolved_key
from app.projects.readers import ProjectFileReaderRegistry
from sdk.features.projects import ProjectAssetType
from ui.bus import EventBus
from ui.platform_api import PlatformApi

_app = qapp()


def _source(relative):
    return (SRC / relative).read_text(encoding="utf-8-sig")


def _class_methods(relative, class_name):
    source = _source(relative)
    tree = ast.parse(source, filename=relative)
    class_node = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    return source, {
        node.name: node
        for node in class_node.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


class MetadataRollbackHelperTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.service = ProjectService(self.root / "projects")
        self.project = self.service.create("Metadata")
        self.service.set_patch_mode("on_file")
        self.service.set_xml_patch_mode("xml_override")
        self.service.set_module_setting("a", 1)

    def _meta(self):
        return json.loads(
            (self.project.root_dir / "project.json").read_text(
                encoding="utf-8"
            )
        )

    def test_partial_metadata_write_rolls_back_all_fields(self):
        revision = self.service.session.revision
        before_meta = self._meta()

        def partial_write(project):
            # Писатель успел частично изменить объект проекта, прежде чем
            # упасть: откат обязан вернуть все поля метаданных.
            project.name = "Broken"
            project.modules.append("broken")
            project.save_mode = "root"
            project.xml_patch_mode = "dxml_lua"
            project.module_settings["a"] = 99
            project.module_settings["partial"] = True
            raise OSError("partial metadata write")

        with patch.object(
            self.service.repository,
            "write_meta",
            side_effect=partial_write,
        ):
            for action in (
                lambda: self.service.set_patch_mode("root"),
                lambda: self.service.set_xml_patch_mode("xml"),
                lambda: self.service.set_module_setting("a", 2),
            ):
                with self.assertRaises(OSError):
                    action()
                self.assertEqual(self.project.name, "Metadata")
                self.assertEqual(self.project.modules, [])
                self.assertEqual(self.project.save_mode, "on_file")
                self.assertEqual(
                    self.project.xml_patch_mode,
                    "xml_override",
                )
                self.assertEqual(
                    self.project.module_settings,
                    {"a": 1},
                )
                self.assertEqual(
                    self.service.session.revision,
                    revision,
                )
                self.assertEqual(self._meta(), before_meta)

    def test_successful_metadata_update_persists_and_bumps_revision(self):
        revision = self.service.session.revision
        self.service.set_patch_mode("root")
        self.service.set_xml_patch_mode("xml")
        self.service.set_module_setting("a", 2)

        self.assertEqual(self.project.save_mode, "root")
        self.assertEqual(self.project.xml_patch_mode, "xml")
        self.assertEqual(self.project.module_settings, {"a": 2})
        self.assertEqual(
            self.service.session.revision,
            revision + 3,
        )
        meta = self._meta()
        self.assertEqual(meta["save_mode"], "root")
        self.assertEqual(meta["xml_patch_mode"], "xml")
        self.assertEqual(meta["module_settings"], {"a": 2})

    def test_setters_use_single_metadata_rollback_helper(self):
        source, methods = _class_methods(
            "app/projects/service.py",
            "ProjectService",
        )
        self.assertIn("_update_project_metadata", methods)
        for name in (
            "set_patch_mode",
            "set_xml_patch_mode",
            "set_module_setting",
        ):
            segment = ast.get_source_segment(source, methods[name])
            self.assertNotIn("write_meta", segment, name)
            self.assertNotIn("except Exception", segment, name)

        helper = ast.get_source_segment(
            source,
            methods["_update_project_metadata"],
        )
        self.assertIn("write_meta", helper)
        self.assertIn("except Exception", helper)
        self.assertIn("_update_project_metadata", source)
        writers = [
            name
            for name, node in methods.items()
            if "write_meta" in (
                ast.get_source_segment(source, node) or ""
            )
        ]
        self.assertEqual(
            sorted(writers),
            ["_update_project_metadata", "create"],
        )


class _DeferredTasks:
    def __init__(self):
        self.calls = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.calls.append((fn, on_done, dict(kwargs)))
        return object()

    def cancel_owner(self, owner):
        return 0

    def complete_next(self):
        fn, on_done, _kwargs = self.calls.pop(0)
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
        else:
            if on_done is not None:
                on_done(result, None)


class _FakeEditor:
    def __init__(self):
        self.change_calls = []
        self.tabs = {}

    def set_change_ranges(self, path, ranges):
        self.change_calls.append((Path(path), ranges))

    def get_tab(self, tab_id):
        return self.tabs.get(str(tab_id))


class _Window:
    def __init__(self, editor):
        self.editor = editor
        self.logs = []

    def log(self, message):
        self.logs.append(str(message))

    def log_status(self, *_args, **_kwargs):
        pass

    def statusBar(self):
        return SimpleNamespace(showMessage=lambda *_a, **_k: None)


class _Services:
    def __init__(self):
        self.cache_control = self
        self.tree = self
        self.resolve = self

    def invalidate_paths(self, _paths):
        return None

    def invalidate_resolver_cache(self):
        return None


class ChangeMapSchedulerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.tasks = _DeferredTasks()
        self.editor = _FakeEditor()
        self.api = PlatformApi(
            EventBus(),
            SimpleNamespace(register=lambda *a, **k: None),
            self.tasks,
            _Services(),
            SimpleNamespace(
                projects_dir=self.root / "projects",
                app_dir=self.root,
            ),
        )
        self.api.window = _Window(self.editor)
        self.project = self.api.project.create("maps")
        self.api.workspace.set_forest(object())
        self.source = self.root / "configs" / "a.ltx"
        self.source.parent.mkdir(parents=True)
        self.source.write_text("[a]\nx = 0\n", encoding="cp1251")

    def test_text_scheduler_dedups_by_operation_key_and_recomputes(self):
        draft = self.api.project.update_draft(
            self.source,
            "[a]\nx = 1\n",
        )
        revision = int(draft.revision)

        self.api._schedule_change_map("text", self.source)
        self.api._schedule_change_map("text", self.source)
        self.assertEqual(len(self.tasks.calls), 2)
        first_key = self.tasks.calls[0][2]["operation_key"]
        second_key = self.tasks.calls[1][2]["operation_key"]
        self.assertEqual(first_key, second_key)
        self.assertIn(self.api.project.path_key(self.source), first_key)
        self.assertTrue(first_key.endswith(":%d" % revision))

        # Работа старой ревизии посчитала карту, но затем пользователь
        # изменил текст: старый результат применять нельзя.
        old_fn, old_done, _kwargs = self.tasks.calls.pop(0)
        self.tasks.calls.pop(0)
        old_fn(lambda _message: None)
        self.api.project.update_draft(self.source, "[a]\nx = 2\n")
        old_done(True, None)
        self.assertEqual(self.editor.change_calls, [])

        new_draft = self.api.project.get_draft(self.source)
        self.assertIsNone(new_draft.change_ranges)
        self.api._schedule_change_map("text", self.source)
        new_key = self.tasks.calls[-1][2]["operation_key"]
        self.assertNotEqual(new_key, first_key)
        self.assertTrue(new_key.endswith(":%d" % new_draft.revision))
        self.tasks.complete_next()
        self.assertEqual(
            self.editor.change_calls,
            [(self.source, new_draft.change_ranges)],
        )
        self.assertEqual(new_draft.change_ranges, ((1, 2),))

    def test_resolved_scheduler_uses_same_pipeline_and_applies_view(self):
        self.api.project.update_resolved_draft(
            "",
            self.source,
            "RESOLVED",
            "one\ntwo\n",
            "one\nchanged\n",
        )
        key = resolved_key("", self.source)
        draft = self.api.project.get_resolved_draft(key)
        revision = int(draft.revision)
        self.assertIsNone(draft.change_ranges)

        class _ResolvedView:
            def __init__(self):
                self.ranges = []

            def set_change_ranges(self, ranges):
                self.ranges.append(ranges)

        view = _ResolvedView()
        self.editor.tabs[key] = view
        with patch("ui.editor.ResolvedView", _ResolvedView):
            self.api._schedule_change_map("resolved", key)
            self.api._schedule_change_map("resolved", key)
            self.assertEqual(len(self.tasks.calls), 2)
            first_key = self.tasks.calls[0][2]["operation_key"]
            second_key = self.tasks.calls[1][2]["operation_key"]
            self.assertEqual(first_key, second_key)
            self.assertIn("project.change_map:resolved:", first_key)
            self.assertIn(key, first_key)
            self.assertTrue(first_key.endswith(":%d" % revision))

            self.tasks.complete_next()
        self.assertEqual(view.ranges, [((1, 2),)])
        self.assertEqual(
            self.api.project.get_resolved_draft(key).change_ranges,
            ((1, 2),),
        )

    def test_restore_change_maps_schedules_text_and_resolved(self):
        self.api.project.update_draft(self.source, "[a]\nx = 1\n")
        self.api.project.update_resolved_draft(
            "tab",
            self.root / "configs" / "system.ltx",
            "RESOLVED",
            "one\ntwo\n",
            "one\nchanged\n",
        )
        self.api.project.get_draft(self.source).change_ranges = None
        self.api.project.get_resolved_draft("tab").change_ranges = None
        self.api._restore_change_maps()
        self.assertEqual(len(self.tasks.calls), 2)
        keys = [call[2]["operation_key"] for call in self.tasks.calls]
        self.assertIn("project.change_map:", keys[0])
        self.assertTrue(
            any(key.startswith("project.change_map:resolved:") for key in keys)
        )

    def test_scheduler_has_no_text_or_resolved_duplicate_methods(self):
        _source_text, methods = _class_methods(
            "ui/controllers/project_controller.py",
            "ProjectControllerMixin",
        )
        self.assertIn("_schedule_change_map", methods)
        self.assertIn("_apply_change_map", methods)
        self.assertNotIn("_schedule_resolved_change_map", methods)
        self.assertNotIn("_apply_resolved_change_map", methods)


class AssetRelativePathPreviewTest(unittest.TestCase):
    def test_asset_preview_delegates_to_asset_registry(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = root / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            system = cfg / "system.ltx"
            system.write_text("[system]\n", encoding="windows-1251")
            texture = root / "gamedata" / "textures" / "a.dds"
            texture.parent.mkdir(parents=True)
            texture.write_bytes(b"OLD")

            registry = ProjectAssetRegistry()
            registry.register(
                ProjectAssetType(
                    key="texture.dds",
                    label="Texture",
                    extensions=(".dds",),
                    vfs_root="textures",
                )
            )
            calls = []
            original = registry.relative_for_path

            def spy(game_root, path):
                calls.append((Path(game_root), Path(path)))
                return original(game_root, path)

            registry.relative_for_path = spy
            service = ProjectService(
                root / "projects",
                asset_registry=registry,
                file_readers=ProjectFileReaderRegistry(),
            )
            service.create("assets")
            service.update_asset_draft(texture, b"NEW")
            service.save_asset_draft(texture)

            forest = FakeForest(cfg, [system])
            forest.cache_id = "SNAP-ASSET"
            preview = service.build_preview(None, forest)
            asset_items = [
                item for item in preview.items if item.kind == "asset"
            ]

            self.assertEqual(len(asset_items), 1)
            self.assertTrue(asset_items[0].ok, asset_items[0].error)
            self.assertEqual(
                calls,
                [(root / "gamedata", texture)],
            )

    def test_preview_asset_relative_path_has_no_own_relpath(self):
        source = _source("app/patching/preview.py")
        _source_text, methods = _class_methods(
            "app/patching/preview.py",
            "ProjectPreviewBuilder",
        )
        segment = ast.get_source_segment(
            source,
            methods["_asset_relative_path"],
        )
        self.assertIn("self.asset_registry.relative_for_path", segment)
        self.assertNotIn("relpath", segment)


class ResolvedKeyCanonicalTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.service = ProjectService(self.root / "projects")

    def test_key_uses_tab_id_or_path_key_and_distinguishes_roots(self):
        ltx_path = self.root / "gamedata" / "configs" / "system.ltx"
        xml_path = self.root / "gamedata" / "configs" / "ui" / "system.xml"
        ltx_path.parent.mkdir(parents=True)
        xml_path.parent.mkdir(parents=True)
        self.assertEqual(resolved_key("  tab  ", ltx_path), "tab")
        self.assertEqual(resolved_key("tab", None), "tab")
        self.assertEqual(resolved_key("", ""), "")
        self.assertEqual(resolved_key(None, None), "")
        self.assertEqual(
            resolved_key("", ltx_path),
            "resolved:" + self.service.path_key(ltx_path),
        )
        forms = (
            ltx_path,
            Path(str(ltx_path).replace("\\", "/")),
            Path(str(ltx_path).upper()),
            ltx_path.parent / ".." / "configs" / ltx_path.name,
        )
        self.assertEqual(
            {resolved_key("", form) for form in forms},
            {resolved_key("", ltx_path)},
        )
        self.assertNotEqual(
            resolved_key("", ltx_path),
            resolved_key("", xml_path),
        )

    def test_service_roundtrip_ltx_and_xml_through_canonical_key(self):
        self.service.create("resolved-keys")
        ltx_root = self.root / "configs" / "system.ltx"
        xml_root = self.root / "configs" / "ui" / "system.xml"
        self.service.update_resolved_draft(
            "",
            ltx_root,
            "LTX",
            "one\ntwo\n",
            "one\nchanged\n",
        )
        ltx_key = resolved_key("", ltx_root)
        ltx_draft = self.service.get_resolved_draft(ltx_key)
        self.assertIsNotNone(ltx_draft)
        self.assertTrue(self.service.save_resolved_draft(ltx_key))

        self.service.update_resolved_draft(
            "  xml-tab  ",
            xml_root,
            "XML",
            "<a/>\n",
            "<a/>\n",
        )
        xml_key = resolved_key("  xml-tab  ")
        self.assertEqual(xml_key, "xml-tab")
        self.assertIs(
            self.service.get_resolved_draft(" xml-tab "),
            self.service.active.resolved_drafts[xml_key],
        )

        self.assertIsNone(self.service.get_resolved_draft("missing"))
        self.assertFalse(self.service.remove_resolved_draft("missing"))
        self.assertFalse(self.service.remove_resolved_draft(""))
        with self.assertRaises(Exception):
            self.service.save_resolved_draft("missing")
        with self.assertRaises(Exception):
            self.service.update_resolved_draft(
                "",
                "",
                "EMPTY",
                "a",
                "b",
            )

        self.assertTrue(self.service.remove_resolved_draft(ltx_key))
        self.assertIsNone(self.service.get_resolved_draft(ltx_key))
        self.assertTrue(self.service.remove_resolved_draft(" xml-tab "))
        self.assertIsNone(self.service.get_resolved_draft(xml_key))

    def test_resolved_draft_is_scoped_to_active_project(self):
        first = self.service.create("first")
        root_path = self.root / "configs" / "system.ltx"
        self.service.update_resolved_draft(
            "tab",
            root_path,
            "RESOLVED",
            "one\ntwo\n",
            "one\nchanged\n",
        )
        first_id = first.id

        self.service.create("second")
        self.assertIsNone(self.service.get_resolved_draft("tab"))
        self.assertFalse(self.service.remove_resolved_draft("tab"))

        self.service.close()
        self.service.load(first_id)
        draft = self.service.get_resolved_draft("tab")
        self.assertIsNotNone(draft)
        self.assertEqual(draft.current_text, "one\nchanged\n")

    def test_preview_rollback_resolved_id_uses_canonical_key(self):
        self.service.create("preview")
        root_path = self.root / "configs" / "system.txt"
        root_path.parent.mkdir(parents=True)
        self.service.update_resolved_draft(
            "  tab  ",
            root_path,
            "RESOLVED",
            "one\ntwo\n",
            "one\nchanged\n",
        )
        forest = FakeForest(root_path.parent, [root_path])
        forest.cache_id = "SNAP"
        preview = self.service.build_preview(SimpleNamespace(), forest)
        items = [item for item in preview.items if item.kind == "resolved"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].rollback_resolved_ids, ("tab",))

    def test_single_resolved_key_owner_and_no_old_duplicates(self):
        owner = []
        for path in (SRC / "app").rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            tree = ast.parse(
                path.read_text(encoding="utf-8"),
                filename=str(path),
            )
            for node in tree.body:
                if (
                    isinstance(node, ast.FunctionDef)
                    and node.name == "resolved_key"
                ):
                    owner.append(path.relative_to(SRC).as_posix())
        self.assertEqual(owner, ["app/projects/models.py"])
        self.assertNotIn("resolved_key", ProjectService.__dict__)

        service_source = _source("app/projects/service.py")
        self.assertNotIn("def resolved_key", service_source)
        preview_source = _source("app/patching/preview.py")
        self.assertNotIn("resolved.tab_id\n", preview_source)
        self.assertNotIn('or resolved_key("",', preview_source)
        preview_tree = ast.parse(preview_source)
        calls = [
            node
            for node in ast.walk(preview_tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "resolved_key"
        ]
        self.assertEqual(len(calls), 1)
        self.assertFalse(
            isinstance(calls[0].args[0], ast.Constant)
            and calls[0].args[0].value == ""
        )
        self.assertEqual(
            _source("app/patching/preview.py").count(
                "self.asset_registry.relative_for_path"
            ),
            1,
        )


if __name__ == "__main__":
    unittest.main()

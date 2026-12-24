# -*- coding: utf-8 -*-
"""P0-12: единая политика инвалидации кэша.

Проверяет:
- asset-пути входят в changed_paths и инвалидацию после сохранения;
- восстановление виртуальных файлов идёт через фасад, а не напрямую;
- mark_preview_stale одинаков для точечной и полной инвалидации;
- после смены проекта нет двойной инвалидации.
"""

import ast
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import ROOT, SRC  # noqa: F401

from sdk.features.documents import ResolvedSection, ResolvedSectionValue
from sdk.features.projects import SavedDraft
from app.projects import ProjectService
from ui.bus import EventBus
from ui.platform_api import PlatformApi


class _InlineTasks:
    def __init__(self):
        self.calls = []

    def run(self, fn, on_done=None, on_log=None, owner=None, **kwargs):
        self.calls.append(kwargs)
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return None

    def cancel_owner(self, _owner):
        return 0

    def operation_active(self, _key):
        return False


class _Services:
    def __init__(self):
        self.tree = self
        self.invalidated_roots = []
        self.full_invalidations = 0
        self.cache_control = SimpleNamespace(
            invalidate_paths=self.invalidate_paths,
            invalidate_resolver_cache=self.invalidate_resolver_cache,
        )
        self.prebuild = SimpleNamespace(ensure=lambda **_kwargs: False)

    def add_virtual_file(self, forest, path, text):
        if path in forest.files:
            return False
        forest.files.append(Path(path))
        return True

    def remove_virtual_file(self, forest, path):
        if path not in forest.files:
            return False
        forest.files = [item for item in forest.files if item != path]
        return True

    def invalidate_paths(self, roots):
        self.invalidated_roots.append(set(roots))

    def invalidate_resolver_cache(self):
        self.full_invalidations += 1


class _Forest:
    def __init__(self, roots=()):
        self.files = []
        self.xml_files = []
        self.roots = [Path(path) for path in roots]
        self.node_parent = {}
        self.include_parents = {}
        self.cache_id = ""
        self.overlay_revision = ""


def _api(root, services=None, tasks=None):
    return PlatformApi(
        EventBus(),
        SimpleNamespace(register=lambda *args, **kwargs: None),
        tasks or _InlineTasks(),
        services or _Services(),
        SimpleNamespace(
            projects_dir=Path(root) / "projects",
            app_dir=Path(root),
        ),
    )


class _PreviewState:
    def __init__(self, api):
        self.api = api
        self.calls = []
        api._patch_preview_dialog = SimpleNamespace(
            set_stale=lambda stale, reason="": self.calls.append(
                (stale, reason)
            ),
        )
        api._patch_preview_stale = False
        api._patch_preview_token = "TOKEN"
        api._patch_preview_content_revision = 5
        api._patch_preview_epoch = 3
        api._project_prebuild_roots = None

    def untouched(self):
        return (
            self.api._patch_preview_stale is False
            and self.api._patch_preview_token == "TOKEN"
            and self.api._patch_preview_content_revision == 5
            and self.api._patch_preview_epoch == 3
            and self.calls == []
        )


class PreviewStalePolicyTest(unittest.TestCase):
    def _bare_api(self, roots_for):
        api = object.__new__(PlatformApi)
        api._patch_preview_dialog = SimpleNamespace(
            set_stale=lambda *_args: None,
        )
        api._patch_preview_stale = False
        api._patch_preview_token = "TOKEN"
        api._patch_preview_content_revision = 5
        api._patch_preview_epoch = 3
        api._project_prebuild_roots = None
        calls = {"targeted": 0, "full": 0}
        api.workspace = SimpleNamespace(roots_for=roots_for)
        api.services = SimpleNamespace(
            cache_control=SimpleNamespace(
                invalidate_paths=lambda _roots: calls.__setitem__(
                    "targeted", calls["targeted"] + 1
                ),
                invalidate_resolver_cache=lambda: calls.__setitem__(
                    "full", calls["full"] + 1
                ),
            )
        )
        api.log = lambda _message: None
        return api, calls

    def test_targeted_invalidation_marks_preview_stale_once(self):
        path = Path("configs/a.ltx")
        root = Path("configs")
        api, calls = self._bare_api(lambda _paths: {root})

        api._invalidate_paths([path])

        self.assertTrue(api._patch_preview_stale)
        self.assertEqual(api._patch_preview_epoch, 4)
        self.assertEqual(calls, {"targeted": 1, "full": 0})

        api._invalidate_paths([path], mark_preview_stale=False)
        self.assertEqual(api._patch_preview_epoch, 4)

    def test_full_fallback_marks_preview_stale_once(self):
        path = Path("external/a.ltx")
        api, calls = self._bare_api(lambda _paths: set())

        api._invalidate_paths(
            [path],
            preview_stale_reason="Причина",
        )

        self.assertTrue(api._patch_preview_stale)
        self.assertEqual(api._patch_preview_epoch, 4)
        self.assertEqual(calls, {"targeted": 0, "full": 1})

        api._invalidate_paths([path], mark_preview_stale=False)
        self.assertEqual(api._patch_preview_epoch, 4)


class InvalidationOwnershipTest(unittest.TestCase):
    def test_controllers_do_not_touch_cache_control_directly(self):
        for relative in (
            "src/ui/controllers/project_controller.py",
            "src/ui/controllers/resolved.py",
        ):
            path = ROOT / relative
            tree = ast.parse(
                path.read_text(encoding="utf-8"),
                filename=str(path),
            )
            attrs = {
                node.attr
                for node in ast.walk(tree)
                if isinstance(node, ast.Attribute)
            }
            self.assertNotIn("cache_control", attrs, relative)

    def test_restore_virtual_files_uses_facade_not_cache_control(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            services = _Services()
            api = _api(root, services=services)
            api.window = None
            api.project.create("vfs", save_mode="root")
            forest = _Forest()
            upstream = root / "configs" / "system.ltx"
            new_file = root / "configs" / "mod_~ace_p.ltx"
            forest.node_parent = {new_file: upstream}
            api.workspace.set_forest(forest)
            api.project.update_draft(new_file, "[item]\n")

            class _ForbiddenCacheControl:
                def __getattr__(self, name):
                    raise AssertionError(
                        "direct cache_control access: %s" % name
                    )

            api.services.cache_control = _ForbiddenCacheControl()
            api.project_overlay()
            forest.overlay_revision = str(
                api.project.content_revision
            )
            forest.cache_id = api.workspace.snapshot_id

            with patch.object(
                api,
                "_invalidate_paths",
                return_value=True,
            ) as invalidate:
                added, removed = api._restore_project_virtual_files()

            self.assertEqual((added, removed), (1, 0))
            invalidate.assert_called_once()
            paths = {
                Path(path)
                for path in invalidate.call_args.args[0]
            }
            self.assertIn(new_file, paths)

    def test_project_change_invalidates_once_with_asset_and_vfs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            services = _Services()
            api = _api(root, services=services)
            api.window = None
            project = api.project.create("change", save_mode="root")
            root_path = root / "configs" / "system.ltx"
            root_path.parent.mkdir(parents=True)
            root_path.write_text("[system]\n", encoding="cp1251")
            new_file = root / "configs" / "new.ltx"
            asset = root / "sounds" / "a.ogg"
            asset.parent.mkdir(parents=True)
            asset.write_bytes(b"ORIGINAL")
            api.project.update_draft(new_file, "[new]\nx = 1\n")
            api.project.update_asset_draft(asset, b"NEW")
            forest = _Forest([root_path])
            forest.node_parent = {new_file: root_path}
            api.workspace.set_forest(forest)
            api.project_overlay()
            forest.overlay_revision = str(
                api.project.content_revision
            )
            forest.cache_id = api.workspace.snapshot_id

            with patch.object(
                api,
                "_invalidate_paths",
                wraps=api._invalidate_paths,
            ) as invalidate:
                with patch.object(api, "_restore_change_maps"):
                    api._activate_project_state(project, "Проект загружен")

            invalidate.assert_called_once()
            paths = {
                Path(path)
                for path in invalidate.call_args.args[0]
                if path is not None
            }
            self.assertIn(asset, paths)
            self.assertIn(new_file, paths)
            invalidations = (
                len(services.invalidated_roots)
                + services.full_invalidations
            )
            self.assertEqual(invalidations, 1)
            self.assertTrue(api._patch_preview_stale)


class EmptyProjectActivationTest(unittest.TestCase):
    def test_empty_project_does_not_trigger_full_invalidation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            services = _Services()
            api = _api(root, services=services)
            api.window = None
            api.project.create("empty", save_mode="root")
            forest = _Forest([root / "configs" / "system.ltx"])
            api.workspace.set_forest(forest)
            api.workspace.set_forest(forest)

            with patch.object(
                api,
                "_invalidate_paths",
                wraps=api._invalidate_paths,
            ) as invalidate:
                api._invalidate_project_cache()

            invalidate.assert_not_called()
            self.assertEqual(services.invalidated_roots, [])
            self.assertEqual(services.full_invalidations, 0)

    def test_empty_project_after_draft_project_is_not_full_invalidated(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            services = _Services()
            api = _api(root, services=services)
            api.window = None
            old = api.project.create("old", save_mode="root")
            source = root / "configs" / "a.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("[a]\nx = 1\n", encoding="cp1251")
            api.project.update_draft(source, "[a]\nx = 2\n")
            self.assertTrue(api.project.changed_paths())

            api.project.create("new", save_mode="root")
            forest = _Forest([source])
            api.workspace.set_forest(forest)
            api.workspace.set_forest(forest)
            with patch.object(
                api,
                "_invalidate_paths",
                wraps=api._invalidate_paths,
            ) as invalidate:
                api._invalidate_project_cache()

            invalidate.assert_not_called()
            self.assertEqual(services.full_invalidations, 0)

    def test_empty_project_marks_old_preview_stale(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            services = _Services()
            api = _api(root, services=services)
            api.window = None
            api.project.create("empty", save_mode="root")
            forest = _Forest([root / "configs" / "system.ltx"])
            api.workspace.set_forest(forest)
            api.workspace.set_forest(forest)
            state = _PreviewState(api)

            with patch.object(api, "_invalidate_paths"):
                api._invalidate_project_cache()

            self.assertFalse(state.untouched())


class SaveInvalidationPolicyTest(unittest.TestCase):
    def _new_api(self, root):
        services = _Services()
        api = _api(root, services=services)
        api.window = None
        project = api.project.create("caches", save_mode="root")
        return api, services, project

    def test_saved_events_cover_file_resolved_and_asset(self):
        with tempfile.TemporaryDirectory() as d:
            api, _services, _project = self._new_api(d)
            file_path = Path(d) / "configs" / "a.ltx"
            resolved_path = Path(d) / "configs" / "b.ltx"
            asset_path = Path(d) / "sounds" / "a.ogg"
            events = [
                SavedDraft(
                    kind="file",
                    key="file",
                    path=file_path,
                    revision=1,
                    size=1,
                ),
                SavedDraft(
                    kind="resolved",
                    key="tab",
                    path=resolved_path,
                    revision=1,
                    size=1,
                ),
                SavedDraft(
                    kind="asset",
                    key="asset",
                    path=asset_path,
                    revision=1,
                    size=1,
                ),
            ]

            with patch.object(
                api,
                "_invalidate_paths",
                return_value=True,
            ) as invalidate:
                api._invalidate_saved(events)

            invalidate.assert_called_once()
            paths = {
                Path(path)
                for path in invalidate.call_args.args[0]
                if path is not None
            }
            self.assertEqual(
                paths,
                {file_path, resolved_path, asset_path},
            )
            self.assertFalse(
                invalidate.call_args.kwargs.get("mark_preview_stale", True)
            )

    def test_text_save_invalidates_without_marking_preview_stale(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            api, _services, _project = self._new_api(root)
            state = _PreviewState(api)
            source = root / "configs" / "a.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("[a]\nx = 0\n", encoding="cp1251")

            with patch.object(
                api,
                "_invalidate_paths",
                wraps=api._invalidate_paths,
            ) as invalidate:
                self.assertTrue(
                    api.save_text_draft(source, "[a]\nx = 1\n")
                )

            invalidate.assert_called()
            paths = {
                Path(path)
                for call in invalidate.call_args_list
                for path in (call.args[0] or ())
                if path is not None
            }
            self.assertIn(source, paths)
            self.assertFalse(
                invalidate.call_args.kwargs.get("mark_preview_stale", True)
            )
            self.assertTrue(state.untouched())

    def test_resolved_save_invalidates_without_marking_preview_stale(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            api, _services, _project = self._new_api(root)
            source = root / "configs" / "system.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("[a]\nx = 1\n", encoding="cp1251")
            api.workspace.set_forest(object())
            tab_id = "base.resolved:system.ltx"
            self.assertTrue(
                api.update_resolved_draft(
                    tab_id,
                    source,
                    "[Res]system.ltx",
                    "[a]\nx = 1\n",
                    "[a]\nx = 1\n",
                    (None, None, None),
                    sections=(
                        ResolvedSection(
                            "a",
                            (),
                            (
                                ResolvedSectionValue(
                                    "x", "1", "a", "", ("a",)
                                ),
                            ),
                        ),
                    ),
                )
            )
            self.assertTrue(
                api.apply_resolved_line_edit(
                    tab_id,
                    "insert",
                    2,
                    "; note",
                )
            )
            state = _PreviewState(api)
            document = api.resolved_document(tab_id)

            with patch.object(
                api,
                "_invalidate_paths",
                wraps=api._invalidate_paths,
            ) as invalidate:
                self.assertTrue(document.save())

            invalidate.assert_called()
            paths = {
                Path(path)
                for call in invalidate.call_args_list
                for path in (call.args[0] or ())
                if path is not None
            }
            self.assertIn(source, paths)
            for call in invalidate.call_args_list:
                self.assertFalse(
                    call.kwargs.get("mark_preview_stale", True)
                )
            self.assertTrue(state.untouched())

    def test_asset_save_invalidates_without_marking_preview_stale(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            api, _services, _project = self._new_api(root)
            asset = root / "sounds" / "a.ogg"
            asset.parent.mkdir(parents=True)
            asset.write_bytes(b"ORIGINAL")
            self.assertTrue(api.update_project_asset(asset, b"NEW"))
            state = _PreviewState(api)

            with patch.object(
                api,
                "_invalidate_paths",
                wraps=api._invalidate_paths,
            ) as invalidate:
                self.assertTrue(api.save_project_asset(asset))

            invalidate.assert_called()
            paths = {
                Path(path)
                for call in invalidate.call_args_list
                for path in (call.args[0] or ())
                if path is not None
            }
            self.assertIn(asset, paths)
            for call in invalidate.call_args_list:
                self.assertFalse(
                    call.kwargs.get("mark_preview_stale", True)
                )
            self.assertTrue(state.untouched())

    def test_project_changed_paths_includes_asset(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            api, _services, _project = self._new_api(root)
            asset = root / "sounds" / "a.ogg"
            asset.parent.mkdir(parents=True)
            asset.write_bytes(b"ORIGINAL")
            api.project.update_asset_draft(asset, b"NEW")

            self.assertIn(asset, api.project_changed_paths())
            self.assertIn(asset, api.project.changed_paths())


if __name__ == "__main__":
    unittest.main()

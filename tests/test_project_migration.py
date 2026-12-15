# -*- coding: utf-8 -*-
"""Строгая схема проекта: без миграций, без перезаписи чужих данных."""

import json
import tempfile
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401

from app.projects import PROJECT_SCHEMA_VERSION, ProjectError, ProjectService


class ProjectSchemaStrictTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.base = Path(self._temp.name) / "projects"
        self.service = ProjectService(self.base)

    def _create_project_with_data(self):
        project = self.service.create(
            "Current",
            modules=["base"],
            save_mode="root",
        )
        source = Path(self._temp.name) / "configs" / "system.ltx"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("[system]\nversion = 1\n", encoding="windows-1251")

        self.service.update_draft(source, "[system]\nversion = 2\n")
        resolved_root = Path(self._temp.name) / "gamedata" / "configs"
        resolved_root.mkdir(parents=True, exist_ok=True)
        self.service.update_resolved_draft(
            "resolved:system",
            resolved_root,
            "SYSTEM",
            "[system]\nversion = 2\n",
            "[system]\nversion = 3\n",
        )
        asset = Path(self._temp.name) / "sounds" / "test.ogg"
        asset.parent.mkdir(parents=True, exist_ok=True)
        self.service.update_asset_draft(asset, b"OGG-BYTES")
        self.service.autosave()

        self.service.set_module_setting("test.mode", "merge")
        self.service.save_tabs(
            [
                {
                    "tab_id": "tab-1",
                    "title": "system.ltx",
                    "kind": "editor",
                    "active": True,
                }
            ]
        )
        self.service.close()
        return project, source, asset

    def _set_schema(self, project_dir, value):
        meta_path = project_dir / "project.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if value is None:
            meta.pop("schema_version", None)
        else:
            meta["schema_version"] = value
        meta_path.write_text(
            json.dumps(meta, ensure_ascii=False),
            encoding="utf-8",
        )
        return meta_path

    def test_current_project_load_preserves_data(self):
        project, source, asset = self._create_project_with_data()
        loaded = self.service.load(project.id)

        self.assertEqual(loaded.save_mode, "root")
        self.assertEqual(loaded.name, "Current")
        self.assertEqual(
            self.service.get_text(source),
            "[system]\nversion = 2\n",
        )
        self.assertEqual(
            self.service.get_resolved_text("resolved:system"),
            "[system]\nversion = 3\n",
        )
        self.assertEqual(self.service.get_asset_bytes(asset), b"OGG-BYTES")
        self.assertEqual(self.service.module_setting("test.mode"), "merge")
        tabs = self.service.load_tabs()
        self.assertEqual(len(tabs), 1)
        self.assertEqual(tabs[0]["tab_id"], "tab-1")
        self.assertEqual(
            list(loaded.root_dir.glob(".migration_backup_*")),
            [],
        )

    def test_legacy_schema_is_rejected_without_rewrite(self):
        project, _source, _asset = self._create_project_with_data()
        meta_path = self._set_schema(project.root_dir, None)
        before = meta_path.read_bytes()

        with self.assertRaises(ProjectError) as ctx:
            self.service.load(project.id)

        self.assertIn("schema_version", str(ctx.exception))
        self.assertEqual(meta_path.read_bytes(), before)
        self.assertEqual(
            list(project.root_dir.glob(".migration_backup_*")),
            [],
        )

    def test_old_schema_version_is_rejected_without_rewrite(self):
        project, _source, _asset = self._create_project_with_data()
        meta_path = self._set_schema(project.root_dir, PROJECT_SCHEMA_VERSION - 1)
        before = meta_path.read_bytes()

        with self.assertRaises(ProjectError) as ctx:
            self.service.load(project.id)

        self.assertIn("устаревшей версией", str(ctx.exception))
        self.assertEqual(meta_path.read_bytes(), before)

    def test_unknown_save_mode_is_rejected(self):
        with self.assertRaises(ProjectError):
            self.service.create("Broken", save_mode="in_place")

    def test_missing_required_field_keeps_project_and_active(self):
        first, source, _asset = self._create_project_with_data()
        broken = self.service.create("Broken")
        self.service.close()
        meta_path = broken.root_dir / "project.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("save_mode")
        meta_path.write_text(
            json.dumps(meta, ensure_ascii=False),
            encoding="utf-8",
        )
        broken_bytes = meta_path.read_bytes()

        self.service.load(first.id)
        self.service.update_draft(source, "[system]\nversion = 9\n")

        with self.assertRaises(ProjectError) as ctx:
            self.service.load(broken.id)

        self.assertIn("save_mode", str(ctx.exception))
        self.assertEqual(meta_path.read_bytes(), broken_bytes)
        self.assertIsNotNone(self.service.active)
        self.assertEqual(self.service.active.id, first.id)
        self.assertEqual(
            self.service.get_text(source),
            "[system]\nversion = 9\n",
        )

    def test_failed_load_keeps_active_project(self):
        first, source, _asset = self._create_project_with_data()
        second = self.service.create("Future")
        self.service.close()
        meta_path = self._set_schema(
            second.root_dir,
            PROJECT_SCHEMA_VERSION + 1,
        )
        before = meta_path.read_bytes()

        self.service.load(first.id)
        self.service.update_draft(source, "[system]\nversion = 9\n")

        with self.assertRaises(ProjectError):
            self.service.load(second.id)

        self.assertEqual(meta_path.read_bytes(), before)
        self.assertIsNotNone(self.service.active)
        self.assertEqual(self.service.active.id, first.id)
        self.assertEqual(
            self.service.get_text(source),
            "[system]\nversion = 9\n",
        )


if __name__ == "__main__":
    unittest.main()

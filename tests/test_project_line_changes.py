# -*- coding: utf-8 -*-
"""Карта изменённых строк проекта: расчёт, запись и восстановление."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import SRC  # noqa: F401

from app.projects import ProjectService
from app.projects.repository import CHANGE_MAP_MARKER
from app.projects.change_ranges import expand_change_ranges
from app.projects.line_changes import (
    changed_line_ranges,
    deserialize_change_map,
    serialize_change_map,
)


class LineChangesTest(unittest.TestCase):
    def test_changed_ranges_cover_modified_and_inserted_lines(self):
        original = "one\ntwo\nthree\n"
        current = "one\ntwo changed\ninserted\nthree\n"

        ranges = changed_line_ranges(original, current)

        self.assertEqual(ranges, ((1, 3),))
        self.assertEqual(
            expand_change_ranges(ranges, 4),
            {1, 2},
        )

    def test_change_map_roundtrip_checks_revision(self):
        data = serialize_change_map(((1, 3), (7, 8)), 4)

        self.assertEqual(
            deserialize_change_map(data, 4),
            ((1, 3), (7, 8)),
        )
        self.assertIsNone(deserialize_change_map(data, 5))

    def test_too_large_text_skips_diff_instead_of_blocking_gil(self):
        with mock.patch(
            "app.projects.line_changes._MAX_DIFF_CHARS",
            10,
        ):
            self.assertIsNone(
                changed_line_ranges(
                    "one\ntwo\nthree\n",
                    "one\nchanged\nthree\n",
                )
            )

    def test_too_many_changed_middle_lines_skip_diff(self):
        with mock.patch(
            "app.projects.line_changes._MAX_DIFF_MIDDLE_LINES",
            2,
        ):
            self.assertIsNone(
                changed_line_ranges(
                    "one\ntwo\nthree\n",
                    "one\nchanged\ninserted\nfour\n",
                )
            )


class ProjectChangeMapPersistenceTest(unittest.TestCase):
    def test_autosave_persists_ranges_and_reopen_restores_them(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            project = service.create("Demo")
            source = root / "gamedata" / "configs" / "a.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("one\ntwo\nthree\n", encoding="cp1251")

            service.update_draft(
                source,
                "one\ntwo changed\nthree\n",
            )
            service.autosave()

            draft = service.get_draft(source)
            self.assertEqual(draft.change_ranges, ((1, 2),))

            service.close()
            service.load(project.id)
            restored = service.get_draft(source)
            self.assertEqual(restored.change_ranges, ((1, 2),))
            service.close()

    def test_legacy_draft_without_map_is_upgraded_on_load(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            project = service.create("Demo")
            source = root / "gamedata" / "configs" / "a.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("one\ntwo\nthree\n", encoding="cp1251")
            service.update_draft(source, "one\nchanged\nthree\n")
            service.autosave()
            service.close()

            draft_file = next(
                (project.root_dir / "drafts").glob("*.json")
            )
            data = json.loads(draft_file.read_text(encoding="utf-8"))
            data.pop("change_map", None)
            draft_file.write_text(
                json.dumps(data, ensure_ascii=False),
                encoding="utf-8",
            )

            service.load(project.id)
            upgraded = json.loads(
                draft_file.read_text(encoding="utf-8")
            )
            self.assertEqual(upgraded["change_map"]["ranges"], [[1, 2]])
            self.assertTrue(
                (project.root_dir / CHANGE_MAP_MARKER).is_file()
            )
            self.assertEqual(
                len(list(project.root_dir.glob(".migration_backup_*"))),
                1,
            )
            service.close()

    def test_marker_prevents_repeated_draft_rewrite(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            project = service.create("Demo")
            source = root / "gamedata" / "configs" / "a.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("one\ntwo\nthree\n", encoding="cp1251")
            service.update_draft(source, "one\nchanged\nthree\n")
            service.autosave()
            service.close()

            draft_file = next(
                (project.root_dir / "drafts").glob("*.json")
            )
            data = json.loads(draft_file.read_text(encoding="utf-8"))
            data.pop("change_map", None)
            draft_file.write_text(
                json.dumps(data, ensure_ascii=False),
                encoding="utf-8",
            )
            service.load(project.id)
            service.close()

            data = json.loads(draft_file.read_text(encoding="utf-8"))
            data.pop("change_map", None)
            draft_file.write_text(
                json.dumps(data, ensure_ascii=False),
                encoding="utf-8",
            )
            service.load(project.id)
            service.close()

            still_without_map = json.loads(
                draft_file.read_text(encoding="utf-8")
            )
            self.assertNotIn("change_map", still_without_map)
            self.assertEqual(
                len(list(project.root_dir.glob(".migration_backup_*"))),
                1,
            )

    def test_reopen_uses_persisted_map_without_recomputing_diff(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            project = service.create("Demo")
            source = root / "gamedata" / "configs" / "a.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("one\ntwo\nthree\n", encoding="cp1251")
            service.update_draft(source, "one\nchanged\nthree\n")
            service.autosave()
            service.close()

            with mock.patch(
                "app.projects.service.changed_line_ranges",
                side_effect=AssertionError("diff must not run"),
            ):
                service.load(project.id)

            restored = service.get_draft(source)
            self.assertEqual(restored.change_ranges, ((1, 2),))
            service.close()

    def test_deferred_save_computes_text_map_in_refresh(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            service.create("Demo")
            source = root / "gamedata" / "configs" / "a.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("one\ntwo\nthree\n", encoding="cp1251")
            service.update_draft(source, "one\nchanged\nthree\n")

            with mock.patch(
                "app.projects.service.changed_line_ranges",
                side_effect=AssertionError("diff in UI save"),
            ):
                service.save_draft(
                    source,
                    "one\nchanged\nthree\n",
                    defer_change_map=True,
                )

            draft = service.get_draft(source)
            self.assertIsNone(draft.change_ranges)
            self.assertTrue(
                service.refresh_change_map(
                    source,
                    int(draft.revision),
                )
            )
            self.assertEqual(
                service.get_draft(source).change_ranges,
                ((1, 2),),
            )
            service.close()

    def test_large_resolved_map_falls_back_to_semantic_diff(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            service.create("Demo")
            root_path = root / "gamedata" / "configs" / "system.ltx"
            service.update_resolved_draft(
                "resolved:system",
                root_path,
                "[Res]system.ltx",
                "one\ntwo\nthree\n",
                "one\nchanged\nthree\n",
            )
            service.save_resolved_draft(
                "resolved:system",
                "one\nchanged\nthree\n",
                defer_change_map=True,
            )
            draft = service.get_resolved_draft("resolved:system")

            with mock.patch(
                "app.projects.service.changed_line_ranges",
                return_value=None,
            ), mock.patch(
                "app.projects.service.analyze_multiline_edit",
                return_value=mock.Mock(
                    changes=(
                        mock.Mock(line_after=2, line_before=0),
                    ),
                ),
            ):
                self.assertTrue(
                    service.refresh_resolved_change_map(
                        "resolved:system",
                        int(draft.revision),
                    )
                )

            self.assertEqual(
                service.get_resolved_draft(
                    "resolved:system"
                ).change_ranges,
                ((1, 2),),
            )
            service.close()

    def test_deferred_resolved_save_computes_map_in_refresh(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            service.create("Demo")
            root_path = root / "gamedata" / "configs" / "system.ltx"
            service.update_resolved_draft(
                "resolved:system",
                root_path,
                "[Res]system.ltx",
                "one\ntwo\nthree\n",
                "one\nchanged\nthree\n",
            )

            with mock.patch(
                "app.projects.service.changed_line_ranges",
                side_effect=AssertionError("diff in UI save"),
            ):
                service.save_resolved_draft(
                    "resolved:system",
                    "one\nchanged\nthree\n",
                    defer_change_map=True,
                )

            draft = service.get_resolved_draft("resolved:system")
            self.assertIsNone(draft.change_ranges)
            self.assertTrue(
                service.refresh_resolved_change_map(
                    "resolved:system",
                    int(draft.revision),
                )
            )
            self.assertEqual(
                service.get_resolved_draft(
                    "resolved:system"
                ).change_ranges,
                ((1, 2),),
            )
            service.close()


if __name__ == "__main__":
    unittest.main()

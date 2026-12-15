# -*- coding: utf-8 -*-
"""P2-01: единые писатели черновиков и единственный сериализатор DraftStore."""

import ast
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from core.api.documents import LineSource
from app.projects import ProjectService
from app.projects.drafts import DraftStore
from app.projects.models import ProjectResolvedDraft


class DraftWriterConsolidationTest(unittest.TestCase):
    def _service_source(self):
        path = SRC / "app" / "projects" / "service.py"
        source = path.read_text(encoding="utf-8")
        return source, ast.parse(source, filename=str(path))

    def test_service_has_single_payload_builder_per_draft_kind(self):
        _source, tree = self._service_source()
        counts = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(
                node.func,
                ast.Attribute,
            ):
                name = node.func.attr
                counts[name] = counts.get(name, 0) + 1
        self.assertEqual(counts.get("build_text_payload"), 1)
        self.assertEqual(counts.get("build_resolved_payload"), 1)
        self.assertEqual(counts.get("build_asset_payload"), 1)
        # Три канонических писателя: text, resolved, asset.
        self.assertEqual(counts.get("write_payload"), 3)
        self.assertEqual(counts.get("apply_change_map"), 1)

    def test_service_does_not_keep_second_line_sources_cache(self):
        source, tree = self._service_source()
        for forbidden in (
            "line_sources_payload",
            "_line_sources_payload",
            "_line_sources_ref",
            "_packed_original",
        ):
            self.assertNotIn(forbidden, source)
        class_node = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef)
            and node.name == "ProjectService"
        )
        methods = [
            node.name
            for node in class_node.body
            if isinstance(node, ast.FunctionDef)
        ]
        self.assertEqual(methods.count("_persist_text_draft"), 1)
        self.assertEqual(methods.count("_write_resolved_draft"), 1)
        self.assertNotIn("write_draft_payload", methods)

    def test_draft_store_owns_line_sources_serialization(self):
        draft = ProjectResolvedDraft(
            root_path=Path("configs"),
            title="system.ltx",
            original_text="[a]\nx = 1\n",
            current_text="[a]\nx = 1\n",
            saved_text="[a]\nx = 1\n",
            tab_id="tab-1",
            line_sources=(
                LineSource(kind="key", display="system.ltx:1"),
                None,
            ),
        )
        with self.assertRaises(TypeError):
            DraftStore.build_resolved_payload(
                draft,
                line_sources_payload={},
            )


class TextWriterCanonicalTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.service = ProjectService(self.root / "projects")
        self.project = self.service.create("writers")
        self.path = self.root / "configs" / "a.ltx"
        self.path.parent.mkdir(parents=True)
        self.path.write_text("[a]\nx = 0\n", encoding="cp1251")

    def test_save_refresh_and_autosave_use_persist_text_draft(self):
        calls = []
        original = self.service._persist_text_draft

        def spy(*args, **kwargs):
            calls.append(Path(args[1].path))
            return original(*args, **kwargs)

        with patch.object(
            self.service,
            "_persist_text_draft",
            side_effect=spy,
        ):
            self.service.save_draft(
                self.path,
                "[a]\nx = 1\n",
                defer_change_map=True,
            )
            draft = self.service.get_draft(self.path)
            self.assertTrue(
                self.service.refresh_change_map(
                    self.path,
                    int(draft.revision),
                )
            )
            self.service.update_draft(self.path, "[a]\nx = 2\n")
            self.service.autosave()

        self.assertEqual(calls, [self.path, self.path, self.path])

    def test_save_draft_stale_snapshot_is_rejected(self):
        original = self.service.draft_store.build_text_payload
        triggered = []

        def racing_build(draft, **kwargs):
            if not triggered:
                triggered.append(True)
                self.service.update_draft(self.path, "[a]\nx = 2\n")
            return original(draft, **kwargs)

        with patch.object(
            self.service.draft_store,
            "build_text_payload",
            side_effect=racing_build,
        ):
            self.service.save_draft(self.path, "[a]\nx = 1\n")

        draft = self.service.get_draft(self.path)
        target = self.service.draft_store.text_target(
            self.project.root_dir,
            self.path,
        )
        self.assertFalse(target.is_file())
        self.assertEqual(draft.current_text, "[a]\nx = 2\n")
        self.assertEqual(draft.saved_text, draft.original_text)
        self.assertTrue(draft.is_dirty)

    def test_staged_write_goes_through_persist_text_draft(self):
        target, payload, revision, _saved_at = (
            self.service.stage_text_draft(self.path, "[a]\nx = 1\n")
        )
        calls = []
        original = self.service._persist_text_draft

        def spy(*args, **kwargs):
            calls.append(kwargs.get("prepared"))
            return original(*args, **kwargs)

        with patch.object(
            self.service,
            "_persist_text_draft",
            side_effect=spy,
        ):
            self.assertTrue(
                self.service.write_staged_draft(
                    self.path,
                    target,
                    payload,
                    revision,
                )
            )
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(calls[0])
        self.assertTrue(target.is_file())

    def test_persist_text_draft_rejects_stale_revision(self):
        draft = self.service.update_draft(self.path, "[a]\nx = 1\n")
        revision = int(draft.revision)
        self.service.update_draft(self.path, "[a]\nx = 2\n")
        target = self.service.draft_store.text_target(
            self.project.root_dir,
            self.path,
        )

        self.assertFalse(
            self.service._persist_text_draft(
                self.project,
                draft,
                revision=revision,
                mark_saved=True,
            )
        )
        self.assertFalse(target.is_file())
        current = self.service.get_draft(self.path)
        self.assertTrue(current.is_dirty)
        self.assertEqual(current.saved_text, current.original_text)


class ResolvedWriterCanonicalTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.service = ProjectService(self.root / "projects")
        self.project = self.service.create("resolved")
        self.tab_id = "resolved:system"
        self.root_path = self.root / "configs" / "system.ltx"
        self.original = "one\ntwo\nthree\n"
        self.current = "one\nchanged\nthree\n"
        self.sources = tuple(
            LineSource(kind="key", display="system.ltx:%d" % index)
            if index else None
            for index in range(4)
        )

    def _draft_files(self):
        return list((self.project.root_dir / "resolved").glob("*.json"))

    def test_refresh_uses_single_writer_and_reuses_sources_cache(self):
        self.service.update_resolved_draft(
            self.tab_id,
            self.root_path,
            "RESOLVED: system.ltx",
            self.original,
            self.current,
            line_sources=self.sources,
        )
        self.service.save_resolved_draft(
            self.tab_id,
            defer_change_map=True,
        )
        draft = self.service.get_resolved_draft(self.tab_id)
        self.assertIsNone(draft.change_ranges)

        writer = self.service._write_resolved_draft
        calls = []

        def spy(*args, **kwargs):
            calls.append(kwargs)
            return writer(*args, **kwargs)

        with patch.object(
            self.service,
            "_write_resolved_draft",
            side_effect=spy,
        ), patch(
            "app.projects.drafts._serialize_line_sources",
            side_effect=AssertionError("line_sources пересобраны"),
        ):
            self.assertTrue(
                self.service.refresh_resolved_change_map(
                    self.tab_id,
                    int(draft.revision),
                )
            )

        self.assertEqual(len(calls), 1)
        self.assertEqual(draft.change_ranges, ((1, 2),))
        self.assertEqual(draft.saved_text, self.current)
        files = self._draft_files()
        self.assertEqual(len(files), 1)
        payload = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(payload["change_map"]["ranges"], [[1, 2]])

    def test_refresh_map_does_not_mark_resolved_draft_saved(self):
        self.service.update_resolved_draft(
            self.tab_id,
            self.root_path,
            "RESOLVED: system.ltx",
            self.original,
            self.current,
            line_sources=self.sources,
        )
        draft = self.service.get_resolved_draft(self.tab_id)
        revision = int(draft.revision)

        self.assertTrue(
            self.service.refresh_resolved_change_map(
                self.tab_id,
                revision,
            )
        )
        self.assertEqual(int(draft.revision), revision)
        self.assertEqual(draft.saved_text, self.original)
        self.assertTrue(draft.is_dirty)
        self.assertEqual(draft.change_ranges, ((1, 2),))


if __name__ == "__main__":
    unittest.main()

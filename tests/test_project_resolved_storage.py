# -*- coding: utf-8 -*-
"""Компактное хранение resolved-черновиков проекта."""

import json
import tempfile
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401

from core.models import LineSource
from app.projects import ProjectResolvedDraft, ProjectService
from app.projects.models import resolved_key
from sdk.features.documents import ResolvedSection, ResolvedSectionValue


class ResolvedDraftStorageTest(unittest.TestCase):
    def _service(self, directory):
        service = ProjectService(Path(directory) / "projects")
        project = service.create("Storage")
        return service, project

    def _draft_file(self, project):
        files = list((project.root_dir / "resolved").glob("*.json"))
        self.assertEqual(len(files), 1)
        return files[0]

    def test_line_sources_are_deduplicated_and_compact(self):
        with tempfile.TemporaryDirectory() as d:
            service, project = self._service(d)
            source_a = LineSource(
                kind="file",
                display="a.ltx",
                path=Path(d) / "a.ltx",
                line=1,
            )
            source_b = LineSource(
                kind="file",
                display="b.ltx",
                path=Path(d) / "b.ltx",
                line=2,
            )
            text = "\n".join("x = %d" % index for index in range(10000))
            sources = tuple(
                (None, source_a, source_b)[index % 3]
                for index in range(10000)
            )

            service.update_resolved_draft(
                "resolved:storage",
                Path(d) / "system.ltx",
                "RESOLVED: system.ltx",
                text,
                text,
                line_sources=sources,
            )
            service.save_resolved_draft("resolved:storage")

            target = self._draft_file(project)
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(payload["version"], 5)
            self.assertEqual(payload["format"], "line-delta-v1")
            self.assertEqual(payload["sections"], [])
            self.assertNotIn("current_text", payload)
            self.assertNotIn("original_text", payload)
            self.assertTrue((target.parent / payload["base_file"]).is_file())
            self.assertEqual(len(payload["line_sources"]["sources"]), 2)
            self.assertNotIsInstance(payload["line_sources"], list)
            # Старый формат для этого текста весил бы несколько мегабайт;
            # текст лежит в базе, а JSON дельты остаётся компактным.
            self.assertLess(target.stat().st_size, 50_000)

            project_id = project.id
            service.close()
            service.load(project_id)
            draft = service.get_resolved_draft("resolved:storage")
            self.assertEqual(len(draft.line_sources), 10000)
            self.assertIsNone(draft.line_sources[0])
            self.assertIs(draft.line_sources[1], draft.line_sources[4])
            self.assertEqual(draft.line_sources[1].display, "a.ltx")

    def test_saved_text_is_restored_when_omitted(self):
        with tempfile.TemporaryDirectory() as d:
            service, project = self._service(d)
            text = "[a]\nx = 1\n"
            service.update_resolved_draft(
                "resolved:system",
                Path(d) / "system.ltx",
                "RESOLVED: system.ltx",
                text,
                text,
                line_sources=(None, None, None),
            )
            service.save_resolved_draft("resolved:system")

            payload = json.loads(
                self._draft_file(project).read_text(encoding="utf-8")
            )
            self.assertNotIn("saved_text", payload)

            project_id = project.id
            service.close()
            service.load(project_id)
            draft = service.get_resolved_draft("resolved:system")
            self.assertEqual(draft.saved_text, text)
            self.assertFalse(draft.is_dirty)

    def test_sections_roundtrip_in_resolved_draft_json(self):
        with tempfile.TemporaryDirectory() as d:
            service, project = self._service(d)
            text = "[a]\nx = 1\n\n[b]\nx = 1\n"
            sections = (
                ResolvedSection(
                    "a",
                    (),
                    (
                        ResolvedSectionValue(
                            "x", "1", "a", "", ("a",)
                        ),
                    ),
                ),
                ResolvedSection(
                    "b",
                    ("a",),
                    (
                        ResolvedSectionValue(
                            "x", "1", "a", "a", ("a", "b")
                        ),
                    ),
                ),
            )
            service.update_resolved_draft(
                "resolved:prov",
                Path(d) / "system.ltx",
                "RESOLVED: system.ltx",
                text,
                text,
                line_sources=(None,) * (text.count("\n") + 1),
                sections=sections,
            )
            service.save_resolved_draft("resolved:prov")

            payload = json.loads(
                self._draft_file(project).read_text(encoding="utf-8")
            )
            self.assertEqual(payload["version"], 5)
            self.assertEqual(
                payload["sections"],
                [
                    {
                        "name": "a",
                        "parents": [],
                        "values": [
                            {
                                "key": "x",
                                "value": "1",
                                "source_section": "a",
                                "parent": "",
                                "chain": ["a"],
                            }
                        ],
                    },
                    {
                        "name": "b",
                        "parents": ["a"],
                        "values": [
                            {
                                "key": "x",
                                "value": "1",
                                "source_section": "a",
                                "parent": "a",
                                "chain": ["a", "b"],
                            }
                        ],
                    },
                ],
            )
            project_id = project.id
            service.close()
            service.load(project_id)
            loaded = service.get_resolved_draft("resolved:prov")
            self.assertEqual(loaded.sections, sections)

    def test_sections_update_bumps_revision_and_preserves_on_none(self):
        with tempfile.TemporaryDirectory() as d:
            service, _project = self._service(d)
            root = Path(d) / "system.ltx"
            text = "[a]\nx = 1\n"
            draft = service.update_resolved_draft(
                "resolved:rev",
                root,
                "RESOLVED: system.ltx",
                text,
                text,
                line_sources=(None, None, None),
                sections=(),
            )
            revision = int(draft.revision)
            sections = (
                ResolvedSection(
                    "a",
                    (),
                    (
                        ResolvedSectionValue(
                            "x", "1", "a", "", ("a",)
                        ),
                    ),
                ),
            )
            updated = service.update_resolved_draft(
                "resolved:rev",
                root,
                "RESOLVED: system.ltx",
                text,
                text,
                line_sources=(None, None, None),
                sections=sections,
            )
            self.assertEqual(updated.sections, sections)
            self.assertEqual(int(updated.revision), revision + 1)

            preserved = service.update_resolved_draft(
                "resolved:rev",
                root,
                "RESOLVED: system.ltx",
                text,
                text,
            )
            self.assertEqual(preserved.sections, sections)
            self.assertEqual(int(preserved.revision), revision + 1)

            cleared = service.update_resolved_draft(
                "resolved:rev",
                root,
                "RESOLVED: system.ltx",
                text,
                text,
                sections=(),
            )
            self.assertEqual(cleared.sections, ())
            self.assertEqual(int(cleared.revision), revision + 2)

    def test_old_resolved_draft_version_is_rejected_without_rewrite(self):
        with tempfile.TemporaryDirectory() as d:
            service, project = self._service(d)
            text = "[a]\nx = 1\n"
            service.update_resolved_draft(
                "resolved:v4",
                Path(d) / "system.ltx",
                "RESOLVED: system.ltx",
                text,
                text,
                line_sources=(None, None, None),
            )
            service.save_resolved_draft("resolved:v4")
            target = self._draft_file(project)
            payload = json.loads(target.read_text(encoding="utf-8"))
            payload["version"] = 4
            target.write_text(json.dumps(payload), encoding="utf-8")
            before = target.read_bytes()

            project_id = project.id
            service.close()
            service.load(project_id)

            self.assertIsNone(service.get_resolved_draft("resolved:v4"))
            self.assertEqual(target.read_bytes(), before)

    def test_resolved_draft_missing_sections_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            service, project = self._service(d)
            text = "[a]\nx = 1\n"
            service.update_resolved_draft(
                "resolved:nosections",
                Path(d) / "system.ltx",
                "RESOLVED: system.ltx",
                text,
                text,
                line_sources=(None, None, None),
            )
            service.save_resolved_draft("resolved:nosections")
            target = self._draft_file(project)
            payload = json.loads(target.read_text(encoding="utf-8"))
            payload["version"] = 5
            payload.pop("sections")
            target.write_text(json.dumps(payload), encoding="utf-8")
            before = target.read_bytes()

            project_id = project.id
            service.close()
            service.load(project_id)

            self.assertIsNone(
                service.get_resolved_draft("resolved:nosections")
            )
            self.assertEqual(target.read_bytes(), before)

    def test_legacy_line_sources_draft_is_not_read(self):
        with tempfile.TemporaryDirectory() as d:
            service, project = self._service(d)
            legacy = {
                "tab_id": "resolved:legacy",
                "root_path": str(Path(d) / "system.ltx"),
                "title": "RESOLVED: legacy",
                "original_text": "[a]\nx = 1\n",
                "current_text": "[a]\nx = 2\n",
                "saved_text": "[a]\nx = 2\n",
                "line_sources": [None],
            }
            target = project.root_dir / "resolved" / "legacy.json"
            target.write_text(json.dumps(legacy), encoding="utf-8")
            before = target.read_bytes()

            loaded = service.load(project.id)

            self.assertEqual(loaded.resolved_drafts, {})
            self.assertEqual(target.read_bytes(), before)


class CorruptedResolvedDraftTest(unittest.TestCase):
    def test_duplicated_current_text_is_collapsed_on_load(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            project = service.create("Corrupted")
            text = "[a]\nx = 1\n"
            draft = ProjectResolvedDraft(
                root_path=Path(d) / "system.ltx",
                title="RESOLVED",
                original_text=text,
                current_text=text + text,
                saved_text=text + text,
                tab_id="resolved:corrupted",
            )
            payload = service.draft_store.build_resolved_payload(draft)
            target = service.draft_store.resolved_target(
                project.root_dir,
                draft,
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            service.draft_store.write_payload(target, payload)

            service.load(project.id)
            loaded = service.get_resolved_draft("resolved:corrupted")
            self.assertEqual(loaded.current_text, text)
            self.assertEqual(loaded.saved_text, text)
            self.assertFalse(loaded.is_dirty)


class ResolvedDraftKeyTest(unittest.TestCase):
    def test_empty_tab_id_roundtrip_uses_same_key(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("Keys")
            root = Path(d) / "system.ltx"

            draft = service.update_resolved_draft(
                "",
                root,
                "RESOLVED",
                "[a]\nx = 1\n",
                "[a]\nx = 2\n",
            )
            key = resolved_key("", root)
            self.assertEqual(resolved_key("", root), key)
            self.assertIs(service.active.resolved_drafts[key], draft)
            self.assertIs(service.get_resolved_draft(key), draft)

            service.save_resolved_draft(key)
            self.assertFalse(draft.is_dirty)
            self.assertTrue(service.remove_resolved_draft(key))
            self.assertIsNone(service.get_resolved_draft(key))


if __name__ == "__main__":
    unittest.main()

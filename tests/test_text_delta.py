# -*- coding: utf-8 -*-
"""Дельта черновиков: модель, хранение, миграция и область секций."""

import json
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from app.projects import ProjectService
from app.projects.drafts import DraftStore, TEXT_DRAFT_FORMAT
from app.projects.models import ProjectDraft
from app.projects.section_index import SectionIndex
from app.projects.text_delta import (
    apply_line_edits,
    compute_line_edits,
    deserialize_line_edits,
    serialize_line_edits,
)


class TextDeltaModelTest(unittest.TestCase):
    def test_roundtrip_line_endings_and_trailing_newline(self):
        samples = [
            ("", ""),
            ("", "a"),
            ("a", ""),
            ("a\n", "a"),
            ("a", "a\n"),
            ("a\r\nb\r\n", "a\r\nc\r\n"),
            ("one\ntwo\nthree", "one\ninsert\ntwo\nthree"),
            ("one\ntwo\nthree\n", "one\nthree\n"),
            ("[a]\nx = 1\n", "[a]\nx = 2\n[b]\ny = 1\n"),
        ]
        for base, current in samples:
            with self.subTest(base=base, current=current):
                edits = compute_line_edits(base, current)
                self.assertEqual(
                    apply_line_edits(base, edits),
                    current,
                )
                restored = deserialize_line_edits(
                    serialize_line_edits(edits)
                )
                self.assertEqual(apply_line_edits(base, restored), current)

    def test_random_edits_match_full_text_oracle(self):
        rng = random.Random(12345)
        line_pool = [
            "[section_%d]" % i if i % 5 == 0 else "key_%d = %d" % (i, i)
            for i in range(60)
        ]
        for _ in range(120):
            base = "\n".join(
                rng.choice(line_pool)
                for _ in range(rng.randint(0, 40))
            )
            current = base
            for _ in range(rng.randint(0, 4)):
                lines = current.split("\n")
                action = rng.choice(("replace", "insert", "delete"))
                if not lines:
                    lines = [""]
                pos = rng.randrange(len(lines))
                if action == "replace":
                    lines[pos] = rng.choice(line_pool)
                elif action == "insert":
                    lines.insert(pos, rng.choice(line_pool))
                elif len(lines) > 1:
                    del lines[pos]
                current = "\n".join(lines)
            edits = compute_line_edits(base, current)
            self.assertEqual(apply_line_edits(base, edits), current)


class TextDeltaStorageTest(unittest.TestCase):
    def test_second_save_does_not_rewrite_base(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            root = Path(d)
            source = root / "system.ltx"
            original = "[a]\nx = 1\n"
            target = store.text_target(root, source)
            first = ProjectDraft(
                path=source,
                original_text=original,
                current_text="[a]\nx = 2\n",
                saved_text=original,
                revision=1,
                updated_at=1.0,
            )
            writes = []
            original_write = __import__(
                "app.projects.drafts",
                fromlist=["write_json_atomic"],
            ).write_json_atomic

            def spy(target_path, payload):
                writes.append(Path(target_path))
                return original_write(target_path, payload)

            with patch(
                "app.projects.drafts.write_json_atomic",
                side_effect=spy,
            ):
                store.write_payload(
                    target,
                    store.build_text_payload(first),
                )
                base_path = next(target.parent.glob(target.stem + ".*.base"))
                self.assertTrue(base_path.is_file())
                self.assertEqual(len(writes), 2)
                writes.clear()
                second = ProjectDraft(
                    path=source,
                    original_text=original,
                    current_text="[a]\nx = 3\n",
                    saved_text="[a]\nx = 2\n",
                    revision=2,
                    updated_at=2.0,
                )
                store.write_payload(
                    target,
                    store.build_text_payload(second),
                )
            self.assertEqual(writes, [target])
            loaded = store.read_text_drafts(root)[0]
            self.assertEqual(loaded.current_text, "[a]\nx = 3\n")

    def test_legacy_text_draft_is_migrated_with_backup(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            project = service.create("LegacyDraft")
            source = root / "configs" / "system.ltx"
            source.parent.mkdir(parents=True)
            source.write_text("[a]\nx = 1\n", encoding="utf-8")
            legacy = {
                "path": str(source),
                "original_text": "[a]\nx = 1\n",
                "current_text": "[a]\nx = 2\n",
                "saved_text": "[a]\nx = 2\n",
                "is_new": False,
                "revision": 4,
                "updated_at": 10.0,
                "saved_at": 9.0,
            }
            target = service.draft_store.text_target(
                project.root_dir,
                source,
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(legacy), encoding="utf-8")
            service.close()

            loaded = service.load(project.id)
            self.assertEqual(service.get_text(source), "[a]\nx = 2\n")
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(payload["format"], TEXT_DRAFT_FORMAT)
            self.assertNotIn("current_text", payload)
            self.assertNotIn("original_text", payload)
            self.assertTrue(
                (target.parent / payload["base_file"]).is_file()
            )
            backups = list(
                loaded.root_dir.glob(".migration_backup_*")
            )
            self.assertEqual(len(backups), 1)
            self.assertTrue(
                (backups[0] / "drafts" / target.name).is_file()
            )


class SectionScopeTest(unittest.TestCase):
    def test_changed_sections_are_per_transition_not_cumulative(self):
        index = SectionIndex()
        base = (
            "[alpha]\nx = 1\n"
            "[beta]\ny = 1\n"
            "[gamma]\nz = 1\n"
        )
        first = base.replace("x = 1", "x = 2")
        second = first.replace("y = 1", "y = 2")
        third = second.replace("z = 1", "z = 2")

        self.assertEqual(
            index.changed_sections("key", base, first),
            ("alpha",),
        )
        self.assertEqual(
            index.changed_sections("key", first, second),
            ("beta",),
        )
        self.assertEqual(
            index.changed_sections("key", second, third),
            ("gamma",),
        )
        self.assertEqual(
            index.changed_sections("key", third, third),
            (),
        )

    def test_changed_sections_for_edit_insert_and_delete(self):
        index = SectionIndex()
        base = (
            "[alpha]\n"
            "x = 1\n"
            "[beta]\n"
            "y = 1\n"
        )
        self.assertEqual(
            index.changed_sections(
                "key",
                base,
                base.replace("color = 1", "").replace("x = 1", "x = 2"),
            ),
            ("alpha",),
        )
        self.assertEqual(
            index.changed_sections(
                "key",
                base,
                "[alpha]\nx = 1\n[gamma]\nz = 1\n[beta]\ny = 1\n",
            ),
            ("alpha", "beta", "gamma"),
        )
        # Удаление старых правил: мигрированная дельта сохраняет
        # согласованность индекса при повторных правках.
        changed = base.replace("[beta]\ny = 1\n", "")
        self.assertIn(
            "beta",
            index.changed_sections("key", base, changed),
        )
        self.assertEqual(
            index.changed_sections("key", changed, changed),
            (),
        )

    def test_saved_draft_event_carries_affected_sections(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            service.create("Sections")
            source = root / "configs" / "system.ltx"
            source.parent.mkdir(parents=True)
            source.write_bytes(
                b"[alpha]\nx = 1\n[beta]\ny = 1\n"
            )
            service.update_draft(source, "[alpha]\nx = 2\n[beta]\ny = 1\n")
            saved = service.autosave()
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0].sections, ("alpha",))
            self.assertFalse(saved[0].full)

            service.update_draft(source, "[alpha]\nx = 2\n[beta]\ny = 2\n")
            saved = service.autosave()
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0].sections, ("beta",))
            self.assertFalse(saved[0].full)

    def test_stage_defers_delta_and_scope_to_worker(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            service.create("Stage")
            source = root / "configs" / "system.ltx"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"[a]\nx = 1\n")
            with patch.object(
                service.draft_store,
                "build_text_payload",
                side_effect=AssertionError("payload собран в UI"),
            ):
                target, payload, revision, saved_at = (
                    service.stage_text_draft(source, "[a]\nx = 2\n")
                )
            self.assertFalse(target.is_file())
            self.assertTrue(
                service.write_staged_draft(
                    source,
                    target,
                    payload,
                    revision,
                )
            )
            self.assertTrue(target.is_file())
            self.assertFalse(saved_at <= 0)

    def test_stale_autosave_does_not_emit_saved_event(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = ProjectService(root / "projects")
            service.create("Stale")
            source = root / "configs" / "system.ltx"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"[a]\nx = 0\n")
            service.update_draft(source, "[a]\nx = 1\n")

            original = service.draft_store.write_payload
            triggered = [False]

            def hook(target, payload):
                if not triggered[0]:
                    triggered[0] = True
                    service.update_draft(source, "[a]\nx = 2\n")
                return original(target, payload)

            service.draft_store.write_payload = hook
            try:
                saved = service.autosave()
            finally:
                service.draft_store.write_payload = original
            self.assertEqual(saved, [])
            draft = service.get_draft(source)
            self.assertTrue(draft.is_dirty)
            self.assertEqual(draft.current_text, "[a]\nx = 2\n")


if __name__ == "__main__":
    unittest.main()

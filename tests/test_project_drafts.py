# -*- coding: utf-8 -*-
"""Хранилище черновиков: формат, сжатие, чтение и удаление."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from core.api.documents import LineSource

from app.documents import apply_line_edit
from app.projects.drafts import (
    LINE_SOURCE_IDS_VERSION,
    RESOLVED_DRAFT_VERSION,
    DraftStore,
    _deserialize_line_sources,
    update_line_sources_payload,
)
from app.projects.models import (
    ProjectAssetDraft,
    ProjectDraft,
    ProjectResolvedDraft,
)

BIG_TEXT = "[system]\n" + ("x = 1\n" * 4000)


def _text_draft(path: Path, current: str, original: str = "") -> ProjectDraft:
    return ProjectDraft(
        path=path,
        original_text=original,
        current_text=current,
        saved_text=original,
        is_new=False,
        revision=2,
        updated_at=10.0,
        saved_at=5.0,
    )


def _resolved_draft(
    root: Path,
    current: str,
    sources=(),
    original: str = "",
) -> ProjectResolvedDraft:
    return ProjectResolvedDraft(
        root_path=root,
        title="system.ltx",
        original_text=original,
        current_text=current,
        saved_text=original,
        tab_id="tab-1",
        line_sources=tuple(sources),
        revision=3,
        updated_at=10.0,
        saved_at=5.0,
    )


class TextDraftStorageTest(unittest.TestCase):
    def test_small_text_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            source = Path(d) / "a.ltx"
            draft = _text_draft(source, "[a]\nx = 2\n", "[a]\nx = 1\n")

            payload = store.build_text_payload(draft)
            self.assertEqual(payload["format"], "line-delta-v1")
            self.assertNotIn("current_text", payload)
            self.assertNotIn("original_text", payload)
            self.assertNotIn("saved_text", payload)
            self.assertTrue(payload["delta"]["edits"])

            target = store.text_target(Path(d), source)
            store.write_payload(target, payload)
            written = json.loads(target.read_text(encoding="utf-8"))
            self.assertNotIn("_base_text", written)
            self.assertNotIn("current_text", written)
            self.assertTrue((target.parent / written["base_file"]).is_file())

            loaded = store.read_text_drafts(Path(d))
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].path, source)
            self.assertEqual(loaded[0].current_text, "[a]\nx = 2\n")
            self.assertEqual(loaded[0].original_text, "[a]\nx = 1\n")
            self.assertEqual(loaded[0].saved_text, "[a]\nx = 2\n")
            self.assertEqual(loaded[0].revision, 2)

    def test_large_text_base_is_compressed_and_delta_is_small(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            source = Path(d) / "system.ltx"
            changed = BIG_TEXT.replace("x = 1", "x = 2", 1)
            draft = _text_draft(source, changed, BIG_TEXT)

            payload = store.build_text_payload(draft)
            target = store.text_target(Path(d), source)
            store.write_payload(target, payload)
            base_path = target.parent / payload["base_file"]
            base_payload = json.loads(base_path.read_text(encoding="utf-8"))
            self.assertEqual(
                base_payload["text"]["encoding"],
                "zlib+base64",
            )
            # Полный текст не пишется в JSON дельты: только одна строка.
            written = json.loads(target.read_text(encoding="utf-8"))
            self.assertLess(target.stat().st_size, 1024)
            self.assertEqual(len(written["delta"]["edits"]), 1)
            self.assertEqual(len(written["delta"]["edits"][0]["text"]), 6)
            loaded = store.read_text_drafts(Path(d))
            self.assertEqual(loaded[0].current_text, changed)
            self.assertEqual(loaded[0].original_text, BIG_TEXT)

    def test_corrupted_draft_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            folder = Path(d) / "drafts"
            folder.mkdir()
            (folder / "broken.json").write_text("{", encoding="utf-8")
            good = _text_draft(Path(d) / "good.ltx", "[a]\nx = 1\n")
            store.write_payload(
                store.text_target(Path(d), good.path),
                store.build_text_payload(good),
            )

            loaded = store.read_text_drafts(Path(d))
            self.assertEqual([draft.path for draft in loaded], [good.path])

    def test_delete_text_removes_file_and_ignores_missing(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            source = Path(d) / "a.ltx"
            target = store.text_target(Path(d), source)
            store.write_payload(
                target,
                store.build_text_payload(_text_draft(source, "x")),
            )
            self.assertTrue(target.is_file())

            for base_path in target.parent.glob(target.stem + ".*.base"):
                self.assertTrue(base_path.is_file())
            store.delete_text(Path(d), source)
            self.assertFalse(target.is_file())
            self.assertEqual(
                list(target.parent.glob(target.stem + ".*.base")),
                [],
            )
            store.delete_text(Path(d), source)


class AssetDraftStorageTest(unittest.TestCase):
    def test_saved_bytes_are_not_duplicated(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            asset = Path(d) / "sound.ogg"
            draft = ProjectAssetDraft(
                path=asset,
                original_sha1="",
                current_bytes=b"OGG",
                saved_bytes=b"OGG",
                is_new=True,
                revision=1,
            )
            payload = store.build_asset_payload(draft)
            self.assertNotIn("saved_b64", payload)

            draft.saved_bytes = b""
            payload = store.build_asset_payload(draft)
            self.assertIn("saved_b64", payload)

            store.write_payload(store.asset_target(Path(d), asset), payload)
            loaded = store.read_asset_drafts(Path(d))
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].current_bytes, b"OGG")
            self.assertEqual(loaded[0].saved_bytes, b"")


class ResolvedDraftStorageTest(unittest.TestCase):
    def test_payload_has_current_format_and_compact_sources(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            root = Path(d) / "configs"
            source = LineSource(
                kind="key",
                display="system.ltx:1",
                path=Path(d) / "system.ltx",
                line=1,
            )
            draft = _resolved_draft(root, "[a]\nx = 1\n", [source, None])

            payload = store.build_resolved_payload(draft)
            self.assertEqual(payload["version"], RESOLVED_DRAFT_VERSION)
            self.assertEqual(payload["format"], "line-delta-v1")
            self.assertNotIn("current_text", payload)
            self.assertNotIn("original_text", payload)
            self.assertEqual(
                payload["line_sources"]["version"],
                LINE_SOURCE_IDS_VERSION,
            )
            self.assertEqual(len(payload["line_sources"]["sources"]), 1)

            store.write_payload(
                store.resolved_target(Path(d), draft),
                payload,
            )
            loaded = store.read_resolved_drafts(Path(d))
            self.assertEqual(len(loaded), 1)
            _, draft = loaded[0]
            self.assertEqual(draft.current_text, "[a]\nx = 1\n")
            self.assertEqual(len(draft.line_sources), 2)
            self.assertEqual(draft.line_sources[0].kind, "key")
            self.assertIsNone(draft.line_sources[1])

    def test_replace_value_keeps_line_sources_for_autosave(self):
        source = LineSource(kind="key", display="system.ltx:1")
        sources = (source, None, None)
        text = "[a]\nx = 1\n"

        updated, new_sources = apply_line_edit(
            text,
            sources,
            "replace",
            2,
            "x = 2",
        )

        self.assertEqual(updated, "[a]\nx = 2\n")
        self.assertIs(new_sources, sources)

    def test_cached_sources_payload_skips_reserialization(self):
        draft = _resolved_draft(
            Path("configs"),
            "[a]\nx = 1\n",
            [LineSource(kind="key", display="system.ltx:1"), None],
        )
        payload = DraftStore.build_resolved_payload(draft)

        with patch(
            "app.projects.drafts._serialize_line_sources",
            side_effect=AssertionError("line_sources пересобраны"),
        ):
            cached = DraftStore.build_resolved_payload(draft)

        self.assertIs(
            cached["line_sources"],
            payload["line_sources"],
        )

    def test_update_line_sources_keeps_incremental_cache(self):
        old = (
            LineSource(kind="key", display="system.ltx:1"),
            None,
            LineSource(kind="key", display="system.ltx:3"),
        )
        inserted = old[:2] + (None,) + old[2:]
        draft = _resolved_draft(
            Path("configs"),
            "[a]\nx = 1\n",
            old,
        )
        DraftStore.build_resolved_payload(draft)

        self.assertTrue(
            DraftStore.update_line_sources(
                draft,
                inserted,
                ("insert", 2),
            )
        )
        with patch(
            "app.projects.drafts._serialize_line_sources",
            side_effect=AssertionError("line_sources пересобраны"),
        ):
            updated = DraftStore.build_resolved_payload(draft)[
                "line_sources"
            ]
        full = DraftStore.build_resolved_payload(
            _resolved_draft(
                Path("configs"),
                "[a]\nx = 1\n",
                inserted,
            )
        )["line_sources"]
        self.assertEqual(
            _deserialize_line_sources(updated),
            _deserialize_line_sources(full),
        )
        self.assertEqual(updated["sources"], full["sources"])

    def test_line_sources_payload_updates_on_insert_and_delete(self):
        old = (
            LineSource(kind="key", display="system.ltx:1"),
            None,
            LineSource(kind="key", display="system.ltx:3"),
        )
        draft = _resolved_draft(
            Path("configs"),
            "[a]\nx = 1\n",
            old,
        )
        base = DraftStore.build_resolved_payload(draft)["line_sources"]

        inserted = old[:2] + (None,) + old[2:]
        updated = update_line_sources_payload(
            base,
            old,
            inserted,
            "insert",
            2,
        )
        full = DraftStore.build_resolved_payload(
            _resolved_draft(
                Path("configs"),
                "[a]\nx = 1\n",
                inserted,
            )
        )["line_sources"]
        self.assertEqual(
            _deserialize_line_sources(updated),
            _deserialize_line_sources(full),
        )
        self.assertEqual(updated["sources"], full["sources"])

        deleted = old[:1] + old[2:]
        updated = update_line_sources_payload(
            base,
            old,
            deleted,
            "delete",
            1,
        )
        full = DraftStore.build_resolved_payload(
            _resolved_draft(
                Path("configs"),
                "[a]\nx = 1\n",
                deleted,
            )
        )["line_sources"]
        self.assertEqual(
            _deserialize_line_sources(updated),
            _deserialize_line_sources(full),
        )

    def test_loaded_consistent_sources_are_reusable(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            root = Path(d) / "configs"
            source = LineSource(kind="key", display="system.ltx:1")
            draft = _resolved_draft(
                root,
                "[a]\nx = 1\n",
                [source, None, None],
            )
            payload = store.build_resolved_payload(draft)
            store.write_payload(
                store.resolved_target(Path(d), draft),
                payload,
            )

            _, loaded = store.read_resolved_drafts(Path(d))[0]

            self.assertEqual(
                loaded._line_sources_payload["version"],
                LINE_SOURCE_IDS_VERSION,
            )
            self.assertEqual(
                loaded._line_sources_payload["ids"],
                payload["line_sources"]["ids"],
            )
            with patch(
                "app.projects.drafts._serialize_line_sources",
                side_effect=AssertionError("line_sources пересобраны"),
            ):
                rebuilt = DraftStore.build_resolved_payload(loaded)
            self.assertEqual(
                rebuilt["line_sources"]["ids"],
                payload["line_sources"]["ids"],
            )

    def test_doubled_saved_text_is_collapsed(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            root = Path(d) / "configs"
            text = "[a]\nx = 1\n"
            draft = _resolved_draft(root, text)
            payload = store.build_resolved_payload(
                draft,
                saved_text=text + text,
            )
            self.assertNotIn("saved_text", payload)

    def test_legacy_source_list_is_read(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            root = Path(d) / "configs"
            folder = Path(d) / "resolved"
            folder.mkdir()
            target = folder / "legacy.json"
            target.write_text(
                json.dumps(
                    {
                        "tab_id": "tab-1",
                        "root_path": str(root),
                        "title": "system.ltx",
                        "current_text": "[a]\nx = 1\n",
                        "line_sources": [
                            {
                                "kind": "key",
                                "display": "system.ltx:1",
                                "path": "",
                                "line": 1,
                                "open_raw": False,
                            },
                            None,
                        ],
                        "revision": 1,
                        "updated_at": 1.0,
                        "saved_at": 2.0,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            loaded = store.read_resolved_drafts(Path(d))
            self.assertEqual(len(loaded), 1)
            draft = loaded[0][1]
            self.assertEqual(draft.current_text, "[a]\nx = 1\n")
            self.assertEqual(len(draft.line_sources), 2)
            self.assertEqual(draft.line_sources[0].kind, "key")
            self.assertIsNone(draft.line_sources[1])

    def test_corrupted_resolved_draft_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            store = DraftStore()
            folder = Path(d) / "resolved"
            folder.mkdir()
            (folder / "broken.json").write_text("[]", encoding="utf-8")

            self.assertEqual(store.read_resolved_drafts(Path(d)), [])


class SharedLockTest(unittest.TestCase):
    def test_store_uses_injected_write_lock(self):
        import threading

        lock = threading.RLock()
        store = DraftStore(lock)
        self.assertIs(store._write_lock, lock)


if __name__ == "__main__":
    unittest.main()

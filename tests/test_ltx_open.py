# -*- coding: utf-8 -*-
"""Сырой просмотр LTX: шапка и переход к строке."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from sdk.features.documents import EffectiveText
from modules.base.ltx_open import LtxFileOpener, ResolvedLtxHandler


class _Session:
    has_tree = True
    forest = object()
    config_dir = None


class _Services:
    def __init__(self, path):
        self.path = path
        self.reads = []

    def read_text(self, path):
        self.reads.append(Path(path))
        return Path(path).read_text(encoding="utf-8")

    def relative_path(self, _forest, path):
        return Path(path).name

    def patch_target(self, _forest, _path):
        return Path("root.ltx")


class _Ui:
    def __init__(self):
        self.opened = []
        self.logs = []

    def raw_show_calls(self):
        raise AssertionError("raw-обработчик не должен показывать текст сам")

    def project_overlay(self):
        return None

    def current_file_request_id(self):
        return 0

    def open_document(self, path, **kwargs):
        self.opened.append((Path(path), kwargs))
        return True

    def request_tab(self, tab_id):
        return False

    def open_resolved_document(self, tab_id, line_number=None):
        return True

    def notify_file_open_failed(self, path, reason="", request_id=None):
        pass

    def set_status(self, *_args, **_kwargs):
        pass

    def log(self, message, *_args, **_kwargs):
        self.logs.append(str(message))

    def show_error(self, message):
        raise AssertionError(message)


class _FocusUi(_Ui):
    """UI с одной уже открытой resolved-вкладкой."""

    def __init__(self, open_tab_id):
        super().__init__()
        self.open_tab_id = str(open_tab_id)
        self.focused = []
        self.activated = []

    def request_tab(self, tab_id):
        self.focused.append(str(tab_id))
        return str(tab_id) == self.open_tab_id

    def open_resolved_document(self, tab_id, line_number=None):
        self.activated.append((str(tab_id), line_number))
        return True


class _Documents:
    """Project text API для сырого просмотра LTX."""

    def read_effective_text(self, path):
        path = Path(path)
        if path.is_file():
            return EffectiveText(
                text=path.read_text(encoding="utf-8"),
                has_draft=False,
                exists=True,
            )
        return EffectiveText(text="", has_draft=False, exists=False)


class _Tasks:
    def run(self, work, on_done=None, on_log=None, **kwargs):
        try:
            result = work(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return None


class _Ctx:
    def __init__(self, path):
        self.ui = _Ui()
        self.documents = _Documents()
        self.services = _Services(path)
        self.tasks = _Tasks()
        self.paths = SimpleNamespace(
            key=lambda value: str(Path(value)).lower(),
        )


class LtxRawMetadataTest(unittest.TestCase):
    def _metadata(self, name):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / name
            path.write_text(
                "[section]\nfirst=1\nsecond=2\n",
                encoding="utf-8",
            )
            ctx = _Ctx(path)
            opener = LtxFileOpener(ctx, _Session())
            metadata = opener.raw_metadata(path)
            return metadata, ctx

    def test_raw_file_metadata(self):
        metadata, ctx = self._metadata("items.ltx")
        self.assertEqual(metadata.title, "[Raw]items.ltx")
        self.assertEqual(metadata.tab_id, "base.raw:items.ltx")
        self.assertIn("СЫРОЙ ФАЙЛ (РЕДАКТИРУЕМЫЙ)", metadata.notice)
        self.assertIn("двойным кликом", metadata.notice)
        self.assertNotIn("Только чтение:", metadata.notice)
        self.assertFalse(metadata.readonly)
        # Метаданные не читают файл и не показывают вкладку: это делает
        # платформенный raw-presenter.
        self.assertEqual(ctx.services.reads, [])

    def test_patch_file_metadata(self):
        metadata, _ctx = self._metadata("mod_items_patch.ltx")
        self.assertTrue(metadata.title.startswith("DLTX PATCH:"))
        self.assertEqual(
            metadata.tab_id,
            "base.raw:mod_items_patch.ltx",
        )
        self.assertIn("DLTX-ПАТЧ", metadata.notice)
        self.assertFalse(metadata.readonly)

    def test_two_patches_get_different_tab_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "mod_items_a.ltx"
            second = Path(directory) / "mod_items_b.ltx"
            first.write_text("[a]\nx = 1\n", encoding="utf-8")
            second.write_text("[b]\ny = 2\n", encoding="utf-8")

            ctx = _Ctx(first)
            opener = LtxFileOpener(ctx, _Session())
            handler = ResolvedLtxHandler(opener)
            self.assertEqual(
                [
                    handler.raw_metadata(first).tab_id,
                    handler.raw_metadata(second).tab_id,
                ],
                ["base.raw:mod_items_a.ltx", "base.raw:mod_items_b.ltx"],
            )

    def test_mod_patch_open_delegates_to_canonical_raw_open(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mod_items_patch.ltx"
            path.write_text("[a]\nx = 1\n", encoding="utf-8")
            ctx = _Ctx(path)
            opener = LtxFileOpener(ctx, _Session())
            self.assertTrue(opener.open(path))
            self.assertEqual(
                ctx.ui.opened,
                [
                    (
                        path,
                        {
                            "context": "view",
                            "raw": True,
                            "request_id": None,
                        },
                    )
                ],
            )


class LtxAlreadyOpenTest(unittest.TestCase):
    def _opener(self, tab_id):
        path = Path("configs") / "evaluation.ltx"
        ctx = _Ctx(path)
        ctx.ui = _FocusUi(tab_id)

        class Tasks:
            def run(self, *_args, **_kwargs):
                raise AssertionError("повторный резолв не должен запускаться")

        ctx.tasks = Tasks()
        ctx.documents.open_resolved_document = ctx.ui.open_resolved_document
        return ctx, LtxFileOpener(ctx, _Session()), path

    def test_open_existing_resolved_tab_skips_resolution(self):
        tab_id = "base.resolved:evaluation.ltx"
        ctx, opener, path = self._opener(tab_id)

        self.assertTrue(opener.open(path))

        self.assertEqual(ctx.ui.focused, [tab_id])
        self.assertEqual(ctx.ui.activated, [(tab_id, None)])
        self.assertFalse(hasattr(ctx.ui, "open_resolved_tab"))
        self.assertIn("Файл уже открыт", "\n".join(ctx.ui.logs))

    def test_open_existing_resolved_tab_keeps_line_navigation(self):
        tab_id = "base.resolved:evaluation.ltx"
        ctx, opener, path = self._opener(tab_id)

        self.assertTrue(opener._open_resolved(path, line_number=42))

        self.assertEqual(ctx.ui.activated, [(tab_id, 42)])


if __name__ == "__main__":
    unittest.main()

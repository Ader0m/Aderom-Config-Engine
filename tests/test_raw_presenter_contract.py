# -*- coding: utf-8 -*-
"""P1-03: единый платформенный raw-presenter и метаданные форматов."""

from __future__ import annotations

import inspect
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC, TEST_PATHS  # noqa: F401

from sdk import FileOpenHandler, RawTextMetadata
from sdk.contracts.events import Events
from sdk.contracts.models import FileOpenFailed
from sdk.features.documents import EffectiveText
from sdk.ui import UiApi
from ui.bus import EventBus
from ui.platform.sdk_bridge import UiApiAdapter
from ui.platform_api import PlatformApi

from modules.base.ltx_open import LtxFileOpener, ResolvedLtxHandler
from modules.base.xml_open import XmlFileOpener, XmlOpenHandler
from modules.ogg_editor.explorer import SoundOpenHandler


class _Commands:
    def __init__(self):
        self.handlers = {}

    def register(self, name, handler):
        self.handlers[name] = handler

    def execute(self, name, *args, **kwargs):
        return self.handlers[name](*args, **kwargs)


class _Editor:
    def __init__(self):
        self.calls = []

    def can_manage_tab(self, tab_id, owner=None):
        return True

    def show_text(self, text, label, **kwargs):
        self.calls.append((text, label, kwargs))
        return True


class _Window:
    def __init__(self):
        self.editor = _Editor()
        self.logs = []

    def log(self, message):
        self.logs.append(str(message))

    def log_status(self, *_args, **_kwargs):
        pass

    def statusBar(self):
        return SimpleNamespace(showMessage=lambda *_a, **_k: None)

    def setWindowTitle(self, _title):
        pass


class _QueuedTasks:
    def __init__(self):
        self.jobs = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.jobs.append((fn, on_done, kwargs))
        return None

    def complete(self, index=0, error=None):
        fn, on_done, _kwargs = self.jobs[index]
        if error is not None:
            on_done(None, error)
            return
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            on_done(None, exc)
            return
        on_done(result, None)


class _RaisingDefault(FileOpenHandler):
    def can_open(self, path):
        return True

    def open(self, path, api):
        raise AssertionError(
            "generic default must not handle raw for a format with "
            "raw metadata"
        )


class _Services:
    def __init__(self):
        self.reads = []

    def relative_path(self, _forest, path):
        return Path(path).name

    def patch_target(self, _forest, _path):
        return Path("root.ltx")


class RawPresenterContractTest(unittest.TestCase):
    def _api(self, tasks=None):
        events = EventBus()
        api = PlatformApi(
            events,
            _Commands(),
            tasks,
            None,
            None,
        )
        window = _Window()
        api.window = window
        return api, events, window

    def test_public_surface_has_single_raw_presenter(self):
        signature = inspect.signature(UiApi.show_raw_text)
        names = list(signature.parameters)
        self.assertEqual(names[0], "self")
        self.assertEqual(names[1], "text")
        self.assertEqual(names[2], "label")
        for name in (
            "source_path",
            "tab_id",
            "readonly",
            "notice",
            "line_number",
            "request_id",
            "owner",
        ):
            self.assertIn(name, names)
        self.assertNotIn("show_text", UiApi.__dict__)
        self.assertNotIn("show_text", PlatformApi.__dict__)
        self.assertNotIn("show_text", UiApiAdapter.__dict__)
        self.assertTrue(issubclass(RawTextMetadata, object))
        self.assertIn("RawTextMetadata", __import__("sdk").__all__)

    def test_platform_show_raw_text_passes_all_metadata(self):
        api, _events, window = self._api()
        path = Path("a.ltx")
        self.assertTrue(
            api.show_raw_text(
                "[a]\n",
                "[Raw]a.ltx",
                source_path=path,
                tab_id="base.raw:a.ltx",
                readonly=False,
                notice="notice",
                line_number=4,
                request_id=12,
                owner="base",
            )
        )
        self.assertEqual(len(window.editor.calls), 1)
        text, label, kwargs = window.editor.calls[0]
        self.assertEqual(text, "[a]\n")
        self.assertEqual(label, "[Raw]a.ltx")
        self.assertEqual(kwargs["source_path"], path)
        self.assertEqual(kwargs["tab_id"], "base.raw:a.ltx")
        self.assertIs(kwargs["readonly"], False)
        self.assertEqual(kwargs["notice"], "notice")
        self.assertEqual(kwargs["line_number"], 4)
        self.assertEqual(kwargs["request_id"], 12)
        self.assertEqual(kwargs["owner"], "base")

    def test_sdk_adapter_forwards_owner_and_raw_metadata(self):
        calls = []

        class _Platform:
            def show_raw_text(self, text, label, **kwargs):
                calls.append((text, label, kwargs))
                return True

        ui = UiApiAdapter(_Platform())
        ui.bind_owner("base")
        path = Path("a.ltx")
        self.assertTrue(
            ui.show_raw_text(
                "[a]\n",
                "[Raw]a.ltx",
                source_path=path,
                tab_id="base.raw:a.ltx",
                readonly=False,
                notice="notice",
                line_number=2,
                request_id=7,
            )
        )
        self.assertEqual(
            calls,
            [
                (
                    "[a]\n",
                    "[Raw]a.ltx",
                    {
                        "source_path": path,
                        "tab_id": "base.raw:a.ltx",
                        "readonly": False,
                        "notice": "notice",
                        "line_number": 2,
                        "request_id": 7,
                        "owner": "base",
                    },
                )
            ],
        )

    def test_base_format_handlers_return_only_metadata(self):
        services = _Services()
        session = SimpleNamespace(
            has_tree=True,
            forest=object(),
            config_dir=None,
        )
        ctx = SimpleNamespace(
            services=services,
            ui=SimpleNamespace(workspace_forest=lambda: None),
            documents=SimpleNamespace(
                read_effective_text=lambda _path: (_ for _ in ()).throw(
                    AssertionError("raw_metadata must not read text")
                )
            ),
            paths=TEST_PATHS,
        )
        ltx = LtxFileOpener(ctx, session)
        xml = XmlFileOpener(ctx, session)

        ltx_meta = ResolvedLtxHandler(ltx).raw_metadata(
            Path("configs/items.ltx")
        )
        self.assertIsInstance(ltx_meta, RawTextMetadata)
        self.assertEqual(ltx_meta.tab_id, "base.raw:items.ltx")
        self.assertFalse(ltx_meta.readonly)
        self.assertTrue(ltx_meta.notice)

        patch_meta = ResolvedLtxHandler(ltx).raw_metadata(
            Path("configs/mod_items_fix.ltx")
        )
        self.assertFalse(patch_meta.readonly)
        self.assertEqual(
            patch_meta.tab_id,
            "base.raw:mod_items_fix.ltx",
        )

        xml_meta = XmlOpenHandler(xml).raw_metadata(
            Path("configs/items.xml")
        )
        self.assertEqual(xml_meta.tab_id, "base.raw:items.xml")
        self.assertFalse(xml_meta.readonly)
        self.assertTrue(xml_meta.notice)

        ogg = SoundOpenHandler(object())
        ogg_meta = ogg.raw_metadata(Path("sounds/shot.ogg"))
        self.assertEqual(ogg_meta.tab_id, "base.raw:shot.ogg")
        self.assertTrue(ogg_meta.readonly)
        self.assertTrue(ogg_meta.notice)
        self.assertEqual(services.reads, [])

    def test_open_document_raw_uses_ltx_metadata_without_default(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "items.ltx"
            path.write_text("[a]\nx = 1\n", encoding="utf-8")
            tasks = _QueuedTasks()
            api, _events, window = self._api(tasks)
            session = SimpleNamespace(
                has_tree=True,
                forest=object(),
                config_dir=None,
            )
            opener = LtxFileOpener(
                SimpleNamespace(
                    services=_Services(),
                    paths=TEST_PATHS,
                ),
                session,
            )
            api.router.register(
                ResolvedLtxHandler(opener),
                owner="base",
            )
            api.router.set_default(_RaisingDefault())
            api.read_effective_text = lambda _path: EffectiveText(
                text="raw ltx",
                has_draft=False,
                exists=True,
            )

            self.assertTrue(
                api.open_document(
                    path,
                    context="edit",
                    raw=True,
                    line=2,
                    request_id=23,
                    owner="base",
                )
            )
            self.assertEqual(len(tasks.jobs), 1)
            _fn, _done, kwargs = tasks.jobs[0]
            self.assertEqual(kwargs["owner"], "base")
            self.assertEqual(
                kwargs["operation_key"],
                "ui.open_raw:%s" % api.paths.key(path),
            )
            self.assertTrue(kwargs["title"])
            self.assertEqual(window.editor.calls, [])

            tasks.complete()
            self.assertEqual(len(window.editor.calls), 1)
            text, label, shown = window.editor.calls[0]
            self.assertEqual(text, "raw ltx")
            self.assertEqual(label, "[Raw]items.ltx")
            self.assertEqual(shown["tab_id"], "base.raw:items.ltx")
            self.assertIs(shown["readonly"], False)
            self.assertIn("СЫРОЙ ФАЙЛ (РЕДАКТИРУЕМЫЙ)", shown["notice"])
            self.assertIn("двойным кликом", shown["notice"])
            self.assertNotIn("Только чтение:", shown["notice"])
            self.assertEqual(shown["line_number"], 2)
            self.assertEqual(shown["request_id"], 23)
            self.assertEqual(shown["owner"], "base")

    def test_open_document_raw_uses_xml_metadata_without_default(self):
        tasks = _QueuedTasks()
        api, _events, window = self._api(tasks)
        opener = XmlFileOpener(
            SimpleNamespace(services=_Services()),
            SimpleNamespace(forest=None),
        )
        api.router.register(XmlOpenHandler(opener), owner="base")
        api.router.set_default(_RaisingDefault())
        api.read_effective_text = lambda _path: EffectiveText(
            text="<root/>",
            has_draft=False,
            exists=True,
        )

        path = Path("configs/items.xml")
        self.assertTrue(
            api.open_document(path, context="edit", raw=True)
        )
        tasks.complete()
        self.assertEqual(len(window.editor.calls), 1)
        text, label, shown = window.editor.calls[0]
        self.assertEqual(text, "<root/>")
        self.assertEqual(label, "[Raw]items.xml")
        self.assertEqual(shown["tab_id"], "base.raw:items.xml")
        self.assertIs(shown["readonly"], False)
        self.assertIn("СЫРОЙ XML", shown["notice"])
        self.assertIn("двойным кликом", shown["notice"])

    def test_open_document_raw_uses_ogg_metadata_without_default(self):
        tasks = _QueuedTasks()
        api, _events, window = self._api(tasks)
        api.router.register(SoundOpenHandler(object()), owner="ogg_editor")
        api.router.set_default(_RaisingDefault())
        api.read_effective_text = lambda _path: EffectiveText(
            text="ogg-bytes",
            has_draft=False,
            exists=True,
        )

        path = Path("sounds/shot.ogg")
        self.assertTrue(
            api.open_document(path, context="edit", raw=True)
        )
        tasks.complete()
        self.assertEqual(len(window.editor.calls), 1)
        text, label, shown = window.editor.calls[0]
        self.assertEqual(text, "ogg-bytes")
        self.assertEqual(label, "[Raw]shot.ogg")
        self.assertEqual(shown["tab_id"], "base.raw:shot.ogg")
        self.assertIs(shown["readonly"], True)
        self.assertIn(".ogg", shown["notice"])

    def test_open_document_raw_async_error_publishes_captured_request(self):
        tasks = _QueuedTasks()
        api, events, window = self._api(tasks)
        api.router.register(
            type(
                "_Raw",
                (FileOpenHandler,),
                {
                    "can_open": lambda self, path: True,
                    "open": lambda self, path, api: True,
                    "raw_metadata": lambda self, path: RawTextMetadata(
                        title="[Raw]bad.ltx",
                        tab_id="base.raw:bad.ltx",
                    ),
                },
            )(),
            owner="base",
        )
        api.router.set_default(_RaisingDefault())
        failed = []
        errors = []
        events.subscribe(Events.FILE_OPEN_FAILED, failed.append)
        api.show_error = errors.append

        def unreadable(_path):
            raise OSError("unreadable")

        api.read_effective_text = unreadable
        path = Path("configs/bad.ltx")
        self.assertTrue(
            api.open_document(
                path,
                context="edit",
                raw=True,
                request_id=31,
                owner="mod_x",
            )
        )
        tasks.complete()
        self.assertEqual(len(failed), 1)
        self.assertIsInstance(failed[0], FileOpenFailed)
        self.assertEqual(failed[0].request_id, 31)
        self.assertIn("unreadable", failed[0].reason)
        self.assertEqual(len(errors), 1)
        self.assertEqual(window.editor.calls, [])

    def test_modules_do_not_own_raw_readers_or_old_entries(self):
        self.assertFalse(hasattr(LtxFileOpener, "open_raw"))
        self.assertFalse(hasattr(LtxFileOpener, "_read_raw"))
        self.assertFalse(hasattr(XmlFileOpener, "open_raw"))
        from modules.base import ltx_open, xml_open
        from modules.ogg_editor import explorer

        for module in (ltx_open, xml_open, explorer):
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertNotIn("show_text", source)
            self.assertNotIn(".show_raw_text(", source)
            self.assertNotIn("editor.open_file", source)


if __name__ == "__main__":
    unittest.main()

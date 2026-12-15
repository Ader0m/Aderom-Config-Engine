# -*- coding: utf-8 -*-
"""Внешний редактор: файлы всегда открываются read-only, сборка одна."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from core.services.resolve import ResolveServices
from core.tools import external
from modules.base.module import BaseModule
from sdk.contracts.events import PLATFORM_OWNER
from ui.bus import CommandBus
from ui.platform.common_actions import CommonActions


class NotepadCommandTest(unittest.TestCase):
    def test_readonly_adds_flag_before_path(self):
        calls = []

        def popen(args):
            calls.append(list(args))

        with patch.object(
            external.shutil,
            "which",
            return_value="notepad++.exe",
        ), patch.object(
            Path,
            "is_file",
            return_value=True,
        ), patch.object(external.subprocess, "Popen", side_effect=popen):
            ok, message = external.open_in_notepad_pp(
                "a.ltx",
                readonly=True,
            )

        self.assertTrue(ok, message)
        self.assertEqual(
            calls,
            [["notepad++.exe", "-ro", "a.ltx"]],
        )

    def test_writable_has_no_flag(self):
        calls = []

        def popen(args):
            calls.append(list(args))

        with patch.object(
            external.shutil,
            "which",
            return_value="notepad++.exe",
        ), patch.object(
            Path,
            "is_file",
            return_value=True,
        ), patch.object(external.subprocess, "Popen", side_effect=popen):
            ok, message = external.open_in_notepad_pp("a.ltx")

        self.assertTrue(ok, message)
        self.assertEqual(
            calls,
            [["notepad++.exe", "a.ltx"]],
        )


class ResolveExternalEditorTest(unittest.TestCase):
    def _services(self):
        return ResolveServices(None, None, None, None)

    def test_no_project_is_readonly(self):
        services = self._services()
        services.set_project_active(lambda: False)
        with patch(
            "core.services.resolve.open_in_notepad_pp",
            return_value=(True, ""),
        ) as opener:
            services.open_external_editor("a.ltx")
        self.assertTrue(opener.call_args.kwargs["readonly"])

    def test_active_project_is_readonly(self):
        services = self._services()
        services.set_project_active(lambda: True)
        with patch(
            "core.services.resolve.open_in_notepad_pp",
            return_value=(True, ""),
        ) as opener:
            services.open_external_editor("a.ltx")
        self.assertTrue(opener.call_args.kwargs["readonly"])


class _Api:
    def __init__(self, forest):
        self.workspace = SimpleNamespace(forest=forest)
        self.paths = SimpleNamespace(key=lambda _path: "path-key")
        self.logs = []
        self.errors = []
        self.statuses = []

    def log(self, message, *_args, **_kwargs):
        self.logs.append(str(message))

    def show_error(self, message):
        self.errors.append(str(message))

    def set_status(self, message, *_args, **_kwargs):
        self.statuses.append(str(message))


class _Resolve:
    def __init__(self, out):
        self.out = Path(out)
        self.calls = []

    def assemble_to_file(self, path, forest):
        self.calls.append(("assemble", Path(path), forest))
        return self.out

    def open_external_editor(self, path):
        self.calls.append(("open", Path(path)))
        return True, ""


class _Tasks:
    def __init__(self):
        self.runs = []

    def run(self, fn, on_done=None, on_log=None, **kwargs):
        self.runs.append(kwargs)
        try:
            result = fn(lambda _message: None)
        except Exception as exc:
            if on_done is not None:
                on_done(None, exc)
            return None
        if on_done is not None:
            on_done(result, None)
        return None


class PlatformExternalActionTest(unittest.TestCase):
    def test_platform_open_notepad_is_readonly_with_active_project(self):
        resolve = ResolveServices(None, None, None, None)
        resolve.set_project_active(lambda: True)
        api = _Api(None)
        actions = CommonActions(
            api,
            SimpleNamespace(resolve=resolve),
            None,
        )
        path = Path("configs") / "system.ltx"

        with patch(
            "core.services.resolve.open_in_notepad_pp",
            return_value=(True, ""),
        ) as opener:
            actions.open_in_external_editor(path)

        self.assertTrue(opener.call_args.kwargs["readonly"])
        self.assertEqual(Path(opener.call_args.args[0]), path)
        self.assertEqual(api.errors, [])

    def test_common_assemble_and_open_is_canonical_task(self):
        path = Path("configs") / "system.ltx"
        forest = object()
        api = _Api(forest)
        resolve = _Resolve(Path("generated") / "system__assembled.ltx")
        tasks = _Tasks()
        actions = CommonActions(
            api,
            SimpleNamespace(resolve=resolve),
            tasks,
        )

        actions.assemble_and_open(path)

        self.assertEqual(len(tasks.runs), 1)
        run = tasks.runs[0]
        self.assertEqual(run["operation_key"], "platform.assemble:path-key")
        self.assertEqual(run["owner"], PLATFORM_OWNER)
        self.assertEqual(run["title"], "Сборка: system.ltx")
        self.assertEqual(
            resolve.calls,
            [
                ("assemble", path, forest),
                ("open", Path("generated") / "system__assembled.ltx"),
            ],
        )

    def test_base_assembly_delegates_to_single_platform_command(self):
        path = Path("configs") / "system.ltx"
        api = _Api(object())
        resolve = _Resolve(Path("generated") / "system__assembled.ltx")
        tasks = _Tasks()
        bus = CommandBus()
        common = CommonActions(
            api,
            SimpleNamespace(resolve=resolve),
            tasks,
        )
        module = object.__new__(BaseModule)
        module.ctx = SimpleNamespace(commands=bus)
        bus.register("platform.assemble_open", common.assemble_and_open)

        self.assertFalse(bus.has("common.assemble_open"))
        self.assertFalse(bus.has("base.assemble_open"))
        bus.execute("platform.assemble_open", path)
        module._assemble_and_open(path)

        self.assertEqual(
            [run["operation_key"] for run in tasks.runs],
            [
                "platform.assemble:path-key",
                "platform.assemble:path-key",
            ],
        )
        self.assertFalse(
            any(
                run["operation_key"].startswith("base.assemble:")
                for run in tasks.runs
            )
        )


if __name__ == "__main__":
    unittest.main()

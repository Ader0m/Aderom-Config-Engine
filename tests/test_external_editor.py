# -*- coding: utf-8 -*-
"""Внешний редактор: без активного проекта файл открывается read-only."""

import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support import SRC  # noqa: F401

from core.services.resolve import ResolveServices
from core.tools import external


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

    def test_active_project_is_writable(self):
        services = self._services()
        services.set_project_active(lambda: True)
        with patch(
            "core.services.resolve.open_in_notepad_pp",
            return_value=(True, ""),
        ) as opener:
            services.open_external_editor("a.ltx")
        self.assertFalse(opener.call_args.kwargs["readonly"])


if __name__ == "__main__":
    unittest.main()

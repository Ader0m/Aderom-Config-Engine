# -*- coding: utf-8 -*-
"""Smoke запуска приложения и пользовательские интеграционные сценарии.

Каждый сценарий поднимает настоящее приложение (composition root + реальные
сервисы + реальные модули + временный VFS) в отдельном процессе.
"""

import tempfile
import unittest
from pathlib import Path

from tests.integration_support import run_scenario, write_standard_vfs


def _assert_process_ok(case, result, process):
    case.assertEqual(
        process.returncode,
        0,
        "scenario failed:\nstdout:\n%s\nstderr:\n%s\nresult:\n%s"
        % (process.stdout, process.stderr, result),
    )
    case.assertIsNotNone(result, "scenario did not write result JSON")
    case.assertTrue(result.get("ok"), result)


class AppStartupSmokeTest(unittest.TestCase):
    def test_bootstrap_startup_open_document_and_module_window(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            config_dir = write_standard_vfs(root)
            result, process = run_scenario(
                "startup",
                root,
                config_dir,
            )
            _assert_process_ok(self, result, process)

            self.assertEqual(
                set(result["modules"]),
                {"base", "death_loot", "item_browser", "ogg_editor"},
            )
            self.assertTrue(
                all(
                    state == "active"
                    for state in result["modules"].values()
                ),
                result["modules"],
            )
            self.assertGreater(result["forest_files"], 0)
            self.assertIn("cost = 100", result["resolved_text"])
            self.assertIn("start = 1", result["resolved_text"])
            self.assertIn("ogg_editor.window", result["window_shown"])
            self.assertEqual(result.get("qt_errors"), [])
            self.assertEqual(result.get("errors"), [])


class AppUserScenarioTest(unittest.TestCase):
    def test_edit_multiple_sections_preview_commit_and_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            config_dir = write_standard_vfs(root)
            patch_output = root / "patch_output"

            result, process = run_scenario(
                "edit_preview",
                root,
                config_dir,
                extra_args=(patch_output,),
                timeout=180,
            )
            _assert_process_ok(self, result, process)

            items = result["preview_items"]
            self.assertTrue(
                any(item["ok"] and item["generated"] for item in items),
                items,
            )
            self.assertTrue(result["written_files"])
            self.assertTrue(
                all(
                    "ACE Patch - Integration" in name
                    for name in result["written_files"]
                ),
                result["written_files"],
            )
            self.assertEqual(
                result["dialog_calls"],
                ["getExistingDirectory"],
            )
            self.assertEqual(result.get("qt_errors"), [])
            self.assertEqual(result.get("errors"), [])

            project_id = result["project_id"]
            reopened, process2 = run_scenario(
                "reopen",
                root,
                config_dir,
                extra_args=(project_id,),
                timeout=120,
            )
            _assert_process_ok(self, reopened, process2)
            self.assertEqual(reopened.get("qt_errors"), [])
            self.assertEqual(reopened.get("errors"), [])
            for needle in ("cost = 111", "cost = 222", "start = 2"):
                self.assertIn(needle, reopened["game_text"])
            for needle in ("value = 11", "value = 21"):
                self.assertIn(needle, reopened["extra_text"])


if __name__ == "__main__":
    unittest.main()

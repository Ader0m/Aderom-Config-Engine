# -*- coding: utf-8 -*-
"""Тесты общих настроек приложения."""

import json
import tempfile
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401
from tests.qt_support import qapp

from app.settings import AppSettings
from ui.app_settings import AppSettingsDialog


class AppSettingsTest(unittest.TestCase):
    def test_default_is_75_percent_and_limits_are_clamped(self):
        settings = AppSettings(cpu_count=8)

        self.assertEqual(settings.process_limits(), (3, 7, 6))
        self.assertEqual(settings.process_workers(), 6)
        self.assertEqual(settings.set_process_workers(100), 7)
        self.assertEqual(settings.set_process_workers(1), 3)
        self.assertEqual(settings.process_workers(), 3)

    def test_low_core_count_stays_valid(self):
        settings = AppSettings(cpu_count=4)
        self.assertEqual(settings.process_limits(), (3, 3, 3))
        self.assertEqual(settings.process_workers(), 3)

        single = AppSettings(cpu_count=1)
        self.assertEqual(single.process_limits(), (1, 1, 1))
        self.assertEqual(single.process_workers(), 1)

    def test_value_is_persisted_and_reloaded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config" / "app.json"
            settings = AppSettings(path, cpu_count=8)
            self.assertEqual(settings.set_process_workers(4), 4)

            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["values"]["process_workers"], 4)

            reloaded = AppSettings(path, cpu_count=8)
            self.assertEqual(reloaded.process_workers(), 4)

    def test_incompatible_version_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app.json"
            path.write_text(
                json.dumps({
                    "version": 999,
                    "values": {"process_workers": 1},
                }),
                encoding="utf-8",
            )
            settings = AppSettings(path, cpu_count=8)
            self.assertEqual(settings.process_workers(), 6)

    def test_last_patch_directory_is_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app.json"
            settings = AppSettings(path, cpu_count=8)
            self.assertEqual(settings.last_patch_dir(), "")
            self.assertEqual(
                settings.set_last_patch_dir(directory),
                directory,
            )
            reloaded = AppSettings(path, cpu_count=8)
            self.assertEqual(reloaded.last_patch_dir(), directory)


class AppSettingsDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qapp()

    def test_slider_uses_limits_and_current_value(self):
        settings = AppSettings(cpu_count=8)
        dialog = AppSettingsDialog(settings)
        self.addCleanup(dialog.deleteLater)

        self.assertEqual(dialog._slider.minimum(), 3)
        self.assertEqual(dialog._slider.maximum(), 7)
        self.assertEqual(dialog.workers(), 6)
        self.assertIn("6 из 8", dialog._value.text())

# -*- coding: utf-8 -*-
"""Portable-раскладка данных приложения."""

import tempfile
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401

from app.paths import application_root


class ApplicationRootTest(unittest.TestCase):
    def test_source_layout_uses_project_root(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "ACE"
            src = root / "src"
            src.mkdir(parents=True)

            self.assertEqual(application_root(src), root.resolve())


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Общие помощники тестов."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.paths import PathsAdapter  # noqa: E402
from sdk.contracts.paths import AppPaths  # noqa: E402

TEST_PATHS = PathsAdapter(
    AppPaths(
        app_dir=ROOT,
        generated_dir=ROOT / "generated",
        projects_dir=ROOT / "projects",
    )
)

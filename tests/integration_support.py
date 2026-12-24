# -*- coding: utf-8 -*-
"""Общие фикстуры и запуск subprocess-сценариев интеграционных тестов.

Сценарии поднимают настоящее приложение через ``main.bootstrap`` в отдельном
процессе, чтобы не делить QApplication, загруженные модули и sys.excepthook
с остальными тестами.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
RUNNER = Path(__file__).resolve().parent / "app_integration_runner.py"

SYSTEM_LTX = """#include "game.ltx"
#include "extra.ltx"

[system]
version = 1
"""

GAME_LTX = """[game]
start = 1

[item_a]
cost = 100
name = item_a

[item_b]
cost = 200
weight = 2.0
"""

EXTRA_LTX = """[extra]
value = 10
flag = 0

[extra_second]
value = 20
"""


def write_standard_vfs(root: Path) -> Path:
    """Создать минимальный VFS с root system.ltx и двумя включаемыми файлами."""
    config_dir = Path(root) / "gamedata" / "configs"
    config_dir.mkdir(parents=True, exist_ok=True)
    _write(config_dir / "system.ltx", SYSTEM_LTX)
    _write(config_dir / "game.ltx", GAME_LTX)
    _write(config_dir / "extra.ltx", EXTRA_LTX)
    return config_dir


def _write(path: Path, text: str) -> None:
    path.write_bytes(text.replace("\n", "\r\n").encode("cp1251"))


def run_scenario(
    scenario: str,
    app_root: Path,
    config_dir: Path,
    *,
    extra_args=(),
    timeout: int = 120,
):
    """Запустить сценарий в отдельном процессе и вернуть (result, process)."""
    app_root = Path(app_root)
    result_path = app_root / ("%s-result.json" % scenario)
    command = [
        sys.executable,
        str(RUNNER),
        scenario,
        str(app_root),
        str(config_dir),
        str(result_path),
        *[str(arg) for arg in extra_args],
    ]
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["ACE_STRICT_UI_THREAD"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        str(ROOT) if not existing else str(ROOT) + os.pathsep + existing
    )
    process = subprocess.run(
        command,
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    result = None
    if result_path.is_file():
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = None
    return result, process

# -*- coding: utf-8 -*-
"""Единый Definition of Done ACE.

Запуск::

    python -m tools.verify
    python -m tools.verify --arch-only

Полный прогон: arch-ratchet, pytest, compileall, git diff --check.
Печатает ``ARCH OK`` только если все шаги зелёные.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]


def run_step(name, command) -> bool:
    print("==> %s" % name)
    print("    " + " ".join(command))
    result = subprocess.run(command, cwd=str(ROOT))
    if result.returncode != 0:
        print("FAIL: %s" % name)
        return False
    print("OK: %s" % name)
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.verify",
        description="Definition of Done ACE.",
    )
    parser.add_argument(
        "--arch-only",
        action="store_true",
        help="без pytest: только arch, compileall и diff --check",
    )
    parser.add_argument(
        "--no-arch",
        action="store_true",
        help="без arch-ratchet (для отладки самого verify)",
    )
    args = parser.parse_args(argv)

    steps = []
    if not args.no_arch:
        steps.append(
            (
                "architecture ratchet",
                [sys.executable, "-m", "tools.arch", "check"],
            )
        )
    if not args.arch_only:
        steps.append(("pytest", [sys.executable, "-m", "pytest", "-q"]))
    steps.extend(
        [
            (
                "compileall",
                [sys.executable, "-m", "compileall", "-q", "src"],
            ),
            ("git diff --check", ["git", "diff", "--check"]),
        ]
    )

    failed = []
    for name, command in steps:
        if not run_step(name, command):
            failed.append(name)

    if failed:
        print()
        print("VERIFY FAILED: %s" % ", ".join(failed))
        return 1
    print()
    print("ARCH OK: архитектура, тесты и рабочее дерево чистые")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

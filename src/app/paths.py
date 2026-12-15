# -*- coding: utf-8 -*-
"""Адаптер ``ctx.paths``: пути приложения + каноническая идентичность.

SDK не может импортировать ``core``, поэтому реализация ``key``/``same``
живёт в порту ``core.api.paths``, а модули получают готовый адаптер.
"""

from __future__ import annotations

import sys
from pathlib import Path

from core.api.paths import path_key, same_path
from sdk.contracts.paths import AppPaths

UPSTREAM_GAME_DIR = Path("Anomaly 1.5.3 up") / "gamedata"
MO2_GAMEDATA_DIR = Path("gamedata")


def application_root(app_dir) -> Path:
    """Каталог portable-приложения, рядом с которым лежат данные.

    В исходной раскладке код лежит в ``<root>/src``, поэтому данные
    должны быть в ``<root>``. В замороженной сборке — рядом с exe.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    app_dir = Path(app_dir).resolve()
    if app_dir.name.lower() == "src":
        return app_dir.parent
    return app_dir


def config_dir_candidates(app_dir) -> list:
    """Каталоги, где может лежать игровая VFS с ``system.ltx``."""
    app_dir = Path(app_dir).resolve()
    cwd = Path.cwd()
    app_root = application_root(app_dir)

    candidates = [
        cwd / MO2_GAMEDATA_DIR,
        cwd,
        app_root / MO2_GAMEDATA_DIR,
        app_root,
        app_root.parent / UPSTREAM_GAME_DIR,
        app_root.parent / UPSTREAM_GAME_DIR.parent,
        app_dir,
        app_dir.parent,
        app_dir.parent.parent,
    ]

    for base in (cwd, app_root, app_root.parent):
        if base == base.parent:
            continue
        try:
            entries = list(base.iterdir())
        except OSError:
            continue
        for child in entries:
            try:
                if (
                    child.is_dir()
                    and (child / "gamedata" / "configs" / "system.ltx").is_file()
                ):
                    candidates.append(child)
            except OSError:
                continue

    result = []
    seen = set()
    for candidate in candidates:
        key = path_key(candidate)
        if key in seen:
            continue
        seen.add(key)
        result.append(candidate)
    return result


class PathsAdapter:
    """Неизменяемые пути приложения и единая идентичность путей."""

    def __init__(self, app_paths: AppPaths):
        self.app_dir = Path(app_paths.app_dir)
        self.generated_dir = Path(app_paths.generated_dir)
        self.projects_dir = Path(app_paths.projects_dir)

    def key(self, path) -> str:
        return path_key(path)

    def same(self, left, right) -> bool:
        return same_path(left, right)

# -*- coding: utf-8 -*-
"""Хранилище проекта: ``project.json``, схема и строгая проверка версии.

Поддерживается только текущая схема проекта. Старые и более новые версии
не читаются и не мигрируются: пользовательские данные не переписываются
молча. Запись ``project.json`` атомарная.

Модуль не знает про Qt, UI и сценарии предпросмотра.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Dict

from app.json_io import write_json_atomic

from .models import Project, ProjectError

log = logging.getLogger(__name__)

# Раскладка каталога проекта. Единственный источник имён: сервис и
# хранилище используют эти константы, а не собственные литералы.
META_NAME = "project.json"
DRAFTS_DIR = "drafts"
RESOLVED_DIR = "resolved"
ASSETS_DIR = "assets"
TABS_NAME = "tabs.json"

PROJECT_SCHEMA_VERSION = 3

# Поля, без которых проект нельзя построить.
_META_REQUIRED_TEXT_FIELDS = ("id", "name", "save_mode", "xml_patch_mode")
_META_NON_EMPTY_FIELDS = ("id", "name")


class ProjectRepository:
    """Чтение/запись ``project.json`` текущей схемы."""

    def __init__(self):
        # ``project.json`` пишет только репозиторий: черновики живут
        # отдельно и сериализуются своими замками.
        self._write_lock = threading.RLock()

    # -------------------------------------------------- чтение
    def read_meta(self, project_dir) -> Dict[str, Any]:
        """Прочитать ``project.json`` как есть, без преобразований."""
        project_dir = Path(project_dir)
        path = project_dir / META_NAME
        if not path.is_file():
            raise ProjectError("Проект не найден: %s" % project_dir.name)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ProjectError("Не удалось прочитать проект: %s" % exc)
        if not isinstance(data, dict):
            raise ProjectError(
                "Не удалось прочитать проект: ожидался объект JSON"
            )
        return data

    @staticmethod
    def schema_version(meta) -> int:
        """Вернуть версию схемы проекта или ошибку для повреждённых данных."""
        if not isinstance(meta, dict) or "schema_version" not in meta:
            raise ProjectError(
                "Проект повреждён: отсутствует schema_version"
            )
        try:
            return int(meta["schema_version"])
        except (TypeError, ValueError) as exc:
            raise ProjectError(
                "Проект повреждён: некорректная schema_version"
            ) from exc

    @classmethod
    def validate_meta(cls, meta) -> None:
        """Проверить обязательные поля и версию схемы до сборки проекта.

        Повреждённый или чужой проект должен давать понятный
        ``ProjectError`` и не перезаписываться.
        """
        if not isinstance(meta, dict):
            raise ProjectError("Проект повреждён: ожидался объект JSON")
        cls.ensure_current(None, meta)
        for field in _META_REQUIRED_TEXT_FIELDS:
            if field not in meta:
                raise ProjectError("Проект повреждён: нет поля %s" % field)
            value = meta[field]
            if not isinstance(value, str):
                raise ProjectError(
                    "Проект повреждён: поле %s должно быть строкой" % field
                )
            if field in _META_NON_EMPTY_FIELDS and not value.strip():
                raise ProjectError(
                    "Проект повреждён: поле %s не может быть пустым" % field
                )

    # -------------------------------------------------- запись
    def write_meta(self, project: Project) -> None:
        """Записать ``project.json`` текущей схемы."""
        data = {
            "schema_version": PROJECT_SCHEMA_VERSION,
            "id": project.id,
            "name": project.name,
            "created_at": project.created_at,
            "modules": list(project.modules),
            "save_mode": project.save_mode,
            "xml_patch_mode": project.xml_patch_mode,
            "module_settings": dict(project.module_settings),
        }
        project.root_dir.mkdir(parents=True, exist_ok=True)
        with self._write_lock:
            write_json_atomic(project.root_dir / META_NAME, data)

    # -------------------------------------------------- проверка схемы
    @staticmethod
    def ensure_current(project_dir, meta) -> Dict[str, Any]:
        """Убедиться, что метаданные имеют поддерживаемую схему.

        Миграций нет: устаревшие и будущие схемы отклоняются без записи.
        ``project_dir`` оставлен в сигнатуре для единообразия вызовов.
        """
        version = ProjectRepository.schema_version(meta)
        if version > PROJECT_SCHEMA_VERSION:
            raise ProjectError(
                "Проект создан более новой версией ACE (схема %s); "
                "обновите приложение" % version
            )
        if version != PROJECT_SCHEMA_VERSION:
            raise ProjectError(
                "Проект создан устаревшей версией ACE (схема %s); "
                "поддерживается только схема %s"
                % (version, PROJECT_SCHEMA_VERSION)
            )
        return meta


__all__ = [
    "ASSETS_DIR",
    "DRAFTS_DIR",
    "META_NAME",
    "PROJECT_SCHEMA_VERSION",
    "ProjectRepository",
    "RESOLVED_DIR",
    "TABS_NAME",
]

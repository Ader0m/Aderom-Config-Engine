# -*- coding: utf-8 -*-
"""Пользовательские настройки приложения.

Файл версионирован: несовместимая версия игнорируется целиком, значения
берутся по умолчанию. Это не кэш и не данные проекта: повреждённый файл
не должен мешать запуску.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

log = logging.getLogger(__name__)

SETTINGS_VERSION = 1

DEFAULT_PROCESS_PERCENT = 75
MAX_PROCESS_PERCENT = 90
MIN_PROCESS_WORKERS = 3


class AppSettings:
    """Настройки приложения, сохраняемые в ``config/app.json``."""

    def __init__(self, path=None, cpu_count=None):
        self._path = Path(path) if path is not None else None
        self._cpu_count = max(1, int(cpu_count or os.cpu_count() or 1))
        self._lock = threading.RLock()
        self._values = {}
        self._load()

    # -------------------------------------------------- файл
    def _load(self):
        if self._path is None or not self._path.is_file():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning(
                "Не удалось прочитать настройки приложения %s: %s",
                self._path,
                exc,
            )
            return
        if not isinstance(data, dict):
            return
        try:
            version = int(data.get("version") or 0)
        except (TypeError, ValueError):
            version = 0
        if version != SETTINGS_VERSION:
            log.warning(
                "Настройки приложения %s имеют несовместимую версию %s "
                "(ожидалось %s); файл игнорируется",
                self._path,
                version,
                SETTINGS_VERSION,
            )
            return
        with self._lock:
            self._values = dict(data.get("values") or {})

    def _save(self):
        if self._path is None:
            return
        try:
            with self._lock:
                payload = json.dumps(
                    {
                        "version": SETTINGS_VERSION,
                        "values": dict(self._values),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                self._path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self._path.with_suffix(
                    self._path.suffix + ".tmp"
                )
                temporary.write_text(payload, encoding="utf-8")
                os.replace(str(temporary), str(self._path))
        except Exception as exc:
            log.warning(
                "Не удалось сохранить настройки приложения %s: %s",
                self._path,
                exc,
            )

    # -------------------------------------------------- процессы
    def cpu_count(self) -> int:
        return self._cpu_count

    def process_limits(self):
        """Допустимый диапазон и значение по умолчанию для числа процессов.

        Верхняя граница — 90% логических процессоров, но не меньше одного.
        Минимум — 3 процесса, если столько вообще доступно. По умолчанию
        75% процессоров, но не больше верхней границы.
        """
        cpu = self._cpu_count
        maximum = max(1, (cpu * MAX_PROCESS_PERCENT) // 100)
        minimum = min(MIN_PROCESS_WORKERS, maximum)
        default = max(1, (cpu * DEFAULT_PROCESS_PERCENT) // 100)
        default = max(minimum, min(maximum, default))
        return minimum, maximum, default

    def process_workers(self) -> int:
        minimum, maximum, default = self.process_limits()
        with self._lock:
            raw = self._values.get("process_workers")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = default
        return max(minimum, min(maximum, value))

    def set_process_workers(self, workers) -> int:
        minimum, maximum, default = self.process_limits()
        try:
            value = int(workers)
        except (TypeError, ValueError):
            value = default
        value = max(minimum, min(maximum, value))
        with self._lock:
            self._values["process_workers"] = value
        self._save()
        return value

    # -------------------------------------------------- патч-мод
    def last_patch_dir(self) -> str:
        """Последний каталог, куда записывали патч-мод."""
        with self._lock:
            value = self._values.get("last_patch_dir")
        return str(value or "")

    def set_last_patch_dir(self, directory) -> str:
        value = str(directory or "").strip()
        with self._lock:
            if value:
                self._values["last_patch_dir"] = value
            else:
                self._values.pop("last_patch_dir", None)
        self._save()
        return value

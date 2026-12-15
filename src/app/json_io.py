# -*- coding: utf-8 -*-
"""Единая атомарная запись JSON-файлов приложения.

Временный файл получает уникальное имя ``<name>.tmp.<pid>.<tid>``,
поэтому параллельные записи из разных потоков и процессов не
перетирают черновики друг друга. При любой ошибке временный файл
удаляется, а целевой файл остаётся прежним до атомарного ``os.replace``.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path


def write_json_atomic(target, data, *, indent=None) -> None:
    """Записать JSON через временный файл и ``os.replace``.

    ``json.dump`` пишет потоком: одна огромная строка ``json.dumps`` на
    60 МБ держит GIL C-энкодера и не даёт UI-потоку выполнять heartbeat
    (watchdog показывает блокировку в ``app.exec_``). Формат байтов JSON
    не меняется.
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(
        "%s.tmp.%d.%d"
        % (target.name, os.getpid(), threading.get_ident())
    )
    try:
        with tmp.open("w", encoding="utf-8", newline="") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=indent)
        os.replace(str(tmp), str(target))
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


__all__ = ["write_json_atomic"]

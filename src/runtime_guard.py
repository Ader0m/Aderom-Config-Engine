# -*- coding: utf-8 -*-
"""Защита от тяжёлых операций в UI-потоке.

Тяжёлые функции помечаются ``@heavy_operation(...)``. Платформа
регистрирует проверку «текущий поток — UI» в composition root; модуль
не импортирует Qt. В strict-режиме вызов из UI-потока сразу бросает
``HeavyOperationOnUiThread``, иначе пишется предупреждение.

Это нейтральная реализация для core/app/sdk; публичный SDK-фасад —
``sdk.contracts.heavy``.
"""

from __future__ import annotations

import functools
import logging
from typing import Callable, Optional

log = logging.getLogger(__name__)

_UI_THREAD_CHECKER: Optional[Callable[[], bool]] = None
_STRICT = False


class HeavyOperationOnUiThread(RuntimeError):
    """Тяжёлая операция вызвана из UI-потока."""


def configure_heavy_guard(
    checker: Optional[Callable[[], bool]],
    *,
    strict: bool = False,
) -> None:
    """Зарегистрировать проверку UI-потока.

    ``checker`` возвращает ``True``, если текущий поток — UI-поток.
    ``None`` отключает проверку (тесты без Qt/standalone-хосты).
    """
    global _UI_THREAD_CHECKER, _STRICT
    _UI_THREAD_CHECKER = checker
    _STRICT = bool(strict)


def _is_ui_thread() -> bool:
    checker = _UI_THREAD_CHECKER
    if checker is None:
        return False
    try:
        return bool(checker())
    except Exception:
        log.exception("Не удалось определить UI-поток")
        return False


def assert_heavy_background(operation: str) -> None:
    """Проверить, что тяжёлая операция не выполняется в UI-потоке."""
    if not _is_ui_thread():
        return
    message = (
        "Тяжёлая операция '%s' вызвана из UI-потока; "
        "перенесите её в TaskService/ProcessExecutor"
        % operation
    )
    if _STRICT:
        raise HeavyOperationOnUiThread(message)
    log.warning(message)


def heavy_operation(name: Optional[str] = None):
    """Пометить функцию как тяжёлую и запретить вызов из UI-потока."""

    def decorate(function):
        operation = str(name or function.__qualname__)

        @functools.wraps(function)
        def wrapper(*args, **kwargs):
            assert_heavy_background(operation)
            return function(*args, **kwargs)

        return wrapper

    return decorate


__all__ = [
    "HeavyOperationOnUiThread",
    "assert_heavy_background",
    "configure_heavy_guard",
    "heavy_operation",
]

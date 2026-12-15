# -*- coding: utf-8 -*-
"""SDK-фасад защиты от тяжёлых операций в UI-потоке.

Реализация живёт в нейтральном ``runtime_guard``; этот модуль только
реэкспортирует публичный контракт для SDK и модулей. Модули могут
импортировать ``sdk.contracts.heavy``, но не ``runtime_guard`` напрямую.
"""

from __future__ import annotations

from runtime_guard import (
    HeavyOperationOnUiThread,
    assert_heavy_background,
    configure_heavy_guard,
    heavy_operation,
)

__all__ = [
    "HeavyOperationOnUiThread",
    "assert_heavy_background",
    "configure_heavy_guard",
    "heavy_operation",
]

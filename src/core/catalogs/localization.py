# -*- coding: utf-8 -*-
"""Индекс ключей локализации для подсказок.

Сортированный снимок строится поверх :class:`LocalizationService`: сам
сервис отвечает за include, языки и overlay, а индекс — только за
быстрый prefix-поиск.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import Dict, Mapping, Tuple

from core.cache.service import CacheService

CATALOG_VERSION = "1"
LOCALIZATION_CATALOG_NAMESPACE = "catalog.localization"


@dataclass(frozen=True)
class LocalizationSet:
    keys: Tuple[str, ...]
    lower_keys: Tuple[str, ...]
    by_lower: Mapping[str, str]
    strings: Mapping[str, str]
    entries: Mapping[str, object]
    signature: str = ""

    def text(self, key) -> str:
        return index_text(self, key)

    def entry(self, key):
        return index_entry(self, key)

    def prefix(self, prefix, limit=100) -> Tuple[str, ...]:
        return index_prefix(self, prefix, limit)

    def __len__(self):
        return len(self.keys)


def index_text(index, key) -> str:
    """Текст записи индекса по точному ключу."""
    strings = getattr(index, "strings", None) or {}
    value = strings.get(str(key or ""), "")
    return "" if value is None else str(value)


def index_entry(index, key):
    """Объявление записи индекса по точному ключу."""
    entries = getattr(index, "entries", None) or {}
    return entries.get(str(key or ""))


def index_prefix(index, prefix, limit=100) -> Tuple[str, ...]:
    """Выдать ключи индекса по префиксу (с fallback без регистра)."""
    keys = tuple(getattr(index, "keys", ()) or ())
    lower_keys = tuple(getattr(index, "lower_keys", ()) or ())
    by_lower = getattr(index, "by_lower", None) or {}
    prefix = str(prefix or "")
    limit = int(limit)
    if limit <= 0:
        return ()

    result = []
    seen = set()
    if prefix:
        start = bisect.bisect_left(keys, prefix)
        for position in range(start, len(keys)):
            key = keys[position]
            if not key.startswith(prefix):
                break
            result.append(key)
            seen.add(key)
            if len(result) >= limit:
                return tuple(result)
    else:
        for key in keys[:limit]:
            result.append(key)
            seen.add(key)
        return tuple(result)

    # Fallback без учёта регистра: ключи X-Ray обычно в нижнем
    # регистре, но пользователь может набрать иначе.
    lowered = prefix.lower()
    start = bisect.bisect_left(lower_keys, lowered)
    for position in range(start, len(lower_keys)):
        low = lower_keys[position]
        if not low.startswith(lowered):
            break
        key = by_lower.get(low)
        if key is None or key in seen:
            continue
        result.append(key)
        seen.add(key)
        if len(result) >= limit:
            break
    return tuple(result)


EMPTY_LOCALIZATION = LocalizationSet(
    keys=(),
    lower_keys=(),
    by_lower={},
    strings={},
    entries={},
)


class LocalizationIndex:
    """Строит ``LocalizationSet`` из таблицы ``LocalizationService``."""

    def __init__(self, cache_service=None):
        self._cache_service = cache_service or CacheService()

    def build(self, table, signature="") -> LocalizationSet:
        if table is None:
            return EMPTY_LOCALIZATION
        strings = dict(getattr(table, "strings", {}) or {})
        entries = dict(getattr(table, "entries", {}) or {})
        table_signature = str(
            signature or getattr(table, "signature", "") or ""
        )
        key = (
            CATALOG_VERSION,
            table_signature,
            len(strings),
        )

        def compute():
            keys = tuple(sorted(str(key_name) for key_name in strings))
            by_lower = {}
            for key_name in keys:
                by_lower.setdefault(key_name.lower(), key_name)
            lower_keys = tuple(sorted(by_lower))
            return LocalizationSet(
                keys=keys,
                lower_keys=lower_keys,
                by_lower=by_lower,
                strings=strings,
                entries=entries,
                signature=str(key),
            )

        return self._cache_service.get_or_compute(
            LOCALIZATION_CATALOG_NAMESPACE,
            key,
            compute,
            snapshot_id=table_signature,
        )

    def clear(self):
        self._cache_service.clear_namespace(
            LOCALIZATION_CATALOG_NAMESPACE
        )

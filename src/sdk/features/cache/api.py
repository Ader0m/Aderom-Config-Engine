# -*- coding: utf-8 -*-
"""Контракт ``ctx.cache``: namespace-кэш поверх CacheService."""

from __future__ import annotations

from typing import Callable, Optional, Protocol

from sdk.features.cache.models import CacheDeps


class CacheApi(Protocol):
    """Публичный фасад кэша для модулей.

    Бэкенды (память/диск, LRU, лимиты) создаёт и держит платформа через
    ``CacheService``. Модуль выбирает namespace и профиль хранения,
    задаёт логический ключ, версию правил и объявляет зависимости;
    отпечатки файлов, поддерева include/DLTX и overlay вычисляет
    платформа. ``ObjectCache`` и регистрация бэкендов модулю недоступны.
    """

    def configure_namespace(
        self,
        namespace: str,
        *,
        storage: str = "memory",
        max_entries: Optional[int] = None,
        max_bytes: Optional[int] = None,
        max_disk_bytes: Optional[int] = None,
        size_fn: Optional[Callable[[object], int]] = None,
    ) -> bool:
        """Зарегистрировать namespace с политикой хранения.

        ``storage`` — ``"memory"`` или ``"disk"``. Дисковый каталог и
        backend создаёт платформа; повторная регистрация того же
        namespace идемпотентна и не заменяет существующий backend.
        Возвращает ``True``, если backend создан этим вызовом.
        """

    def fingerprint(
        self,
        *,
        version: str = "",
        key=(),
        deps: Optional[CacheDeps] = None,
    ) -> str:
        """Непрозрачный отпечаток версии, логического ключа и зависимостей.

        Зависимости (файлы, поддерево леса, overlay, значения) вычисляет
        платформа; модуль не читает метки файлов и не строит собственных
        подписей/SHA1-ключей.
        """

    def get(
        self,
        namespace: str,
        key,
        *,
        version: str = "",
        deps: Optional[CacheDeps] = None,
    ):
        """Вернуть значение или ``None``; чужие отпечатки не читаются."""

    def set(
        self,
        namespace: str,
        key,
        value,
        *,
        version: str = "",
        deps: Optional[CacheDeps] = None,
    ) -> None:
        """Сохранить значение в namespace для отпечатка версии/зависимостей."""

    def get_or_compute(
        self,
        namespace: str,
        key,
        compute: Callable[[], object],
        *,
        version: str = "",
        deps: Optional[CacheDeps] = None,
        cacheable: Optional[Callable[[object], bool]] = None,
    ):
        """Вернуть значение или вычислить его ровно один раз.

        Single-flight, вычисление отпечатка и запись результата
        принадлежат ``CacheService``; ``cacheable(value) -> False``
        возвращает результат без записи.
        """

    def clear_namespace(self, namespace: str) -> None:
        """Очистить память namespace, не затрагивая другие namespace'ы."""


__all__ = ["CacheApi"]

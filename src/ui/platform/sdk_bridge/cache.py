# -*- coding: utf-8 -*-
"""CacheApiAdapter: namespace-кэш модулей поверх CacheService."""

from __future__ import annotations

import threading
from pathlib import Path

from sdk.contracts.forest import unwrap_forest
from sdk.features.cache.models import CacheDeps

from .common import _SDK_API_MARKER


class CacheApiAdapter:
    """Реализация :class:`sdk.features.cache.CacheApi`."""

    _sdk_api_kind = "cache"

    def __init__(self, service, cache_root=None):
        self._service = service
        self._cache_root = Path(cache_root) if cache_root else None
        self._lock = threading.RLock()

    @classmethod
    def wrap(cls, service, cache_root=None):
        if getattr(service, _SDK_API_MARKER, None) == cls._sdk_api_kind:
            if cache_root is not None:
                service._cache_root = Path(cache_root)
            return service
        return cls(service, cache_root=cache_root)

    def _require_service(self):
        if self._service is None:
            raise RuntimeError("CacheService недоступен платформе")
        return self._service

    def _disk_root(self):
        if self._cache_root is not None:
            return self._cache_root
        resolved_dir = self._service.resolved_cache_dir
        if resolved_dir:
            return Path(resolved_dir).parent
        return None

    @staticmethod
    def _namespace_dir(namespace):
        text = str(namespace or "").strip()
        cleaned = "".join(
            char if char.isalnum() or char in "._-" else "_"
            for char in text
        )
        if not cleaned or cleaned in (".", ".."):
            raise ValueError("cache: некорректный namespace %r" % namespace)
        return cleaned

    @staticmethod
    def _deps_parts(deps):
        if deps is None:
            return (), None, None, None, ()
        if not isinstance(deps, CacheDeps):
            raise TypeError("cache: deps должен быть CacheDeps")
        return (
            tuple(deps.paths or ()),
            unwrap_forest(deps.forest),
            deps.subtree_root,
            deps.overlay,
            tuple(deps.values or ()),
        )

    def _snapshot(self, version, key, deps):
        paths, forest, subtree_root, overlay, values = self._deps_parts(deps)
        return self._require_service().fingerprint(
            version=version,
            key=key,
            paths=paths,
            forest=forest,
            subtree_root=subtree_root,
            overlay=overlay,
            values=values,
        )

    @staticmethod
    def _invalidation_deps(deps):
        if deps is None:
            return ()
        paths = list(deps.paths or ())
        if deps.subtree_root is not None:
            paths.append(deps.subtree_root)
        return tuple(paths)

    def configure_namespace(
        self,
        namespace,
        *,
        storage="memory",
        max_entries=None,
        max_bytes=None,
        max_disk_bytes=None,
        size_fn=None,
    ):
        service = self._require_service()
        storage = str(storage or "memory").lower()
        cache_dir = None
        if storage == "disk":
            root = self._disk_root()
            if root is None:
                raise RuntimeError(
                    "cache: дисковый каталог namespace недоступен платформе"
                )
            cache_dir = Path(root) / self._namespace_dir(namespace)
        with self._lock:
            return bool(
                service.configure_namespace(
                    str(namespace),
                    storage=storage,
                    cache_dir=cache_dir,
                    max_entries=max_entries,
                    max_bytes=max_bytes,
                    max_disk_bytes=max_disk_bytes,
                    size_fn=size_fn,
                )
            )

    def fingerprint(self, *, version="", key=(), deps=None):
        return self._snapshot(version, key, deps)

    def get(self, namespace, key, *, version="", deps=None):
        snapshot_id = self._snapshot(version, key, deps)
        return self._require_service().get(
            str(namespace),
            key,
            snapshot_id=snapshot_id,
        )

    def set(self, namespace, key, value, *, version="", deps=None):
        snapshot_id = self._snapshot(version, key, deps)
        self._require_service().set(
            str(namespace),
            key,
            value,
            deps=self._invalidation_deps(deps),
            snapshot_id=snapshot_id,
        )

    def get_or_compute(
        self,
        namespace,
        key,
        compute,
        *,
        version="",
        deps=None,
        cacheable=None,
    ):
        snapshot_id = self._snapshot(version, key, deps)
        return self._require_service().get_or_compute(
            str(namespace),
            key,
            compute,
            deps=self._invalidation_deps(deps),
            snapshot_id=snapshot_id,
            cacheable=cacheable,
        )

    def clear_namespace(self, namespace):
        self._require_service().clear_namespace(str(namespace))


__all__ = ["CacheApiAdapter"]

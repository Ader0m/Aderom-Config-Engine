# -*- coding: utf-8 -*-
"""LocalizationApiAdapter: строковые таблицы поверх DataServices."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from sdk.contracts.forest import unwrap_forest
from sdk.contracts.heavy import heavy_operation
from sdk.features.localization.api import LocalizationLookup
from sdk.features.localization.models import (
    LocalizationEntry,
    LocalizationSet,
    LocalizationTable,
)

from .common import _SDK_API_MARKER


def _to_entry(raw):
    if raw is None:
        return None
    path = getattr(raw, "path", None)
    return LocalizationEntry(
        key=str(getattr(raw, "key", "") or ""),
        text=str(getattr(raw, "text", "") or ""),
        path=Path(path) if path is not None else None,
        line=int(getattr(raw, "line", 0) or 0),
        raw_text=str(getattr(raw, "raw_text", "") or ""),
    )


def _to_table(raw):
    if raw is None:
        return LocalizationTable(language="")
    entries = {}
    for key, entry in (getattr(raw, "entries", {}) or {}).items():
        converted = _to_entry(entry)
        if converted is not None:
            entries[str(key)] = converted
    return LocalizationTable(
        language=str(getattr(raw, "language", "") or ""),
        configured_language=str(
            getattr(raw, "configured_language", "") or ""
        ),
        strings=dict(getattr(raw, "strings", {}) or {}),
        files=tuple(
            Path(path)
            for path in (getattr(raw, "files", ()) or ())
            if path is not None
        ),
        signature=str(getattr(raw, "signature", "") or ""),
        warnings=tuple(
            str(item) for item in (getattr(raw, "warnings", ()) or ())
        ),
        entries=entries,
    )


def _to_set(raw):
    if raw is None:
        return LocalizationSet()
    entries = {}
    for key, entry in (getattr(raw, "entries", {}) or {}).items():
        converted = _to_entry(entry)
        if converted is not None:
            entries[str(key)] = converted
    return LocalizationSet(
        keys=tuple(getattr(raw, "keys", ()) or ()),
        lower_keys=tuple(getattr(raw, "lower_keys", ()) or ()),
        by_lower=dict(getattr(raw, "by_lower", {}) or {}),
        strings=dict(getattr(raw, "strings", {}) or {}),
        entries=entries,
        signature=str(getattr(raw, "signature", "") or ""),
    )


class LocalizationApiAdapter:
    """Реализация :class:`sdk.features.localization.LocalizationApi`."""

    _sdk_api_kind = "localization"

    def __init__(self, service, index=None, ops=None):
        self._service = service
        self._index = index
        self._ops = ops

    @classmethod
    def wrap(cls, service, index=None, ops=None):
        if getattr(service, _SDK_API_MARKER, None) == cls._sdk_api_kind:
            if index is not None:
                service._index = index
            if ops is not None:
                service._ops = ops
            return service
        return cls(service, index=index, ops=ops)

    def _require_service(self):
        if self._service is None:
            raise RuntimeError("Сервис локализации недоступен платформе")
        return self._service

    def _require_index(self):
        if self._index is None:
            raise RuntimeError("Индекс локализации недоступен платформе")
        return self._index

    def _require_ops(self):
        if self._ops is None:
            raise RuntimeError("Операции локализации недоступны платформе")
        return self._ops

    def version(self):
        return int(self._require_ops().LOCALIZATION_VERSION)

    @heavy_operation("LocalizationApi.load")
    def load(
        self,
        forest=None,
        *,
        config_dir=None,
        log=None,
        overlay=None,
    ):
        raw = self._require_service().load(
            unwrap_forest(forest),
            config_dir=config_dir,
            log=log,
            overlay=overlay,
        )
        return _to_table(raw)

    @heavy_operation("LocalizationApi.signature")
    def signature(
        self,
        forest=None,
        *,
        config_dir=None,
        overlay=None,
    ):
        return str(
            self._require_service().signature(
                unwrap_forest(forest),
                config_dir=config_dir,
                overlay=overlay,
            )
            or ""
        )

    @heavy_operation("LocalizationApi.build_index")
    def build_index(self, table, signature=""):
        raw = self._require_index().build(table, signature=signature)
        return _to_set(raw)

    def lookup(self, table) -> LocalizationLookup:
        return self._require_ops().lookup_table(table)

    def index_text(self, index, key) -> str:
        return str(self._require_ops().index_text(index, key) or "")

    def index_entry(self, index, key) -> Optional[LocalizationEntry]:
        return self._require_ops().index_entry(index, key)

    def index_prefix(self, index, prefix, limit=100) -> tuple[str, ...]:
        return tuple(
            str(item)
            for item in (
                self._require_ops().index_prefix(
                    index,
                    prefix,
                    limit=limit,
                )
                or ()
            )
        )

    def edit_localization_text(self, text, key, value):
        return self._require_ops().edit_localization_text(
            text,
            key,
            value,
        )

    def append_localization_strings(
        self,
        text,
        entries,
        *,
        newline="\n",
        create_document=False,
        allow_fragment_append=False,
        multiline=False,
    ):
        return self._require_ops().append_localization_strings(
            text,
            entries,
            newline=newline,
            create_document=create_document,
            allow_fragment_append=allow_fragment_append,
            multiline=multiline,
        )

    def localization_string_ids(self, text):
        return tuple(
            str(item)
            for item in (
                self._require_ops().localization_string_ids(text) or ()
            )
        )


__all__ = ["LocalizationApiAdapter"]

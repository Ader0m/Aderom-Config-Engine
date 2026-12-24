# -*- coding: utf-8 -*-
"""Хранилище черновиков проекта: текстовые, resolved и бинарные.

Модуль отвечает за формат файлов черновиков, их имена, сериализацию и
атомарную запись. Он не знает про активный проект, overlay, предпросмотр
и Qt: этим владеет ``ProjectService``.

Формат расширяется аддитивно; чтение поддерживает только текущие
``format``/``version`` черновиков. Старые и неизвестные версии
пропускаются без преобразования и перезаписи.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sys
import threading
import time
import zlib
from array import array
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.api.documents import LineSource
from core.api.paths import path_key
from sdk.features.documents import ResolvedSection, ResolvedSectionValue

from app.documents import collapse_duplicated_text
from app.json_io import write_json_atomic

from .line_changes import (
    deserialize_change_map,
    serialize_change_map,
)
from .models import (
    ProjectAssetDraft,
    ProjectDraft,
    ProjectResolvedDraft,
    resolved_key,
)
from .text_delta import (
    TEXT_DELTA_VERSION,
    apply_line_edits,
    compute_line_edits,
    deserialize_line_edits,
    serialize_line_edits,
)
from .repository import (
    ASSETS_DIR,
    DRAFTS_DIR,
    RESOLVED_DIR,
)

log = logging.getLogger(__name__)

# Крупные тексты храним в JSON сжатыми: system.ltx — это десятки
# мегабайт, а plain JSON раздувает его и диск, и время автосохранения.
_TEXT_COMPRESSION_THRESHOLD = 16 * 1024

# Текстовые черновики хранятся как неизменяемая база + дельта строк.
# База пишется один раз в отдельный <key>.<sha>.base, поэтому обычное
# сохранение перезаписывает только маленький JSON с правками.
TEXT_DRAFT_FORMAT = "line-delta-v1"
TEXT_DRAFT_VERSION = 2

# resolved-черновик: уникальные LineSource + сжатый массив индексов на
# строку, zlib-сжатие крупных текстовых полей и provenance-секции.
RESOLVED_DRAFT_VERSION = 5
BASE_FILE_VERSION = 1
LINE_SOURCE_IDS_VERSION = 2

_ZLIB_BASE64 = "zlib+base64"


def _text_sha1(text) -> str:
    return hashlib.sha1(
        str(text or "").encode("utf-8", "replace")
    ).hexdigest()


def _draft_base_meta(draft):
    """Вернуть (original_text, sha1) с кэшем на объекте черновика."""
    original = str(draft.original_text or "")
    if getattr(draft, "_base_sha_ref", None) is original:
        cached = getattr(draft, "_base_sha_value", "")
        if cached:
            return original, cached
    digest = _text_sha1(original)
    setattr(draft, "_base_sha_ref", original)
    setattr(draft, "_base_sha_value", digest)
    return original, digest


def _base_filename(stem: str, digest: str) -> str:
    return "%s.%s.base" % (stem, str(digest)[:16])


def _read_base_text(folder, base_file, expected_sha="") -> str:
    """Прочитать неизменяемую базу черновика из каталога проекта."""
    name = str(base_file or "")
    if (
        not name
        or "/" in name
        or "\\" in name
        or name.startswith(".")
    ):
        raise ValueError("Некорректное имя базового файла черновика")
    base_path = Path(folder) / name
    data = json.loads(base_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Повреждённый базовый файл черновика")
    if int(data.get("version") or 0) != BASE_FILE_VERSION:
        raise ValueError("Неизвестная версия базового файла черновика")
    actual = str(data.get("sha1") or "")
    if expected_sha and actual and actual != str(expected_sha):
        raise ValueError("Базовый файл черновика не совпадает по sha1")
    return _read_text_field(data, "text")


def _pack_text(value) -> object:
    """Упаковать текст для JSON: маленькие строки остаются как есть."""
    text = str(value or "")
    raw = text.encode("utf-8", "replace")
    if len(raw) < _TEXT_COMPRESSION_THRESHOLD:
        return text
    return {
        "encoding": _ZLIB_BASE64,
        "data": base64.b64encode(zlib.compress(raw, 1)).decode("ascii"),
    }


def _unpack_text(value, default="") -> str:
    """Прочитать текстовое поле с поддержкой сжатого представления."""
    if isinstance(value, dict):
        if value.get("encoding") != _ZLIB_BASE64:
            return str(default or "")
        try:
            raw = zlib.decompress(
                base64.b64decode(value.get("data") or "")
            )
            return raw.decode("utf-8", "replace")
        except Exception:
            log.warning("Проект: повреждено сжатое текстовое поле")
            return str(default or "")
    if value is None:
        return str(default or "")
    return str(value)


def _read_text_field(data, key, default=""):
    """Прочитать текстовое поле с поддержкой сжатого представления."""
    if key not in data:
        return default
    return _unpack_text(data.get(key), default=default)


def _line_source_record(source) -> dict:
    path = getattr(source, "path", None)
    return {
        "kind": str(getattr(source, "kind", "") or ""),
        "display": str(getattr(source, "display", "") or ""),
        "path": str(path) if path is not None else "",
        "line": int(getattr(source, "line", 0) or 0),
        "open_raw": bool(getattr(source, "open_raw", False)),
    }


def _line_source_key(record):
    if record is None:
        return None
    return (
        str(record.get("kind") or ""),
        str(record.get("display") or ""),
        str(record.get("path") or ""),
        int(record.get("line") or 0),
        bool(record.get("open_raw")),
    )


def _line_source_from_record(record):
    if record is None:
        return None
    path = str(record.get("path") or "")
    return LineSource(
        kind=str(record.get("kind") or "none"),
        display=str(record.get("display") or ""),
        path=Path(path) if path else None,
        line=int(record.get("line") or 0),
        open_raw=bool(record.get("open_raw")),
    )


def _serialize_line_sources(line_sources) -> dict:
    """Уникальные источники + сжатый массив индексов на каждую строку.

    Старый формат писал по объекту на строку. Для system.ltx это
    миллион объектов и сотни мегабайт, хотя уникальных источников —
    порядка тысячи. Индекс 0 означает ``None``; источник с индексом
    ``n`` лежит в ``sources[n - 1]``.
    """
    records = []
    record_index = {}
    ids = array("I")

    for position, source in enumerate(line_sources or ()):
        if position % 8192 == 0:
            # Карта на миллион строк не должна надолго занимать GIL:
            # иначе watchdog и UI-события ждут окончания прохода.
            time.sleep(0)
        if source is None:
            ids.append(0)
            continue

        record = _line_source_record(source)
        key = _line_source_key(record)
        index = record_index.get(key)
        if index is None:
            records.append(record)
            index = len(records)
            record_index[key] = index
        ids.append(index)

    if sys.byteorder != "little":
        ids.byteswap()

    packed = zlib.compress(ids.tobytes(), 6)
    return {
        "version": LINE_SOURCE_IDS_VERSION,
        "sources": records,
        "ids": base64.b64encode(packed).decode("ascii"),
    }


def update_line_sources_payload(
    payload,
    old_sources,
    new_sources,
    action,
    index,
) -> Optional[dict]:
    """Обновить готовую карту при вставке/удалении одной строки.

    Возвращает ``None``, если карта другого формата или изменение не
    является одиночной вставкой/удалением. Полная пересборка тогда
    остаётся страховочным путём.
    """
    if not isinstance(payload, dict):
        return None
    if payload.get("version") != LINE_SOURCE_IDS_VERSION:
        return None
    try:
        ids = array("I")
        ids.frombytes(
            zlib.decompress(
                base64.b64decode(payload.get("ids") or "")
            )
        )
    except Exception:
        return None

    old_sources = tuple(old_sources or ())
    new_sources = tuple(new_sources or ())
    if len(ids) != len(old_sources):
        return None

    try:
        index = int(index)
    except (TypeError, ValueError):
        return None

    sources = list(payload.get("sources") or ())
    if action == "insert":
        if len(new_sources) != len(old_sources) + 1:
            return None
        if index < 0 or index >= len(new_sources):
            return None
        source = new_sources[index]
        if source is None:
            source_id = 0
        else:
            record = _line_source_record(source)
            key = _line_source_key(record)
            source_id = 0
            for record_index, existing in enumerate(sources, 1):
                if _line_source_key(existing) == key:
                    source_id = record_index
                    break
            if source_id == 0:
                sources.append(record)
                source_id = len(sources)
        ids.insert(index, source_id)
    elif action == "delete":
        if len(new_sources) != len(old_sources) - 1:
            return None
        if index < 0 or index >= len(ids):
            return None
        del ids[index]
    else:
        return None

    if sys.byteorder != "little":
        ids.byteswap()
    packed = zlib.compress(ids.tobytes(), 1)
    return {
        "version": LINE_SOURCE_IDS_VERSION,
        "sources": sources,
        "ids": base64.b64encode(packed).decode("ascii"),
    }


def _deserialize_line_sources(values) -> tuple:
    """Прочитать компактный формат ``line_sources`` текущей версии."""
    if (
        not isinstance(values, dict)
        or values.get("version") != LINE_SOURCE_IDS_VERSION
    ):
        raise ValueError("Неподдерживаемый формат line_sources")
    return _deserialize_line_sources_v2(values)


def _deserialize_line_sources_v2(values) -> tuple:
    records = values.get("sources") or ()
    parsed = tuple(
        _line_source_from_record(record)
        for record in records
        if isinstance(record, dict)
    )

    try:
        packed = base64.b64decode(values.get("ids") or "")
        ids = array("I")
        ids.frombytes(zlib.decompress(packed))
        if sys.byteorder != "little":
            ids.byteswap()
    except Exception:
        return ()

    return tuple(
        0 < index <= len(parsed) and parsed[index - 1] or None
        for index in ids
    )


def _serialize_resolved_sections(sections) -> list:
    """Детерминированно представить provenance-секции для JSON."""
    result = []
    for section in tuple(sections or ()):
        values = []
        for value in tuple(section.values or ()):
            raw = value.value
            values.append(
                {
                    "key": str(value.key),
                    "value": "" if raw is None else str(raw),
                    "source_section": str(value.source_section or ""),
                    "parent": str(value.parent or ""),
                    "chain": [
                        str(item) for item in tuple(value.chain or ())
                    ],
                }
            )
        result.append(
            {
                "name": str(section.name),
                "parents": [
                    str(parent)
                    for parent in tuple(section.parents or ())
                ],
                "values": values,
            }
        )
    return result


def _deserialize_resolved_sections(raw) -> tuple:
    """Восстановить SDK-секции provenance из текущего JSON-формата."""
    if not isinstance(raw, list):
        raise ValueError("Некорректные секции resolved-черновика")
    result = []
    for section in raw:
        if not isinstance(section, dict):
            raise ValueError("Некорректная секция resolved-черновика")
        name = str(section.get("name") or "")
        if not name:
            raise ValueError("Секция resolved-черновика без имени")
        parents_raw = section.get("parents", ())
        if not isinstance(parents_raw, list):
            raise ValueError("Некорректные родители секции черновика")
        values_raw = section.get("values", ())
        if not isinstance(values_raw, list):
            raise ValueError("Некорректные значения секции черновика")
        values = []
        for value in values_raw:
            if not isinstance(value, dict):
                raise ValueError(
                    "Некорректное значение секции resolved-черновика"
                )
            chain_raw = value.get("chain", ())
            if not isinstance(chain_raw, list):
                raise ValueError(
                    "Некорректная цепочка значения resolved-черновика"
                )
            values.append(
                ResolvedSectionValue(
                    key=str(value.get("key") or ""),
                    value=str(value.get("value") or ""),
                    source_section=str(value.get("source_section") or ""),
                    parent=str(value.get("parent") or ""),
                    chain=tuple(str(item) for item in chain_raw),
                )
            )
        result.append(
            ResolvedSection(
                name=name,
                parents=tuple(str(parent) for parent in parents_raw),
                values=tuple(values),
            )
        )
    return tuple(result)


def _unlink(path) -> None:
    """Удалить файл черновика, если он есть; ошибки не пробрасывать."""
    try:
        path = Path(path)
        if path.is_file():
            path.unlink()
    except OSError:
        pass


class DraftStore:
    """Файловое хранилище черновиков проекта."""

    def __init__(self, write_lock=None):
        # Один замок на все файлы проекта: его передаёт ProjectService,
        # чтобы автосохранение и фоновая запись не писали одновременно.
        self._write_lock = (
            write_lock if write_lock is not None else threading.RLock()
        )

    # -------------------------------------------------- текстовые
    @staticmethod
    def text_filename(path) -> str:
        digest = hashlib.sha1(
            path_key(path).encode("utf-8", "replace")
        ).hexdigest()
        return digest + ".json"

    def text_target(self, project_dir, path) -> Path:
        return Path(project_dir) / DRAFTS_DIR / self.text_filename(path)

    @staticmethod
    def _cached_line_sources_payload(draft):
        payload = getattr(draft, "_line_sources_payload", None)
        if (
            payload is not None
            and getattr(draft, "_line_sources_ref", None)
            is draft.line_sources
        ):
            return payload
        return None

    @staticmethod
    def _remember_line_sources_payload(draft, sources, payload) -> None:
        setattr(draft, "_line_sources_payload", payload)
        setattr(draft, "_line_sources_ref", sources)

    @staticmethod
    def _forget_line_sources_payload(draft) -> None:
        for name in ("_line_sources_payload", "_line_sources_ref"):
            try:
                delattr(draft, name)
            except AttributeError:
                pass

    @classmethod
    def update_line_sources(
        cls,
        draft: ProjectResolvedDraft,
        line_sources,
        sources_edit=None,
    ) -> bool:
        """Обновить line_sources черновика и его кэш сериализации.

        Инкрементальный ``sources_edit`` (одиночная вставка/удаление
        строки) применяется к уже сжатой карте, чтобы не пересобирать
        миллион источников в UI-потоке. При любом другом изменении кэш
        сбрасывается и карта будет пересобрана при сохранении.
        """
        normalized = tuple(line_sources)
        if normalized is draft.line_sources:
            return False
        payload = None
        if sources_edit is not None:
            cached = cls._cached_line_sources_payload(draft)
            if cached is not None:
                payload = update_line_sources_payload(
                    cached,
                    draft.line_sources,
                    normalized,
                    sources_edit[0],
                    sources_edit[1],
                )
        if payload is not None:
            cls._remember_line_sources_payload(
                draft,
                normalized,
                payload,
            )
        else:
            cls._forget_line_sources_payload(draft)
        draft.line_sources = normalized
        return True

    @classmethod
    def adopt_resolved_cache(cls, draft, snapshot) -> None:
        """Перенести кэш сериализации со снимка на живой черновик."""
        payload = getattr(snapshot, "_line_sources_payload", None)
        sources_ref = getattr(snapshot, "_line_sources_ref", None)
        if payload is not None and sources_ref is draft.line_sources:
            cls._remember_line_sources_payload(
                draft,
                draft.line_sources,
                payload,
            )
        packed = getattr(snapshot, "_packed_original", None)
        packed_ref = getattr(snapshot, "_packed_original_ref", None)
        if packed is not None and packed_ref is draft.original_text:
            setattr(draft, "_packed_original", packed)
            setattr(draft, "_packed_original_ref", packed_ref)

    @staticmethod
    def apply_change_map(payload, change_ranges, revision) -> Dict[str, object]:
        """Записать карту изменений в payload черновика.

        Единственный владелец сериализации ``change_map``: вызывающий
        передаёт только диапазоны и ревизию.
        """
        result = dict(payload)
        revision = int(revision)
        result["revision"] = revision
        change_map = serialize_change_map(change_ranges, revision)
        if change_map is not None:
            result["change_map"] = change_map
        else:
            result.pop("change_map", None)
        return result

    @classmethod
    def build_text_payload(
        cls,
        draft: ProjectDraft,
        saved_text=None,
        saved_at=None,
        change_ranges=None,
        revision=None,
    ) -> Dict[str, object]:
        current = str(draft.current_text or "")
        original, digest = _draft_base_meta(draft)
        saved = current if saved_text is None else str(saved_text)
        effective_revision = int(
            draft.revision if revision is None else revision
        )
        effective_ranges = (
            draft.change_ranges
            if change_ranges is None
            else change_ranges
        )
        stem = cls.text_filename(draft.path)[:-5]
        payload = {
            "format": TEXT_DRAFT_FORMAT,
            "version": TEXT_DRAFT_VERSION,
            "path": str(draft.path),
            "base_file": _base_filename(stem, digest),
            "base_sha1": digest,
            "delta": serialize_line_edits(
                compute_line_edits(original, current)
            ),
            "is_new": bool(draft.is_new),
            "revision": effective_revision,
            "updated_at": draft.updated_at,
            "saved_at": (
                draft.saved_at if saved_at is None else float(saved_at)
            ),
            # Служебное поле: write_payload атомарно кладёт базу в
            # отдельный файл и удаляет его из JSON дельты.
            "_base_text": original,
        }
        if saved != current:
            payload["saved_delta"] = serialize_line_edits(
                compute_line_edits(original, saved)
            )
        return cls.apply_change_map(
            payload,
            effective_ranges,
            effective_revision,
        )

    def read_text_drafts(self, project_dir) -> List[ProjectDraft]:
        folder = Path(project_dir) / DRAFTS_DIR
        if not folder.is_dir():
            return []
        result = []
        for draft_path in sorted(folder.glob("*.json")):
            draft = self._read_text_draft(draft_path)
            if draft is not None:
                result.append(draft)
        return result

    def delete_target(self, target) -> None:
        target = Path(target)
        _unlink(target)
        # Удаляем базовые файлы этого черновика (имя содержит stem цели).
        try:
            for base_path in target.parent.glob(
                target.stem + ".*.base"
            ):
                _unlink(base_path)
        except OSError:
            pass

    def delete_text(self, project_dir, path) -> None:
        self.delete_target(self.text_target(project_dir, path))

    @staticmethod
    def _read_text_draft(draft_path: Path) -> Optional[ProjectDraft]:
        try:
            data = json.loads(draft_path.read_text(encoding="utf-8"))
            if data.get("format") != TEXT_DRAFT_FORMAT:
                raise ValueError("Неподдерживаемый формат черновика")
            if int(data.get("version") or 0) != TEXT_DRAFT_VERSION:
                raise ValueError("Неподдерживаемая версия черновика")
            path = Path(data["path"])
            revision = int(data.get("revision") or 0)
            original = _read_base_text(
                draft_path.parent,
                data.get("base_file"),
                data.get("base_sha1"),
            )
            edits = deserialize_line_edits(data.get("delta"))
            current = apply_line_edits(original, edits)
            if "saved_delta" in data:
                saved = apply_line_edits(
                    original,
                    deserialize_line_edits(data.get("saved_delta")),
                )
            else:
                saved = current
            return ProjectDraft(
                path=path,
                original_text=original,
                current_text=current,
                saved_text=saved,
                is_new=bool(data["is_new"]),
                revision=revision,
                updated_at=float(data.get("updated_at") or 0.0),
                saved_at=float(data.get("saved_at") or 0.0),
                change_ranges=deserialize_change_map(
                    data.get("change_map"),
                    revision,
                ),
            )
        except Exception as exc:
            log.warning(
                "Проект: не удалось прочитать черновик %s: %s",
                draft_path,
                exc,
            )
            return None

    # -------------------------------------------------- бинарные
    @staticmethod
    def asset_filename(path) -> str:
        digest = hashlib.sha1(
            path_key(path).encode("utf-8", "replace")
        ).hexdigest()
        return digest + ".json"

    def asset_target(self, project_dir, path) -> Path:
        return Path(project_dir) / ASSETS_DIR / self.asset_filename(path)

    @staticmethod
    def build_asset_payload(
        draft: ProjectAssetDraft,
        saved_bytes=None,
        saved_at=None,
    ) -> Dict[str, object]:
        saved = (
            draft.saved_bytes if saved_bytes is None else bytes(saved_bytes)
        )
        data = {
            "path": str(draft.path),
            "original_sha1": draft.original_sha1,
            "current_b64": base64.b64encode(draft.current_bytes).decode(
                "ascii"
            ),
            "is_new": bool(draft.is_new),
            "revision": int(draft.revision),
            "updated_at": draft.updated_at,
            "saved_at": (
                draft.saved_at if saved_at is None else float(saved_at)
            ),
        }
        # saved == current после обычного сохранения: не пишем вторую
        # копию бинарника.
        if saved != draft.current_bytes:
            data["saved_b64"] = base64.b64encode(saved).decode("ascii")
        return data

    def read_asset_drafts(self, project_dir) -> List[ProjectAssetDraft]:
        folder = Path(project_dir) / ASSETS_DIR
        if not folder.is_dir():
            return []
        result = []
        for draft_path in sorted(folder.glob("*.json")):
            draft = self._read_asset_draft(draft_path)
            if draft is not None:
                result.append(draft)
        return result

    def delete_asset(self, project_dir, path) -> None:
        self.delete_target(self.asset_target(project_dir, path))

    @staticmethod
    def _read_asset_draft(
        draft_path: Path,
    ) -> Optional[ProjectAssetDraft]:
        try:
            data = json.loads(draft_path.read_text(encoding="utf-8"))
            current = base64.b64decode(data.get("current_b64") or "")
            saved = (
                base64.b64decode(data["saved_b64"])
                if "saved_b64" in data
                else current
            )
            return ProjectAssetDraft(
                path=Path(data["path"]),
                original_sha1=str(data.get("original_sha1") or ""),
                current_bytes=current,
                saved_bytes=saved,
                is_new=bool(data.get("is_new")),
                revision=int(data.get("revision") or 0),
                updated_at=float(data.get("updated_at") or 0.0),
                saved_at=float(data.get("saved_at") or 0.0),
            )
        except Exception as exc:
            log.warning(
                "Проект: не удалось прочитать двоичный черновик %s: %s",
                draft_path,
                exc,
            )
            return None

    # -------------------------------------------------- resolved
    @staticmethod
    def resolved_filename(draft: ProjectResolvedDraft) -> str:
        digest = hashlib.sha1(
            resolved_key(draft.tab_id, draft.root_path).encode(
                "utf-8",
                "replace",
            )
        ).hexdigest()
        return digest + ".json"

    def resolved_target(
        self,
        project_dir,
        draft: ProjectResolvedDraft,
    ) -> Path:
        return (
            Path(project_dir)
            / RESOLVED_DIR
            / self.resolved_filename(draft)
        )

    @classmethod
    def build_resolved_payload(
        cls,
        draft: ProjectResolvedDraft,
        saved_text=None,
        saved_at=None,
        change_ranges=None,
        revision=None,
    ) -> Dict[str, object]:
        current = str(draft.current_text or "")
        original, digest = _draft_base_meta(draft)
        saved = current if saved_text is None else str(saved_text)
        if saved == current + current:
            saved = current
        effective_revision = int(
            draft.revision if revision is None else revision
        )
        effective_ranges = (
            draft.change_ranges
            if change_ranges is None
            else change_ranges
        )
        line_sources_payload = cls._cached_line_sources_payload(draft)
        if line_sources_payload is None:
            line_sources_payload = _serialize_line_sources(
                draft.line_sources
            )
            cls._remember_line_sources_payload(
                draft,
                draft.line_sources,
                line_sources_payload,
            )

        key = resolved_key(draft.tab_id, draft.root_path)
        stem = hashlib.sha1(
            key.encode("utf-8", "replace")
        ).hexdigest()
        data = {
            "format": TEXT_DRAFT_FORMAT,
            "version": RESOLVED_DRAFT_VERSION,
            "tab_id": draft.tab_id,
            "root_path": str(draft.root_path),
            "title": draft.title,
            "base_file": _base_filename(stem, digest),
            "base_sha1": digest,
            "delta": serialize_line_edits(
                compute_line_edits(original, current)
            ),
            "line_sources": line_sources_payload,
            "sections": _serialize_resolved_sections(
                getattr(draft, "sections", ())
            ),
            "revision": effective_revision,
            "updated_at": draft.updated_at,
            "saved_at": (
                draft.saved_at if saved_at is None else float(saved_at)
            ),
            "_base_text": original,
        }
        if saved != current:
            data["saved_delta"] = serialize_line_edits(
                compute_line_edits(original, saved)
            )
        return cls.apply_change_map(
            data,
            effective_ranges,
            effective_revision,
        )

    def read_resolved_drafts(
        self,
        project_dir,
    ) -> List[Tuple[Path, ProjectResolvedDraft]]:
        folder = Path(project_dir) / RESOLVED_DIR
        if not folder.is_dir():
            return []
        result = []
        for draft_path in sorted(folder.glob("*.json")):
            draft = self._read_resolved_draft(draft_path)
            if draft is not None:
                result.append((draft_path, draft))
        return result

    def delete_resolved(self, target) -> None:
        self.delete_target(target)

    @staticmethod
    def _read_resolved_draft(
        draft_path: Path,
    ) -> Optional[ProjectResolvedDraft]:
        try:
            data = json.loads(draft_path.read_text(encoding="utf-8"))
            if data.get("format") != TEXT_DRAFT_FORMAT:
                raise ValueError(
                    "Неподдерживаемый формат resolved-черновика"
                )
            if int(data.get("version") or 0) != RESOLVED_DRAFT_VERSION:
                raise ValueError(
                    "Неподдерживаемая версия resolved-черновика"
                )
            if "sections" not in data:
                raise ValueError(
                    "Resolved-черновик не содержит provenance-секций"
                )
            sections = _deserialize_resolved_sections(data.get("sections"))
            original_text = _read_base_text(
                draft_path.parent,
                data.get("base_file"),
                data.get("base_sha1"),
            )
            raw_current = apply_line_edits(
                original_text,
                deserialize_line_edits(data.get("delta")),
            )
            if "saved_delta" in data:
                saved_raw = apply_line_edits(
                    original_text,
                    deserialize_line_edits(data.get("saved_delta")),
                )
            else:
                saved_raw = raw_current
            current_text = collapse_duplicated_text(
                raw_current,
                original_text,
            )
            if saved_raw == raw_current:
                saved_text = current_text
            else:
                saved_text = collapse_duplicated_text(
                    saved_raw,
                    original_text,
                )
            revision = int(data.get("revision") or 0)
            raw_sources = data.get("line_sources")
            line_sources = _deserialize_line_sources(raw_sources)
            draft = ProjectResolvedDraft(
                root_path=Path(data["root_path"]),
                title=str(data.get("title") or ""),
                original_text=original_text,
                current_text=current_text,
                saved_text=saved_text,
                tab_id=str(data.get("tab_id") or ""),
                line_sources=line_sources,
                sections=sections,
                revision=revision,
                updated_at=float(data.get("updated_at") or 0.0),
                saved_at=float(data.get("saved_at") or 0.0),
                change_ranges=deserialize_change_map(
                    data.get("change_map"),
                    revision,
                ),
            )
            # Компактная карта уже есть в файле: не сериализуем
            # миллион источников заново при первом автосохранении.
            # Кэш валиден только при точном совпадении числа строк.
            expected = current_text.count("\n") + 1
            if len(line_sources) == expected:
                DraftStore._remember_line_sources_payload(
                    draft,
                    line_sources,
                    raw_sources,
                )
            return draft
        except Exception as exc:
            log.warning(
                "Проект: не удалось прочитать resolved-черновик %s: %s",
                draft_path,
                exc,
            )
            return None

    # -------------------------------------------------- запись
    def write_payload(self, target, payload) -> None:
        """Атомарно записать черновик под общим замком проекта.

        Для дельта-формата сначала лениво пишется неизменяемая база, а в
        итоговый JSON попадает только сама дельта без служебного текста.
        """
        with self._write_lock:
            if (
                isinstance(payload, dict)
                and payload.get("format") == TEXT_DRAFT_FORMAT
                and "_base_text" in payload
            ):
                clean = dict(payload)
                base_text = clean.pop("_base_text")
                base_file = clean.get("base_file")
                if base_file:
                    base_path = Path(target).parent / Path(
                        base_file
                    ).name
                    if not base_path.is_file():
                        base_payload = {
                            "version": BASE_FILE_VERSION,
                            "sha1": str(clean.get("base_sha1") or ""),
                            "text": _pack_text(base_text),
                        }
                        write_json_atomic(base_path, base_payload)
                write_json_atomic(target, clean)
                return
            write_json_atomic(target, payload)


__all__ = [
    "BASE_FILE_VERSION",
    "DraftStore",
    "LINE_SOURCE_IDS_VERSION",
    "RESOLVED_DRAFT_VERSION",
    "TEXT_DRAFT_FORMAT",
    "TEXT_DRAFT_VERSION",
]

# -*- coding: utf-8 -*-
"""Маршрутизация impact-правок resolved-документа к файлам-владельцам.

Resolved-документ — производная проекция. Источник истины для правки
поля — черновик физического файла, где объявлена строка (локальный ключ)
или секция (унаследованный/новый ключ). Модуль не читает и не пишет файлы
сам: текст владельца и владельца объявления секции передают колбэки
прикладного слоя. Здесь только чистая маршрутизация и подготовка новых
текстов через единый движок полей ядра.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple

from core.api.documents import (
    analyze_multiline_edit,
    parse_ltx_document,
    plan_ltx_field_batch,
    resolve_line_source_path,
)
from core.api.paths import path_key

from .documents import normalize_text


@dataclass(frozen=True)
class OwnerTextSnapshot:
    """Текущий и исходный текст файла-владельца для подготовки правки."""

    current_text: str
    original_text: str
    is_new: bool = False
    has_draft: bool = False
    revision: int = 0


@dataclass(frozen=True)
class OwnerResolvedDraftSnapshot:
    """Снимок существующего resolved-черновика для переноса полей владельцам."""

    key: str
    tab_id: str
    root_path: Path
    original_text: str
    current_text: str
    line_sources: tuple = ()
    sections: tuple = ()
    revision: int = 0


@dataclass(frozen=True)
class PreparedDraftUpdate:
    """Готовая атомарная правка черновика физического файла-владельца."""

    path: Path
    expected_text: str
    new_text: str
    original_text: str


@dataclass(frozen=True)
class OwnerRoutePlan:
    """План обновления черновиков-владельцев и удаления перенесённых
    resolved-черновиков."""

    updates: tuple = ()
    remove_resolved: tuple = ()


@dataclass(frozen=True)
class _FieldIntent:
    section: str
    key: str
    action: str = "set"
    value: str = ""


def _provenance_values(sections) -> dict:
    result = {}
    for section in tuple(sections or ()):
        name = str(getattr(section, "name", "") or "").strip().lower()
        if not name:
            continue
        values = {}
        for value in tuple(getattr(section, "values", ()) or ()):
            key = str(getattr(value, "key", "") or "").strip().lower()
            if key:
                values[key] = value
        result[name] = values
    return result


def _source_path(source, root_path, forest, config_dir) -> Optional[Path]:
    if source is None:
        return None
    path = getattr(source, "path", None)
    if path:
        return Path(path)
    resolved = resolve_line_source_path(
        source,
        root_path,
        forest=forest,
        config_dir=config_dir,
    )
    return Path(resolved) if resolved is not None else None


def _provenance_kind(provenance, section: str, key: str) -> str:
    """Вид поля в секции: ``local``/``inherited``/``new``/``unknown``."""
    section_low = str(section or "").strip().lower()
    key_low = str(key or "").strip().lower()
    values = provenance.get(section_low)
    if values is None:
        return "unknown"
    value = values.get(key_low)
    if value is None:
        return "new"
    source = str(getattr(value, "source_section", "") or "").strip().lower()
    if not source:
        return "unknown"
    if source == section_low:
        return "local"
    return "inherited"


def _candidate_sources(parsed, line_sources, section: str):
    bounds = parsed.section_bounds(section)
    if bounds is None:
        return ()
    start, end = bounds
    last = min(int(end), len(line_sources) + 1)
    result = []
    for line_number in range(int(start), last):
        index = line_number - 1
        if 0 <= index < len(line_sources):
            source = line_sources[index]
            if source is not None:
                result.append(source)
    return tuple(result)


def _section_declaration_owner(
    section,
    parsed,
    line_sources,
    *,
    root_path,
    forest,
    config_dir,
    read_owner_text,
    section_owner,
):
    candidates = []
    seen = set()
    for source in _candidate_sources(parsed, line_sources, section):
        path = _source_path(source, root_path, forest, config_dir)
        if path is None:
            continue
        key = path_key(path)
        if key in seen:
            continue
        seen.add(key)
        candidates.append(path)

    fallback = None
    for path in candidates:
        snapshot = read_owner_text(path)
        if snapshot is None:
            continue
        document = parse_ltx_document(str(snapshot.current_text or ""))
        model = document.section(section)
        if model is None:
            continue
        if str(getattr(model, "header_kind", "") or "") == "base":
            return path
        if fallback is None:
            fallback = path
    if fallback is not None:
        return fallback

    if callable(section_owner):
        try:
            declared = section_owner(section)
        except Exception:
            declared = None
        if declared is not None:
            path = Path(declared)
            snapshot = read_owner_text(path)
            if snapshot is not None:
                document = parse_ltx_document(
                    str(snapshot.current_text or "")
                )
                if document.section(section) is not None:
                    return path
    return None


def _route_edit_groups(
    text,
    line_sources,
    sections,
    edits,
    *,
    root_path,
    forest,
    config_dir,
    read_owner_text,
    section_owner,
):
    """Сгруппировать правки по файлам-владельцам.

    Возвращает ``{path_key: (Path, {(section,key): intent})}`` или ``None``.
    """
    normalized = normalize_text(text)
    parsed = parse_ltx_document(normalized)
    sources = tuple(line_sources or ())
    provenance = _provenance_values(sections)
    grouped = {}
    for edit in tuple(edits or ()):
        section = str(getattr(edit, "section", "") or "").strip()
        key = str(getattr(edit, "key", "") or "").strip()
        action = str(getattr(edit, "action", "set") or "set").strip().lower()
        raw_value = getattr(edit, "value", "")
        value = "" if raw_value is None else str(raw_value)
        if not section or not key:
            return None
        if action not in ("set", "delete"):
            return None
        if action == "delete" and parsed.field_line(section, key) <= 0:
            # Канонический план уже пропускает удаление отсутствующей
            # строки resolved-текста; это не требует правки владельца.
            continue

        kind = _provenance_kind(provenance, section, key)
        owner = None
        if kind == "local":
            line_number = parsed.field_line(section, key)
            if line_number <= 0 or line_number > len(sources):
                return None
            owner = _source_path(
                sources[line_number - 1],
                root_path,
                forest,
                config_dir,
            )
        elif kind in ("inherited", "new"):
            owner = _section_declaration_owner(
                section,
                parsed,
                sources,
                root_path=root_path,
                forest=forest,
                config_dir=config_dir,
                read_owner_text=read_owner_text,
                section_owner=section_owner,
            )
        else:
            return None
        if owner is None:
            return None
        owner = Path(owner)
        key_path = path_key(owner)
        if key_path not in grouped:
            grouped[key_path] = (owner, {})
        grouped[key_path][1][(section.lower(), key.lower())] = _FieldIntent(
            section=section,
            key=key,
            action=action,
            value=value,
        )
    return grouped


def _resolved_draft_field_edits(snapshot):
    """Сконвертировать field-правки resolved-черновика или ``None``."""
    if str(snapshot.original_text or "") == str(snapshot.current_text or ""):
        return None
    analysis = analyze_multiline_edit(
        str(snapshot.original_text or ""),
        str(snapshot.current_text or ""),
        line_sources=tuple(snapshot.line_sources or ()),
    )
    if any(issue.severity == "error" for issue in analysis.issues):
        return None
    edits = []
    for change in analysis.changes:
        kind = str(getattr(change, "kind", "") or "")
        section = str(getattr(change, "section", "") or "").strip()
        key = str(getattr(change, "key", "") or "").strip()
        if not section or not key:
            return None
        if kind in ("set_key", "add_key"):
            raw_value = getattr(change, "new_value", "")
            edits.append(
                _FieldIntent(
                    section=section,
                    key=key,
                    action="set",
                    value="" if raw_value is None else str(raw_value),
                )
            )
        elif kind == "delete_key":
            edits.append(
                _FieldIntent(
                    section=section,
                    key=key,
                    action="delete",
                    value="",
                )
            )
        else:
            return None
    return tuple(edits) if edits else None


def prepare_owner_draft_updates(
    text,
    line_sources,
    sections,
    edits,
    *,
    root_path,
    forest=None,
    config_dir=None,
    read_owner_text: Callable,
    section_owner: Optional[Callable] = None,
    resolved_drafts=(),
) -> Optional[OwnerRoutePlan]:
    """Подготовить правки черновиков физических владельцев.

    Возвращает ``None``, если владелец хотя бы одной правки не определяется
    или операция не выражается каноническим движком полей. Это не
    разрешение сохранять прежнее resolved-поведение: вызывающий обязан
    вернуть явную ошибку и не менять документ либо проектный черновик.
    Существующие field-only resolved-черновики затронутых файлов
    переносятся в черновики-владельцы и помечаются к удалению в той же
    транзакции.
    """
    edit_list = tuple(edits or ())
    if not edit_list:
        return None
    grouped = _route_edit_groups(
        text,
        line_sources,
        sections,
        edit_list,
        root_path=root_path,
        forest=forest,
        config_dir=config_dir,
        read_owner_text=read_owner_text,
        section_owner=section_owner,
    )
    if grouped is None:
        return None

    touched = set(grouped)
    root_key = path_key(root_path) if root_path is not None else ""
    remove_keys = []
    for snapshot in tuple(resolved_drafts or ()):
        draft_root = Path(snapshot.root_path)
        draft_key = path_key(draft_root)
        if draft_key not in touched and draft_key != root_key:
            continue
        draft_edits = _resolved_draft_field_edits(snapshot)
        if draft_edits is None:
            continue
        draft_routes = _route_edit_groups(
            snapshot.current_text,
            snapshot.line_sources,
            snapshot.sections,
            draft_edits,
            root_path=draft_root,
            forest=forest,
            config_dir=config_dir,
            read_owner_text=read_owner_text,
            section_owner=section_owner,
        )
        if draft_routes is None:
            continue
        for owner_key, (owner, owner_edits) in draft_routes.items():
            if owner_key not in grouped:
                grouped[owner_key] = (owner, {})
            target_edits = grouped[owner_key][1]
            for field_key, intent in owner_edits.items():
                if field_key not in target_edits:
                    target_edits[field_key] = intent
            touched.add(owner_key)
        remove_keys.append(
            (str(snapshot.key), int(getattr(snapshot, "revision", 0) or 0))
        )

    updates = []
    for key_path, (owner, owner_intents) in grouped.items():
        owner_edits = tuple(
            (
                intent.section,
                intent.key,
                intent.action,
                intent.value,
            )
            for intent in owner_intents.values()
        )
        snapshot = read_owner_text(owner)
        if snapshot is None:
            return None
        current_text = str(snapshot.current_text or "")
        base_text = normalize_text(current_text)
        try:
            plan = plan_ltx_field_batch(base_text, owner_edits)
        except Exception:
            return None
        new_text = normalize_text(plan.new_text)
        if new_text == base_text:
            continue
        updates.append(
            PreparedDraftUpdate(
                path=Path(owner),
                expected_text=current_text,
                new_text=new_text,
                original_text=str(snapshot.original_text or ""),
            )
        )
    return OwnerRoutePlan(
        updates=tuple(updates),
        remove_resolved=tuple(remove_keys),
    )


__all__ = [
    "OwnerResolvedDraftSnapshot",
    "OwnerRoutePlan",
    "OwnerTextSnapshot",
    "PreparedDraftUpdate",
    "prepare_owner_draft_updates",
]

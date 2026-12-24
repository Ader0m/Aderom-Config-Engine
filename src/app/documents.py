# -*- coding: utf-8 -*-
"""Живые документы прикладного слоя.

Один :class:`ResolvedDocumentSession` — единственный владелец состояния
resolved-файла: текста, карты источников, ревизии и признака изменений.
Все представления (resolved-вид, карточка предмета, preview) являются
проекциями документа и не хранят собственных копий.

Документ намеренно не знает про Qt и про проект: сохранение и запись
черновика передаются колбэками. Это позволяет тестировать его как
обычный Python-объект.
"""

from __future__ import annotations

import logging
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.api.documents import (
    apply_line_edit,
    apply_line_operations_to_sources,
    edit_ltx_field,
    fit_sources,
    parse_ltx_document,
    plan_ltx_field_batch,
    prepare_ltx_line_edit,
)
from core.api.impact import (
    IMPACT_DEFAULT_MODE,
    ImpactEdit,
    ImpactUnavailableError,
    ResolvedSection as CoreResolvedSection,
    ResolvedSectionValue as CoreResolvedSectionValue,
    plan_edit,
    plan_edits,
    refresh_resolved_sections,
)
from sdk.contracts.events import Events
from sdk.features.documents import (
    ResolvedDraftInfo,
    ResolvedImpactEntry,
    ResolvedImpactReport,
    ResolvedSection,
    ResolvedSectionValue,
    field_line as sdk_field_line,
    parse_key_line,
    parse_section_header,
    parse_value,
    section_at_line,
    strip_comments,
)

log = logging.getLogger(__name__)

# Ниже этого размера полный разбор дешевле накладных расходов процесса.
FIELD_EDIT_PROCESS_MIN_CHARS = 300_000


def normalize_text(text) -> str:
    """Привести переводы строк к ``\\n`` (внутренний формат документа)."""
    value = str(text or "")
    if "\r" not in value:
        return value
    return value.replace("\r\n", "\n").replace("\r", "\n")


def collapse_duplicated_text(text, original=""):
    """Схлопнуть ``text + text`` в один экземпляр.

    Это инвариант предметной модели: resolved-текст не может быть точной
    двойной копией самого себя. Вторая половина должна быть близка по
    размеру к original, иначе замена считается легитимной.
    """
    value = str(text or "")
    original = str(original or "")
    if not value or not original or len(value) % 2:
        return value
    half = len(value) // 2
    if value[:half] != value[half:]:
        return value
    tolerance = max(1024, int(len(original) * 0.02))
    if abs(half - len(original)) > tolerance:
        return value
    return value[:half]


def sections_from_sdk(sections) -> tuple:
    """Явно преобразовать SDK/core-секции в ядровые ``ResolvedSection``."""
    result = []
    for section in tuple(sections or ()):
        values = []
        for value in section.values:
            raw = value.value
            values.append(
                CoreResolvedSectionValue(
                    key=str(value.key),
                    value="" if raw is None else str(raw),
                    source_section=str(value.source_section or ""),
                    parent=str(value.parent or ""),
                    chain=tuple(str(item) for item in value.chain),
                )
            )
        result.append(
            CoreResolvedSection(
                name=str(section.name),
                parents=tuple(str(parent) for parent in section.parents),
                values=tuple(values),
            )
        )
    return tuple(result)


def sections_to_sdk(sections) -> tuple:
    """Явно преобразовать ядровые секции в SDK DTO."""
    result = []
    for section in tuple(sections or ()):
        values = []
        for value in section.values:
            raw = value.value
            values.append(
                ResolvedSectionValue(
                    key=str(value.key),
                    value="" if raw is None else str(raw),
                    source_section=str(value.source_section or ""),
                    parent=str(value.parent or ""),
                    chain=tuple(str(item) for item in value.chain),
                )
            )
        result.append(
            ResolvedSection(
                name=str(section.name),
                parents=tuple(str(parent) for parent in section.parents),
                values=tuple(values),
            )
        )
    return tuple(result)


def normalize_impact_edits(edits) -> tuple:
    """Привести ``ResolvedFieldEdit``/кортежи к 6-кортежам impact-правок."""
    result = []
    for edit in tuple(edits or ()):
        if isinstance(edit, (tuple, list)):
            if len(edit) == 4:
                section, key, action, value = edit
                mode = None
                blocking = ""
            elif len(edit) == 6:
                section, key, action, value, mode, blocking = edit
            else:
                raise ValueError("Некорректная impact-правка: %r" % (edit,))
        else:
            section = edit.section
            key = edit.key
            action = edit.action
            value = edit.value
            mode = edit.inheritance_mode
            blocking = edit.blocking_value
        mode_value = None
        if mode is not None:
            mode_value = str(mode).strip() or None
        result.append(
            (
                str(section or "").strip(),
                str(key or "").strip(),
                str(action or "set").strip().lower(),
                str(value if value is not None else ""),
                mode_value,
                str(blocking or ""),
            )
        )
    return tuple(result)


def _core_impact_edit(row) -> ImpactEdit:
    section, key, action, value, mode, blocking = row
    return ImpactEdit(
        section=section,
        key=key,
        action=action,
        value=value,
        blocking_value=blocking,
        mode=mode,
    )


def _impact_plan_core(text, sections, rows, default_mode, decisions=None):
    if not sections:
        raise ImpactUnavailableError(
            "Семантическая модель секций отсутствует или пуста"
        )
    refreshed = refresh_resolved_sections(sections, text)
    edits = tuple(_core_impact_edit(row) for row in rows)
    if not edits:
        raise ValueError("Пакет правок полей пуст")
    if len(edits) == 1:
        edit = edits[0]
        mode = (
            edit.mode
            if edit.mode is not None and str(edit.mode).strip()
            else default_mode
        )
        plan = plan_edit(
            refreshed,
            edit,
            mode=mode,
            decisions=decisions,
        )
    else:
        plan = plan_edits(
            refreshed,
            edits,
            default_mode=default_mode,
            decisions=decisions,
        )
    return plan, refreshed


def _impact_report_mode(rows, default_mode) -> str:
    if len(rows) == 1:
        mode = rows[0][4]
        if mode is not None and str(mode).strip():
            return str(mode)
        return str(default_mode)
    explicit = [
        row[4] for row in rows if row[4] is not None and str(row[4]).strip()
    ]
    if len(explicit) == len(rows) and len(set(explicit)) == 1:
        return str(explicit[0])
    return str(default_mode)


def _entries_to_sdk(entries) -> tuple:
    return tuple(
        ResolvedImpactEntry(
            section=str(entry.section),
            key=str(entry.key),
            action=str(entry.action),
            old_value=entry.old_value,
            new_value=entry.new_value,
            kind=str(entry.kind),
            source_section=str(entry.source_section),
            parent=str(entry.parent),
            chain=tuple(str(item) for item in entry.chain),
            target=bool(entry.target),
            needs_decision=bool(entry.needs_decision),
        )
        for entry in tuple(entries or ())
    )


@dataclass(frozen=True)
class ImpactBatchTarget:
    """Результат планирования impact-правок (без карты источников)."""

    mode: str = IMPACT_DEFAULT_MODE
    needs_decision: bool = False
    entries: tuple = ()
    sections: tuple = ()
    new_text: str = ""
    line_ops: tuple = ()
    semantic_sections: Optional[tuple] = None
    edits: tuple = ()


@dataclass(frozen=True)
class PreparedImpactEditResult:
    """Результат фоновой подготовки impact-правки/пакета."""

    mode: str = IMPACT_DEFAULT_MODE
    needs_decision: bool = False
    entries: tuple = ()
    prepared: Optional["PreparedFieldBatch"] = None
    owner_routed: bool = False
    owner_updates: tuple = ()
    owner_remove_resolved: tuple = ()


@dataclass(frozen=True)
class RawLineEditClassification:
    """Классификация сырой строковой правки: полевое намерение или raw."""

    is_field: bool = False
    field_edits: tuple = ()
    header_changed: bool = False
    section: str = ""


@dataclass(frozen=True)
class RawTextEditClassification:
    """Классификация сырой правки текста resolved-документа.

    ``is_field`` — все смысловые изменения сводятся к правкам полей;
    ``header_changed`` — затронуты заголовки секций (provenance очищается);
    ``raw_changed`` — есть не-полевые изменения текста; ``mixed`` — в одной
    правке смешаны поля и сырой текст.
    """

    is_field: bool = False
    field_edits: tuple = ()
    header_changed: bool = False
    raw_changed: bool = False
    mixed: bool = False


@dataclass(frozen=True)
class PreparedRawTextEditResult:
    """Результат фоновой подготовки сырой не-полевой правки текста."""

    text: str
    semantic_sections: Optional[tuple] = None


@dataclass(frozen=True)
class PreparedResolvedTextOutcome:
    """Результат фоновой классификации/планирования правки текста."""

    raw: Optional[PreparedRawTextEditResult] = None
    target: Optional["ImpactBatchTarget"] = None
    mode: str = IMPACT_DEFAULT_MODE
    needs_decision: bool = False
    entries: tuple = ()


def _same_field_value(parsed, section, key, value) -> bool:
    view = parsed.section_view(section)
    wanted = str(key or "").strip().lower()
    found = False
    present_value = ""
    for existing_key, raw_value in view.present.items():
        if str(existing_key).lower() != wanted:
            continue
        found = True
        present_value = "" if raw_value is None else str(raw_value)
    if not found:
        return False
    desired, _inside = parse_value(str(value))
    desired_value = "" if desired is None else str(desired)
    return present_value == desired_value


def _unique_sections(plan) -> tuple:
    result = []
    seen = set()
    for edit in plan.edits:
        name = str(edit.section)
        low = name.lower()
        if low in seen:
            continue
        seen.add(low)
        result.append(name)
    return tuple(result)


def prepare_impact_batch_target(
    text,
    sections,
    edits,
    *,
    default_mode=IMPACT_DEFAULT_MODE,
    decisions=None,
) -> ImpactBatchTarget:
    """Спланировать impact-правки и атомарный текстовый пакет.

    Provenance обязателен: при отсутствии/непригодности модели
    ``ImpactUnavailableError`` пробрасывается вызывающему без обходного
    применения правок.
    """
    normalized = normalize_text(text)
    rows = normalize_impact_edits(edits)
    if not rows:
        raise ValueError("Пакет правок полей пуст")
    seen_targets = set()
    for section, key, _action, _value, _mode, _blocking in rows:
        marker = (section.lower(), key.lower())
        if marker in seen_targets:
            raise ValueError(
                "Поле [%s] %s встречается в пакете дважды"
                % (section, key)
            )
        seen_targets.add(marker)
    plan, _refreshed = _impact_plan_core(
        normalized,
        sections,
        rows,
        default_mode,
        decisions=decisions,
    )

    mode = _impact_report_mode(rows, default_mode)
    entries = _entries_to_sdk(plan.entries)
    semantic = tuple(plan.sections)
    if plan.needs_decision:
        return ImpactBatchTarget(
            mode=mode,
            needs_decision=True,
            entries=entries,
            sections=(),
            new_text=normalized,
            line_ops=(),
            semantic_sections=semantic,
            edits=tuple(plan.edits),
        )

    parsed = parse_ltx_document(normalized)
    for section, key, action, value, _step_mode, _blocking in rows:
        if action == "delete" and parsed.field_line(section, key) <= 0:
            raise ValueError(
                "Поле %s не найдено в секции [%s]" % (key, section)
            )

    canonical = []
    target_delete_values = {
        (str(entry.section).lower(), str(entry.key).lower()): (
            entry.new_value
        )
        for entry in plan.entries
        if entry.target and str(entry.action).lower() == "delete"
    }
    for edit in plan.edits:
        action = str(edit.action or "").lower()
        if action == "delete":
            marker = (str(edit.section).lower(), str(edit.key).lower())
            fallback = target_delete_values.get(marker)
            if fallback is not None:
                if _same_field_value(
                    parsed,
                    edit.section,
                    edit.key,
                    fallback,
                ):
                    continue
                canonical.append(
                    (edit.section, edit.key, "set", str(fallback))
                )
                continue
            if parsed.field_line(edit.section, edit.key) <= 0:
                continue
            canonical.append((edit.section, edit.key, "delete", ""))
        elif action == "set":
            if _same_field_value(parsed, edit.section, edit.key, edit.value):
                continue
            canonical.append(
                (edit.section, edit.key, "set", str(edit.value))
            )

    if canonical:
        ltx_plan = plan_ltx_field_batch(normalized, canonical)
        new_text = ltx_plan.new_text
        line_ops = tuple(ltx_plan.line_ops)
        sections_changed = tuple(ltx_plan.sections)
    else:
        new_text = normalized
        line_ops = ()
        sections_changed = _unique_sections(plan)

    return ImpactBatchTarget(
        mode=mode,
        needs_decision=False,
        entries=entries,
        sections=sections_changed,
        new_text=new_text,
        line_ops=line_ops,
        semantic_sections=semantic,
        edits=tuple(plan.edits),
    )


def prepare_impact_batch_target_job(payload) -> ImpactBatchTarget:
    """Top-level worker: impact-план и текстовый пакет в процессе."""
    text, sections, edits, default_mode, decisions = payload
    return prepare_impact_batch_target(
        text,
        sections,
        edits,
        default_mode=default_mode,
        decisions=decisions,
    )


def prepared_field_batch_from_target(
    target: ImpactBatchTarget,
    text,
    line_sources,
) -> PreparedFieldBatch:
    """Собрать ``PreparedFieldBatch`` из impact-цели и карты источников."""
    normalized = normalize_text(text)
    new_text = normalize_text(target.new_text)
    line_count = normalized.count("\n") + 1
    new_sources = apply_line_operations_to_sources(
        line_sources,
        target.line_ops,
        line_count,
    )
    return PreparedFieldBatch(
        new_text=new_text,
        new_sources=new_sources,
        line_ops=tuple(target.line_ops),
        sections=tuple(target.sections),
        semantic_sections=target.semantic_sections,
    )


def rename_impact_edits(
    text,
    section,
    old_key,
    new_key,
    value,
    inheritance_mode=None,
    blocking_value="",
) -> tuple:
    """Развернуть переименование в канонические impact-правки поля."""
    section_s = str(section or "").strip()
    old_s = str(old_key or "").strip()
    new_s = str(new_key or "").strip()
    if not new_s:
        raise ValueError("Не задан новый ключ")
    mode_value = None
    if inheritance_mode is not None:
        mode_value = str(inheritance_mode).strip() or None
    blocking = str(blocking_value or "")
    result = []
    if old_s and old_s.lower() != new_s.lower():
        parsed = parse_ltx_document(normalize_text(text))
        if parsed.field_line(section_s, old_s) > 0:
            result.append(
                (section_s, old_s, "delete", "", mode_value, "")
            )
    result.append(
        (
            section_s,
            new_s,
            "set",
            str(value if value is not None else ""),
            mode_value,
            blocking,
        )
    )
    return tuple(result)


def _parse_raw_field(clean: str):
    if not clean or parse_section_header(clean) is not None:
        return None
    parsed = parse_key_line(clean)
    if parsed is None:
        return None
    operation, key, raw_value, has_value = parsed
    operation = str(operation or "").lower()
    key_s = str(key or "").strip()
    if operation not in ("set", "delete") or not key_s:
        return None
    if operation == "delete":
        return ("delete", key_s, "")
    if has_value:
        value, _inside = parse_value(raw_value)
        return ("set", key_s, "" if value is None else str(value))
    return ("set", key_s, "")


def classify_raw_line_edit(
    text,
    action,
    line_number,
    new_line="",
    section="",
) -> RawLineEditClassification:
    """Разобрать сырую строковую правку канонической проекцией парсера.

    Изменение ``key = value``/удаление строки поля превращается в полевое
    намерение; комментарии/пустые строки/заголовки остаются raw. Смена
    заголовка/структуры помечается ``header_changed=True``.
    """
    normalized = normalize_text(text)
    lines = normalized.split("\n")
    action = str(action or "").lower()
    try:
        line_no = int(line_number)
    except (TypeError, ValueError):
        return RawLineEditClassification()
    body = str(new_line or "").rstrip("\r\n")

    old_line = None
    new_text = None
    if action in ("replace", "delete") and 1 <= line_no <= len(lines):
        old_line = lines[line_no - 1]
    if action == "replace":
        new_text = body
    elif action == "insert":
        new_text = body

    old_clean = (
        strip_comments(old_line).strip() if old_line is not None else ""
    )
    new_clean = (
        strip_comments(new_text).strip() if new_text is not None else ""
    )
    header_changed = bool(
        (old_clean and parse_section_header(old_clean) is not None)
        or (new_clean and parse_section_header(new_clean) is not None)
    )
    sec = str(section or "").strip()
    if not sec:
        probe = max(1, line_no) if action == "insert" else line_no
        sec = section_at_line(normalized, probe) or ""
    if header_changed:
        return RawLineEditClassification(
            is_field=False,
            field_edits=(),
            header_changed=True,
            section=sec,
        )
    if not sec:
        return RawLineEditClassification(section="")

    old_decl = _parse_raw_field(old_clean)
    new_decl = _parse_raw_field(new_clean)
    old_present = old_decl if old_decl and old_decl[0] == "set" else None
    new_present = new_decl if new_decl and new_decl[0] == "set" else None
    new_delete = new_decl if new_decl and new_decl[0] == "delete" else None

    edits = []
    if action == "replace":
        if old_present is not None:
            if new_present is not None:
                if old_present[1].lower() == new_present[1].lower():
                    edits.append(
                        (sec, new_present[1], "set", new_present[2], None, "")
                    )
                else:
                    edits.append((sec, old_present[1], "delete", "", None, ""))
                    edits.append(
                        (sec, new_present[1], "set", new_present[2], None, "")
                    )
            elif new_delete is not None:
                if old_present[1].lower() == new_delete[1].lower():
                    edits.append(
                        (sec, old_present[1], "delete", "", None, "")
                    )
                else:
                    edits.append((sec, old_present[1], "delete", "", None, ""))
                    if sdk_field_line(normalized, sec, new_delete[1]) > 0:
                        edits.append(
                            (sec, new_delete[1], "delete", "", None, "")
                        )
            else:
                edits.append((sec, old_present[1], "delete", "", None, ""))
        elif new_present is not None:
            edits.append(
                (sec, new_present[1], "set", new_present[2], None, "")
            )
        elif new_delete is not None:
            if sdk_field_line(normalized, sec, new_delete[1]) > 0:
                edits.append(
                    (sec, new_delete[1], "delete", "", None, "")
                )
    elif action == "delete":
        if old_present is not None:
            edits.append((sec, old_present[1], "delete", "", None, ""))
    elif action == "insert":
        if new_present is not None:
            edits.append(
                (sec, new_present[1], "set", new_present[2], None, "")
            )
        elif new_delete is not None:
            if sdk_field_line(normalized, sec, new_delete[1]) > 0:
                edits.append(
                    (sec, new_delete[1], "delete", "", None, "")
                )

    if not edits:
        return RawLineEditClassification(section=sec)
    return RawLineEditClassification(
        is_field=True,
        field_edits=tuple(edits),
        header_changed=False,
        section=sec,
    )


def _is_section_header_line(line) -> bool:
    clean = strip_comments(str(line or "")).strip()
    return bool(clean and parse_section_header(clean) is not None)


def _merge_raw_field_edits(rows) -> tuple:
    merged = {}
    for row in rows or ():
        section, key, action, value, mode, blocking = row
        marker = (
            str(section or "").strip().lower(),
            str(key or "").strip().lower(),
        )
        merged[marker] = row
    return tuple(merged.values())


def classify_raw_text_edit(
    old_text,
    new_text,
) -> RawTextEditClassification:
    """Разобрать сырую правку текста resolved-документа через парсер полей.

    Дельта строк от редактора раскладывается на изменения строк; полевое
    изменение ``key = value``/добавление/удаление поля даёт impact-намерения,
    не-полевые изменения (комментарии/пустые строки) остаются raw, а
    изменение заголовков/структуры помечается ``header_changed``.
    """
    from app.projects.text_delta import compute_line_edits

    old = normalize_text(old_text)
    new = normalize_text(new_text)
    if old == new:
        return RawTextEditClassification()
    edits = compute_line_edits(old, new)
    if not edits:
        return RawTextEditClassification()

    old_lines = old.split("\n")
    collected = []
    header_changed = False
    raw_changed = False
    field_seen = False

    def record(res, old_line, new_line, action):
        nonlocal header_changed, raw_changed, field_seen
        if res.header_changed:
            header_changed = True
            raw_changed = True
            return
        if not res.is_field:
            raw_changed = True
            return
        collected.extend(res.field_edits)
        field_seen = True
        old_clean = (
            strip_comments(old_line).strip()
            if old_line is not None
            else ""
        )
        new_clean = (
            strip_comments(new_line).strip()
            if new_line is not None
            else ""
        )
        old_decl = _parse_raw_field(old_clean)
        new_decl = _parse_raw_field(new_clean)
        if action == "replace":
            if old_decl is None or new_decl is None:
                raw_changed = True
        elif action == "insert":
            if new_decl is None:
                raw_changed = True
        elif action == "delete":
            if old_decl is None:
                raw_changed = True

    def header_line(line) -> bool:
        return _is_section_header_line(line)

    def insertion_section(start_index) -> str:
        if start_index > 0:
            return section_at_line(old, start_index) or ""
        first = old_lines[0] if old_lines else ""
        if first and parse_section_header(first.strip()) is not None:
            return ""
        return section_at_line(old, 1) or ""

    for edit in edits:
        start = int(edit["start"])
        end = int(edit["end"])
        replacement = str(edit.get("text") or "")
        repl_lines = replacement.splitlines()
        old_count = max(0, end - start)
        new_count = len(repl_lines)

        if old_count == 0:
            ins_sec = insertion_section(start)
            for offset, new_line in enumerate(repl_lines):
                if header_line(new_line):
                    header_changed = True
                    raw_changed = True
                    continue
                res = classify_raw_line_edit(
                    old,
                    "insert",
                    start + offset,
                    new_line,
                    ins_sec,
                )
                record(res, None, new_line, "insert")
            continue

        if new_count == 0:
            for offset in range(old_count):
                line_no = start + offset + 1
                old_line = old_lines[line_no - 1]
                if header_line(old_line):
                    header_changed = True
                    raw_changed = True
                    continue
                sec = section_at_line(old, line_no) or ""
                res = classify_raw_line_edit(
                    old,
                    "delete",
                    line_no,
                    "",
                    sec,
                )
                record(res, old_line, None, "delete")
            continue

        common = min(old_count, new_count)
        for offset in range(common):
            line_no = start + offset + 1
            old_line = old_lines[line_no - 1]
            new_line = repl_lines[offset]
            if header_line(old_line) or header_line(new_line):
                header_changed = True
                raw_changed = True
                continue
            sec = section_at_line(old, line_no) or ""
            res = classify_raw_line_edit(
                old,
                "replace",
                line_no,
                new_line,
                sec,
            )
            record(res, old_line, new_line, "replace")

        for offset in range(common, old_count):
            line_no = start + offset + 1
            old_line = old_lines[line_no - 1]
            if header_line(old_line):
                header_changed = True
                raw_changed = True
                continue
            sec = section_at_line(old, line_no) or ""
            res = classify_raw_line_edit(
                old,
                "delete",
                line_no,
                "",
                sec,
            )
            record(res, old_line, None, "delete")

        if new_count > common:
            extra_sec = (
                section_at_line(old, end)
                if end > 0
                else insertion_section(0)
            ) or ""
            for offset in range(common, new_count):
                new_line = repl_lines[offset]
                if header_line(new_line):
                    header_changed = True
                    raw_changed = True
                    continue
                res = classify_raw_line_edit(
                    old,
                    "insert",
                    end + offset - common,
                    new_line,
                    extra_sec,
                )
                record(res, None, new_line, "insert")

    field_edits = _merge_raw_field_edits(collected)
    is_field = bool(field_edits) and not header_changed
    if not is_field and not header_changed:
        raw_changed = True
    mixed = bool(is_field and raw_changed)
    return RawTextEditClassification(
        is_field=is_field,
        field_edits=field_edits if is_field else (),
        header_changed=header_changed,
        raw_changed=raw_changed,
        mixed=mixed,
    )


def prepare_resolved_text_edit_job(payload) -> PreparedResolvedTextOutcome:
    """Top-level worker: классифицировать сырую правку текста и спланировать impact."""
    old_text, new_text, sections, default_mode, decisions = payload
    normalized_old = normalize_text(old_text)
    normalized_new = normalize_text(new_text)
    classification = classify_raw_text_edit(normalized_old, normalized_new)
    if classification.header_changed or not classification.is_field:
        semantic = (
            ()
            if classification.header_changed
            else tuple(sections or ())
        )
        return PreparedResolvedTextOutcome(
            raw=PreparedRawTextEditResult(
                text=normalized_new,
                semantic_sections=semantic,
            ),
            mode=str(default_mode),
        )
    if classification.mixed:
        raise ValueError(
            "Правка одновременно меняет поля и сырой текст; "
            "разделите изменения на отдельные шаги"
        )
    target = prepare_impact_batch_target(
        normalized_old,
        sections,
        classification.field_edits,
        default_mode=default_mode,
        decisions=decisions,
    )
    return PreparedResolvedTextOutcome(
        target=target,
        mode=target.mode,
        needs_decision=bool(target.needs_decision),
        entries=target.entries,
    )


def analyze_resolved_impact(
    tab_id,
    text,
    sections,
    edits,
    default_mode=IMPACT_DEFAULT_MODE,
) -> ResolvedImpactReport:
    """Read-only impact-отчёт по текущему тексту и модели (в фоне)."""
    normalized = normalize_text(text)
    rows = normalize_impact_edits(edits)
    mode = _impact_report_mode(rows, default_mode) if rows else default_mode
    try:
        plan, _refreshed = _impact_plan_core(
            normalized,
            sections,
            rows,
            default_mode,
            decisions=None,
        )
    except ImpactUnavailableError as exc:
        return ResolvedImpactReport(
            tab_id=str(tab_id or ""),
            mode=str(mode),
            entries=(),
            needs_decision=False,
            error=str(exc),
        )
    return ResolvedImpactReport(
        tab_id=str(tab_id or ""),
        mode=str(mode),
        entries=_entries_to_sdk(plan.entries),
        needs_decision=bool(plan.needs_decision),
        error="",
    )


@dataclass(frozen=True)
class PreparedEditTarget:
    """Минимальный результат подготовки правки для ProcessExecutor.

    В дочерний процесс нельзя передавать карту ``line_sources`` (для
    system.ltx это миллион ссылок) и нельзя возвращать разобранный LTX
    (сотни мегабайт pickle): и передача, и приём держат GIL Python на
    несколько секунд. Поэтому процесс возвращает только адрес правки и
    новый текст, а карта источников остаётся в родителе.
    """

    action: str
    line_number: int
    body: str
    section: str
    new_text: str


@dataclass(frozen=True)
class PreparedLineEdit:
    """Результат фоновой подготовки правки одной строки."""

    action: str
    line_number: int
    body: str
    new_text: str
    new_sources: tuple
    parsed: object
    section: str
    semantic_sections: Optional[tuple] = None


@dataclass(frozen=True)
class PreparedFieldBatch:
    """Готовый атомарный пакет правок полей resolved-документа."""

    new_text: str
    new_sources: tuple
    line_ops: tuple
    sections: tuple
    semantic_sections: Optional[tuple] = None


def prepare_line_edit_target_job(payload) -> PreparedEditTarget:
    """Top-level worker: найти адрес правки строки и новый текст."""
    text, action, line_number, new_line, section = payload
    result = prepare_ltx_line_edit(
        normalize_text(text),
        (),
        action,
        line_number,
        new_line,
        parsed=None,
        section=section,
    )
    return PreparedEditTarget(
        action=result.action,
        line_number=int(result.line_number),
        body=result.body,
        section=result.section,
        new_text=result.new_text,
    )


def prepare_line_edit(
    text,
    line_sources,
    action,
    line_number,
    new_line="",
    parsed=None,
    section="",
):
    """Подготовить правку строки без изменения документа."""
    result = prepare_ltx_line_edit(
        normalize_text(text),
        line_sources,
        action,
        line_number,
        new_line,
        parsed=parsed,
        section=section,
    )
    return PreparedLineEdit(
        action=result.action,
        line_number=int(result.line_number),
        body=result.body,
        new_text=result.new_text,
        new_sources=result.new_sources,
        parsed=None,
        section=result.section,
    )


@dataclass
class DocumentSubscription:
    """Подписка на изменения документа."""

    _callback: Callable
    _owner: "ResolvedDocumentSession"
    closed: bool = field(default=False)

    def unsubscribe(self):
        if self.closed:
            return
        self.closed = True
        self._owner._unsubscribe(self._callback)


@dataclass(frozen=True)
class LineEditIntent:
    """Правка одной строки документа."""

    action: str
    line_number: int
    text: str = ""
    section: Optional[str] = None
    persist: bool = True
    prepared: Optional[tuple] = None
    parsed: object = None
    semantic_sections: Optional[tuple] = None


@dataclass(frozen=True)
class UndoIntent:
    """Отменить последнюю правку."""


@dataclass(frozen=True)
class RedoIntent:
    """Повторить отменённую правку."""


@dataclass(frozen=True)
class ResetIntent:
    """Полная перезагрузка состояния документа (lifecycle)."""

    text: str
    line_sources: Optional[tuple] = None
    saved_text: Optional[str] = None
    original_text: Optional[str] = None
    persist: bool = False
    semantic_sections: Optional[tuple] = None
    owner_projected: bool = False


@dataclass(frozen=True)
class FieldEditIntent:
    section: str
    key: str
    value: str


@dataclass(frozen=True)
class RenameFieldIntent:
    section: str
    old_key: str
    new_key: str
    value: str


@dataclass(frozen=True)
class DeleteFieldIntent:
    section: str
    key: str


@dataclass(frozen=True)
class InsertFieldIntent:
    section: str
    key: str
    value: str


@dataclass(frozen=True)
class ReplaceTextIntent:
    text: str
    line_sources: Optional[tuple] = None
    origin: Optional[object] = None
    sections: tuple = ()
    persist: bool = True
    atomic: bool = False
    focus_line: Optional[int] = None
    full: bool = False
    semantic_sections: Optional[tuple] = None
    owner_projected: bool = False


@dataclass(frozen=True)
class BatchFieldEditIntent:
    """Атомарный пакет правок полей resolved-документа."""

    prepared: PreparedFieldBatch
    persist: bool = True
    owner_projected: bool = False


class ResolvedDocumentSession:
    """Единственный владелец состояния одного resolved-файла.

    Публичный вход правок — :meth:`apply`. Прямые мутаторы
    (``replace_text``, ``apply_line_edit``, ``apply_field_edit``,
    ``rename_field``, ``delete_field``, ``insert_field``, ``reset``,
    ``undo``, ``redo``) — implementation detail и lifecycle: UI обязан
    вызывать только ``apply(intent)`` (это проверяет
    ``tests/test_architecture.py``).
    """

    def apply(self, intent) -> bool:
        """Применить правку документа (единственный вход из UI).

        Поддерживаются ``LineEditIntent``, ``FieldEditIntent``,
        ``RenameFieldIntent``, ``DeleteFieldIntent``,
        ``InsertFieldIntent``, ``ReplaceTextIntent``, ``ResetIntent``,
        ``UndoIntent`` и ``RedoIntent``. Неизвестный тип — ошибка, а не
        молчаливый no-op.
        """
        if isinstance(intent, LineEditIntent):
            return self.apply_line_edit(
                intent.action,
                intent.line_number,
                intent.text,
                section=intent.section,
                persist=intent.persist,
                prepared=intent.prepared,
                parsed=intent.parsed,
                semantic_sections=intent.semantic_sections,
            )
        if isinstance(intent, FieldEditIntent):
            return self.apply_field_edit(
                intent.section,
                intent.key,
                intent.value,
            )
        if isinstance(intent, RenameFieldIntent):
            return self.rename_field(
                intent.section,
                intent.old_key,
                intent.new_key,
                intent.value,
            )
        if isinstance(intent, DeleteFieldIntent):
            return self.delete_field(intent.section, intent.key)
        if isinstance(intent, InsertFieldIntent):
            return self.insert_field(
                intent.section,
                intent.key,
                intent.value,
            )
        if isinstance(intent, BatchFieldEditIntent):
            return self.apply_field_batch(
                intent.prepared,
                persist=intent.persist,
                owner_projected=intent.owner_projected,
            )
        if isinstance(intent, ReplaceTextIntent):
            return self.replace_text(
                intent.text,
                line_sources=intent.line_sources,
                origin=intent.origin,
                sections=intent.sections,
                persist=intent.persist,
                atomic=intent.atomic,
                focus_line=intent.focus_line,
                full=intent.full,
                semantic_sections=intent.semantic_sections,
                owner_projected=intent.owner_projected,
            )
        if isinstance(intent, UndoIntent):
            return self.undo()
        if isinstance(intent, RedoIntent):
            return self.redo()
        if isinstance(intent, ResetIntent):
            return self.reset(
                intent.text,
                line_sources=intent.line_sources,
                saved_text=intent.saved_text,
                original_text=intent.original_text,
                persist=intent.persist,
                semantic_sections=intent.semantic_sections,
                owner_projected=intent.owner_projected,
            )
        raise TypeError(
            "Неизвестная правка документа: %r" % (intent,)
        )

    def __init__(
        self,
        tab_id,
        root_path,
        title,
        text,
        line_sources=(),
        saved_text=None,
        original_text=None,
        events=None,
        persist=None,
        save=None,
        log_fn=None,
        document_format="ltx",
        sections=(),
    ):
        self.tab_id = str(tab_id or "")
        self.root_path = Path(root_path) if root_path is not None else None
        self.title = str(title or "")
        self.document_format = str(document_format or "ltx").lower()

        normalized = normalize_text(text)
        original = normalize_text(
            normalized if original_text is None else original_text
        )
        normalized = collapse_duplicated_text(normalized, original)
        if saved_text is None:
            saved = normalized
        else:
            saved = collapse_duplicated_text(
                normalize_text(saved_text),
                original,
            )
        self._text = normalized
        self._line_sources = fit_sources(
            line_sources,
            self._text.count("\n") + 1,
        )
        self._saved_text = saved
        self._original_text = original
        self.revision = 0
        self.persist_error = False

        self._events = events
        self._persist = persist
        self._save = save
        self._log_fn = log_fn or (lambda message: None)

        self._view = None
        self._subscribers = []
        self._clients = 0

        self._spans = None
        self._span_by_name = None
        self._parsed = None
        self._sources_edit = None
        self._semantic_sections = sections_from_sdk(sections)
        self._semantic_stale = False
        self._owner_projected = False
        self._refresh_requested_revision = -1
        self._refresh_applied_revision = -1

        # История нужна только когда текстового представления нет:
        # при открытом ResolvedView undo живёт в самом Scintilla.
        self._undo_stack = []
        self._redo_stack = []

    # -------------------------------------------------- provenance
    def _set_semantic_sections(self, sections, *, stale=False) -> None:
        self._semantic_sections = tuple(sections or ())
        self._semantic_stale = bool(stale) and bool(self._semantic_sections)

    def _mark_semantic_stale(self) -> None:
        if self._semantic_sections:
            self._semantic_stale = True

    def provenance_sections(self) -> tuple:
        """Сохранённая ядровая модель для фонового пересчёта provenance."""
        return tuple(self._semantic_sections or ())

    def semantic_sections(self) -> tuple:
        """Актуальная ядровая модель или ``()``, если она устарела."""
        if not self._semantic_sections or self._semantic_stale:
            return ()
        return tuple(self._semantic_sections)

    # -------------------------------------------------- состояние
    @property
    def current_text(self) -> str:
        return self._text

    @property
    def saved_text(self) -> str:
        return self._saved_text

    @property
    def original_text(self) -> str:
        return self._original_text

    @property
    def line_sources(self):
        return self._line_sources

    def take_sources_edit(self):
        """Забрать описание одиночной вставки/удаления строки.

        Нужно только для инкрементального обновления кэша line_sources
        в проекте. После чтения описание сбрасывается.
        """
        value = self._sources_edit
        self._sources_edit = None
        return value

    @property
    def is_dirty(self) -> bool:
        return self._text != self._saved_text

    @property
    def has_changes(self) -> bool:
        return self._text != self._original_text

    @property
    def owner_projected(self) -> bool:
        """Текст обновлён правкой черновика-владельца, а не resolved-планом."""
        return bool(self._owner_projected)

    @property
    def refresh_requested_revision(self) -> int:
        """Ревизия проекта, для которой уже запрошена фоновая пересборка."""
        return int(self._refresh_requested_revision)

    @property
    def refresh_applied_revision(self) -> int:
        """Последняя ревизия проекта, применённая фоновой пересборкой."""
        return int(self._refresh_applied_revision)

    def mark_refresh_requested(self, revision) -> None:
        self._refresh_requested_revision = int(revision)

    def mark_refresh_finished(self, revision, *, applied=False) -> None:
        revision = int(revision)
        if self._refresh_requested_revision == revision:
            self._refresh_requested_revision = -1
        if applied:
            self._refresh_applied_revision = revision

    @property
    def line_count(self) -> int:
        return self._text.count("\n") + 1

    @property
    def is_xml(self) -> bool:
        return self.document_format == "xml"

    def snapshot(self) -> ResolvedDraftInfo:
        return ResolvedDraftInfo(
            text=self._text,
            saved_text=self._saved_text,
            original_text=self._original_text,
            line_sources=tuple(self._line_sources),
            sections=sections_to_sdk(self.semantic_sections()),
        )

    def parsed_document(self):
        """Разобранная структура текущего текста или ``None``.

        Может быть передана в фоновую подготовку правки: объект
        рассматривается как read-only снимок.
        """
        return self._parsed

    # -------------------------------------------------- подписки
    def subscribe(self, callback) -> DocumentSubscription:
        self._subscribers.append(callback)
        return DocumentSubscription(callback, self)

    def _unsubscribe(self, callback):
        try:
            self._subscribers.remove(callback)
        except ValueError:
            pass

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def retain(self):
        """Удержать документ, пока им пользуется внешнее представление."""
        self._clients += 1

    def release(self):
        self._clients = max(0, self._clients - 1)

    @property
    def client_count(self) -> int:
        return self._clients

    def can_drop(self) -> bool:
        return (
            self._view is None
            and not self._subscribers
            and self._clients <= 0
        )

    # -------------------------------------------------- представления
    def bind_view(self, view):
        """Привязать текстовое представление (ResolvedView)."""
        self._view = view
        # У представления своя история; документная больше не нужна.
        self._undo_stack.clear()
        self._redo_stack.clear()

    def unbind_view(self, view=None):
        if view is None or self._view is view:
            self._view = None
        self._undo_stack.clear()
        self._redo_stack.clear()

    @property
    def has_view(self) -> bool:
        return self._view is not None

    # -------------------------------------------------- изменение текста
    def replace_text(
        self,
        text,
        line_sources=None,
        origin=None,
        sections=(),
        persist=True,
        atomic=False,
        focus_line=None,
        full=False,
        semantic_sections=None,
        owner_projected=False,
    ) -> bool:
        """Заменить весь текст (ввод в редакторе, перезагрузка проекта)."""
        normalized = normalize_text(text)

        # Инвариант: документ не может внезапно стать своей точной
        # двойной копией. Это защищает от ошибочного append во view и
        # не даёт такому тексту уйти в overlay/Resolver4.
        if (
            self._text
            and len(normalized) == len(self._text) * 2
            and normalized == self._text + self._text
        ):
            log.error(
                "ResolvedDocumentSession %s: отклонена замена текста его "
                "двойной копией.\n%s",
                self.tab_id,
                "".join(traceback.format_stack(limit=16)),
            )
            return False

        if line_sources is None:
            sources = fit_sources(
                self._line_sources,
                normalized.count("\n") + 1,
            )
        else:
            sources = fit_sources(
                line_sources,
                normalized.count("\n") + 1,
            )

        old_semantic = tuple(self._semantic_sections or ())
        old_stale = bool(self._semantic_stale)
        if semantic_sections is not None:
            new_semantic = sections_from_sdk(semantic_sections)
            new_stale = False
        else:
            new_semantic = old_semantic
            new_stale = bool(old_semantic)

        if normalized == self._text and sources == self._line_sources:
            if semantic_sections is not None:
                self._set_semantic_sections(
                    new_semantic,
                    stale=new_stale,
                )
            return False

        old = (self._text, self._line_sources)
        old_sources_edit = self._sources_edit
        old_owner_projected = bool(self._owner_projected)
        self._text = normalized
        self._line_sources = sources
        self._sources_edit = None
        self._spans = None
        self._span_by_name = None
        self._parsed = None
        self._set_semantic_sections(new_semantic, stale=new_stale)
        self._owner_projected = bool(owner_projected)
        self.revision += 1

        if persist and not self._persist_state(atomic=atomic):
            if atomic:
                self._text, self._line_sources = old
                self._sources_edit = old_sources_edit
                self._owner_projected = old_owner_projected
                self.revision -= 1
                self._spans = None
                self._span_by_name = None
                self._parsed = None
                self._set_semantic_sections(old_semantic, stale=old_stale)
                return False

        self._publish(
            sections,
            origin=origin,
            full=full,
            focus_line=focus_line or 0,
        )
        return True

    def apply_line_edit(
        self,
        action,
        line_number,
        text="",
        section=None,
        persist=True,
        prepared=None,
        parsed=None,
        semantic_sections=None,
    ) -> bool:
        """Точечная правка строки с транзакционной семантикой.

        Сначала вычисляется новое состояние, затем оно фиксируется.
        Если запись черновика не удалась, состояние и представление
        остаются прежними.

        ``prepared`` — готовые ``(new_text, new_sources)``, вычисленные
        в фоновом потоке. ``parsed`` — разобранная структура нового
        текста: она позволяет не разбирать весь ``system.ltx`` повторно
        в UI-потоке. ``semantic_sections`` — пересчитанная в фоне
        ядровая модель (``()`` явно помечает provenance недоступной).
        """
        if prepared is None:
            try:
                new_text, new_sources = apply_line_edit(
                    self._text,
                    self._line_sources,
                    action,
                    line_number,
                    text,
                )
            except ValueError as exc:
                self._log_fn(str(exc))
                return False
        else:
            new_text, new_sources = prepared

        if section is None:
            if action == "insert":
                section = self.section_at_line(max(1, int(line_number)))
            else:
                section = self.section_at_line(int(line_number))

        old_text = self._text
        old_sources = self._line_sources
        old_revision = self.revision
        old_spans = self._spans
        old_by_name = self._span_by_name
        old_parsed = self._parsed
        old_sources_edit = self._sources_edit
        old_owner_projected = bool(self._owner_projected)
        old_semantic = tuple(self._semantic_sections or ())
        old_stale = bool(self._semantic_stale)
        if semantic_sections is not None:
            new_semantic = tuple(semantic_sections or ())
            new_stale = False
        else:
            new_semantic = old_semantic
            new_stale = bool(old_semantic)

        if action == "insert":
            sources_edit = ("insert", int(line_number))
        elif action == "delete":
            sources_edit = ("delete", int(line_number) - 1)
        else:
            sources_edit = None

        self._text = new_text
        self._line_sources = new_sources
        self._sources_edit = sources_edit
        self._spans = None
        self._span_by_name = None
        self._parsed = parsed
        self._set_semantic_sections(new_semantic, stale=new_stale)
        self._owner_projected = False
        self.revision += 1

        if persist and not self._persist_state(atomic=True):
            self._text = old_text
            self._line_sources = old_sources
            self._sources_edit = old_sources_edit
            self._owner_projected = old_owner_projected
            self.revision = old_revision
            self._spans = old_spans
            self._span_by_name = old_by_name
            self._parsed = old_parsed
            self._set_semantic_sections(old_semantic, stale=old_stale)
            return False

        view = self._view
        if view is not None:
            applied = view.apply_line_edit(action, line_number, text)
            if not applied:
                # Откат уже зафиксированного состояния: представление
                # осталось прежним, значит и документ должен совпадать.
                self._text = old_text
                self._line_sources = old_sources
                self._sources_edit = old_sources_edit
                self._owner_projected = old_owner_projected
                self.revision = old_revision
                self._spans = old_spans
                self._span_by_name = old_by_name
                self._parsed = old_parsed
                self._set_semantic_sections(old_semantic, stale=old_stale)
                self._persist_state(atomic=False)
                return False
            view.set_dirty_state(self.is_dirty)
        else:
            old_lines = old_text.split("\n")
            index = int(line_number) - 1
            old_line = (
                old_lines[index]
                if 0 <= index < len(old_lines)
                else ""
            )
            old_source = (
                old_sources[index]
                if 0 <= index < len(old_sources)
                else None
            )
            self._remember(
                action,
                line_number,
                old_line,
                text,
                old_source,
                semantic_before=(old_semantic, old_stale),
                semantic_after=(new_semantic, new_stale),
            )

        self._publish((section,) if section else ())
        return True

    def _persist_state(self, atomic=True) -> bool:
        if self._persist is None:
            return True
        try:
            ok = bool(self._persist(self))
        except Exception as exc:
            log.exception("Не удалось обновить resolved-черновик")
            self._log_fn("Не удалось обновить черновик: %s" % exc)
            ok = False
        self.persist_error = not ok
        if not ok:
            self._log_fn(
                "Resolved-черновик не обновлён: изменения остались в документе"
            )
        return ok

    # -------------------------------------------------- семантика полей
    def _apply_field_result(self, result, persist=True) -> bool:
        return self.apply_line_edit(
            result.action,
            result.line_number,
            result.body,
            section=result.section,
            persist=persist,
            prepared=(result.new_text, result.new_sources),
            parsed=result.parsed,
        )

    def _require_xml_field_edit(self, operation) -> None:
        if self.is_xml:
            return
        raise ValueError(
            "%s разрешена только для XML resolved-документа; "
            "LTX-правки полей идут через impact/owner-конвейер" % operation
        )

    def apply_field_edit(self, section, key, new_value, persist=True) -> bool:
        """Заменить значение поля или добавить его в секцию (только XML)."""
        self._require_xml_field_edit("Правка поля")
        key = str(key or "").strip()
        if not key:
            return False
        try:
            result = edit_ltx_field(
                self._text,
                self._line_sources,
                section,
                key,
                new_value,
                action="set",
                parsed=self._parsed,
            )
        except ValueError:
            return False
        return self._apply_field_result(result, persist)

    def delete_field(self, section, key, persist=True) -> bool:
        self._require_xml_field_edit("Удаление поля")
        try:
            result = edit_ltx_field(
                self._text,
                self._line_sources,
                section,
                key,
                action="delete",
                parsed=self._parsed,
            )
        except ValueError:
            return False
        return self._apply_field_result(result, persist)

    def rename_field(
        self,
        section,
        old_key,
        new_key,
        new_value,
        persist=True,
    ) -> bool:
        """Переименовать поле, найдя его по секции и старому ключу (XML)."""
        self._require_xml_field_edit("Переименование поля")
        new_key = str(new_key or "").strip()
        if not new_key:
            return False
        try:
            result = edit_ltx_field(
                self._text,
                self._line_sources,
                section,
                new_key,
                new_value,
                action="set",
                old_key=old_key,
                parsed=self._parsed,
            )
        except ValueError:
            return False
        return self._apply_field_result(result, persist)

    def insert_field(
        self,
        section,
        key,
        value,
        after_key=None,
        persist=True,
    ) -> bool:
        self._require_xml_field_edit("Вставка поля")
        key = str(key or "").strip()
        if not key:
            return False
        try:
            result = edit_ltx_field(
                self._text,
                self._line_sources,
                section,
                key,
                value,
                action="insert",
                after_key=after_key,
                parsed=self._parsed,
            )
        except ValueError:
            return False
        return self._apply_field_result(result, persist)

    def apply_field_batch(
        self,
        prepared,
        persist=True,
        owner_projected=False,
    ) -> bool:
        """Атомарно применить подготовленный пакет правок полей."""
        if not isinstance(prepared, PreparedFieldBatch):
            raise TypeError("Ожидался PreparedFieldBatch")
        new_text = normalize_text(prepared.new_text)
        new_sources = fit_sources(
            prepared.new_sources,
            new_text.count("\n") + 1,
        )
        old_semantic = tuple(self._semantic_sections or ())
        old_stale = bool(self._semantic_stale)
        if prepared.semantic_sections is not None:
            new_semantic = tuple(prepared.semantic_sections or ())
            new_stale = False
        else:
            new_semantic = old_semantic
            new_stale = bool(old_semantic)
        if new_text == self._text and new_sources == self._line_sources:
            if prepared.semantic_sections is not None:
                self._set_semantic_sections(new_semantic, stale=new_stale)
                self._owner_projected = bool(owner_projected)
                self._publish(prepared.sections)
                return True
            return False

        old_text = self._text
        old_sources = self._line_sources
        old_revision = self.revision
        old_spans = self._spans
        old_by_name = self._span_by_name
        old_parsed = self._parsed
        old_sources_edit = self._sources_edit
        old_owner_projected = bool(self._owner_projected)

        self._text = new_text
        self._line_sources = new_sources
        self._sources_edit = None
        self._spans = None
        self._span_by_name = None
        self._parsed = None
        self._set_semantic_sections(new_semantic, stale=new_stale)
        self._owner_projected = bool(owner_projected)
        self.revision += 1

        if persist and not self._persist_state(atomic=True):
            self._text = old_text
            self._line_sources = old_sources
            self.revision = old_revision
            self._spans = old_spans
            self._span_by_name = old_by_name
            self._parsed = old_parsed
            self._sources_edit = old_sources_edit
            self._owner_projected = old_owner_projected
            self._set_semantic_sections(old_semantic, stale=old_stale)
            return False

        view = self._view
        if view is not None:
            applied = view.apply_batch_line_edits(prepared.line_ops)
            if not applied:
                self._text = old_text
                self._line_sources = old_sources
                self.revision = old_revision
                self._spans = old_spans
                self._span_by_name = old_by_name
                self._parsed = old_parsed
                self._sources_edit = old_sources_edit
                self._owner_projected = old_owner_projected
                self._set_semantic_sections(old_semantic, stale=old_stale)
                self._persist_state(atomic=False)
                return False
            view.set_dirty_state(self.is_dirty)
        else:
            self._undo_stack.append(
                (
                    "batch",
                    old_text,
                    old_sources,
                    new_text,
                    new_sources,
                    tuple(prepared.sections or ()),
                    (old_semantic, old_stale),
                    (new_semantic, new_stale),
                )
            )
            self._redo_stack.clear()

        self._publish(prepared.sections)
        return True

    # -------------------------------------------------- индекс секций
    def _build_spans(self):
        # Единственный LTX-парсер живёт в core. Здесь только кэшируем
        # результат, чтобы навигация и правки не разбирали текст повторно.
        self._parsed = (
            None
            if self.is_xml
            else parse_ltx_document(self._text)
        )
        self._spans = []
        self._span_by_name = {}

    def _ensure_spans(self):
        if self._parsed is None and not self.is_xml:
            self._build_spans()

    def section_at_line(self, line_number) -> Optional[str]:
        """Секция, в которой находится строка (1-based), или ``None``."""
        self._ensure_spans()
        if self._parsed is None:
            return None
        try:
            return self._parsed.section_at_line(int(line_number))
        except (TypeError, ValueError):
            return None

    def section_bounds(self, section) -> Optional[tuple]:
        """Границы секции ``(start, end)``, 1-based, ``end`` исключающая."""
        self._ensure_spans()
        if self._parsed is None:
            return None
        return self._parsed.section_bounds(section)

    def section_block(self, section) -> Optional[tuple]:
        """Текст блока секции и смещение строк (без полного копирования)."""
        self._ensure_spans()
        if self._parsed is None:
            return None
        return self._parsed.section_block(section)

    def section_names(self):
        self._ensure_spans()
        if self._parsed is None:
            return ()
        result = []
        seen = set()
        for name, _line in self._parsed.headers:
            if name in seen:
                continue
            seen.add(name)
            result.append(name)
        return tuple(result)

    def field_line(self, section, key) -> int:
        """Номер строки поля в секции (последнее вхождение) или 0."""
        self._ensure_spans()
        if self._parsed is None:
            return 0
        return self._parsed.field_line(section, key)

    # -------------------------------------------------- сохранение
    def mark_saved(self, text=None) -> bool:
        new_saved = normalize_text(
            self._text if text is None else text
        )
        # Устаревший текст сохранения не должен откатывать baseline
        # документа, который уже ушёл вперёд.
        if new_saved != self._text:
            return False
        if new_saved == self._saved_text:
            return False
        self._saved_text = new_saved
        return True

    def save(self) -> bool:
        if self._save is None:
            return False
        try:
            ok = bool(self._save(self))
        except Exception as exc:
            log.exception("Не удалось сохранить resolved-документ")
            self._log_fn("Не удалось сохранить документ: %s" % exc)
            return False
        if ok:
            self.mark_saved()
        return ok

    def reset(
        self,
        text,
        line_sources=None,
        saved_text=None,
        original_text=None,
        persist=False,
        semantic_sections=None,
        owner_projected=False,
    ) -> bool:
        """Полная перезагрузка состояния (lifecycle; через ``ResetIntent``)."""
        original = (
            self._original_text
            if original_text is None
            else normalize_text(original_text)
        )
        text = collapse_duplicated_text(normalize_text(text), original)
        if saved_text is not None:
            self._saved_text = collapse_duplicated_text(
                normalize_text(saved_text),
                original,
            )
        if original_text is not None:
            self._original_text = original
        return self.replace_text(
            text,
            line_sources=line_sources,
            persist=persist,
            atomic=False,
            sections=(),
            full=True,
            semantic_sections=semantic_sections,
            owner_projected=owner_projected,
        )

    # -------------------------------------------------- undo/redo
    def _remember(
        self,
        action,
        line_number,
        old_line,
        new_line,
        old_source=None,
        semantic_before=None,
        semantic_after=None,
    ):
        self._undo_stack.append(
            (
                action,
                int(line_number),
                old_line,
                new_line,
                old_source,
                semantic_before,
                semantic_after,
            )
        )
        self._redo_stack.clear()

    def undo(self) -> bool:
        view = self._view
        if view is not None:
            view.undo()
            self._mark_semantic_stale()
            return True
        if not self._undo_stack:
            return False

        entry = self._undo_stack.pop()
        if entry and entry[0] == "batch":
            (
                _tag,
                old_text,
                old_sources,
                _new_text,
                _new_sources,
                sections,
                semantic_before,
                _semantic_after,
            ) = entry
            ok = self._restore_batch_state(
                old_text,
                old_sources,
                sections,
                semantic_state=semantic_before,
            )
            if ok:
                self._redo_stack.append(entry)
            return ok
        (
            action,
            line_number,
            old_line,
            new_line,
            old_source,
            semantic_before,
            _semantic_after,
        ) = entry

        if action == "replace":
            ok = self._replay(
                "replace",
                line_number,
                old_line,
                semantic_state=semantic_before,
            )
        elif action == "insert":
            ok = self._replay(
                "delete",
                line_number + 1,
                "",
                semantic_state=semantic_before,
            )
        elif action == "delete":
            ok = self._replay(
                "insert",
                line_number - 1,
                old_line,
                line_source=old_source,
                semantic_state=semantic_before,
            )
        else:
            ok = False

        if ok:
            self._redo_stack.append(entry)
        return ok

    def redo(self) -> bool:
        view = self._view
        if view is not None:
            view.redo()
            self._mark_semantic_stale()
            return True
        if not self._redo_stack:
            return False

        entry = self._redo_stack.pop()
        if entry and entry[0] == "batch":
            (
                _tag,
                _old_text,
                _old_sources,
                new_text,
                new_sources,
                sections,
                _semantic_before,
                semantic_after,
            ) = entry
            ok = self._restore_batch_state(
                new_text,
                new_sources,
                sections,
                semantic_state=semantic_after,
            )
            if ok:
                self._undo_stack.append(entry)
            return ok
        (
            action,
            line_number,
            _old_line,
            new_line,
            _old_source,
            _semantic_before,
            semantic_after,
        ) = entry

        if action == "replace":
            ok = self._replay(
                "replace",
                line_number,
                new_line,
                semantic_state=semantic_after,
            )
        elif action == "insert":
            ok = self._replay(
                "insert",
                line_number,
                new_line,
                semantic_state=semantic_after,
            )
        elif action == "delete":
            ok = self._replay(
                "delete",
                line_number,
                "",
                semantic_state=semantic_after,
            )
        else:
            ok = False

        if ok:
            self._undo_stack.append(entry)
        return ok

    def _restore_batch_state(
        self,
        text,
        sources,
        sections,
        semantic_state=None,
    ) -> bool:
        """Восстановить состояние batch-правки для undo/redo без представления."""
        normalized = normalize_text(text)
        fitted = fit_sources(
            sources,
            normalized.count("\n") + 1,
        )
        old_text = self._text
        old_sources = self._line_sources
        old_revision = self.revision
        old_spans = self._spans
        old_by_name = self._span_by_name
        old_parsed = self._parsed
        old_sources_edit = self._sources_edit
        old_semantic = tuple(self._semantic_sections or ())
        old_stale = bool(self._semantic_stale)
        if semantic_state is None:
            new_semantic = old_semantic
            new_stale = bool(old_semantic)
        else:
            new_semantic = tuple(semantic_state[0] or ())
            new_stale = bool(semantic_state[1])

        self._text = normalized
        self._line_sources = fitted
        self._sources_edit = None
        self._spans = None
        self._span_by_name = None
        self._parsed = None
        self._set_semantic_sections(new_semantic, stale=new_stale)
        self.revision += 1

        if not self._persist_state(atomic=True):
            self._text = old_text
            self._line_sources = old_sources
            self.revision = old_revision
            self._spans = old_spans
            self._span_by_name = old_by_name
            self._parsed = old_parsed
            self._sources_edit = old_sources_edit
            self._set_semantic_sections(old_semantic, stale=old_stale)
            return False

        self._publish(tuple(sections or ()))
        return True

    def _replay(
        self,
        action,
        line_number,
        text,
        line_source=None,
        semantic_state=None,
    ) -> bool:
        """Применить правку истории, не записывая её снова."""
        try:
            new_text, new_sources = apply_line_edit(
                self._text,
                self._line_sources,
                action,
                line_number,
                text,
            )
        except ValueError:
            return False

        if (
            action == "insert"
            and line_source is not None
            and 0 <= int(line_number) < len(new_sources)
        ):
            sources = list(new_sources)
            sources[int(line_number)] = line_source
            new_sources = tuple(sources)

        old_text = self._text
        old_sources = self._line_sources
        old_revision = self.revision
        old_semantic = tuple(self._semantic_sections or ())
        old_stale = bool(self._semantic_stale)
        if semantic_state is None:
            new_semantic = old_semantic
            new_stale = bool(old_semantic)
        else:
            new_semantic = tuple(semantic_state[0] or ())
            new_stale = bool(semantic_state[1])

        self._text = new_text
        self._line_sources = new_sources
        self._spans = None
        self._span_by_name = None
        self._parsed = None
        self._set_semantic_sections(new_semantic, stale=new_stale)
        self.revision += 1

        if not self._persist_state(atomic=True):
            self._text = old_text
            self._line_sources = old_sources
            self.revision = old_revision
            self._spans = None
            self._span_by_name = None
            self._parsed = None
            self._set_semantic_sections(old_semantic, stale=old_stale)
            return False

        view = self._view
        if view is not None:
            view.apply_line_edit(action, line_number, text)
            view.set_dirty_state(self.is_dirty)

        section = self.section_at_line(line_number)
        self._publish((section,) if section else ())
        return True

    # -------------------------------------------------- события
    def _publish(self, sections, origin=None, full=False, focus_line=0):
        sections = tuple(
            str(section).strip().lower()
            for section in (sections or ())
            if str(section or "").strip()
        )

        from sdk.features.documents import ResolvedDocumentChange

        change = ResolvedDocumentChange(
            tab_id=self.tab_id,
            revision=self.revision,
            sections=sections,
            full=bool(full),
            focus_line=int(focus_line or 0),
        )

        for callback in list(self._subscribers):
            try:
                callback(change)
            except Exception:
                log.exception("Подписчик документа упал")

        if self._events is None:
            return

        try:
            self._events.publish(Events.RESOLVED_DOCUMENT_CHANGED, change)
        except Exception:
            log.exception("Не удалось опубликовать изменение документа")

# -*- coding: utf-8 -*-
"""DLTX Override: полная копия LTX-файла-победителя строки.

В общем случае режим не формирует DLTX-дельту. Он берёт физический
LTX-файл, в котором находится изменённая строка (победитель), и записывает
его полную копию с заменённой строкой. Победителем может быть корневой
файл, include-файл или чужой DLTX-патч: в опасном режиме Override его файл
тоже перезаписывается.

Если изменённое значение наследуется из другой секции и явной строки в
редактируемой секции нет, полная копия файла не может выразить такую
правку простой заменой строки. Если целевая секция есть в файле-победителе,
в её копию добавляется локальное переопределение; если секции нет, для
этого изменения формируется DLTX-дельта, а файл-победитель не копируется.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from runtime_guard import heavy_operation

from core.patching.ltx.changes import (
    ResolvedLineChange,
    analyze_resolved_changes,
    inherited_value_copies,
    line_context,
    line_source_identity,
)
from core.patching.ltx.diff import DocumentChange
from core.patching.ltx.document import (
    parse_key_line,
    parse_ltx_document,
    parse_value,
)
from core.patching.ltx.formatting import format_ltx_indentation
from core.patching.ltx.generator import DltxGenerator, PatchGenerationError
from core.patching.ltx.source import (
    apply_replacements,
    insert_section_lines,
    read_ltx,
    resolve_source_path,
    value_from_new_line,
    winner_relative_path,
)
from core.patching.models import (
    GeneratedPatch,
    PatchFile,
    PatchIssue,
    PatchOptions,
    PatchPlan,
    PatchTarget,
    VerificationCheck,
    VerificationResult,
)
from core.patching.targets import (
    choose_load_last_suffix,
    existing_patch_names,
    patch_file_rel,
    preferred_suffix,
    resolve_patch_target,
)
from core.tools.fs import strip_comments
from core.tools.paths import path_key


class LtxOverrideError(Exception):
    """LTX Override нельзя построить."""


@dataclass(frozen=True)
class LtxOverrideResult:
    plan: PatchPlan
    generated: GeneratedPatch


def _line_value(line: str) -> Optional[str]:
    """Значение ключа из физической LTX-строки или ``None``."""
    clean = strip_comments(str(line or "")).strip()
    parsed = parse_key_line(clean)
    if parsed is None:
        return None

    operation, _key, raw_value, has_value = parsed
    if operation != "set" or not has_value:
        return None

    value, _inside = parse_value(raw_value)
    return value


def _fallback_reason(source, winner: Optional[Path], section: str) -> str:
    if source is None:
        return "владелец строки неизвестен"
    if winner is None:
        return "файл-победитель не найден"
    return "в файле-победителе нет блока [%s]" % section


class LtxOverrideService:
    """Планирование полной копии и DLTX-фолбэка."""

    @heavy_operation("LtxOverrideService.plan")
    def plan(
        self,
        source_path,
        baseline_text: str,
        edited_text: str,
        line_sources=(),
        forest=None,
        options: Optional[PatchOptions] = None,
        resolved: bool = False,
    ) -> LtxOverrideResult:
        source_path = Path(source_path)
        options = options or PatchOptions()
        config_dir = (
            Path(getattr(forest, "scan_dir"))
            if forest is not None and getattr(forest, "scan_dir", None)
            else source_path.parent
        )

        if source_path.suffix.lower() != ".ltx":
            raise LtxOverrideError(
                "DLTX Override поддерживает только .ltx: %s" % source_path
            )

        warnings: List[PatchIssue] = []
        issues: List[PatchIssue] = []
        changes: List[DocumentChange] = []
        replacements: Dict[Path, Dict[int, str]] = {}
        section_inserts: Dict[Path, Dict[str, List[str]]] = {}
        source_by_winner: Dict[Path, object] = {}
        documents = {}
        semantic_changes: Dict[Tuple[str, str], DocumentChange] = {}
        delta_changes: Dict[Tuple[str, str], DocumentChange] = {}

        def document_for(path: Path):
            document = documents.get(path)
            if document is None and path.is_file():
                text, _encoding = read_ltx(path)
                document = parse_ltx_document(text, source_path=path)
                documents[path] = document
            return document

        if not resolved:
            # Сырой файл: все строки — оригинальные, копируем файл целиком.
            replacements[source_path] = {}
            changes.append(
                DocumentChange(
                    kind="override_file",
                    section="",
                    risk="confirm",
                    note="Полная копия изменённого LTX-файла",
                )
            )
        else:
            old_lines = str(baseline_text or "").replace(
                "\r\n", "\n"
            ).replace("\r", "\n").split("\n")
            new_lines = str(edited_text or "").replace(
                "\r\n", "\n"
            ).replace("\r", "\n").split("\n")

            sources = list(line_sources or ())
            sections, keys, section_lines, _key_lines = line_context(
                old_lines
            )
            resolved_context = (sections, keys, section_lines)
            if len(old_lines) == len(new_lines):
                # Для system.ltx в миллион строк полный SequenceMatcher
                # недопустимо дорог. При равном числе строк это просто
                # построчная замена.
                resolved_changes = []
                for index, (old_line, new_line) in enumerate(
                    zip(old_lines, new_lines)
                ):
                    if old_line == new_line:
                        continue
                    resolved_changes.append(
                        ResolvedLineChange(
                            line_number=index + 1,
                            old_line=old_line,
                            new_line=new_line,
                            section=(
                                sections[index]
                                if index < len(sections)
                                else None
                            ),
                            key=(
                                keys[index] if index < len(keys) else None
                            ),
                            source=(
                                sources[index]
                                if index < len(sources)
                                else None
                            ),
                            kind="value",
                        )
                    )
            else:
                resolved_changes = list(
                    analyze_resolved_changes(
                        baseline_text,
                        edited_text,
                        line_sources,
                        allow_key_insertions=True,
                    ).changes
                )

            value_changes = [
                change for change in resolved_changes
                if change.kind == "value"
                and change.section
                and change.key
            ]
            intended_value_keys = {
                (str(change.section).lower(), str(change.key).lower())
                for change in value_changes
            }
            inherited_index = {}
            for copy in inherited_value_copies(
                baseline_text,
                line_sources,
                value_changes,
                lines=old_lines,
                context=resolved_context,
            ):
                ident = line_source_identity(copy.source)
                inherited_index.setdefault(
                    (ident, str(copy.key).lower()),
                    [],
                ).append(copy)
            preserved_keys = set()
            section_winner_cache = {}

            def section_winner_for(
                section_name,
                header_source,
                header_line_number,
            ):
                """Найти файл, объявляющий секцию-наследник.

                Заголовок resolved-секции может ссылаться на файл-предок
                (первый item секции), а не на файл, где секция реально
                объявлена. Поэтому при отсутствии секции в файле заголовка
                ищем среди источников строк этой секции файл, который её
                содержит.
                """
                key = str(section_name or "").strip().lower()
                if key in section_winner_cache:
                    return section_winner_cache[key]
                candidates = []
                if header_source is not None:
                    candidates.append(header_source)
                if header_line_number > 0:
                    start = int(header_line_number) - 1
                    index = start
                    while index < len(old_lines):
                        if index > start:
                            current = (
                                sections[index]
                                if index < len(sections)
                                else None
                            )
                            if str(current or "").strip().lower() != key:
                                break
                        if index < len(sources) and sources[index] is not None:
                            candidates.append(sources[index])
                        index += 1
                tried = set()
                for candidate_source in candidates:
                    candidate = resolve_source_path(
                        candidate_source,
                        source_path,
                        forest=forest,
                        config_dir=config_dir,
                    )
                    if candidate is None:
                        continue
                    candidate = Path(candidate)
                    candidate_key = path_key(candidate)
                    if candidate_key in tried:
                        continue
                    tried.add(candidate_key)
                    candidate_document = document_for(candidate)
                    if (
                        candidate_document is not None
                        and candidate_document.section(section_name)
                        is not None
                    ):
                        result = (candidate, candidate_source)
                        section_winner_cache[key] = result
                        return result
                section_winner_cache[key] = (None, None)
                return (None, None)

            for change in resolved_changes:
                if change.kind not in ("value", "add_key"):
                    warnings.append(
                        PatchIssue(
                            code="ltx_override_structural",
                            message=(
                                "Строка %d: структурная правка не "
                                "поддержана Override" % change.line_number
                            ),
                            severity="warning",
                        )
                    )
                    continue

                if not change.section or not change.key:
                    warnings.append(
                        PatchIssue(
                            code="ltx_override_no_context",
                            message=(
                                "Строка %d: не удалось определить секцию "
                                "или ключ" % change.line_number
                            ),
                            severity="warning",
                        )
                    )
                    continue

                key, value = value_from_new_line(change)
                if key is None:
                    warnings.append(
                        PatchIssue(
                            code="ltx_override_not_value",
                            message=(
                                "Строка %d: новая строка не является "
                                "заменой значения ключа"
                                % change.line_number
                            ),
                            severity="warning",
                            section=change.section,
                            key=change.key,
                        )
                    )
                    continue

                section = str(change.section)
                source = change.source
                source_kind = getattr(source, "kind", None)

                if change.kind == "add_key":
                    winner, winner_source = section_winner_for(
                        section,
                        change.header_source,
                        change.header_line_number,
                    )
                    if winner is not None:
                        winner = Path(winner)
                        winner_document = document_for(winner)
                        if (
                            winner_document is None
                            or winner_document.section(section) is None
                        ):
                            winner = None
                            winner_source = None
                    if winner is not None:
                        replacements.setdefault(winner, {})
                        source_by_winner.setdefault(
                            winner,
                            winner_source or change.header_source,
                        )
                        section_inserts.setdefault(
                            winner,
                            {},
                        ).setdefault(section, []).append(
                            change.new_line
                        )
                        if getattr(winner_source, "kind", None) == "patch":
                            warnings.append(
                                PatchIssue(
                                    code="ltx_override_dltx_patch_winner",
                                    message=(
                                        "Строка %d: победитель — "
                                        "DLTX-патч '%s'. Опасный режим "
                                        "Override перезапишет этот патч "
                                        "своим файлом."
                                        % (
                                            change.line_number,
                                            getattr(
                                                winner_source,
                                                "display",
                                                "",
                                            )
                                            or getattr(
                                                winner_source,
                                                "path",
                                                "?",
                                            ),
                                        )
                                    ),
                                    severity="warning",
                                    section=section,
                                    key=key,
                                )
                            )
                        semantic_changes[
                            (section.lower(), key.lower())
                        ] = DocumentChange(
                            kind="add_key",
                            section=section,
                            key=key,
                            old_value=None,
                            new_value=value,
                            risk="confirm",
                            line_after=0,
                            note="Добавлено в [%s] файла %s"
                            % (section, winner.name),
                        )
                        continue

                    fallback_change = DocumentChange(
                        kind="add_key",
                        section=section,
                        key=key,
                        old_value=None,
                        new_value=value,
                        risk="confirm",
                        note=(
                            "DLTX-фолбэк: секция не найдена в "
                            "файлах-победителях"
                        ),
                    )
                    delta_changes[
                        (section.lower(), key.lower())
                    ] = fallback_change
                    semantic_changes[
                        (section.lower(), key.lower())
                    ] = fallback_change
                    warnings.append(
                        PatchIssue(
                            code="ltx_override_dltx_fallback",
                            message=(
                                "Строка %d: [%s] %s — ключ добавлен "
                                "DLTX-патчем: секция не найдена в "
                                "файлах-победителях"
                                % (
                                    change.line_number,
                                    section,
                                    key,
                                )
                            ),
                            severity="warning",
                            section=section,
                            key=key,
                        )
                    )
                    continue

                if source is None:
                    warnings.append(
                        PatchIssue(
                            code="ltx_override_no_source",
                            message=(
                                "Строка %d: неизвестен файл-победитель; "
                                "используется открытый файл или "
                                "DLTX-фолбэк"
                                % change.line_number
                            ),
                            severity="warning",
                        )
                    )

                winner = None
                if source is not None:
                    if source_kind == "original":
                        winner = source_path
                    else:
                        winner = resolve_source_path(
                            source,
                            source_path,
                            forest=forest,
                            config_dir=config_dir,
                        )
                        if winner is None:
                            fallback = getattr(source, "path", None)
                            if (
                                fallback is not None
                                and Path(fallback).is_file()
                            ):
                                winner = Path(fallback)
                        if winner is None:
                            warnings.append(
                                PatchIssue(
                                    code="ltx_override_winner_missing",
                                    message=(
                                        "Строка %d: не удалось определить "
                                        "файл победителя '%s'"
                                        % (
                                            change.line_number,
                                            getattr(
                                                source,
                                                "display",
                                                "",
                                            )
                                            or getattr(
                                                source,
                                                "path",
                                                "?",
                                            ),
                                        )
                                    ),
                                    severity="warning",
                                )
                            )
                elif source_path.is_file():
                    # Владелец неизвестен: пробуем открытый файл, но
                    # только как файл с явной строкой целевой секции.
                    winner = source_path

                if winner is None and source_path.is_file():
                    # Владелец не найден: текущий файл — последний шанс
                    # записать изменение в существующую секцию.
                    winner = source_path

                target_file: Optional[Path] = None
                target_line = 0

                if winner is not None:
                    winner = Path(winner)
                    document = document_for(winner)
                    if document is not None:
                        target_line = document.field_line(
                            section,
                            change.key,
                        )
                        if target_line > 0:
                            target_file = winner
                        elif document.section(section) is not None:
                            # Секция в файле есть, но ключ наследуется.
                            # Добавляем локальное переопределение в неё,
                            # не трогая секцию-предка.
                            target_file = winner
                            view = document.section_view(section)
                            if change.key.lower() in view.list_ops:
                                warnings.append(
                                    PatchIssue(
                                        code="ltx_override_list_operation",
                                        message=(
                                            "Строка %d: [%s] %s уже "
                                            "участвует в операции >/<; "
                                            "добавление значения может "
                                            "изменить семантику списка"
                                            % (
                                                change.line_number,
                                                section,
                                                change.key,
                                            )
                                        ),
                                        severity="warning",
                                        section=section,
                                        key=change.key,
                                    )
                                )

                if target_file is not None:
                    replacements.setdefault(target_file, {})
                    source_by_winner[target_file] = source

                    if source_kind == "patch":
                        warnings.append(
                            PatchIssue(
                                code="ltx_override_dltx_patch_winner",
                                message=(
                                    "Строка %d: победитель — DLTX-патч "
                                    "'%s'. Опасный режим Override "
                                    "перезапишет этот патч своим файлом."
                                    % (
                                        change.line_number,
                                        getattr(source, "display", "")
                                        or getattr(
                                            source,
                                            "path",
                                            "?",
                                        ),
                                    )
                                ),
                                severity="warning",
                            )
                        )

                    if target_line > 0:
                        replacements[target_file][
                            target_line
                        ] = change.new_line
                        note = "Строка %d из %s" % (
                            target_line,
                            target_file.name,
                        )
                        line_after = target_line
                        ident = line_source_identity(change.source)
                        for copy in inherited_index.get(
                            (ident, str(change.key).lower()),
                            (),
                        ):
                            copy_section = str(copy.section or "").strip()
                            if not copy_section:
                                continue
                            if copy_section.lower() == section.lower():
                                continue
                            copy_key = (
                                copy_section.lower(),
                                str(copy.key).lower(),
                            )
                            if copy_key in intended_value_keys:
                                continue
                            if copy_key in preserved_keys:
                                continue
                            preserved_keys.add(copy_key)
                            copy_winner, copy_source = section_winner_for(
                                copy_section,
                                copy.header_source,
                                copy.header_line_number,
                            )
                            if (
                                copy_winner is None
                                and document is not None
                                and document.section(copy_section)
                                is not None
                            ):
                                copy_winner = winner
                                copy_source = change.source
                            copy_document = None
                            if copy_winner is not None:
                                copy_document = document_for(copy_winner)
                                if (
                                    copy_document is None
                                    or copy_document.section(copy_section)
                                    is None
                                ):
                                    copy_winner = None
                                    copy_document = None
                            if copy_winner is None:
                                issues.append(
                                    PatchIssue(
                                        code=(
                                            "ltx_override_inherited_"
                                            "preserve_failed"
                                        ),
                                        message=(
                                            "Не удалось сохранить "
                                            "унаследованное значение "
                                            "[%s] %s: секция не найдена "
                                            "в файле-победителе"
                                            % (copy_section, copy.key)
                                        ),
                                        severity="error",
                                        section=copy_section,
                                        key=copy.key,
                                    )
                                )
                                continue
                            if (
                                copy_document.field_line(
                                    copy_section,
                                    copy.key,
                                ) > 0
                            ):
                                continue
                            section_inserts.setdefault(
                                copy_winner,
                                {},
                            ).setdefault(copy_section, []).append(
                                str(copy.old_line or "").strip()
                            )
                            source_by_winner.setdefault(
                                copy_winner,
                                copy_source or change.source,
                            )
                    else:
                        section_inserts.setdefault(
                            target_file,
                            {},
                        ).setdefault(section, []).append(
                            change.new_line
                        )
                        note = "Добавлено в [%s] файла %s" % (
                            section,
                            target_file.name,
                        )
                        line_after = 0
                        warnings.append(
                            PatchIssue(
                                code="ltx_override_inherited_insert",
                                message=(
                                    "Строка %d: [%s] %s — значение "
                                    "унаследовано; добавлено локальное "
                                    "переопределение в [%s] файла %s"
                                    % (
                                        change.line_number,
                                        section,
                                        change.key,
                                        section,
                                        target_file.name,
                                    )
                                ),
                                severity="warning",
                                section=section,
                                key=change.key,
                            )
                        )

                    semantic_changes[
                        (section.lower(), change.key.lower())
                    ] = DocumentChange(
                        kind="set_key",
                        section=section,
                        key=change.key,
                        old_value=_line_value(change.old_line),
                        new_value=value,
                        risk="confirm",
                        line_after=line_after,
                        note=note,
                    )
                    continue

                # В файле-победителе нет целевой секции: полная копия
                # изменила бы секцию-предка. Выражаем изменение DLTX-дельтой.
                fallback_change = DocumentChange(
                    kind="set_key",
                    section=section,
                    key=change.key,
                    old_value=_line_value(change.old_line),
                    new_value=value,
                    risk="confirm",
                    note="DLTX-фолбэк: явной строки в целевой секции нет",
                )
                delta_changes[
                    (section.lower(), change.key.lower())
                ] = fallback_change
                semantic_changes[
                    (section.lower(), change.key.lower())
                ] = fallback_change
                warnings.append(
                    PatchIssue(
                        code="ltx_override_dltx_fallback",
                        message=(
                            "Строка %d: [%s] %s — %s; изменение "
                            "выражено DLTX-патчем, файл-победитель "
                            "не изменяется"
                            % (
                                change.line_number,
                                section,
                                change.key,
                                _fallback_reason(
                                    source,
                                    winner,
                                    section,
                                ),
                            )
                        ),
                        severity="warning",
                        section=section,
                        key=change.key,
                    )
                )

        if not replacements and not delta_changes:
            raise LtxOverrideError(
                "Нет изменений строк, которые можно выразить "
                "LTX-файлом или DLTX-патчем"
            )

        files: List[PatchFile] = []
        checks: List[VerificationCheck] = []
        issues = list(warnings) + issues
        delta_file: Optional[PatchFile] = None
        delta_target: Optional[PatchTarget] = None

        winners = list(replacements)
        for extra_winner in section_inserts:
            if extra_winner not in replacements:
                winners.append(extra_winner)
        for winner in winners:
            line_map = replacements.get(winner, {})
            if not winner.is_file():
                issues.append(
                    PatchIssue(
                        code="ltx_override_winner_missing",
                        message="Файл-победитель не найден: %s" % winner,
                        severity="error",
                    )
                )
                continue

            inserts = section_inserts.get(winner, {})
            # 1-based номера строк в итоговом тексте. Замены не меняют
            # количество строк; вставка сдвигает все отмеченные строки
            # ниже неё, поэтому карту ведём в одной координате.
            changed_lines = set(line_map)
            raw_text: Optional[str] = None

            if line_map or inserts:
                text, encoding = apply_replacements(winner, line_map)
                insert_failed = False
                for section, lines in inserts.items():
                    updated, numbers = insert_section_lines(
                        text,
                        section,
                        lines,
                    )
                    if updated is None:
                        insert_failed = True
                        break
                    if numbers:
                        first = int(numbers[0])
                        count = len(numbers)
                        changed_lines = {
                            line + count if line >= first else line
                            for line in changed_lines
                        }
                        changed_lines.update(
                            int(number) for number in numbers
                        )
                    text = updated
                if insert_failed:
                    issues.append(
                        PatchIssue(
                            code="ltx_override_insert_failed",
                            message=(
                                "Не удалось вставить строку в секцию "
                                "файла %s" % winner
                            ),
                            severity="error",
                        )
                    )
                    continue
                # Проверка ниже сравнивает исходную копию без
                # переформатирования. Патчу отдаём уже выровненный текст:
                # меняются только ведущие пробелы ключей, число строк и
                # карта changed_lines остаются прежними.
                raw_text = text
                text = format_ltx_indentation(text)
            else:
                _original, encoding = read_ltx(winner)
                text = edited_text

            rel = winner_relative_path(
                source_by_winner.get(winner),
                winner,
                forest=forest,
                config_dir=config_dir,
            )
            if not str(rel):
                issues.append(
                    PatchIssue(
                        code="ltx_override_path",
                        message="Не удалось определить путь %s" % winner,
                        severity="error",
                    )
                )
                continue

            files.append(
                PatchFile(
                    relative_path=Path("gamedata") / "configs" / rel,
                    text=text,
                    encoding=encoding,
                    change_lines=tuple(
                        line - 1 for line in sorted(changed_lines)
                    ),
                )
            )

            # Проверка: повторяем замену и вставку из оригинала.
            if line_map or inserts:
                expected, _encoding = apply_replacements(
                    winner,
                    line_map,
                )
                ok = True
                for section, lines in inserts.items():
                    expected, _numbers = insert_section_lines(
                        expected,
                        section,
                        lines,
                    )
                    if expected is None:
                        ok = False
                        break
                if ok:
                    ok = expected == raw_text
            else:
                ok = True
            checks.append(
                VerificationCheck(
                    name="override:%s" % winner.name,
                    ok=ok,
                    detail=(
                        "Полная копия совпадает с ожидаемой"
                        if ok
                        else "Полная копия не совпала с ожидаемой"
                    ),
                )
            )
            if not ok:
                issues.append(
                    PatchIssue(
                        code="ltx_override_mismatch",
                        message="Полная копия %s не совпала" % winner.name,
                        severity="error",
                    )
                )

        if delta_changes:
            delta_target = resolve_patch_target(
                forest,
                source_path,
                options.target_root,
            )
            if not delta_target.resolved:
                issues.append(
                    PatchIssue(
                        code="ltx_override_dltx_target",
                        message=(
                            "Не удалось определить корень загрузки для "
                            "DLTX-фолбэка: %s. Выберите корень проекта "
                            "или откройте resolved-вид от корневого файла."
                            % (delta_target.reason or "корень не найден")
                        ),
                        severity="error",
                    )
                )
            else:
                suffix = choose_load_last_suffix(
                    delta_target.root_path,
                    existing_patch_names(delta_target.root_path),
                    preferred_suffix(options),
                )
                delta_plan = PatchPlan(
                    source_path=source_path,
                    target=delta_target,
                    patch_mod=options.patch_mod or "ACE Patch",
                    patch_file_rel=patch_file_rel(
                        forest,
                        delta_target.root_path,
                        suffix,
                    ),
                    changes=tuple(delta_changes.values()),
                    issues=(),
                    warnings=(),
                    preview="",
                    diff=None,
                    snapshot_id=options.snapshot_id,
                    encoding=options.encoding,
                    format="ltx",
                )
                try:
                    delta_generated = DltxGenerator().generate(delta_plan)
                except PatchGenerationError as exc:
                    issues.append(
                        PatchIssue(
                            code="ltx_override_dltx_generate",
                            message=(
                                "DLTX-фолбэк не сгенерирован: %s" % exc
                            ),
                            severity="error",
                        )
                    )
                else:
                    if not delta_generated.files:
                        issues.append(
                            PatchIssue(
                                code="ltx_override_dltx_empty",
                                message="DLTX-фолбэк не создал файл",
                                severity="error",
                            )
                        )
                    else:
                        delta_file = delta_generated.files[0]
                        files.extend(delta_generated.files)
                        checks.append(
                            VerificationCheck(
                                name="dltx_fallback",
                                ok=True,
                                detail=(
                                    "Изменения без явной строки "
                                    "выражены DLTX-патчем: %s"
                                    % delta_file.relative_path
                                ),
                            )
                        )

        if not files:
            issues.append(
                PatchIssue(
                    code="ltx_override_no_files",
                    message="Override не создал файлов",
                    severity="error",
                )
            )

        if delta_target is not None and delta_target.resolved:
            target = delta_target
        else:
            target = PatchTarget(
                source_path=source_path,
                root_path=source_path,
                candidates=(source_path,),
                reason="DLTX Override: копия файла-победителя",
                ambiguous=False,
            )

        if delta_file is not None:
            relative = Path(delta_file.relative_path)
            patch_file = (
                Path(*relative.parts[2:])
                if len(relative.parts) >= 3
                else relative
            )
        elif files:
            relative = Path(files[0].relative_path)
            patch_file = (
                Path(*relative.parts[2:])
                if len(relative.parts) >= 3
                else relative
            )
        else:
            patch_file = None

        plan = PatchPlan(
            source_path=source_path,
            target=target,
            patch_mod=options.patch_mod or "ACE Patch",
            patch_file_rel=patch_file,
            changes=(
                tuple(semantic_changes.values())
                if resolved
                else tuple(changes)
            ),
            issues=tuple(issues),
            warnings=tuple(warnings),
            preview="",
            diff=None,
            snapshot_id=options.snapshot_id,
            encoding=files[0].encoding if files else options.encoding,
            format="ltx_override",
            patch_target_dir="configs",
        )

        verification = VerificationResult(
            ok=not any(issue.severity == "error" for issue in issues)
            and bool(files),
            checks=tuple(checks)
            + (
                VerificationCheck(
                    name="resolver",
                    ok=True,
                    detail=(
                        "DLTX Override: файлы патча сформированы; "
                        "полный round-trip выполняет проект"
                    ),
                ),
            ),
            issues=tuple(issues),
        )
        preview_parts = []
        for file in files:
            if file is delta_file:
                preview_parts.append(
                    "; === DLTX fallback: %s ===" % file.relative_path
                )
            else:
                preview_parts.append("; === %s ===" % file.relative_path)
            preview_parts.append(file.text.rstrip())
            preview_parts.append("")
        preview = "\n".join(preview_parts)
        generated = GeneratedPatch(
            plan=plan,
            files=tuple(files),
            text=preview,
            verification=verification,
        )
        return LtxOverrideResult(plan=plan, generated=generated)

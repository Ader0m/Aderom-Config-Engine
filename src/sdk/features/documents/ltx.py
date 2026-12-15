# -*- coding: utf-8 -*-
"""SDK-проекция LTX/DLTX-документа.

Канонический парсер живёт в ``core.patching.ltx.document``. Модули и
прикладные фичи не могут импортировать ``core`` (LAY-006/LAY-003), поэтому
этот модуль даёт чистую проекцию тех же правил разбора без зависимостей от
внутренних слоёв. Совпадение поведения с ядром и ``Resolver4``
проверяется parity-тестами; второй семантики здесь нет.

Проекция не читает файлы, не пишет, не применяет include/DLTX и не
вычисляет итоговые значения секции с учётом других файлов.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


# ---------------------------------------------------------------- комментарии


def strip_comments(line: str) -> str:
    """Убрать комментарии ``;`` и ``//`` вне кавычек.

    Зеркало ``core.tools.fs.strip_comments``.
    """
    if ";" not in line and "//" not in line:
        return line.strip()

    in_q = False
    i = 0
    n = len(line)

    while i < n:
        ch = line[i]

        if ch == '"':
            in_q = not in_q
        elif not in_q:
            if ch == ";":
                return line[:i].strip()

            if ch == "/" and i + 1 < n and line[i + 1] == "/":
                return line[:i].strip()

        i += 1

    return line.strip()


# ---------------------------------------------------------------- значения


def _parse_value_partial(
    raw: str,
    inside: bool = False,
) -> Tuple[str, bool]:
    """Разобрать фрагмент значения, начав в состоянии ``inside``."""
    if '"' not in raw:
        if inside:
            return raw, True
        return "".join(raw.split()), False

    out: List[str] = []
    i = 0
    n = len(raw)

    while i < n:
        ch = raw[i]

        if ch.isspace():
            if inside:
                out.append(ch)
                i += 1
                continue

            while i < n and raw[i].isspace():
                i += 1
            if i >= n:
                break
            ch = raw[i]

        if ch == '"':
            inside = not inside

        out.append(ch)
        i += 1

    return "".join(out), inside


def _parse_value(raw: str) -> Tuple[Optional[str], bool]:
    """Разобрать значение так, как это делает ``CInifile::_parse``."""
    text, inside = _parse_value_partial(raw, False)
    return (text if text else None), inside


def _split_csv(text: str) -> List[str]:
    """Разделить список по запятым вне кавычек."""
    parts: List[str] = []
    current: List[str] = []
    inside = False

    for ch in text:
        if ch == '"':
            inside = not inside
            current.append(ch)
        elif ch == "," and not inside:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)

    parts.append("".join(current).strip())
    return [p for p in parts if p]


def _find_unquoted(text: str, needle: str) -> int:
    """Позиция символа вне кавычек или -1."""
    if '"' not in text:
        return text.find(needle)

    inside = False
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]
        if ch == '"':
            inside = not inside
        elif not inside and ch == needle:
            return i
        i += 1

    return -1


# ---------------------------------------------------------------- структуры


@dataclass(frozen=True)
class LtxEntry:
    """Одна значимая строка внутри секции."""

    key: str
    value: Optional[str]
    operation: str          # set | delete | append | remove
    line_number: int
    raw: str = ""
    multiline: bool = False


@dataclass(frozen=True)
class SectionView:
    """Эффективное представление секции внутри одного документа."""

    present: Dict[str, Optional[str]] = field(default_factory=dict)
    deleted: frozenset = field(default_factory=frozenset)
    list_ops: Dict[str, Tuple[Tuple[str, Optional[str]], ...]] = field(
        default_factory=dict
    )

    @property
    def is_empty(self) -> bool:
        return not self.present and not self.deleted and not self.list_ops


@dataclass
class LtxSectionModel:
    """Секция одного документа."""

    name: str
    header_kind: str        # base | override | safe | delete
    parents: List[str] = field(default_factory=list)
    entries: List[LtxEntry] = field(default_factory=list)
    line_number: int = 0

    def effective_parents(self) -> Tuple[str, ...]:
        out: List[str] = []

        for token in self.parents:
            if token.startswith("!"):
                target = token[1:]
                out = [p for p in out if p != target]
            elif token not in out:
                out.append(token)

        return tuple(out)

    def view(self) -> SectionView:
        present: Dict[str, Optional[str]] = {}
        deleted = set()
        list_ops: Dict[str, List[Tuple[str, Optional[str]]]] = {}

        for entry in self.entries:
            if entry.operation == "set":
                present[entry.key] = entry.value
                deleted.discard(entry.key)
            elif entry.operation == "delete":
                present.pop(entry.key, None)
                deleted.add(entry.key)
            elif entry.operation in ("append", "remove"):
                list_ops.setdefault(entry.key, []).append(
                    (entry.operation, entry.value)
                )

        return SectionView(
            present=dict(present),
            deleted=frozenset(deleted),
            list_ops={k: tuple(v) for k, v in list_ops.items()},
        )


@dataclass
class LtxDocument:
    """Разобранный физический LTX-документ."""

    source_path: Optional[Path]
    text: str
    sections: Dict[str, LtxSectionModel] = field(default_factory=dict)
    deleted_sections: set = field(default_factory=set)
    includes: Tuple[str, ...] = ()
    diagnostics: Tuple[str, ...] = ()
    headers: Tuple[Tuple[str, int], ...] = ()

    def section(self, name: str) -> Optional[LtxSectionModel]:
        return self.sections.get((name or "").lower())

    def section_view(self, name: str) -> SectionView:
        section = self.section(name)
        return section.view() if section is not None else SectionView()

    def values(self, name: str) -> Dict[str, Optional[str]]:
        return dict(self.section_view(name).present)

    def parents(self, name: str) -> Tuple[str, ...]:
        section = self.section(name)
        return section.effective_parents() if section is not None else ()

    def defined_names(self) -> set:
        return set(self.sections)

    def section_at_line(self, line_number) -> Optional[str]:
        """Имя секции, в которой находится строка (1-based)."""
        try:
            line_number = int(line_number)
        except (TypeError, ValueError):
            return None
        if line_number < 1:
            return None
        found = None
        for name, line in self.headers:
            if line > line_number:
                break
            found = name
        return found

    def section_bounds(self, name) -> Optional[Tuple[int, int]]:
        """Границы последнего объявления секции ``(start, end)``."""
        wanted = str(name or "").strip().lower()
        if not wanted:
            return None
        total = self.text.count("\n") + 1
        index = None
        for position, (header, _line) in enumerate(self.headers):
            if header == wanted:
                index = position
        if index is None:
            return None
        start = self.headers[index][1]
        end = total + 1
        if index + 1 < len(self.headers):
            end = self.headers[index + 1][1]
        return start, end

    def line_offsets(self) -> Tuple[int, ...]:
        """Смещения начала каждой строки в ``text`` (0-based)."""
        cached = getattr(self, "_line_offsets_cache", None)
        if cached is not None:
            return cached
        offsets = [0]
        position = 0
        for line in self.text.split("\n")[:-1]:
            position += len(line) + 1
            offsets.append(position)
        self._line_offsets_cache = tuple(offsets)
        return self._line_offsets_cache

    def section_block(self, name) -> Optional[Tuple[str, int]]:
        """Текст блока последнего объявления секции и смещение (0-based)."""
        bounds = self.section_bounds(name)
        if bounds is None:
            return None
        start, end = bounds
        offsets = self.line_offsets()
        char_start = offsets[start - 1]
        char_end = (
            offsets[end - 1]
            if 0 < end <= len(offsets)
            else len(self.text)
        )
        return self.text[char_start:char_end], start - 1

    def field_line(self, section, key) -> int:
        """Номер строки поля (последнее ``set``-вхождение) или 0."""
        model = self.section(section)
        if model is None:
            return 0
        wanted = str(key or "").strip().lower()
        if not wanted:
            return 0
        found = 0
        for entry in model.entries:
            if entry.key.lower() == wanted and entry.operation == "set":
                found = entry.line_number
        return found

    @property
    def is_empty(self) -> bool:
        return not self.sections and not self.deleted_sections


# ---------------------------------------------------------------- парсер


def _parse_section_header(line: str):
    """Вернуть ``(kind, name, parents, rest)`` или ``None``."""
    if line.startswith("!!["):
        close = line.find("]")
        if close == -1:
            return None
        return ("delete", line[3:close].strip().lower(), [], "")

    candidates = (
        ("![", "override"),
        ("@[", "safe"),
        ("[", "base"),
    )

    for prefix, kind in candidates:
        if not line.startswith(prefix):
            continue

        close = line.find("]", len(prefix))
        if close == -1:
            return None

        name = line[len(prefix):close].strip().lower()
        rest = line[close + 1:]

        parents: List[str] = []
        if rest.startswith(":"):
            for token in _split_csv(rest[1:]):
                token = token.strip().lower()
                if token:
                    parents.append(token)

        return (kind, name, parents, rest)

    return None


def _parse_key_line(line: str):
    """Вернуть ``(operation, key, raw_value, has_value)`` или ``None``."""
    if not line:
        return None

    if (
        line.startswith("![")
        or line.startswith("!![")
        or line.startswith("@[")
    ):
        return None

    operation = "set"
    body = line

    if line.startswith("!"):
        operation = "delete"
        body = line[1:].lstrip()
    elif line.startswith(">"):
        operation = "append"
        body = line[1:].lstrip()
    elif line.startswith("<"):
        operation = "remove"
        body = line[1:].lstrip()

    eq = _find_unquoted(body, "=")

    if eq == -1:
        key = body.strip()
        return (operation, key, "", False) if key else None

    key = body[:eq].strip()
    if not key:
        return None

    return (operation, key, body[eq + 1:], True)


def parse_section_header(line: str):
    """Разобрать заголовок секции LTX/DLTX.

    Возвращает ``(kind, name, parents, rest)`` или ``None``.
    """
    return _parse_section_header(line)


def parse_key_line(line: str):
    """Разобрать ключевую строку LTX/DLTX.

    Возвращает ``(operation, key, raw_value, has_value)`` или ``None``.
    """
    return _parse_key_line(line)


def parse_value(raw: str):
    """Разобрать значение (с флагом незакрытой кавычки)."""
    return _parse_value(raw)


def split_csv(text: str):
    """Разобрать CSV-список."""
    return _split_csv(text)


def parse_ltx_document(text: str, source_path=None) -> LtxDocument:
    """Разобрать LTX-текст в :class:`LtxDocument`."""
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    sections: Dict[str, LtxSectionModel] = {}
    deleted_sections = set()
    includes: List[str] = []
    diagnostics: List[str] = []
    headers: List[Tuple[str, int]] = []

    current: Optional[LtxSectionModel] = None
    i = 0

    while i < len(lines):
        raw_line = lines[i]
        line_number = i + 1
        line = strip_comments(raw_line).strip()

        if not line:
            i += 1
            continue

        if line.startswith("#"):
            includes.append(line)
            i += 1
            continue

        header = _parse_section_header(line)

        if header is not None:
            kind, name, parents, _rest = header

            if not name:
                diagnostics.append(
                    "Строка %d: пустое имя секции" % line_number
                )
                current = None
                i += 1
                continue

            headers.append((name, line_number))

            if kind == "delete":
                deleted_sections.add(name)
                sections.pop(name, None)
                current = None
                i += 1
                continue

            if name in deleted_sections:
                diagnostics.append(
                    "Строка %d: секция [%s] определяется после !![%s]"
                    % (line_number, name, name)
                )

            block = LtxSectionModel(
                name=name,
                header_kind=kind,
                parents=list(parents),
                line_number=line_number,
            )

            existing = sections.get(name)
            if existing is None:
                sections[name] = block
            else:
                if existing.header_kind == "base" and kind == "base":
                    diagnostics.append(
                        "Строка %d: повторное объявление [%s] без ! "
                        "будет ошибкой движка"
                        % (line_number, name)
                    )
                existing.parents.extend(block.parents)
                existing.entries.extend(block.entries)

            current = sections.get(name)
            i += 1
            continue

        parsed_key = _parse_key_line(line)

        if parsed_key is None:
            diagnostics.append(
                "Строка %d: нераспознанная конструкция: %s"
                % (line_number, line)
            )
            i += 1
            continue

        operation, key, raw_value, has_value = parsed_key

        if current is None:
            diagnostics.append(
                "Строка %d: ключ '%s' вне секции" % (line_number, key)
            )
            i += 1
            continue

        value = None
        multiline = False

        if has_value and operation != "delete":
            value, inside = _parse_value(raw_value)
            while inside and i + 1 < len(lines):
                i += 1
                piece, inside = _parse_value_partial(lines[i], True)
                value = (value or "") + "\n" + piece
                multiline = True

            if inside:
                diagnostics.append(
                    "Строка %d: незакрытая кавычка в секции [%s]"
                    % (line_number, current.name)
                )

        current.entries.append(
            LtxEntry(
                key=key,
                value=value if operation != "delete" else None,
                operation=operation,
                line_number=line_number,
                raw=line,
                multiline=multiline,
            )
        )
        i += 1

    return LtxDocument(
        source_path=Path(source_path) if source_path is not None else None,
        text=normalized,
        sections=sections,
        deleted_sections=deleted_sections,
        includes=tuple(includes),
        diagnostics=tuple(diagnostics),
        headers=tuple(headers),
    )


def declared_sections(text) -> Tuple[str, ...]:
    """Имена всех объявленных секций в порядке появления."""
    document = parse_ltx_document(text)
    result = []
    seen = set()
    for name, _line in document.headers:
        if name in seen:
            continue
        seen.add(name)
        result.append(name)
    return tuple(result)


_HEADER_CANDIDATE_RE = re.compile(
    r"^[^\S\r\n]*(?:!!\[|!\[|@\[|\[)",
    re.MULTILINE,
)


def _iter_document_headers(text):
    """Быстро пройти заголовки документа каноническим разбором строки.

    Возвращает записи ``(name, line_number, line_start, line_end)`` в
    порядке появления. Текст нормализуется так же, как в
    :func:`parse_ltx_document`.
    """
    source = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    line_no = 1
    position = 0
    for match in _HEADER_CANDIDATE_RE.finditer(source):
        start = match.start()
        line_no += source.count("\n", position, start)
        position = start
        line_end = source.find("\n", start)
        if line_end == -1:
            line_end = len(source)
        clean = strip_comments(source[start:line_end]).strip()
        header = _parse_section_header(clean)
        if header is None:
            continue
        _kind, name, _parents, _rest = header
        if not name:
            continue
        yield name, line_no, start, line_end


def section_at_line(text, line_number):
    """Имя секции на строке (1-based) или ``None``."""
    try:
        line_number = int(line_number)
    except (TypeError, ValueError):
        return None
    if line_number < 1:
        return None
    found = None
    for name, header_line, _start, _end in _iter_document_headers(text):
        if header_line > line_number:
            break
        found = name
    return found


def section_bounds(text, section):
    """Границы последнего объявления секции ``(start, end)``."""
    wanted = str(section or "").strip().lower()
    if not wanted:
        return None
    source = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    total = source.count("\n") + 1
    last_start = None
    last_end = None
    next_line = None
    for name, line_no, _line_start, _line_end in _iter_document_headers(source):
        if name == wanted:
            last_start = line_no
            last_end = None
        elif last_start is not None and last_end is None:
            last_end = line_no
    if last_start is None:
        return None
    return last_start, (last_end if last_end is not None else total + 1)


def section_block(text, section):
    """Текст блока последнего объявления секции и смещение (0-based)."""
    wanted = str(section or "").strip().lower()
    if not wanted:
        return None
    source = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    last_start = None
    last_line_no = None
    next_start = None
    for name, line_no, line_start, _line_end in _iter_document_headers(source):
        if name == wanted:
            last_start = line_start
            last_line_no = line_no
            next_start = None
        elif last_start is not None and next_start is None:
            next_start = line_start
    if last_start is None:
        return None
    char_end = next_start if next_start is not None else len(source)
    return source[last_start:char_end], last_line_no - 1


def field_line(text, section, key) -> int:
    """Номер строки поля (последнее ``set``-вхождение) или 0."""
    return parse_ltx_document(text).field_line(section, key)


__all__ = [
    "LtxDocument",
    "LtxEntry",
    "LtxSectionModel",
    "SectionView",
    "declared_sections",
    "field_line",
    "parse_key_line",
    "parse_ltx_document",
    "parse_section_header",
    "parse_value",
    "section_at_line",
    "section_block",
    "section_bounds",
    "split_csv",
    "strip_comments",
]

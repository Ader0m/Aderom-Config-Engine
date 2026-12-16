# -*- coding: utf-8 -*-
"""Модель LTX-документа и отслеживание изменений.

Модуль не является резолвером и не подменяет ``Resolver4.py``. Его задача
уже: представить один физический LTX-файл как структуру секций и ключей,
пригодную для семантического сравнения черновика с оригиналом.

Модель сознательно повторяет наблюдаемые правила движка:

- имена секций приводятся к нижнему регистру;
- поддерживаются ``[section]``, ``![section]``, ``@[section]``,
  ``!![section]`` и наследование ``[section]:p1,p2``;
- поддерживаются ``!key``, ``>key``, ``<key``;
- комментарии ``;`` и ``//`` не учитываются внутри кавычек;
- пустое значение (``key =`` или ``key``) хранится как ``None``;
- многострочные значения собираются по нечётному числу кавычек.

Модель не пытается применять include и не вычисляет финальное значение
секции с учётом других файлов. Это задача резолвера и семантического слоя.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from runtime_guard import heavy_operation

from core.tools.fs import read_text_safe, strip_comments


# ---------------------------------------------------------------- значения


def _parse_value_partial(
    raw: str,
    inside: bool = False,
) -> Tuple[str, bool]:
    """Разобрать фрагмент значения, начав в состоянии ``inside``.

    Отдельная функция нужна для многострочных значений: раньше при
    добавлении каждой строки заново разбиралось всё накопленное значение,
    что давало O(n²) на длинных блоках. Теперь каждая строка разбирается
    один раз, а состояние кавычек переносится.
    """
    # Быстрые пути без посимвольного разбора.
    if '"' not in raw:
        if inside:
            # Внутри кавычек пробелы сохраняются как есть.
            return raw, True
        # Вне кавычек пробелы удаляются полностью.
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
    """Разобрать значение так, как это делает ``CInifile::_parse``.

    Возвращает ``(value, inside_quotes)``. Пробелы вне кавычек удаляются,
    пробелы внутри кавычек сохраняются. Кавычки остаются частью значения,
    потому что именно так их хранит ``Resolver4``.
    """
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
    """Секция одного документа.

    ``parents`` хранит токены наследования в исходном порядке, включая
    удаления вида ``!parent``. Эффективный набор родителей вычисляется
    методом :meth:`effective_parents`.
    """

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
    # Все заголовки в порядке появления: (имя, номер строки). Нужны для
    # навигации/редактирования, где важны границы секции, а не только
    # эффективные значения.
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
        """Границы последнего объявления секции ``(start, end)``.

        Эффективное объявление секции — последнее в файле (как в
        каталоге предметов и карточке): более ранние блоки могут быть
        перекрыты DLTX-объявлением или повторной секцией.
        """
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
    """Публичная обёртка разбора заголовка секции."""
    return _parse_section_header(line)


def parse_key_line(line: str):
    """Публичная обёртка разбора ключевой строки LTX/DLTX.

    Возвращает ``(operation, key, raw_value, has_value)`` или ``None``.
    Нужна каталогам и подсказкам, чтобы не дублировать правила DLTX.
    """
    return _parse_key_line(line)


def parse_value(raw: str):
    """Публичная обёртка разбора значения (с флагом незакрытой кавычки)."""
    return _parse_value(raw)


def split_csv(text: str):
    """Публичная обёртка разбора CSV-списка."""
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
                # Продолжение многострочного значения разбираем только
                # для новой строки, не переразбирая всё накопленное.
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


@heavy_operation("parse_ltx_file")
def parse_ltx_file(path) -> LtxDocument:
    """Прочитать и разобрать LTX-файл."""
    path = Path(path)
    return parse_ltx_document(read_text_safe(path), source_path=path)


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


def _normalize_ltx_text(text) -> str:
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n")


def fit_sources(sources, count):
    """Дополнить/обрезать карту источников до числа строк."""
    values = tuple(sources or ())
    if len(values) == count:
        return values
    result = list(values)
    if len(result) < count:
        result.extend([None] * (count - len(result)))
    else:
        del result[count:]
    return tuple(result)


@heavy_operation("apply_line_edit")
def apply_line_edit(
    text,
    line_sources,
    action,
    line_number,
    new_line="",
):
    """Чистая правка одной строки LTX-текста.

    Возвращает ``(new_text, new_sources)``. При некорректной строке
    бросает :class:`ValueError`; исходное состояние не меняется.
    Единственная реализация построчной правки для ядра, app и UI.
    """
    normalized = _normalize_ltx_text(text)
    lines = normalized.split("\n")
    fitted_sources = fit_sources(line_sources, len(lines))
    sources = list(fitted_sources)

    try:
        line_number = int(line_number)
    except (TypeError, ValueError):
        raise ValueError("Некорректный номер строки: %r" % (line_number,))

    body = str(new_line or "").rstrip("\r\n")
    if "\n" in body or "\r" in body:
        raise ValueError("Правка строки не должна содержать переводы строк")

    action = str(action or "").lower()
    if action == "replace":
        index = line_number - 1
        if index < 0 or index >= len(lines):
            raise ValueError("Строка %s не найдена" % line_number)
        lines[index] = body
        # Замена значения не меняет карту источников: возвращаем тот же
        # tuple, чтобы автосохранение не пересобирало миллион записей.
        return "\n".join(lines), fitted_sources
    if action == "delete":
        index = line_number - 1
        if index < 0 or index >= len(lines):
            raise ValueError("Строка %s не найдена" % line_number)
        del lines[index]
        del sources[index]
    elif action == "insert":
        if line_number < 0 or line_number > len(lines):
            raise ValueError("Строка %s не найдена" % line_number)
        lines.insert(line_number, body)
        sources.insert(line_number, None)
    else:
        raise ValueError("Неизвестное действие правки: %r" % (action,))
    return "\n".join(lines), tuple(sources)


@dataclass(frozen=True)
class LtxEditResult:
    """Результат точечной правки LTX-документа."""

    action: str
    line_number: int
    body: str
    new_text: str
    new_sources: tuple
    parsed: Optional[LtxDocument]
    section: str


class LtxBatchCancelled(RuntimeError):
    """Кооперативная отмена пакетной правки полей."""


@dataclass(frozen=True)
class LtxBatchPlan:
    """План атомарной пакетной правки полей LTX-документа.

    ``line_ops`` — последовательность построчных операций в порядке,
    пригодном для применения к тексту и представлению: ``(action,
    line_number, body)``, где номера строк уже учитывают предыдущие
    операции. ``sections`` — затронутые секции в порядке первого
    упоминания.
    """

    new_text: str
    line_ops: tuple
    sections: tuple


def _section_insert_line(document: LtxDocument, section: str) -> int:
    """Номер строки, после которой добавляется новое поле секции."""
    block = document.section_block(section)
    if block is None:
        raise ValueError("Секция [%s] не найдена" % section)
    block_text, offset = block
    line_number = offset + 1
    for index, line in enumerate(block_text.split("\n"), 1):
        if line.strip():
            line_number = offset + index
    return line_number


def _parsed_for_edit(text, parsed):
    if parsed is not None and parsed.text == text:
        return parsed
    return parse_ltx_document(text)


@heavy_operation("prepare_line_edit")
def prepare_line_edit(
    text,
    line_sources,
    action,
    line_number,
    new_line="",
    parsed=None,
    section="",
) -> LtxEditResult:
    """Подготовить правку строки без полного разбора нового текста."""
    normalized = _normalize_ltx_text(text)
    action = str(action or "").lower()
    try:
        line_number = int(line_number)
    except (TypeError, ValueError):
        raise ValueError("Некорректный номер строки: %r" % (line_number,))
    body = str(new_line or "").rstrip("\r\n")
    new_text, new_sources = apply_line_edit(
        normalized,
        line_sources,
        action,
        line_number,
        body,
    )
    section = str(section or "").strip()
    if not section:
        base = _parsed_for_edit(normalized, parsed)
        probe = max(1, line_number) if action == "insert" else line_number
        section = base.section_at_line(probe) or ""
    return LtxEditResult(
        action=action,
        line_number=line_number,
        body=body,
        new_text=new_text,
        new_sources=new_sources,
        parsed=None,
        section=section,
    )


@heavy_operation("edit_ltx_field")
def edit_ltx_field(
    text,
    line_sources,
    section,
    key,
    value="",
    *,
    action="set",
    old_key=None,
    after_key=None,
    raw_line=None,
    parsed=None,
) -> LtxEditResult:
    """Единый движок правки поля/строки секции LTX.

    ``action``: ``set`` (заменить существующее поле или добавить в конец
    секции), ``insert`` (добавить строку после поля/в конец секции),
    ``delete`` (удалить поле). ``raw_line`` позволяет задать готовую
    строку вместо форматирования ``key = value``.
    """
    normalized = _normalize_ltx_text(text)
    section = str(section or "").strip()
    if not section:
        raise ValueError("Не задана секция")
    base = _parsed_for_edit(normalized, parsed)
    if base.section_bounds(section) is None:
        raise ValueError("Секция [%s] не найдена" % section)

    action = str(action or "set").lower()
    key_text = str(key or "")
    searched_key = old_key if old_key is not None else key_text
    if raw_line is not None:
        body = str(raw_line).rstrip("\r\n")
    else:
        body = "%s = %s" % (key_text, str(value).rstrip("\r\n"))

    if action == "set":
        line_number = base.field_line(section, searched_key)
        if old_key is not None and line_number <= 0:
            # Семантика rename_field: если старого ключа нет, поле
            # добавляется/обновляется под новым именем.
            line_number = base.field_line(section, key_text)
        if line_number > 0:
            effective_action = "replace"
        else:
            effective_action = "insert"
            line_number = _section_insert_line(base, section)
    elif action == "insert":
        line_number = 0
        if after_key is not None:
            line_number = base.field_line(section, after_key)
        if line_number <= 0:
            line_number = _section_insert_line(base, section)
        effective_action = "insert"
    elif action == "delete":
        line_number = base.field_line(section, key_text)
        if line_number <= 0:
            raise ValueError(
                "Поле %s не найдено в секции [%s]" % (key_text, section)
            )
        effective_action = "delete"
        body = ""
    else:
        raise ValueError("Неизвестное действие правки поля: %r" % (action,))

    new_text, new_sources = apply_line_edit(
        normalized,
        line_sources,
        effective_action,
        line_number,
        body,
    )

    if effective_action == "delete":
        new_parsed = None
    elif (
        effective_action == "insert"
        or key_text.strip().lower() != searched_key.strip().lower()
    ):
        new_parsed = parse_ltx_document(new_text)
    else:
        new_parsed = copy.copy(base)
        new_parsed.text = new_text
        new_parsed._line_offsets_cache = None

    return LtxEditResult(
        action=effective_action,
        line_number=int(line_number),
        body=body,
        new_text=new_text,
        new_sources=new_sources,
        parsed=new_parsed,
        section=section,
    )


@heavy_operation("plan_ltx_field_batch")
def plan_ltx_field_batch(
    text,
    edits,
    *,
    parsed=None,
    progress=None,
    should_stop=None,
) -> LtxBatchPlan:
    """Спланировать пакет правок полей за один разбор документа.

    ``edits`` — последовательность кортежей ``(section, key, action,
    value)``, где ``action`` равен ``set`` (заменить существующее поле
    или добавить отсутствующее) или ``delete`` (удалить поле). Каждое
    поле ``(section, key)`` может встречаться в пакете только один раз.
    Правка атомарна: любая ошибка поднимает ``ValueError`` и не даёт
    частичного плана. Пакет использует канонический движок полей
    (``field_line``/``_section_insert_line``/формат ``key = value``) без
    повторного разбора документа на каждое поле.
    """
    normalized = _normalize_ltx_text(text)
    edits = tuple(edits or ())
    if not edits:
        raise ValueError("Пакет правок полей пуст")
    base = _parsed_for_edit(normalized, parsed)
    lines = normalized.split("\n")
    replacements = {}
    deleted = set()
    inserts_after = {}
    seen = set()
    touched = []
    touched_seen = set()
    total = len(edits)

    for index, edit in enumerate(edits):
        if callable(should_stop) and should_stop():
            raise LtxBatchCancelled("Пакетная правка отменена")
        try:
            section, key, action, value = edit
        except (TypeError, ValueError):
            raise ValueError("Некорректная правка в пакете: %r" % (edit,))
        section = str(section or "").strip()
        key_text = str(key or "").strip()
        action = str(action or "").lower()
        if not section:
            raise ValueError("Не задана секция")
        if not key_text:
            raise ValueError("Не задан ключ поля")
        if action not in ("set", "delete"):
            raise ValueError("Неизвестное действие правки поля: %r" % action)
        if base.section_bounds(section) is None:
            raise ValueError("Секция [%s] не найдена" % section)
        target = (section.lower(), key_text.lower())
        if target in seen:
            raise ValueError(
                "Поле [%s] %s встречается в пакете дважды"
                % (section, key_text)
            )
        seen.add(target)
        if section.lower() not in touched_seen:
            touched_seen.add(section.lower())
            touched.append(section)

        if action == "set":
            body = "%s = %s" % (key_text, str(value).rstrip("\r\n"))
            if "\n" in body or "\r" in body:
                raise ValueError(
                    "Значение поля не должно содержать переводы строк"
                )
            line_number = base.field_line(section, key_text)
            if line_number > 0:
                replacements[int(line_number)] = body
            else:
                anchor = _section_insert_line(base, section)
                inserts_after.setdefault(int(anchor), []).append(body)
        else:
            line_number = base.field_line(section, key_text)
            if line_number <= 0:
                raise ValueError(
                    "Поле %s не найдено в секции [%s]"
                    % (key_text, section)
                )
            deleted.add(int(line_number))

        if callable(progress):
            try:
                progress(
                    index + 1,
                    total,
                    "Проверка правок: %d/%d" % (index + 1, total),
                )
            except Exception:
                pass

    if callable(should_stop) and should_stop():
        raise LtxBatchCancelled("Пакетная правка отменена")

    line_ops = []
    for line_number in range(len(lines), 0, -1):
        bodies = inserts_after.get(line_number)
        if bodies:
            for body in reversed(bodies):
                line_ops.append(("insert", line_number, body))
        if line_number in deleted:
            line_ops.append(("delete", line_number, ""))
        elif line_number in replacements:
            line_ops.append(
                ("replace", line_number, replacements[line_number])
            )

    new_lines = []
    for line_number, line in enumerate(lines, 1):
        if line_number not in deleted:
            new_lines.append(replacements.get(line_number, line))
        bodies = inserts_after.get(line_number)
        if bodies:
            new_lines.extend(bodies)
    return LtxBatchPlan(
        new_text="\n".join(new_lines),
        line_ops=tuple(line_ops),
        sections=tuple(touched),
    )


def apply_line_operations_to_sources(line_sources, line_ops, line_count):
    """Применить последовательность ``line_ops`` к карте источников.

    ``line_count`` — число строк исходного текста, к которому относится
    ``line_sources``. Замена строки источник не меняет, вставка получает
    ``None``, удаление убирает источник.
    """
    operations = tuple(line_ops or ())
    if not any(
        operation[0] in ("insert", "delete")
        for operation in operations
    ):
        # Чистые замены не меняют карту источников: сохраняем тот же
        # объект, чтобы DraftStore не пересобирал и не перезаписывал
        # многомегабайтный payload line_sources.
        if isinstance(line_sources, tuple) and len(line_sources) == int(
            line_count
        ):
            return line_sources
    sources = list(fit_sources(line_sources, int(line_count)))
    for operation in operations:
        action, line_number, _body = operation
        if action == "insert":
            index = max(0, min(int(line_number), len(sources)))
            sources.insert(index, None)
        elif action == "delete":
            index = int(line_number) - 1
            if 0 <= index < len(sources):
                del sources[index]
    return tuple(sources)


@heavy_operation("edit_ltx_section_text")
def edit_ltx_section_text(
    text,
    section,
    key,
    action,
    new_line=None,
    after_key=None,
):
    """Каноническая правка строки секции с сохранением переводов строк."""
    original = str(text or "")
    newline = "\r\n" if "\r\n" in original else "\n"
    normalized = _normalize_ltx_text(original)
    action = str(action or "").lower()
    if action == "replace":
        field_action = "set"
        target_after = None
    elif action == "delete":
        field_action = "delete"
        target_after = None
    elif action == "insert":
        field_action = "insert"
        target_after = after_key if after_key is not None else key
    else:
        return None
    try:
        result = edit_ltx_field(
            normalized,
            (),
            section,
            key,
            action=field_action,
            after_key=target_after,
            raw_line="" if new_line is None else str(new_line),
        )
    except ValueError:
        return None
    if newline != "\n":
        return result.new_text.replace("\n", newline)
    return result.new_text


class DocumentSession:
    """Исходный текст + текущий черновик одного LTX-документа.

    Сессия работает с текстом конкретного физического файла. Resolved-вид
    сюда передавать нельзя: это проекция нескольких файлов, и diff по ней
    не равен изменению одного исходника.
    """

    def __init__(self, source_path, baseline_text: str):
        self.source_path = Path(source_path)
        self._baseline_text = str(baseline_text or "")
        self._current_text = self._baseline_text

        self._baseline_document = parse_ltx_document(
            self._baseline_text,
            source_path=self.source_path,
        )
        self._current_document = self._baseline_document
        self.revision = 0

    @classmethod
    def from_file(cls, path):
        path = Path(path)
        return cls(path, read_text_safe(path))

    @property
    def baseline_text(self) -> str:
        return self._baseline_text

    @property
    def current_text(self) -> str:
        return self._current_text

    @property
    def baseline_document(self) -> LtxDocument:
        return self._baseline_document

    @property
    def current_document(self) -> LtxDocument:
        return self._current_document

    @property
    def is_dirty(self) -> bool:
        return self._current_text != self._baseline_text

    def set_text(self, text: str) -> bool:
        """Заменить черновик. Возвращает True, если состояние изменилось."""
        text = str(text or "")
        if text == self._current_text:
            return False

        self._current_text = text
        self._current_document = parse_ltx_document(
            text,
            source_path=self.source_path,
        )
        self.revision += 1
        return True

    def revert(self) -> bool:
        """Вернуть черновик к исходному тексту."""
        if not self.is_dirty:
            return False
        self.set_text(self._baseline_text)
        return True

    def mark_saved(self, text: Optional[str] = None) -> None:
        """Зафиксировать новый baseline.

        Для патч-конвейера это означает «черновик принят», а не «оригинал
        изменён». Оригинальный файл по-прежнему не трогается.
        """
        if text is not None:
            self._current_text = str(text or "")

        self._baseline_text = self._current_text
        self._baseline_document = parse_ltx_document(
            self._baseline_text,
            source_path=self.source_path,
        )
        self._current_document = self._baseline_document
        self.revision += 1

    def diff(self) -> DocumentDiff:
        """Семантическое сравнение baseline и черновика."""
        # Локальный импорт: ltx.diff сам импортирует модели этого модуля.
        from core.patching.ltx.diff import diff_documents

        return diff_documents(
            self._baseline_document,
            self._current_document,
        )

    def plan(self, forest=None, options=None):
        """Построить план патча по текущему черновику."""
        from core.patching.planner import PatchPlanner

        return PatchPlanner().plan_document_change(
            self.source_path,
            self._baseline_text,
            self._current_text,
            forest,
            options,
        )


class FileDocumentTracker:
    """Слежение за внешними изменениями файла.

    Хранит последний прочитанный текст и позволяет узнать, изменился ли
    файл на диске с момента загрузки.
    """

    def __init__(self, path):
        self.path = Path(path)
        self._text = ""
        self._loaded = False

    def load(self) -> str:
        self._text = read_text_safe(self.path)
        self._loaded = True
        return self._text

    @property
    def text(self) -> str:
        if not self._loaded:
            self.load()
        return self._text

    def refresh(self) -> bool:
        """Перечитать файл. True — содержимое изменилось."""
        if not self._loaded:
            self.load()
            return True

        current = read_text_safe(self.path)
        if current == self._text:
            return False

        self._text = current
        return True

    def session(self) -> DocumentSession:
        return DocumentSession(self.path, self.text)

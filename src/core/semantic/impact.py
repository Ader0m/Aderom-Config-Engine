# -*- coding: utf-8 -*-
"""Семантический impact-анализ правок полей LTX и стратегии наследования.

Модуль — ядровый владелец анализа последствий правки ``section/key`` по
семантической модели ``ResolvedSection`` (provenance Resolver4). Он не
парсит LTX самостоятельно: разбор resolved-текста идёт через
``core.patching.ltx.document.parse_ltx_document``, а модель значений и
родителей — через ``core.resolver.ltx.ResolvedSection`` /
``ResolvedSectionValue``. Семантика ``Resolver4`` не меняется.

Публичный контракт (экспортируется в ``core.api.impact``):

* :class:`ImpactEdit` — намерение правки поля;
* :class:`ImpactEntry` — строка отчёта о влиянии;
* :class:`ImpactPlan` — итоговый план: упорядоченные правки, отчёт,
  обновлённая семантическая модель секций;
* :class:`ImpactUnavailableError` — модель/текст непригодны для анализа
  (нет секций, изменились заголовки);
* ``refresh_resolved_sections(sections, text)`` — пересчёт provenance по
  текущему resolved-тексту с сохранением графа родителей;
* ``analyze_edit(sections, edit)`` / ``analyze_edits(sections, edits)`` —
  отчёт о влиянии без выбора стратегии;
* ``plan_edit(sections, edit, *, mode=None, decisions=None)`` /
  ``plan_edits(sections, edits, *, default_mode=..., decisions=None)`` —
  разворачивание стратегии в итоговый план правок;
* ``apply_impact_edits(sections, edits)`` — применить локальные правки к
  семантической модели и получить обновлённые секции.

Режимы стратегии (строки, без импортов SDK):

* ``preserve_children`` (встроенный дефолт) — цель меняется, у
  существующих наследников сохраняется старое эффективное значение
  явной правкой; новый ключ блокируется в наследниках доменным
  ``blocking_value``; при пустом ``blocking_value`` план помечается
  ``needs_decision=True`` и НЕ должен применяться до решения (безопасное
  поведение: молчаливый leak нового ключа запрещён);
* ``propagate_children`` — цель меняется, затронутые наследники получают
  новое эффективное значение явной правкой (``set``), либо ``delete``,
  если новое значение отсутствует; локальные override не трогаются;
* ``ask`` — цель меняется, но для каждого затронутого наследника (или
  нового ключа, который унаследовался бы) строка отчёта получает
  ``needs_decision=True``; план с ``needs_decision=True`` не применяется.

Индивидуальные решения передаются как отображение
``(section_lower, key_lower) -> Optional[str]``: строка — желаемое
значение наследника (``set``), ``None`` — удалить поле у наследника
(``delete``). Явное решение имеет приоритет над режимом.

Гарантии детерминизма и безопасности:

* входные ``sections`` не мутируются;
* возвращаемые dataclass'ы заморожены и picklable (только строки,
  кортежи, ``None``);
* циклы родителей безопасно обрываются, без бесконечной рекурсии;
* в одном плане нет двух правок одного ``(section, key)``; явная правка
  шага пакета заменяет ранее сгенерированную правку того же поля.

Ограничение модели: ``ResolvedSection`` не хранит локальных tombstone'ов
(``!key``), поэтому после ``refresh_resolved_sections`` отсутствие ключа
в тексте означает отсутствие значения в секции, но последующий анализ
выводит наследование из локальных объявлений по provenance.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Dict, FrozenSet, List, Mapping, Optional, Tuple

from core.patching.ltx.document import parse_ltx_document
from core.resolver.ltx import ResolvedSection, ResolvedSectionValue

IMPACT_MODE_PRESERVE_CHILDREN = "preserve_children"
IMPACT_MODE_PROPAGATE_CHILDREN = "propagate_children"
IMPACT_MODE_ASK = "ask"
IMPACT_MODES = (
    IMPACT_MODE_PRESERVE_CHILDREN,
    IMPACT_MODE_PROPAGATE_CHILDREN,
    IMPACT_MODE_ASK,
)
IMPACT_DEFAULT_MODE = IMPACT_MODE_PRESERVE_CHILDREN

_ACTION_SET = "set"
_ACTION_DELETE = "delete"

_KIND_DIRECT = "direct"
_KIND_INHERITED = "inherited"
_KIND_LOCAL_OVERRIDE = "local_override"
_KIND_NEW_INHERITED = "new_inherited"
_KIND_FALLBACK = "fallback"
_KIND_DELETED = "deleted"
_KIND_PRESERVED = "preserved"
_KIND_UNCHANGED = "unchanged"

_DECISION_MISSING = object()
_CACHE_MISSING = object()


class ImpactUnavailableError(RuntimeError):
    """Impact-анализ недоступен для текущей модели/текста."""


@dataclass(frozen=True)
class ImpactEdit:
    """Намерение правки поля секции.

    ``action`` — ``set`` или ``delete``. ``blocking_value`` — доменное
    значение для сохранения отсутствия нового ключа у наследников
    (например, ``"0.0"``); пустая строка означает «доменного значения
    нет». ``mode`` — необязательный явный режим шага; ``None``/пустая
    строка означают режим по умолчанию.
    """

    section: str
    key: str
    action: str = "set"
    value: str = ""
    blocking_value: str = ""
    mode: Optional[str] = None


@dataclass(frozen=True)
class ImpactEntry:
    """Строка отчёта о влиянии правки на секцию/ключ.

    ``old_value``/``new_value`` — эффективные значения до/после (``None``
    означает отсутствие ключа). ``kind`` — вид влияния: ``direct``,
    ``inherited``, ``local_override``, ``new_inherited``, ``fallback``,
    ``deleted``, ``preserved``, ``unchanged``. ``source_section``,
    ``parent`` и ``chain`` описывают provenance результата.
    """

    section: str
    key: str
    action: str
    old_value: Optional[str]
    new_value: Optional[str]
    kind: str
    source_section: str = ""
    parent: str = ""
    chain: Tuple[str, ...] = field(default_factory=tuple)
    target: bool = False
    needs_decision: bool = False


@dataclass(frozen=True)
class ImpactPlan:
    """Итоговый план правок и обновлённая семантическая модель.

    ``edits`` — упорядоченные правки (цель + сгенерированные правки
    наследников) без дублей ``(section, key)``. ``entries`` — отчёт.
    ``sections`` — семантическая модель после применения всех правок.
    ``needs_decision`` — план не окончательный и не должен применяться без
    решения пользователя/платформы.
    """

    edits: Tuple[ImpactEdit, ...] = field(default_factory=tuple)
    entries: Tuple[ImpactEntry, ...] = field(default_factory=tuple)
    sections: Tuple[ResolvedSection, ...] = field(default_factory=tuple)
    needs_decision: bool = False


# ---------------------------------------------------------------- модель


@dataclass(frozen=True)
class _Effective:
    """Эффективное значение секции с происхождением."""

    value: str
    source_section: str
    parent: str
    chain: Tuple[str, ...]


@dataclass(frozen=True)
class _Local:
    """Локальное объявление ключа в секции."""

    key: str
    value: str


class _SemanticState:
    """Изменяемая рабочая модель секций для симуляции правок."""

    def __init__(self, sections):
        self.order: List[str] = []
        self.by_name: Dict[str, str] = {}
        self.parents: Dict[str, Tuple[str, ...]] = {}
        self.local: Dict[str, Dict[str, _Local]] = {}
        self.tombstones: Dict[str, set] = {}
        self.value_order: Dict[str, List[str]] = {}
        self.key_order: List[str] = []
        self.key_display: Dict[str, str] = {}
        self._cache: Dict[Tuple[str, str], Optional[_Effective]] = {}

        for section in sections or ():
            name = str(section.name)
            low = name.lower()
            if not low:
                raise ValueError("Пустое имя секции в семантической модели")
            if low in self.by_name:
                raise ValueError(
                    "Секция [%s] встречается в модели дважды" % name
                )
            self.order.append(name)
            self.by_name[low] = name
            self.parents[low] = tuple(
                str(parent) for parent in section.parents
            )
            self.local[low] = {}
            self.tombstones[low] = set()
            order: List[str] = []
            for value in section.values:
                key = str(value.key)
                key_low = key.lower()
                self._register_key(key)
                if key_low not in order:
                    order.append(key_low)
                source = str(value.source_section or "")
                if not source or source.lower() == low:
                    raw = value.value
                    self.local[low][key_low] = _Local(
                        key,
                        "" if raw is None else str(raw),
                    )
            self.value_order[low] = order

    def _register_key(self, key: str) -> str:
        key_low = str(key).lower()
        if key_low not in self.key_display:
            self.key_display[key_low] = str(key)
            self.key_order.append(key_low)
        return key_low

    def clear_cache(self) -> None:
        self._cache.clear()

    def clone(self) -> "_SemanticState":
        other = _SemanticState.__new__(_SemanticState)
        other.order = list(self.order)
        other.by_name = dict(self.by_name)
        other.parents = dict(self.parents)
        other.local = {
            section: dict(values)
            for section, values in self.local.items()
        }
        other.tombstones = {
            section: set(values)
            for section, values in self.tombstones.items()
        }
        other.value_order = {
            section: list(values)
            for section, values in self.value_order.items()
        }
        other.key_order = list(self.key_order)
        other.key_display = dict(self.key_display)
        other._cache = {}
        return other

    def _section_lower(self, section: str) -> str:
        low = str(section or "").strip().lower()
        if not low or low not in self.by_name:
            raise ValueError("Секция [%s] не найдена" % section)
        return low

    def apply_set(self, section: str, key: str, value: str) -> None:
        low = self._section_lower(section)
        key_low = self._register_key(key)
        order = self.value_order.setdefault(low, [])
        if key_low not in order:
            order.append(key_low)
        self.local[low][key_low] = _Local(
            str(key),
            "" if value is None else str(value),
        )
        self.tombstones[low].discard(key_low)
        self._cache.clear()

    def apply_delete(self, section: str, key: str) -> None:
        low = self._section_lower(section)
        key_low = self._register_key(key)
        if key_low in self.local[low]:
            # Удаление локального объявления раскрывает наследование.
            del self.local[low][key_low]
        else:
            # Ключ был унаследован: удаление строки гасит наследование.
            self.tombstones[low].add(key_low)
        self._cache.clear()

    def effective(
        self,
        section: str,
        key: str,
    ) -> Optional[_Effective]:
        sec_low = str(section or "").lower()
        key_low = str(key or "").lower()
        if sec_low not in self.by_name or not key_low:
            return None
        cache_key = (sec_low, key_low)
        cached = self._cache.get(cache_key, _CACHE_MISSING)
        if cached is not _CACHE_MISSING:
            return cached
        result, hit_cycle = self._resolve(
            sec_low,
            key_low,
            frozenset(),
        )
        if not hit_cycle:
            self._cache[cache_key] = result
        return result

    def _resolve(
        self,
        sec_low: str,
        key_low: str,
        stack: FrozenSet[str],
    ) -> Tuple[Optional[_Effective], bool]:
        if sec_low in stack:
            return None, True
        if key_low in self.tombstones.get(sec_low, ()):
            return None, False

        display = self.by_name.get(sec_low, sec_low)
        next_stack = stack | {sec_low}
        parent_eff: Optional[_Effective] = None
        winning_parent = ""
        hit_cycle = False

        for parent in self.parents.get(sec_low, ()):
            parent_low = str(parent).lower()
            if parent_low not in self.by_name:
                continue
            candidate, cycle = self._resolve(
                parent_low,
                key_low,
                next_stack,
            )
            if cycle:
                hit_cycle = True
            if candidate is not None:
                parent_eff = candidate
                winning_parent = self.by_name.get(parent_low, str(parent))

        local = self.local.get(sec_low, {}).get(key_low)
        if local is not None:
            # Локальное значение всегда выше родителей; parent хранит
            # затенённого прямого родителя по конвенции provenance.
            return (
                _Effective(
                    value=local.value,
                    source_section=display,
                    parent=winning_parent,
                    chain=(display,),
                ),
                hit_cycle,
            )

        if parent_eff is not None:
            chain = parent_eff.chain
            if not chain or chain[-1] != display:
                chain = chain + (display,)
            return (
                _Effective(
                    value=parent_eff.value,
                    source_section=parent_eff.source_section,
                    parent=winning_parent,
                    chain=chain,
                ),
                hit_cycle,
            )

        return None, hit_cycle

    def descendants(self, section: str) -> FrozenSet[str]:
        """Транзитивные наследники секции (lower-case имена)."""
        target = str(section or "").lower()
        children: Dict[str, List[str]] = {}
        for child_low, parents in self.parents.items():
            for parent in parents:
                parent_low = str(parent).lower()
                children.setdefault(parent_low, []).append(child_low)
        seen = {target}
        result = set()
        queue = [target]
        while queue:
            current = queue.pop(0)
            for child_low in children.get(current, ()):
                if child_low in seen:
                    continue
                seen.add(child_low)
                result.add(child_low)
                queue.append(child_low)
        return frozenset(result)

    def materialize(self) -> Tuple[ResolvedSection, ...]:
        """Собрать неизменяемые секции из текущего состояния."""
        result: List[ResolvedSection] = []
        for name in self.order:
            sec_low = name.lower()
            ordered: List[str] = []
            seen = set()
            for key_low in self.value_order.get(sec_low, ()):
                if key_low in seen:
                    continue
                seen.add(key_low)
                ordered.append(key_low)
            for key_low in self.key_order:
                if key_low in seen:
                    continue
                seen.add(key_low)
                ordered.append(key_low)

            values: List[ResolvedSectionValue] = []
            for key_low in ordered:
                eff = self.effective(sec_low, key_low)
                if eff is None:
                    continue
                values.append(
                    ResolvedSectionValue(
                        key=self.key_display.get(key_low, key_low),
                        value=eff.value,
                        source_section=eff.source_section,
                        parent=eff.parent,
                        chain=eff.chain,
                    )
                )
            result.append(
                ResolvedSection(
                    name=name,
                    parents=tuple(self.parents.get(sec_low, ())),
                    values=tuple(values),
                )
            )
        return tuple(result)


# ---------------------------------------------------------------- утилиты


def _validate_sections(sections) -> Tuple[ResolvedSection, ...]:
    value = tuple(sections or ())
    if not value:
        raise ImpactUnavailableError(
            "Семантическая модель секций отсутствует или пуста"
        )
    return value


def _validate_edit(edit: ImpactEdit) -> None:
    if not str(edit.section or "").strip():
        raise ValueError("В правке не задана секция")
    if not str(edit.key or "").strip():
        raise ValueError("В правке не задан ключ")
    action = str(edit.action or "").lower()
    if action not in (_ACTION_SET, _ACTION_DELETE):
        raise ValueError("Неизвестное действие правки поля: %r" % edit.action)


def _validate_mode(mode: str) -> str:
    value = str(mode or "").strip()
    if value not in IMPACT_MODES:
        raise ValueError("Неизвестный режим наследования: %r" % mode)
    return value


def _apply_edit_to_state(state: _SemanticState, edit: ImpactEdit) -> None:
    action = str(edit.action or "").lower()
    if action == _ACTION_SET:
        state.apply_set(edit.section, edit.key, edit.value)
    elif action == _ACTION_DELETE:
        state.apply_delete(edit.section, edit.key)
    else:
        raise ValueError("Неизвестное действие правки поля: %r" % edit.action)


def _effective_changed(
    old_eff: Optional[_Effective],
    new_eff: Optional[_Effective],
) -> bool:
    if old_eff is None and new_eff is None:
        return False
    if old_eff is None or new_eff is None:
        return True
    return old_eff.value != new_eff.value


def _value_of(eff: Optional[_Effective]) -> Optional[str]:
    return None if eff is None else eff.value


# ---------------------------------------------------------------- refresh


def refresh_resolved_sections(
    sections,
    text,
) -> Tuple[ResolvedSection, ...]:
    """Пересчитать provenance секций по текущему resolved-тексту.

    Граф родителей берётся из ``sections`` (в rendered-тексте заголовки
    ``[name]`` без ``:parents``). Неизменённые значения сохраняют старое
    происхождение; значения, изменённые сырой правкой строки, становятся
    локальными override (``source_section == section``, локальная цепочка).
    Новые ключи текста становятся локальными; удалённые локальные ключи
    исчезают. Если набор/число заголовков секций в тексте не совпадает с
    семантической моделью, анализ недоступен (``ImpactUnavailableError``).
    Входные ``sections`` не изменяются.
    """
    semantic = _validate_sections(sections)
    document = parse_ltx_document(text or "")
    if document.deleted_sections:
        raise ImpactUnavailableError(
            "В resolved-тексте есть удалённые секции (!![...])"
        )

    expected = []
    seen = set()
    for section in semantic:
        low = str(section.name).lower()
        if low in seen:
            raise ImpactUnavailableError(
                "Секция [%s] встречается в модели дважды" % section.name
            )
        seen.add(low)
        expected.append(low)

    actual = set(document.sections)
    if (
        len(document.headers) != len(semantic)
        or actual != seen
    ):
        raise ImpactUnavailableError(
            "Заголовки секций resolved-текста не совпадают с семантической "
            "моделью"
        )

    state = _SemanticState(semantic)
    old_values_by_section: Dict[str, Dict[str, ResolvedSectionValue]] = {}
    text_maps: Dict[str, Dict[str, Tuple[str, str]]] = {}

    # Первый проход: локальные объявления из старого provenance + текст.
    for section in semantic:
        sec_low = str(section.name).lower()
        view = document.section_view(section.name)
        text_map: Dict[str, Tuple[str, str]] = {}
        for key, raw_value in view.present.items():
            key_low = str(key).lower()
            if key_low not in text_map:
                text_map[key_low] = (
                    str(key),
                    "" if raw_value is None else str(raw_value),
                )
        text_maps[sec_low] = text_map

        old_values = {}
        for value in section.values:
            old_values[str(value.key).lower()] = value
        old_values_by_section[sec_low] = old_values

        old_local = state.local[sec_low]
        new_local: Dict[str, _Local] = {}
        for key_low, decl in old_local.items():
            if key_low in text_map:
                parsed_key, text_value = text_map[key_low]
                if text_value == decl.value:
                    new_local[key_low] = _Local(decl.key, decl.value)
                else:
                    new_local[key_low] = _Local(parsed_key, text_value)

        for key_low, (parsed_key, text_value) in text_map.items():
            if key_low in new_local:
                continue
            old_value = old_values.get(key_low)
            if old_value is not None:
                old_text = (
                    "" if old_value.value is None else str(old_value.value)
                )
                old_source = str(old_value.source_section or "")
                if (
                    old_text == text_value
                    and old_source
                    and old_source.lower() != sec_low
                ):
                    # Неизменённое наследуемое значение: проверим
                    # пересчитанным разрешением ниже.
                    continue
                new_local[key_low] = _Local(parsed_key, text_value)
            else:
                new_local[key_low] = _Local(parsed_key, text_value)

        state.local[sec_low] = new_local
        state.tombstones[sec_low] = set()
        for key_low, (parsed_key, _text_value) in text_map.items():
            state._register_key(parsed_key)
            order = state.value_order.setdefault(sec_low, [])
            if key_low not in order:
                order.append(key_low)
        state.clear_cache()

    # Второй проход: согласовать наследование с текстом. Если
    # пересчитанное эффективное значение не совпадает с текстом (например,
    # родитель изменён, а строка ребёнка осталась прежней) — это локальный
    # override из сырой правки.
    for _ in range(len(semantic) + 2):
        changed = False
        state.clear_cache()
        for section in semantic:
            sec_low = str(section.name).lower()
            for key_low, (parsed_key, text_value) in text_maps[
                sec_low
            ].items():
                eff = state.effective(sec_low, key_low)
                if eff is not None and eff.value == text_value:
                    continue
                if key_low in state.local[sec_low]:
                    state.local[sec_low].pop(key_low, None)
                state.tombstones[sec_low].discard(key_low)
                state.local[sec_low][key_low] = _Local(
                    parsed_key,
                    text_value,
                )
                changed = True
        if not changed:
            break

    state.clear_cache()
    result: List[ResolvedSection] = []
    for section in semantic:
        sec_low = str(section.name).lower()
        text_map = text_maps[sec_low]
        old_values = old_values_by_section[sec_low]
        ordered_keys: List[str] = []
        seen_keys = set()
        for key_low in old_values:
            if key_low in text_map and key_low not in seen_keys:
                seen_keys.add(key_low)
                ordered_keys.append(key_low)
        for key_low in text_map:
            if key_low not in seen_keys:
                seen_keys.add(key_low)
                ordered_keys.append(key_low)

        values: List[ResolvedSectionValue] = []
        for key_low in ordered_keys:
            parsed_key, text_value = text_map[key_low]
            eff = state.effective(sec_low, key_low)
            old_value = old_values.get(key_low)
            if old_value is not None:
                old_text = (
                    "" if old_value.value is None else str(old_value.value)
                )
                old_source = str(old_value.source_section or "")
                same_value = old_text == text_value
                same_source = (
                    eff is not None
                    and str(eff.source_section).lower() == old_source.lower()
                )
                if same_value and same_source:
                    values.append(
                        ResolvedSectionValue(
                            key=old_value.key,
                            value=old_value.value,
                            source_section=old_value.source_section,
                            parent=old_value.parent,
                            chain=tuple(old_value.chain),
                        )
                    )
                    continue
            if eff is not None:
                values.append(
                    ResolvedSectionValue(
                        key=parsed_key,
                        value=eff.value,
                        source_section=eff.source_section,
                        parent=eff.parent,
                        chain=eff.chain,
                    )
                )
            else:
                values.append(
                    ResolvedSectionValue(
                        key=parsed_key,
                        value=text_value,
                        source_section=section.name,
                        parent="",
                        chain=(section.name,),
                    )
                )
        result.append(
            ResolvedSection(
                name=section.name,
                parents=tuple(section.parents),
                values=tuple(values),
            )
        )
    return tuple(result)


# ---------------------------------------------------------------- анализ


def _analyze_state(
    state: _SemanticState,
    edit: ImpactEdit,
) -> Tuple[ImpactEntry, ...]:
    _validate_edit(edit)
    target_low = state._section_lower(edit.section)
    target_name = state.by_name[target_low]
    key_low = str(edit.key).lower()
    action = str(edit.action or "").lower()

    old_eff = state.effective(target_low, key_low)
    old_had_local = key_low in state.local[target_low]
    new_state = state.clone()
    _apply_edit_to_state(new_state, edit)
    new_eff = new_state.effective(target_low, key_low)

    entries: List[ImpactEntry] = []

    if action == _ACTION_SET:
        target_kind = _KIND_DIRECT
    else:
        if new_eff is None:
            if old_eff is not None or old_had_local:
                target_kind = _KIND_DELETED
            else:
                target_kind = _KIND_UNCHANGED
        elif old_had_local:
            target_kind = _KIND_FALLBACK
        elif old_eff is not None and new_eff.value == old_eff.value:
            target_kind = _KIND_UNCHANGED
        else:
            target_kind = _KIND_DELETED

    if new_eff is not None:
        target_source = new_eff.source_section
        target_parent = new_eff.parent
        target_chain = new_eff.chain
    else:
        target_source = ""
        target_parent = ""
        target_chain = ()

    entries.append(
        ImpactEntry(
            section=target_name,
            key=edit.key,
            action=action,
            old_value=_value_of(old_eff),
            new_value=_value_of(new_eff),
            kind=target_kind,
            source_section=target_source,
            parent=target_parent,
            chain=target_chain,
            target=True,
            needs_decision=False,
        )
    )

    descendants = state.descendants(target_low)
    for section_name in state.order:
        sec_low = section_name.lower()
        if sec_low == target_low:
            continue
        old_child = state.effective(sec_low, key_low)
        new_child = new_state.effective(sec_low, key_low)
        if _effective_changed(old_child, new_child):
            if old_child is None:
                kind = _KIND_NEW_INHERITED
            elif new_child is None:
                kind = _KIND_DELETED
            elif action == _ACTION_DELETE:
                kind = _KIND_FALLBACK
            else:
                kind = _KIND_INHERITED

            if new_child is not None:
                source = new_child.source_section
                parent = new_child.parent
                chain = new_child.chain
            elif old_child is not None:
                source = old_child.source_section
                parent = old_child.parent
                chain = old_child.chain
            else:
                source = ""
                parent = ""
                chain = ()

            entries.append(
                ImpactEntry(
                    section=section_name,
                    key=edit.key,
                    action=action,
                    old_value=_value_of(old_child),
                    new_value=_value_of(new_child),
                    kind=kind,
                    source_section=source,
                    parent=parent,
                    chain=chain,
                    target=False,
                    needs_decision=False,
                )
            )
        elif sec_low in descendants and key_low in state.local[sec_low]:
            local_value = state.local[sec_low][key_low].value
            parent = old_child.parent if old_child is not None else ""
            entries.append(
                ImpactEntry(
                    section=section_name,
                    key=edit.key,
                    action=action,
                    old_value=local_value,
                    new_value=local_value,
                    kind=_KIND_LOCAL_OVERRIDE,
                    source_section=section_name,
                    parent=parent,
                    chain=(section_name,),
                    target=False,
                    needs_decision=False,
                )
            )
    return tuple(entries)


def analyze_edit(sections, edit: ImpactEdit) -> Tuple[ImpactEntry, ...]:
    """Проанализировать одну правку по текущей семантической модели.

    Возвращает кортеж строк отчёта: цель (``target=True``), затронутые
    наследники (``inherited``/``new_inherited``/``fallback``/``deleted``)
    и не изменённые локальные override наследников (``local_override``,
    ``needs_decision=False``). ``needs_decision`` в чистом анализе всегда
    ``False`` — режимы применяет планировщик.
    """
    _validate_edit(edit)
    state = _SemanticState(_validate_sections(sections))
    return _analyze_state(state, edit)


def analyze_edits(
    sections,
    edits,
) -> Tuple[ImpactEntry, ...]:
    """Последовательный анализ пакета правок по виртуальному состоянию."""
    state = _SemanticState(_validate_sections(sections))
    entries: List[ImpactEntry] = []
    for edit in edits or ():
        _validate_edit(edit)
        entries.extend(_analyze_state(state, edit))
        _apply_edit_to_state(state, edit)
    return tuple(entries)


# ---------------------------------------------------------------- планирование


class _PlannedEdits:
    """Упорядоченный список правок без дублей ``(section, key)``."""

    def __init__(self):
        self._slots: List[Optional[ImpactEdit]] = []
        self._index: Dict[Tuple[str, str], int] = {}

    @staticmethod
    def _key(edit: ImpactEdit) -> Tuple[str, str]:
        return (
            str(edit.section).lower(),
            str(edit.key).lower(),
        )

    def record(self, edit: ImpactEdit) -> None:
        key = self._key(edit)
        old_index = self._index.get(key)
        if old_index is not None:
            self._slots[old_index] = None
        self._slots.append(edit)
        self._index[key] = len(self._slots) - 1

    def result(self) -> Tuple[ImpactEdit, ...]:
        return tuple(
            edit for edit in self._slots if edit is not None
        )


def _effective_mode(
    edit: ImpactEdit,
    default_mode: str,
    explicit_mode: Optional[str],
) -> str:
    if explicit_mode is not None:
        return _validate_mode(explicit_mode)
    if edit.mode is not None and str(edit.mode).strip():
        return _validate_mode(str(edit.mode))
    return _validate_mode(default_mode)


def _plan_sequence(
    sections,
    edits,
    default_mode: str,
    explicit_mode: Optional[str],
    decisions: Optional[Mapping[Tuple[str, str], Optional[str]]],
) -> ImpactPlan:
    edit_list = tuple(edits or ())
    initial_sections = _validate_sections(sections)
    state = _SemanticState(initial_sections)
    if not edit_list:
        return ImpactPlan(
            edits=(),
            entries=(),
            sections=initial_sections,
            needs_decision=False,
        )

    # Заранее нормализуем решения, чтобы ошибка ключа всплыла сразу.
    normalized_decisions: Optional[Dict[Tuple[str, str], Optional[str]]]
    if decisions is None:
        normalized_decisions = None
    else:
        normalized_decisions = {}
        for marker, value in decisions.items():
            try:
                section_part, key_part = marker
            except (TypeError, ValueError):
                raise ValueError(
                    "Ключ решения должен быть парой (section, key): %r"
                    % (marker,)
                )
            normalized_decisions[
                (str(section_part).lower(), str(key_part).lower())
            ] = value

    planned = _PlannedEdits()
    plan_entries: List[ImpactEntry] = []
    needs_decision = False

    for edit in edit_list:
        _validate_edit(edit)
        mode = _effective_mode(edit, default_mode, explicit_mode)
        works = state.clone()
        analysis = _analyze_state(state, edit)

        planned.record(edit)
        _apply_edit_to_state(works, edit)

        key_low = str(edit.key).lower()
        for entry in analysis:
            if entry.target or entry.kind == _KIND_LOCAL_OVERRIDE:
                plan_entries.append(entry)
                continue

            decision = _DECISION_MISSING
            if normalized_decisions is not None:
                decision = normalized_decisions.get(
                    (entry.section.lower(), key_low),
                    _DECISION_MISSING,
                )

            if decision is not _DECISION_MISSING:
                if decision is None:
                    generated = ImpactEdit(
                        section=entry.section,
                        key=edit.key,
                        action=_ACTION_DELETE,
                        value="",
                    )
                    _apply_edit_to_state(works, generated)
                    planned.record(generated)
                    plan_entries.append(
                        replace(
                            entry,
                            new_value=None,
                            kind=_KIND_DELETED,
                            source_section="",
                            parent="",
                            chain=(),
                            needs_decision=False,
                        )
                    )
                else:
                    value = str(decision)
                    generated = ImpactEdit(
                        section=entry.section,
                        key=edit.key,
                        action=_ACTION_SET,
                        value=value,
                    )
                    _apply_edit_to_state(works, generated)
                    planned.record(generated)
                    plan_entries.append(
                        replace(
                            entry,
                            new_value=value,
                            source_section=entry.section,
                            parent=entry.parent,
                            chain=(entry.section,),
                            needs_decision=False,
                        )
                    )
                continue

            if mode == IMPACT_MODE_ASK:
                plan_entries.append(replace(entry, needs_decision=True))
                needs_decision = True
                continue

            if mode == IMPACT_MODE_PRESERVE_CHILDREN:
                if entry.old_value is None:
                    if str(edit.blocking_value or "") != "":
                        blocking = str(edit.blocking_value)
                        generated = ImpactEdit(
                            section=entry.section,
                            key=edit.key,
                            action=_ACTION_SET,
                            value=blocking,
                        )
                        _apply_edit_to_state(works, generated)
                        planned.record(generated)
                        plan_entries.append(
                            replace(
                                entry,
                                new_value=blocking,
                                source_section=entry.section,
                                parent=entry.parent,
                                chain=(entry.section,),
                                needs_decision=False,
                            )
                        )
                    else:
                        plan_entries.append(
                            replace(entry, needs_decision=True)
                        )
                        needs_decision = True
                else:
                    old_value = entry.old_value
                    generated = ImpactEdit(
                        section=entry.section,
                        key=edit.key,
                        action=_ACTION_SET,
                        value=old_value,
                    )
                    _apply_edit_to_state(works, generated)
                    planned.record(generated)
                    plan_entries.append(
                        replace(
                            entry,
                            new_value=old_value,
                            kind=_KIND_PRESERVED,
                            source_section=entry.section,
                            parent=entry.parent,
                            chain=(entry.section,),
                            needs_decision=False,
                        )
                    )
                continue

            # propagate_children
            if entry.new_value is None:
                generated = ImpactEdit(
                    section=entry.section,
                    key=edit.key,
                    action=_ACTION_DELETE,
                    value="",
                )
                _apply_edit_to_state(works, generated)
                planned.record(generated)
                plan_entries.append(
                    replace(entry, needs_decision=False)
                )
            else:
                value = entry.new_value
                generated = ImpactEdit(
                    section=entry.section,
                    key=edit.key,
                    action=_ACTION_SET,
                    value=value,
                )
                _apply_edit_to_state(works, generated)
                planned.record(generated)
                plan_entries.append(
                    replace(entry, needs_decision=False)
                )

        state = works

    return ImpactPlan(
        edits=planned.result(),
        entries=tuple(plan_entries),
        sections=state.materialize(),
        needs_decision=needs_decision,
    )


def plan_edit(
    sections,
    edit: ImpactEdit,
    *,
    mode: Optional[str] = None,
    decisions: Optional[Mapping[Tuple[str, str], Optional[str]]] = None,
) -> ImpactPlan:
    """Построить план для одной правки с выбранной стратегией.

    Приоритет режима: явный ``mode`` аргумента → ``edit.mode`` →
    ``preserve_children``.
    """
    return _plan_sequence(
        sections,
        (edit,),
        IMPACT_DEFAULT_MODE,
        mode,
        decisions,
    )


def plan_edits(
    sections,
    edits,
    *,
    default_mode: str = IMPACT_DEFAULT_MODE,
    decisions: Optional[Mapping[Tuple[str, str], Optional[str]]] = None,
) -> ImpactPlan:
    """Построить план для пакета правок последовательно.

    Режим каждого шага: ``edit.mode`` (если задан) → ``default_mode``.
    Шаги анализируются по виртуальному состоянию после предыдущих шагов
    и их сгенерированных правок. Явная правка шага заменяет ранее
    сгенерированную правку того же ``(section, key)``.
    """
    return _plan_sequence(
        sections,
        edits,
        default_mode,
        None,
        decisions,
    )


def apply_impact_edits(
    sections,
    edits,
) -> Tuple[ResolvedSection, ...]:
    """Применить локальные правки к семантической модели секций.

    ``edits`` — последовательность ``ImpactEdit`` (например,
    ``plan.edits``). Возвращает обновлённые секции с пересчитанным
    происхождением; входная модель не изменяется.
    """
    state = _SemanticState(_validate_sections(sections))
    for edit in edits or ():
        _validate_edit(edit)
        _apply_edit_to_state(state, edit)
    return state.materialize()


__all__ = [
    "IMPACT_DEFAULT_MODE",
    "IMPACT_MODES",
    "IMPACT_MODE_ASK",
    "IMPACT_MODE_PRESERVE_CHILDREN",
    "IMPACT_MODE_PROPAGATE_CHILDREN",
    "ImpactEdit",
    "ImpactEntry",
    "ImpactPlan",
    "ImpactUnavailableError",
    "analyze_edit",
    "analyze_edits",
    "apply_impact_edits",
    "plan_edit",
    "plan_edits",
    "refresh_resolved_sections",
]

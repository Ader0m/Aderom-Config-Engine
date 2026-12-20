# -*- coding: utf-8 -*-
"""Доменная модель лута из трупов (death_generic.ltx).

Модуль не парсит LTX самостоятельно: секции, упорядоченные родители и
происхождение значений приходят из SDK-контракта resolved-структуры.
Здесь остаётся только доменная логика лута: классификация секций,
шансы, item_count, clean_body, наследование и проверка правок.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional, Tuple

BASE_SECTIONS = frozenset(
    {
        "base",
        "base_experienced",
        "clean_body",
        "private",
        "private_experienced",
    }
)
SERVICE_SECTIONS = frozenset(
    {
        "item_count",
        "keep_one",
        "keep_items",
        "spawn_by_story_id",
        "weapon_drop_condition",
        "outfit_drop_condition",
        "outfit_drop_settings",
        "outfit_by_visual",
    }
)
RANK_ORDER = {
    "": 0,
    "novice": 1,
    "trainee": 2,
    "experienced": 3,
    "professional": 4,
    "veteran": 5,
    "expert": 6,
    "master": 7,
    "legend": 8,
}
_RANKS = tuple(rank for rank in RANK_ORDER if rank)
_COUNT_RE = re.compile(r"^\s*(\d+)\s*[,;]\s*(\d+)\s*$")
_ITEM_SUFFIX_RE = re.compile(r"^(.*)__(\d+)$")


def item_base_section(item_id: str) -> str:
    """Базовая секция предмета: ``drug_coagulant__1`` → ``drug_coagulant``.

    Игровые ``ItemProcessor``/``utils_item`` разбирают суффикс ``__N`` как
    количество использований, если базовая секция существует в ``system.ltx``.
    """
    return split_item_uses(item_id)[0]


def split_item_uses(item_id: str):
    """Вернуть ``(базовая_секция, uses|None)`` для ключа таблицы дропа."""
    lowered = str(item_id or "").strip().lower()
    match = _ITEM_SUFFIX_RE.match(lowered)
    if match is not None:
        return match.group(1), int(match.group(2))
    return lowered, None


def validate_uses(text, max_uses) -> Tuple[Optional[int], Optional[str]]:
    raw = str(text or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return None, "Кол-во использований должно быть целым числом."
    limit = int(max_uses or 0)
    if value < 1:
        return None, "Кол-во использований должно быть не меньше 1."
    if limit and value > limit:
        return None, "Кол-во использований не может быть больше %d." % limit
    return value, None


def item_key_for_uses(base_section: str, uses: int, max_uses: int) -> str:
    base = str(base_section or "").strip().lower()
    if int(uses) >= int(max_uses or 0):
        return base
    return "%s__%d" % (base, int(uses))


def descendant_sections(model: DeathLootModel, section_name: str):
    """Все транзитивные наследники секции (без служебных секций)."""
    lookup = model.by_name()
    target = str(section_name or "").lower()
    children = {}
    for section in model.sections:
        if section.group == "service":
            continue
        for parent in section.parents:
            children.setdefault(str(parent).lower(), []).append(section.name)
    result = []
    seen = {target}
    stack = [target]
    while stack:
        current = stack.pop(0)
        for child_name in children.get(current, ()):
            key = child_name.lower()
            if key in seen:
                continue
            seen.add(key)
            result.append(child_name)
            stack.append(key)
    return tuple(result)


def section_exists_for_item(item_id: str, known_sections) -> bool:
    """Есть ли секция предмета (с учётом суффикса ``__N``) в system.ltx."""
    known = {str(name or "").strip().lower() for name in (known_sections or ())}
    lowered = str(item_id or "").strip().lower()
    if not lowered:
        return False
    if lowered in known:
        return True
    return item_base_section(lowered) in known


@dataclass(frozen=True)
class LootEntry:
    item_id: str
    raw_value: str
    chance: float
    source_section: str = ""
    parent: str = ""
    chain: tuple[str, ...] = field(default_factory=tuple)
    is_local: bool = False
    is_override: bool = False
    hidden: bool = False

    @property
    def badge_target(self) -> str:
        if self.is_local:
            return self.parent or self.source_section
        return self.source_section or self.parent

    @property
    def badge_kind(self) -> str:
        if self.is_local and self.is_override:
            return "override"
        if self.is_local:
            return "local"
        return "inherited"


@dataclass(frozen=True)
class LootSection:
    name: str
    parents: tuple[str, ...] = field(default_factory=tuple)
    entries: tuple[LootEntry, ...] = field(default_factory=tuple)
    raw_values: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    group: str = "loot"
    faction: str = ""
    private: bool = False
    rank_index: int = 0
    hidden_count: int = 0

    @property
    def visible_entries(self):
        return tuple(entry for entry in self.entries if not entry.hidden)

    def entry_map(self):
        return {entry.item_id.lower(): entry for entry in self.entries}

    def raw_map(self):
        return dict(self.raw_values)


@dataclass(frozen=True)
class DeathLootModel:
    sections: tuple[LootSection, ...] = field(default_factory=tuple)
    counts: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    clean_body_keys: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def by_name(self):
        return {section.name.lower(): section for section in self.sections}

    def section(self, name) -> Optional[LootSection]:
        wanted = str(name or "").strip().lower()
        for section in self.sections:
            if section.name.lower() == wanted:
                return section
        return None

    def count_map(self):
        return {
            str(key).lower(): str(value)
            for key, value in self.counts
        }

    def count_for(self, item_id) -> str:
        return self.count_map().get(str(item_id or "").lower(), "")

    def has_clean_body(self, item_id) -> bool:
        return str(item_id or "").lower() in set(self.clean_body_keys)


def parse_chance(raw) -> Optional[float]:
    text = str(raw or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


def validate_chance(text) -> Tuple[Optional[str], Optional[str]]:
    """Проверить шанс: только 0..1, как в файле. Вернуть (текст, ошибка)."""
    raw = str(text or "").strip().replace(",", ".")
    value = parse_chance(raw)
    if value is None:
        return None, "Шанс должен быть числом (например, 0.05)."
    if value < 0.0 or value > 1.0:
        return None, "Шанс должен быть в диапазоне 0..1."
    return raw, None


def validate_count(text) -> Tuple[Optional[str], Optional[str]]:
    match = _COUNT_RE.match(str(text or ""))
    if match is None:
        return None, "Количество задаётся как «мин, макс», например «1, 1»."
    low = int(match.group(1))
    high = int(match.group(2))
    if low < 0 or high < 0:
        return None, "Количество не может быть отрицательным."
    if low > high:
        return None, "Минимум не может быть больше максимума."
    return "%d, %d" % (low, high), None


def _looks_like_service(name: str) -> bool:
    low = str(name or "").lower()
    return low in SERVICE_SECTIONS or low.startswith("outfit_")


def _section_sort_key(section: LootSection):
    if section.group == "base":
        return (0, section.name.lower())
    if section.group == "service":
        return (2, section.name.lower())
    return (
        1,
        section.faction.lower(),
        1 if section.private else 0,
        section.rank_index,
        section.name.lower(),
    )


def _parse_loot_section_name(name: str):
    base = str(name or "").lower()
    rank = ""
    faction_part = base
    for candidate in _RANKS:
        suffix = "_" + candidate
        if base.endswith(suffix):
            rank = candidate
            faction_part = base[: -len(suffix)]
            break
    private = False
    if faction_part.endswith("_private"):
        private = True
        faction_part = faction_part[: -len("_private")]
    return faction_part, private, RANK_ORDER.get(rank, 0)


def build_loot_model(sections) -> DeathLootModel:
    """Собрать модель лута из разрешённых секций SDK."""
    raw_sections = {}
    order = []
    for section in sections or ():
        name = str(section.name)
        raw_sections[name] = section
        order.append(name)

    counts = []
    item_count = raw_sections.get("item_count")
    if item_count is not None:
        counts = [
            (str(value.key), str(value.value))
            for value in item_count.values
        ]
    clean_body = raw_sections.get("clean_body")
    clean_keys = (
        tuple(str(value.key).lower() for value in clean_body.values)
        if clean_body is not None
        else ()
    )

    loot_sections = []
    for name in order:
        section = raw_sections[name]
        parents = tuple(str(parent) for parent in section.parents)
        if _looks_like_service(name):
            raw_values = tuple(
                (str(value.key), str(value.value))
                for value in section.values
            )
            loot_sections.append(
                LootSection(
                    name=name,
                    parents=parents,
                    raw_values=raw_values,
                    group="service",
                )
            )
            continue

        parsed = []
        had_float = False
        for value in section.values:
            key = str(value.key)
            raw_value = str(value.value)
            chance = parse_chance(raw_value)
            if chance is None:
                continue
            had_float = True
            source_section = str(value.source_section or "")
            parent = str(value.parent or "")
            is_local = (
                not source_section
                or source_section.lower() == name.lower()
            )
            is_override = is_local and bool(parent)
            hidden = chance <= 0.0
            parsed.append(
                LootEntry(
                    item_id=key,
                    raw_value=raw_value,
                    chance=chance,
                    source_section=source_section,
                    parent=parent,
                    chain=tuple(str(item) for item in value.chain),
                    is_local=is_local,
                    is_override=is_override,
                    hidden=hidden,
                )
            )
        if not had_float:
            raw_values = tuple(
                (str(value.key), str(value.value))
                for value in section.values
            )
            loot_sections.append(
                LootSection(
                    name=name,
                    parents=parents,
                    raw_values=raw_values,
                    group="service",
                )
            )
            continue

        group = "base" if name.lower() in BASE_SECTIONS else "loot"
        faction, private, rank_index = _parse_loot_section_name(name)
        hidden_count = sum(1 for entry in parsed if entry.hidden)
        loot_sections.append(
            LootSection(
                name=name,
                parents=parents,
                entries=tuple(parsed),
                group=group,
                faction=faction,
                private=private,
                rank_index=rank_index,
                hidden_count=hidden_count,
            )
        )

    loot_sections.sort(key=_section_sort_key)
    warnings = []
    if not any(section.group == "loot" for section in loot_sections):
        warnings.append("В death_generic.ltx не найдены секции лута.")
    return DeathLootModel(
        sections=tuple(loot_sections),
        counts=tuple(counts),
        clean_body_keys=clean_keys,
        warnings=tuple(warnings),
    )


def _entry_for(section: LootSection, item_id: str) -> Optional[LootEntry]:
    wanted = str(item_id or "").lower()
    for entry in section.entries:
        if entry.item_id.lower() == wanted:
            return entry
    return None


def _winning_parent(model: DeathLootModel, section: LootSection,
                    item_id: str) -> str:
    lookup = model.by_name()
    for parent_name in reversed(section.parents):
        parent = lookup.get(str(parent_name).lower())
        if parent is None:
            continue
        if _entry_for(parent, item_id) is not None:
            return parent.name
    return ""


def affected_inheritors(model: DeathLootModel, target_section: str,
                        item_id: str):
    """Наследники, чьё значение реально идёт через редактируемую секцию.

    Учитывает каскад нескольких родителей: более поздний родитель или
    локальный ключ блокирует влияние.
    """
    lookup = model.by_name()
    target = lookup.get(str(target_section or "").lower())
    if target is None:
        return ()
    wanted = str(item_id or "").lower()
    if _entry_for(target, wanted) is None:
        return ()
    result = []
    for section in model.sections:
        if section.group == "service":
            continue
        if section.name.lower() == target.name.lower():
            continue
        entry = _entry_for(section, item_id)
        if entry is None:
            continue
        if entry.is_local:
            continue
        current = section
        seen = set()
        while current is not None and current.name.lower() not in seen:
            seen.add(current.name.lower())
            parent_name = _winning_parent(model, current, item_id)
            if not parent_name:
                break
            if parent_name.lower() == target.name.lower():
                result.append((section.name, entry.raw_value))
                break
            parent = lookup.get(parent_name.lower())
            if parent is None:
                break
            parent_entry = _entry_for(parent, item_id)
            if parent_entry is None:
                break
            if parent_entry.is_local:
                break
            current = parent
    return tuple(result)


@dataclass(frozen=True)
class LootSearchResult:
    section: str
    section_index: int
    item_id: str
    display_name: str
    raw_value: str
    chance: float
    count_text: str
    uses: Optional[int]
    max_uses: int
    badge_kind: str
    badge_target: str
    source_section: str
    parent: str
    chain: tuple[str, ...] = field(default_factory=tuple)
    missing_section: bool = False


def search_loot_model(
    model: DeathLootModel,
    meta_payload,
    query,
    kinds,
    known_sections,
) -> tuple[LootSearchResult, ...]:
    """Найти предмет во всех секциях лута (для процессного поиска)."""
    needle = str(query or "").strip().lower()
    if not needle or model is None:
        return ()
    tokens = [token for token in needle.split() if token]
    meta = {}
    for row in meta_payload or ():
        try:
            section_name, name, kind, max_uses = row
        except (TypeError, ValueError):
            continue
        meta[str(section_name).lower()] = (
            str(name or ""),
            str(kind or ""),
            int(max_uses or 0),
        )
    kind_filter = {str(kind) for kind in (kinds or ()) if str(kind)}
    known = {
        str(name or "").strip().lower()
        for name in (known_sections or ())
        if str(name or "").strip()
    }
    counts = {
        str(key).lower(): str(value)
        for key, value in (model.counts or ())
    }
    results = []
    for section_index, section in enumerate(model.sections):
        if section.group == "service":
            continue
        section_lower = section.name.lower()
        for entry in section.entries:
            if entry.hidden:
                continue
            item_lower = entry.item_id.lower()
            base_id = item_base_section(item_lower)
            name, kind, max_uses = meta.get(base_id, ("", "", 0))
            if kind_filter and kind not in kind_filter:
                continue
            missing = bool(known) and (
                item_lower not in known and base_id not in known
            )
            display_name = (
                entry.item_id
                if missing
                else (name or base_id)
            )
            haystack = " ".join(
                [
                    item_lower,
                    base_id,
                    name.lower(),
                    kind.lower(),
                ]
            )
            if not all(token in haystack for token in tokens):
                continue
            uses_value = None
            if max_uses > 1:
                _base, suffix_uses = split_item_uses(item_lower)
                uses_value = (
                    suffix_uses
                    if suffix_uses is not None
                    else max_uses
                )
            if entry.is_local and entry.is_override:
                badge_kind = "override"
            elif entry.is_local:
                badge_kind = "local"
            else:
                badge_kind = "inherited"
            results.append(
                LootSearchResult(
                    section=section_lower,
                    section_index=section_index,
                    item_id=entry.item_id,
                    display_name=display_name,
                    raw_value=entry.raw_value,
                    chance=entry.chance,
                    count_text=counts.get(item_lower, ""),
                    uses=uses_value,
                    max_uses=max_uses,
                    badge_kind=badge_kind,
                    badge_target=entry.badge_target,
                    source_section=entry.source_section,
                    parent=entry.parent,
                    chain=tuple(entry.chain),
                    missing_section=missing,
                )
            )
    results.sort(
        key=lambda result: (
            result.display_name.lower(),
            result.section_index,
            result.item_id.lower(),
        )
    )
    return tuple(results)


@dataclass(frozen=True)
class AddPlan:
    """План добавления предмета: кандидаты, включённые секции и правки."""

    sections: tuple = ()
    candidates: tuple = ()
    excluded: tuple = ()
    overrides: tuple = ()
    target: str = ""


def _add_plan(
    model: DeathLootModel,
    section_name: str,
    item_id: str,
    chance_text: str,
    excluded_sections=(),
) -> AddPlan:
    lookup = model.by_name()
    target = lookup.get(str(section_name or "").strip().lower())
    key = str(item_id or "").strip().lower()
    if target is None or not key:
        return AddPlan()
    local = {}
    for section in model.sections:
        if section.group == "service":
            continue
        entry = section.entry_map().get(key)
        if entry is not None and entry.is_local:
            local[section.name.lower()] = entry.raw_value
    target_low = target.name.lower()
    local[target_low] = str(chance_text or "").strip()
    if target_low != "clean_body" and not model.has_clean_body(key):
        if "clean_body" in lookup:
            local["clean_body"] = "0.0"

    def effective_map(extra=None):
        current = dict(local)
        if extra:
            current.update(extra)
        cache = {}

        def effective(name, stack):
            if name in cache:
                return cache[name]
            if name in stack:
                return None
            section = lookup.get(name)
            if section is None or section.group == "service":
                return None
            stack = stack | {name}
            value = None
            for parent in section.parents:
                parent_value = effective(str(parent).lower(), stack)
                if parent_value is not None:
                    value = parent_value
            if name in current:
                value = current[name]
            cache[name] = value
            return value

        values = {}
        for section in model.sections:
            if section.group == "service":
                continue
            values[section.name.lower()] = effective(
                section.name.lower(),
                frozenset(),
            )
        return values

    base_values = effective_map()
    potential = {}
    potential_order = []
    for section in model.sections:
        if section.group == "service":
            continue
        low = section.name.lower()
        value = base_values.get(low)
        if value is None:
            continue
        chance = parse_chance(value)
        if chance is None or chance <= 0.0:
            continue
        potential[low] = str(value)
        potential_order.append(low)

    excluded = {
        str(name or "").strip().lower()
        for name in (excluded_sections or ())
        if str(name or "").strip()
    }
    excluded.discard(target_low)
    excluded &= set(potential)
    overrides = {
        low: "0.0" for low in potential_order if low in excluded
    }
    for _ in range(len(model.sections) + 2):
        sim_values = effective_map(overrides)
        changed = False
        for low in potential_order:
            if low in excluded:
                continue
            value = sim_values.get(low)
            chance = parse_chance(value)
            if chance is not None and chance > 0.0:
                continue
            desired = potential[low]
            if overrides.get(low) != desired:
                overrides[low] = desired
                changed = True
        if not changed:
            break
    final_values = effective_map(overrides)
    result = []
    for low in potential_order:
        if low in excluded:
            continue
        value = final_values.get(low)
        chance = parse_chance(value)
        if chance is not None and chance > 0.0:
            result.append((lookup[low].name, str(value)))
    return AddPlan(
        sections=tuple(result),
        candidates=tuple(
            (lookup[low].name, str(potential[low]))
            for low in potential_order
        ),
        excluded=tuple(
            lookup[low].name
            for low in potential_order
            if low in excluded
        ),
        overrides=tuple(
            (lookup[low].name, str(value))
            for low, value in overrides.items()
            if low in lookup
        ),
        target=target.name,
    )


def add_sections_plan(
    model: DeathLootModel,
    section_name: str,
    item_id: str,
    chance_text: str,
    excluded_sections=(),
) -> AddPlan:
    """План появления предмета в секциях с учётом исключений."""
    return _add_plan(
        model,
        section_name,
        item_id,
        chance_text,
        excluded_sections,
    )


def sections_after_add(model: DeathLootModel, section_name: str,
                       item_id: str, chance_text: str,
                       excluded_sections=()):
    """Секции, где предмет будет эффективно виден после добавления."""
    plan = _add_plan(
        model,
        section_name,
        item_id,
        chance_text,
        excluded_sections,
    )
    return plan.sections


def build_add_edits(model: DeathLootModel, section_name: str, item_id: str,
                    chance_text: str = "1.0", count_text: str = "1, 1",
                    excluded_sections=()):
    """Пакет правок для добавления предмета в секцию."""
    from sdk.features.documents import ResolvedFieldEdit

    section_name = str(section_name or "")
    item_id = str(item_id or "").strip()
    if not section_name or not item_id:
        return []
    plan = _add_plan(
        model,
        section_name,
        item_id,
        chance_text,
        excluded_sections,
    )
    edits = {}
    order = []

    def put(section, key, value):
        marker = (str(section).lower(), str(key).lower())
        if marker in edits:
            return
        edits[marker] = ResolvedFieldEdit(
            section=str(section),
            key=str(key),
            action="set",
            value=str(value),
        )
        order.append(marker)

    put(section_name, item_id, chance_text)
    section = model.section(section_name)
    if section is not None and section.group == "service":
        return [edits[item] for item in order]

    if not model.count_for(item_id):
        put("item_count", item_id, count_text or "1, 1")
    if (
        section_name.lower() != "clean_body"
        and not model.has_clean_body(item_id)
    ):
        put("clean_body", item_id, "0.0")
    for override_section, value in plan.overrides:
        put(override_section, item_id, value)
    return [edits[item] for item in order]

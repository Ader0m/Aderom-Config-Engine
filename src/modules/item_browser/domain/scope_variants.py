# -*- coding: utf-8 -*-
"""Прицельные варианты оружия: группировка и модель полей карточки.

Доменные правила для секций-клонов оружия с установленным прицелом:

- вариант определяется по непустому ``1icon_layer``, оружейному ``kind``
  (``w_*``) и ``parent_section``, указывающему на базовое оружие;
- вариант привязывается к секции прицела только если суффикс имени
  варианта после базовой секции совпадает с существующей секцией прицела;
- модель отображаемых в карточке прицела полей фиксирована для всего
  текущего каталога и строится как объединение ключей, которые хотя бы у
  одного прицельного варианта отсутствуют в базе или отличаются от неё
  по значению (например, ``inv_weight`` попадает в модель, даже если у
  конкретного прицела вес совпадает с базой);
- для каждого варианта строка модели содержит его текущее значение, а
  отсутствующий в секции ключ показывается пустым и может быть добавлен
  правкой.

Секции без найденной секции прицела (включая ``custom``-оружие) остаются
обычными самостоятельными предметами и в группу не попадают.
"""

from __future__ import annotations

from sdk.features.items.models import (
    ItemField,
    ItemWeaponScopeGroup,
    ItemWeaponScopeVariant,
)


def _entry_fields(entry):
    return tuple(getattr(entry, "fields", ()) or ())


def _field_map(entry):
    result = {}
    for field in _entry_fields(entry):
        key = str(getattr(field, "key", "") or "")
        lower = key.strip().lower()
        if lower and lower not in result:
            result[lower] = field
    return result


def _entry_field_map(entry, field_maps=None):
    if field_maps is None:
        return _field_map(entry)
    key = id(entry)
    mapping = field_maps.get(key)
    if mapping is None:
        mapping = _field_map(entry)
        field_maps[key] = mapping
    return mapping


def _field_value(entry, key, field_maps=None):
    wanted = str(key or "").strip().lower()
    if not wanted:
        return ""
    field = _entry_field_map(entry, field_maps).get(wanted)
    if field is None:
        return ""
    return str(getattr(field, "value", "") or "")


def _has_weapon_kind(entry, field_maps=None):
    return (
        _field_value(entry, "kind", field_maps)
        .strip()
        .lower()
        .startswith("w_")
    )


def _looks_like_scope(entry, field_maps=None):
    section_class = (
        _field_value(entry, "class", field_maps).strip().upper()
    )
    if section_class == "WP_SCOPE":
        return True
    if (
        _field_value(entry, "repair_type", field_maps)
        .strip()
        .lower()
        == "scope"
    ):
        return True
    spawn = (
        _field_value(entry, "$spawn", field_maps)
        .strip()
        .strip('"')
        .lower()
    )
    return "scope" in spawn


def _changed_fields(base_entry, variant_entry, field_maps=None):
    base_values = {
        lower: str(getattr(field, "value", "") or "")
        for lower, field in _entry_field_map(
            base_entry,
            field_maps,
        ).items()
    }
    changed = []
    for field in _entry_fields(variant_entry):
        key = str(getattr(field, "key", "") or "")
        lower = key.strip().lower()
        if not key:
            continue
        value = str(getattr(field, "value", "") or "")
        if lower not in base_values or value != base_values[lower]:
            changed.append(field)
    changed.sort(key=lambda item: str(getattr(item, "key", "")).lower())
    return tuple(changed)


def _build_weapon_scope_variant(
    base_entry,
    variant_entry,
    scope_section,
    field_keys,
    field_maps=None,
) -> ItemWeaponScopeVariant:
    if not field_keys:
        changed = _changed_fields(
            base_entry,
            variant_entry,
            field_maps,
        )
        key_names = {}
        for field in changed:
            key = str(getattr(field, "key", "") or "")
            if key:
                key_names.setdefault(key.lower(), key)
        field_keys = tuple(
            sorted(key_names.values(), key=lambda key: key.lower())
        )

    variant_map = _entry_field_map(variant_entry, field_maps)
    fields = []
    for key in field_keys:
        key = str(key or "")
        if not key:
            continue
        field = variant_map.get(key.lower())
        if field is None:
            fields.append(ItemField(key=key, value="", line_number=0))
            continue
        fields.append(
            ItemField(
                key=str(getattr(field, "key", "") or key),
                value=str(getattr(field, "value", "") or ""),
                line_number=int(
                    getattr(field, "line_number", 0) or 0
                ),
            )
        )
    return ItemWeaponScopeVariant(
        section=str(getattr(variant_entry, "section", "") or ""),
        scope_section=str(scope_section or ""),
        fields=tuple(fields),
    )


def build_weapon_scope_variant(
    base_entry,
    variant_entry,
    scope_section,
    field_keys=None,
) -> ItemWeaponScopeVariant:
    """Собрать строки фиксированной модели полей для варианта прицела.

    ``field_keys`` — ключи модели, общие для всех прицельных карточек.
    Без него (совместимый вызов для одной записи) модель строится по
    полям, отличающимся от базовой секции.
    """
    return _build_weapon_scope_variant(
        base_entry,
        variant_entry,
        scope_section,
        field_keys,
    )


def _scope_memberships(entries, field_maps=None):
    records = [entry for entry in (entries or ()) if entry is not None]
    by_section = {
        str(getattr(entry, "section", "") or "").lower(): entry
        for entry in records
        if str(getattr(entry, "section", "") or "").strip()
    }
    members = []
    for entry in records:
        variant_section = str(getattr(entry, "section", "") or "").strip()
        if not variant_section:
            continue
        variant_lower = variant_section.lower()

        if not _field_value(entry, "1icon_layer", field_maps).strip():
            continue
        if not _has_weapon_kind(entry, field_maps):
            continue

        parent_lower = (
            _field_value(entry, "parent_section", field_maps)
            .strip()
            .lower()
        )
        if not parent_lower or parent_lower == variant_lower:
            continue
        base_entry = by_section.get(parent_lower)
        if base_entry is None or not _has_weapon_kind(
            base_entry,
            field_maps,
        ):
            continue
        if not variant_lower.startswith(parent_lower + "_"):
            continue

        scope_key = variant_lower[len(parent_lower) + 1:]
        if not scope_key:
            continue
        scope_entry = by_section.get(scope_key)
        if scope_entry is None or not _looks_like_scope(
            scope_entry,
            field_maps,
        ):
            continue

        members.append(
            (
                parent_lower,
                str(getattr(base_entry, "section", "") or ""),
                base_entry,
                entry,
                str(getattr(scope_entry, "section", "") or scope_key),
            )
        )
    return members


def build_weapon_scope_model(entries):
    """Вернуть ``(группы, ключи фиксированной модели полей)``."""
    field_maps = {}
    members = _scope_memberships(entries, field_maps)

    key_names = {}
    for _parent, _base_section, base, variant, _scope in members:
        changed = _changed_fields(base, variant, field_maps)
        for field in changed:
            key = str(getattr(field, "key", "") or "")
            if key:
                key_names.setdefault(key.lower(), key)
    field_keys = tuple(
        sorted(key_names.values(), key=lambda key: key.lower())
    )

    grouped = {}
    for parent_lower, base_section, base, variant_entry, scope_section in (
        members
    ):
        variant = _build_weapon_scope_variant(
            base,
            variant_entry,
            scope_section,
            field_keys,
            field_maps=field_maps,
        )
        grouped.setdefault(
            parent_lower,
            (base_section, []),
        )[1].append(variant)

    groups = []
    for _base_lower, (base_section, variants) in sorted(
        grouped.items(),
        key=lambda pair: pair[0],
    ):
        variants.sort(
            key=lambda item: (
                item.scope_section.lower(),
                item.section.lower(),
            )
        )
        groups.append(
            ItemWeaponScopeGroup(
                base_section=base_section,
                variants=tuple(variants),
            )
        )
    return tuple(groups), field_keys


def build_weapon_scope_groups(entries):
    """Сгруппировать прицельные варианты оружия по базовым секциям."""
    groups, _field_keys = build_weapon_scope_model(entries)
    return groups

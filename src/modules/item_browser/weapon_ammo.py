# -*- coding: utf-8 -*-
"""Патроны оружия для карточки предмета.

Чистые правила модуля ``item_browser``:

- оружие определяется по ``kind = w_*`` (кроме ``w_ammo``, ``w_misc``
  и ``w_base``) и не отключённому ``show_ammo``; ``w_misc`` — это
  навесное оборудование (прицелы, глушители, подствольники), у него
  нет патронов;
- патрон — предмет с ``kind = w_ammo`` (или классом боеприпаса);
  фиктивные патроны (``fake_ammo``) не предлагаются для добавления;
- список доступных оружию патронов — поле ``ammo_class`` секции оружия
  (секции патронов через запятую);
- добавление/удаление патрона меняет только значение ``ammo_class``,
  запись выполняет общий конвейер документа.
"""

from __future__ import annotations

AMMO_CLASS_KEY = "ammo_class"

_FALSE_VALUES = frozenset(("false", "off", "0", "no"))
_TRUE_VALUES = frozenset(("true", "on", "1", "yes"))
_AMMO_CLASS_NAMES = frozenset(("AMMO", "AMMO_S"))
_NON_WEAPON_KINDS = frozenset(("w_ammo", "w_misc", "w_base"))


def _field(entry, key):
    if entry is None:
        return ""
    value = entry.field(key)
    return str(value or "").strip()


def _bool_field(entry, key, default=False):
    value = _field(entry, key).strip('"').strip().lower()
    if not value:
        return default
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    return default


def is_weapon_entry(entry) -> bool:
    """Является ли предмет оружием, которому можно менять патроны."""
    if entry is None:
        return False
    kind = _field(entry, "kind").lower()
    if not kind.startswith("w_") or kind in _NON_WEAPON_KINDS:
        return False
    if not _bool_field(entry, "show_ammo", default=True):
        return False
    return True


def is_ammo_entry(entry) -> bool:
    """Является ли предмет патроном."""
    if entry is None:
        return False
    if _field(entry, "kind").lower() == "w_ammo":
        return True
    class_name = _field(entry, "class").upper()
    if class_name in _AMMO_CLASS_NAMES:
        return True
    return class_name.startswith("S_")


def is_selectable_ammo_entry(entry) -> bool:
    """Патрон, доступный для добавления оружию в списке каталога."""
    if not is_ammo_entry(entry):
        return False
    if _bool_field(entry, "fake_ammo", default=False):
        return False
    return True


def parse_ammo_class(value) -> tuple[str, ...]:
    """Разобрать значение ``ammo_class`` в кортеж секций патронов."""
    tokens = []
    for raw in str(value or "").split(","):
        token = str(raw or "").strip().strip('"').strip("'").strip()
        if token:
            tokens.append(token)
    return tuple(tokens)


def format_ammo_class(tokens) -> str:
    return ", ".join(
        str(token).strip()
        for token in (tokens or ())
        if str(token).strip()
    )


def weapon_ammo_sections(entry) -> tuple[str, ...]:
    """Секции патронов из поля ``ammo_class`` оружия."""
    return parse_ammo_class(_field(entry, AMMO_CLASS_KEY))


def add_ammo_class_section(value, section) -> tuple[str, bool]:
    """Вернуть ``(новое значение ammo_class, изменилось ли)``."""
    wanted = str(section or "").strip()
    current = str(value or "")
    if not wanted:
        return current, False
    tokens = list(parse_ammo_class(current))
    wanted_key = wanted.lower()
    if any(token.lower() == wanted_key for token in tokens):
        return format_ammo_class(tokens), False
    tokens.append(wanted)
    return format_ammo_class(tokens), True


def remove_ammo_class_section(value, section) -> tuple[str, bool]:
    """Убрать секцию патрона из ``ammo_class``."""
    wanted = str(section or "").strip()
    current = str(value or "")
    if not wanted:
        return current, False
    tokens = list(parse_ammo_class(current))
    wanted_key = wanted.lower()
    remaining = [
        token for token in tokens if token.lower() != wanted_key
    ]
    if len(remaining) == len(tokens):
        return format_ammo_class(tokens), False
    return format_ammo_class(remaining), True

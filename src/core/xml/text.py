# -*- coding: utf-8 -*-
"""Общее экранирование и разэкранирование XML-текста."""

from __future__ import annotations

import re


_XML_ESCAPE = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
}

_XML_ENTITIES = {
    "lt": "<",
    "gt": ">",
    "amp": "&",
    "quot": '"',
    "apos": "'",
}

_XML_ENTITY_RE = re.compile(r"&(#?)([0-9A-Za-z]+);")
_TAG_ATTR_RE = re.compile(r"""([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def iter_tag_attributes(text, tag):
    """Перебрать атрибуты всех тегов ``<tag ...>`` как словари."""
    pattern = re.compile(r"<%s\b([^>]*)>" % re.escape(str(tag)), re.IGNORECASE)
    for match in pattern.finditer(str(text or "")):
        attrs = {}
        for attr in _TAG_ATTR_RE.finditer(match.group(1)):
            key = attr.group(1).lower()
            value = attr.group(2)
            if value is None:
                value = attr.group(3)
            attrs[key] = value
        yield attrs


def escape_attr(value) -> str:
    """Экранировать значение атрибута."""
    return re.sub(
        r"[&<>\"]",
        lambda match: _XML_ESCAPE[match.group(0)],
        str(value),
    )


def escape_text(value) -> str:
    """Экранировать текстовый узел."""
    return re.sub(
        r"[&<>]",
        lambda match: _XML_ESCAPE[match.group(0)],
        str(value),
    )


def unescape_text(value) -> str:
    """Раскрыть XML-сущности (именованные и числовые)."""
    text = str(value)

    def replace(match):
        marker, body = match.group(1), match.group(2)
        if marker == "#":
            try:
                if body[:1].lower() == "x":
                    code = int(body[1:], 16)
                else:
                    code = int(body, 10)
            except ValueError:
                return match.group(0)
            return chr(code)
        return _XML_ENTITIES.get(body, match.group(0))

    return _XML_ENTITY_RE.sub(replace, text)


__all__ = ["escape_attr", "escape_text", "iter_tag_attributes", "unescape_text"]

# -*- coding: utf-8 -*-
"""Порт документов: разбор LTX/XML и точечные правки."""

from core.models import LineSource
from core.patching.ltx.document import (
    LtxEditResult,
    apply_line_edit,
    declared_sections,
    edit_ltx_field,
    edit_ltx_section_text,
    fit_sources,
    parse_ltx_document,
    parse_section_header,
    prepare_line_edit as prepare_ltx_line_edit,
)
from core.patching.ltx.multiline import analyze_multiline_edit
from core.patching.xml.document import parse_xml_document
from core.tools.fs import strip_comments


def edit_section_text(
    text,
    section,
    key,
    action,
    new_line=None,
    after_key=None,
):
    """Публичный адаптер порта к единому движку правки секции."""
    return edit_ltx_section_text(
        text,
        section,
        key,
        action,
        new_line=new_line,
        after_key=after_key,
    )


__all__ = [
    "LineSource",
    "analyze_multiline_edit",
    "declared_sections",
    "edit_section_text",
    "parse_ltx_document",
    "parse_section_header",
    "parse_xml_document",
    "strip_comments",
]

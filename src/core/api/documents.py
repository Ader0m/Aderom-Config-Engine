# -*- coding: utf-8 -*-
"""Порт документов: разбор LTX/XML и точечные правки."""

from pathlib import Path

from core.models import LineSource
from core.patching.ltx.document import (
    LtxBatchCancelled,
    LtxBatchPlan,
    LtxEditResult,
    apply_line_edit,
    apply_line_operations_to_sources,
    declared_sections,
    edit_ltx_field,
    edit_ltx_section_text,
    fit_sources,
    parse_ltx_document,
    parse_section_header,
    plan_ltx_field_batch,
    prepare_line_edit as prepare_ltx_line_edit,
)
from core.patching.ltx.multiline import analyze_multiline_edit
from core.patching.ltx.source import (
    resolve_source_path as _resolve_source_path,
)
from core.patching.xml.document import parse_xml_document
from core.tools.fs import strip_comments


def resolve_line_source_path(source, source_path, forest=None, config_dir=None):
    """Порт поиска физического файла-победителя строки ``LineSource``."""
    return _resolve_source_path(
        source,
        Path(source_path) if source_path is not None else Path("."),
        forest=forest,
        config_dir=Path(config_dir) if config_dir is not None else None,
    )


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
    "LtxBatchCancelled",
    "LtxBatchPlan",
    "analyze_multiline_edit",
    "apply_line_operations_to_sources",
    "declared_sections",
    "edit_section_text",
    "parse_ltx_document",
    "parse_section_header",
    "parse_xml_document",
    "plan_ltx_field_batch",
    "resolve_line_source_path",
    "strip_comments",
]

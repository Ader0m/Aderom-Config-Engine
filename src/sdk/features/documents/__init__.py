# -*- coding: utf-8 -*-
"""Документы: DTO, разбор текста движка и контракт DocumentApi."""

from .api import DocumentApi
from .engine_text import (
    EngineTextRun,
    engine_source_text,
    engine_text_lines,
    parse_color_definitions,
    parse_engine_text,
)
from .ltx import (
    LtxDocument,
    LtxEntry,
    LtxSectionModel,
    SectionView,
    declared_sections,
    field_line,
    parse_key_line,
    parse_ltx_document,
    parse_section_header,
    parse_value,
    section_at_line,
    section_block,
    section_bounds,
    split_csv,
    strip_comments,
)
from .models import (
    EffectiveBytes,
    EffectiveText,
    FileView,
    LineSource,
    ResolvedDocumentChange,
    ResolvedDraftInfo,
    ResolvedLineEdit,
    XmlResolveResult,
)
from .tabs import make_tab_id, normalize_document_format

__all__ = [
    "DocumentApi",
    "EffectiveBytes",
    "EffectiveText",
    "FileView",
    "LineSource",
    "ResolvedDocumentChange",
    "ResolvedDraftInfo",
    "ResolvedLineEdit",
    "XmlResolveResult",
    "EngineTextRun",
    "LtxDocument",
    "LtxEntry",
    "LtxSectionModel",
    "SectionView",
    "declared_sections",
    "engine_source_text",
    "engine_text_lines",
    "field_line",
    "make_tab_id",
    "normalize_document_format",
    "parse_color_definitions",
    "parse_engine_text",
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

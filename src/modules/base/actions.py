# -*- coding: utf-8 -*-
"""Предикаты LTX/XML-действий базового модуля."""

from pathlib import Path


def is_xml_path(path) -> bool:
    """True для файлов с расширением .xml."""
    return Path(path).suffix.lower() == ".xml"


def is_ltx_path(path) -> bool:
    """True для файлов с расширением .ltx."""
    return Path(path).suffix.lower() == ".ltx"


def is_ltx_or_xml_path(path) -> bool:
    """True для документов, которые обрабатывает базовый модуль."""
    return is_ltx_path(path) or is_xml_path(path)

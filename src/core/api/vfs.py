# -*- coding: utf-8 -*-
"""Порт файловой системы и VFS."""

from core.tools.cache import file_index_signature
from core.tools.fs import (
    forest_config_dir,
    game_root_from_scan_dir,
    normalize_path,
    path_is_file,
    read_bytes,
    read_text_safe,
    read_xml_text,
)
from core.tools.text import safe_filename_component
from core.tools.vfs import resolve_asset_path

__all__ = [
    "file_index_signature",
    "forest_config_dir",
    "game_root_from_scan_dir",
    "normalize_path",
    "path_is_file",
    "read_bytes",
    "read_text_safe",
    "read_xml_text",
    "resolve_asset_path",
    "safe_filename_component",
]

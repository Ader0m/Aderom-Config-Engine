# -*- coding: utf-8 -*-
"""Процессный worker для построения графа связей секции."""

from __future__ import annotations

import os

from core.cache.service import CacheService
from core.resolver.service import ResolverService
from core.tools.cache import CACHE_FORMAT_VERSION
from core.services.graph import GraphServices
from core.tree.graph import ReferenceGraphBuilder
from core.xml.service import XmlResolveService


def build_section_graph_job(payload):
    """Построить core-граф секции в дочернем процессе.

    Module contributors в этот worker не входят: они собираются в
    родителе после получения готового ``SectionGraph``.
    """
    forest, section_name, vfs_mode, overlay, config_dir = payload[:5]
    cancel_path = payload[5] if len(payload) > 5 else None
    cache_dir = payload[6] if len(payload) > 6 else None
    format_version = payload[7] if len(payload) > 7 else None
    cache_service = None
    if cache_dir:
        cache_service = CacheService(
            cache_dir=cache_dir,
            format_version=(
                int(format_version)
                if format_version is not None
                else CACHE_FORMAT_VERSION
            ),
        )
    resolver = ResolverService(cache_service=cache_service)
    resolver.ensure_adapter(forest, config_dir)
    graph = GraphServices(
        ReferenceGraphBuilder(),
        resolver,
        XmlResolveService(cache_service=cache_service),
    )
    cancel_check = (
        (lambda: os.path.exists(cancel_path))
        if cancel_path
        else None
    )
    return graph.build_section_graph(
        forest,
        section_name,
        vfs_mode=bool(vfs_mode),
        log=None,
        overlay=overlay,
        cancel_check=cancel_check,
    )


__all__ = ["build_section_graph_job"]

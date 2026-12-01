# -*- coding: utf-8 -*-
"""Процессный worker для построения графа связей секции."""

from __future__ import annotations

from core.resolver.service import ResolverService
from core.services.graph import GraphServices
from core.tree.graph import ReferenceGraphBuilder
from core.xml.service import XmlResolveService


def build_section_graph_job(payload):
    """Построить core-граф секции в дочернем процессе.

    Module contributors в этот worker не входят: они собираются в
    родителе после получения готового ``SectionGraph``.
    """
    forest, section_name, vfs_mode, overlay, config_dir = payload
    resolver = ResolverService()
    resolver.ensure_adapter(forest, config_dir)
    graph = GraphServices(
        ReferenceGraphBuilder(),
        resolver,
        XmlResolveService(),
    )
    return graph.build_section_graph(
        forest,
        section_name,
        vfs_mode=bool(vfs_mode),
        log=None,
        overlay=overlay,
    )


__all__ = ["build_section_graph_job"]

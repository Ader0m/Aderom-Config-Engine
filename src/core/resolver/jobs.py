# -*- coding: utf-8 -*-
"""Top-level process jobs для ResolverService.

Функции здесь picklable и не зависят от UI/сервисов: их выполняет
``ProcessExecutor`` в spawn-процессе, чтобы CPU-heavy Resolver4 не
держал GIL UI-потока.
"""

from __future__ import annotations


def assemble_resolved_job(payload):
    """Собрать resolved LTX в отдельном процессе."""
    include_sections = False
    if len(payload) > 5:
        (
            root_path,
            resolver_script,
            source_map,
            abs_map,
            overlay,
            include_sections,
        ) = payload
    else:
        (
            root_path,
            resolver_script,
            source_map,
            abs_map,
            overlay,
        ) = payload
    from core.resolver.ltx import LtxResolverAdapter

    adapter = LtxResolverAdapter(resolver_script)
    return adapter.assemble_resolved(
        str(root_path),
        source_map,
        abs_map,
        overlay=overlay,
        include_sections=bool(include_sections),
    )


__all__ = ["assemble_resolved_job"]

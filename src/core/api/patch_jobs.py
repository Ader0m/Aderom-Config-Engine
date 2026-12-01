# -*- coding: utf-8 -*-
"""Процессные worker'ы для patch-конвейера.

Функции этого модуля специально top-level и принимают только простые
pickle-совместимые данные. Они создают core-сервисы внутри дочернего
процесса, поэтому не зависят от живых объектов UI и `TaskService`.
"""

from __future__ import annotations

from core.patching.roundtrip import PatchRoundTripVerifier
from core.resolver.ltx import LtxResolverAdapter
from core.resolver.service import ResolverService
from core.services.patch import PatchServices
from core.xml.service import XmlResolveService


_WORKER_PATCH_SERVICES = {}


def _patch_services(forest, config_dir):
    """Собрать/переиспользовать patch-конвейер внутри процесса."""
    key = (
        str(getattr(forest, "cache_id", "") or ""),
        str(getattr(forest, "scan_dir", "") or ""),
        str(config_dir or ""),
    )
    cached = _WORKER_PATCH_SERVICES.get(key)
    if cached is not None:
        return cached

    resolver = ResolverService()
    resolver.ensure_adapter(forest, config_dir)
    services = PatchServices(resolver, XmlResolveService())
    _WORKER_PATCH_SERVICES.clear()
    _WORKER_PATCH_SERVICES[key] = services
    return services


def plan_ltx_patch_job(payload):
    """Построить LTX-план/патч в дочернем процессе."""
    (
        source_path,
        before_text,
        after_text,
        mode,
        line_sources,
        forest,
        options,
        resolved,
        analysis,
        verify_resolver,
        config_dir,
    ) = payload
    services = _patch_services(forest, config_dir)
    return services.plan_ltx_patch(
        source_path,
        before_text,
        after_text,
        mode=mode,
        line_sources=line_sources,
        forest=forest,
        options=options,
        resolved=resolved,
        analysis=analysis,
        verify_resolver=verify_resolver,
    )


def plan_xml_patch_job(payload):
    """Построить XML-план/патч в дочернем процессе."""
    (
        source_path,
        before_text,
        after_text,
        mode,
        line_sources,
        forest,
        options,
        project_mode,
        overlay,
        config_dir,
    ) = payload
    services = _patch_services(forest, config_dir)
    return services.plan_xml_patch(
        source_path,
        before_text,
        after_text,
        mode=mode,
        line_sources=line_sources,
        forest=forest,
        options=options,
        project_mode=project_mode,
        overlay=overlay,
    )


def verify_patch_job(payload):
    """Проверить сгенерированный LTX-патч в дочернем процессе."""
    generated, resolver_script = payload
    if not resolver_script:
        raise ValueError("Не задан Resolver4.py для процессной проверки")
    adapter = LtxResolverAdapter(resolver_script, cache=None)
    return PatchRoundTripVerifier(adapter=adapter).verify(generated)


__all__ = [
    "plan_ltx_patch_job",
    "plan_xml_patch_job",
    "verify_patch_job",
]

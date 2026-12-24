# -*- coding: utf-8 -*-
"""Сборка ModuleContext из сервисов приложения."""

from __future__ import annotations

from sdk.kernel.capabilities import CapabilityRegistry, CapabilityScope
from sdk.kernel.context import ModuleContext
from sdk.kernel.registrations import RegistrationScope

from .assets import AssetsApiAdapter
from .cache import CacheApiAdapter
from .commands import CommandApiAdapter
from .core import CoreApiAdapter
from .documents import DocumentApiAdapter
from .events import EventApiAdapter
from .localization import LocalizationApiAdapter
from .patch import PatchApiAdapter
from .projects import ProjectApiAdapter
from .tasks import TaskApiAdapter
from .textures import TextureApiAdapter
from .ui import UiApiAdapter


def build_module_context(
    manifest,
    *,
    sdk_version,
    events,
    commands,
    ui,
    tasks,
    services,
    paths,
    capabilities=None,
    section_graph_contributors=None,
    cache=None,
    assets=None,
    localization=None,
    localization_index=None,
    localization_ops=None,
    textures=None,
    cache_root=None,
    process_executor=None,
    graph_worker=None,
):
    """Создать контекст модуля с явными адаптерами."""
    module_id = str(manifest.id or "")
    scope = RegistrationScope(module_id)

    events_api = EventApiAdapter.wrap(events)
    events_api.bind_scope(scope)
    events_api.bind_owner(module_id)

    commands_api = CommandApiAdapter.wrap(commands)
    commands_api.bind_scope(scope)
    commands_api.bind_owner(module_id)

    tasks_api = TaskApiAdapter.wrap(
        tasks,
        process_executor=process_executor,
    )
    tasks_api.bind_owner(module_id)

    core_api = CoreApiAdapter(
        services,
        contributors=section_graph_contributors,
        process_executor=process_executor,
        graph_worker=graph_worker,
    )
    core_api.bind_owner(module_id, scope)

    ui_api = UiApiAdapter(ui)
    ui_api.bind_owner(module_id, scope)

    documents_api = DocumentApiAdapter(ui, events=events_api)
    documents_api.bind_owner(module_id, scope)

    projects_api = ProjectApiAdapter(ui)
    projects_api.bind_owner(module_id, scope)

    cache_provider = (
        cache if cache is not None
        else getattr(services, "cache_service", None)
    )
    assets_provider = (
        assets if assets is not None
        else getattr(services, "tree", None)
    )
    data_provider = getattr(services, "data", None)
    localization_provider = (
        localization if localization is not None
        else getattr(data_provider, "localization", None)
    )
    localization_index_provider = (
        localization_index if localization_index is not None
        else getattr(data_provider, "localization_index", None)
    )
    textures_provider = (
        textures if textures is not None
        else getattr(services, "graphics", None)
    )
    cache_api = CacheApiAdapter.wrap(
        cache_provider,
        cache_root=cache_root,
    )
    assets_api = AssetsApiAdapter.wrap(assets_provider)
    localization_api = LocalizationApiAdapter.wrap(
        localization_provider,
        index=localization_index_provider,
        ops=localization_ops,
    )
    textures_api = TextureApiAdapter.wrap(textures_provider)

    if capabilities is None:
        capabilities = CapabilityScope(
            CapabilityRegistry(),
            module_id,
        )

    context = ModuleContext(
        sdk_version,
        module_id=module_id,
        services=core_api,
        ui=ui_api,
        tasks=tasks_api,
        events=events_api,
        commands=commands_api,
        paths=paths,
        capabilities=capabilities,
        documents=documents_api,
        patches=PatchApiAdapter(),
        projects=projects_api,
        cache=cache_api,
        assets=assets_api,
        localization=localization_api,
        textures=textures_api,
        registrations=scope,
    )
    ui_api.bind_context(context)
    return context

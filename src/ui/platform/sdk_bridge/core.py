# -*- coding: utf-8 -*-
"""CoreApiAdapter: сервисы ядра без доменных методов предметов."""

from __future__ import annotations

import tempfile
import threading
import uuid
import weakref
from pathlib import Path

from sdk.contracts.forest import forest_ref, unwrap_forest
from sdk.contracts.models import (
    GraphNode,
    ProjectOverlay,
    SectionGraphContribution,
    SectionGraphRequest,
)
from sdk.features.documents.models import (  # noqa: F401
    LineSource,
    ResolvedLtxResult,
    ResolvedSection,
    ResolvedSectionValue,
    XmlResolveResult,
)
from sdk.features.patches.models import PatchTargetInfo
from sdk.kernel.registrations import RegistrationHandle, remove_identity

from .common import _SDK_API_MARKER, _to_patch_target_info, _to_section_graph_view
from ..tasks import current_task
from ..tree_summary import summarize_forest


_CONTRIBUTOR_REGISTRIES = weakref.WeakKeyDictionary()
_CONTRIBUTOR_REGISTRIES_BY_ID = {}
_CONTRIBUTOR_LOCK = threading.Lock()


class CoreApiAdapter:
    """Реализация :class:`sdk.kernel.CoreApi` поверх фасада ядра."""

    _sdk_api_kind = "core"

    def __init__(
        self,
        provider,
        contributors=None,
        process_executor=None,
        graph_worker=None,
    ):
        self._provider = provider
        self._owner = ""
        self._scope = None
        self._process_executor = process_executor
        self._graph_worker = graph_worker
        self._section_graph_contributors = (
            contributors
            if contributors is not None
            else self._shared_contributors()
        )

    def bind_owner(self, owner, scope=None):
        """Привязать адаптер к модулю: его имя и набор регистраций."""
        self._owner = str(owner or "")
        self._scope = scope

    def _shared_contributors(self):
        """Один реестр на провайдера, без setattr на самом провайдере."""
        owner = self._provider
        if isinstance(owner, CoreApiAdapter):
            return owner._section_graph_contributors

        registry = getattr(owner, "section_graph_contributors", None)
        if registry is not None:
            return registry

        try:
            with _CONTRIBUTOR_LOCK:
                registry = _CONTRIBUTOR_REGISTRIES.get(owner)
                if registry is None:
                    registry = []
                    _CONTRIBUTOR_REGISTRIES[owner] = registry
                return registry
        except TypeError:
            with _CONTRIBUTOR_LOCK:
                key = id(owner)
                item = _CONTRIBUTOR_REGISTRIES_BY_ID.get(key)
                if item is None or item[0] is not owner:
                    item = (owner, [])
                    _CONTRIBUTOR_REGISTRIES_BY_ID[key] = item
                return item[1]

    @classmethod
    def wrap(
        cls,
        provider,
        contributors=None,
        process_executor=None,
        graph_worker=None,
    ):
        if getattr(provider, _SDK_API_MARKER, None) == cls._sdk_api_kind:
            if process_executor is not None:
                provider._process_executor = process_executor
            if graph_worker is not None:
                provider._graph_worker = graph_worker
            return provider
        return cls(
            provider,
            contributors=contributors,
            process_executor=process_executor,
            graph_worker=graph_worker,
        )

    def detect_config_dir(self, candidates):
        return self._provider.resolve.detect_config_dir(candidates)

    def find_system_ltx(self, selected_dir):
        return self._provider.tree.find_system_ltx(selected_dir)

    def resolve_scan_dir(self, config_dir):
        return self._provider.tree.resolve_scan_dir(config_dir)

    def build_tree(self, scan_dir, system_root, log=None, clean=False,
                   overlay=None):
        raw = self._provider.tree.build_tree(
            scan_dir,
            system_root,
            log=log,
            clean=clean,
            overlay=overlay,
        )
        return forest_ref(raw)

    def tree_summary(self, forest):
        return summarize_forest(unwrap_forest(forest))

    def relative_path(self, forest, path):
        return self._provider.tree.relative_path(unwrap_forest(forest), path)

    def forest_scan_dir(self, forest):
        forest = unwrap_forest(forest)
        value = getattr(forest, "scan_dir", None)
        return Path(value) if value else None

    def forest_system_root(self, forest):
        forest = unwrap_forest(forest)
        value = getattr(forest, "system_root", None)
        return Path(value) if value else None

    def game_root(self, forest):
        return self._provider.tree.game_root(unwrap_forest(forest))

    def add_virtual_file(self, forest, path, text):
        return self._provider.tree.add_virtual_file(
            unwrap_forest(forest),
            path,
            text,
        )

    def patch_target_info(self, forest, path):
        target = self._provider.tree.patch_target_info(
            unwrap_forest(forest),
            path,
        )
        return _to_patch_target_info(target)

    def patch_target(self, forest, path):
        return self._provider.tree.patch_target(unwrap_forest(forest), path)

    def color_definitions(self, forest, overlay=None, config_dir=None):
        return self._provider.data.color_definitions(
            unwrap_forest(forest),
            overlay=overlay,
            config_dir=config_dir,
        )

    def ltx_section_at_line(self, text, line_number):
        return self._provider.resolve.ltx_section_at_line(text, line_number)

    def ltx_section_bounds(self, text, section):
        return self._provider.resolve.ltx_section_bounds(text, section)

    def ltx_field_line(self, text, section, key):
        return self._provider.resolve.ltx_field_line(text, section, key)

    def ltx_key_from_line(self, line):
        return self._provider.resolve.ltx_key_from_line(line)

    def ltx_declared_sections(self, text):
        return self._provider.resolve.ltx_declared_sections(text)

    def ltx_edit_section(
        self,
        text,
        section,
        key,
        action,
        new_line=None,
        after_key=None,
    ):
        return self._provider.resolve.ltx_edit_section(
            text,
            section,
            key,
            action,
            new_line=new_line,
            after_key=after_key,
        )

    def start_prebuild(self, forest, config_dir, overlay=None):
        return self._provider.prebuild.start(
            unwrap_forest(forest),
            config_dir,
            overlay=overlay,
        )

    def ensure_prebuild(self, forest=None, config_dir=None, overlay=None):
        return self._provider.prebuild.ensure(
            unwrap_forest(forest),
            config_dir,
            overlay=overlay,
        )

    def prebuild_status(self):
        return self._provider.prebuild.status()

    def wait_prebuild(self, log=None, timeout=None):
        return self._provider.prebuild.wait(log=log, timeout=timeout)

    def stop_prebuild(self):
        return self._provider.prebuild.stop()

    def run_resolver(self, forest, config_dir, log=None):
        return self._provider.resolve.run_resolver(
            unwrap_forest(forest),
            config_dir,
            log=log,
        )

    def assemble_text(self, root_path, forest, config_dir, log=None,
                      overlay=None):
        return self._provider.resolve.assemble_text(
            root_path,
            unwrap_forest(forest),
            config_dir,
            log=log,
            overlay=overlay,
        )

    def assemble_to_file(self, root_path, forest):
        return self._provider.resolve.assemble_to_file(
            root_path,
            unwrap_forest(forest),
        )

    def assemble_resolved(self, root_path, forest, config_dir, log=None,
                          overlay=None, include_sections=False):
        kwargs = {
            "log": log,
            "overlay": overlay,
        }
        if include_sections:
            kwargs["include_sections"] = True
        raw = self._provider.resolve.assemble_resolved(
            root_path,
            unwrap_forest(forest),
            config_dir,
            **kwargs,
        )
        if isinstance(raw, ResolvedLtxResult):
            return raw
        if hasattr(raw, "sections") and hasattr(raw, "text"):
            text = raw.text
            sources = tuple(getattr(raw, "line_sources", ()) or ())
            raw_sections = getattr(raw, "sections", ()) or ()
        else:
            text, sources = raw
            raw_sections = ()
        sections = tuple(
            ResolvedSection(
                name=str(section.name),
                parents=tuple(str(name) for name in section.parents),
                values=tuple(
                    ResolvedSectionValue(
                        key=str(value.key),
                        value=str(value.value or ""),
                        source_section=str(value.source_section or ""),
                        parent=str(value.parent or ""),
                        chain=tuple(str(item) for item in value.chain),
                    )
                    for value in section.values
                ),
            )
            for section in raw_sections
        )
        return ResolvedLtxResult(
            text=str(text or ""),
            line_sources=tuple(sources or ()),
            sections=sections,
        )

    def resolve_xml(self, path, config_dir, log=None, dxml=True,
                    overlay=None):
        raw = self._provider.resolve.resolve_xml(
            path,
            config_dir,
            log=log,
            dxml=dxml,
            overlay=overlay,
        )
        return XmlResolveResult(
            text=raw.text,
            virtual_name=raw.virtual_name,
            dxml_applied=bool(raw.dxml_applied),
            notes=tuple(raw.notes or ()),
            line_sources=tuple(getattr(raw, "line_sources", ()) or ()),
        )

    def resolve_xml_to_file(self, path, config_dir, log=None, dxml=True,
                            overlay=None):
        return self._provider.resolve.resolve_xml_to_file(
            path,
            config_dir,
            log=log,
            dxml=dxml,
            overlay=overlay,
        )

    def build_section_graph(self, forest, section_name, vfs_mode=False,
                            log=None, overlay=None):
        forest = unwrap_forest(forest)
        graph = None
        cache_service = getattr(self._provider, "cache_service", None)
        cache_dir = getattr(cache_service, "resolved_cache_dir", None)
        cache_format = getattr(cache_service, "format_version", None)
        handle = current_task()
        cancel_check = (
            (lambda: handle.is_cancelled)
            if handle is not None
            else None
        )
        should_stop = (
            (lambda: handle.is_cancelled)
            if handle is not None
            else None
        )
        cancel_path = str(
            Path(tempfile.gettempdir())
            / ("ace-graph-cancel-%s.flag" % uuid.uuid4().hex)
        )
        monitor_stop = None
        monitor = None
        if (
            self._process_executor is not None
            and self._graph_worker is not None
        ):
            try:
                if should_stop is not None:
                    monitor_stop = threading.Event()

                    def watch_cancel():
                        while not monitor_stop.wait(0.1):
                            if should_stop():
                                try:
                                    Path(cancel_path).touch(
                                        exist_ok=True,
                                    )
                                except OSError:
                                    pass
                                return

                    monitor = threading.Thread(
                        target=watch_cancel,
                        name="ace-graph-cancel",
                        daemon=True,
                    )
                    monitor.start()
                graph = self._process_executor.map(
                    self._graph_worker,
                    [(
                        forest,
                        section_name,
                        bool(vfs_mode),
                        overlay,
                        getattr(forest, "scan_dir", None),
                        cancel_path,
                        str(cache_dir) if cache_dir is not None else None,
                        cache_format,
                    )],
                    chunksize=1,
                    label="Граф связей: %s" % section_name,
                    should_stop=should_stop,
                )[0]
            except Exception as exc:
                if should_stop is not None and should_stop():
                    raise
                if log is not None:
                    log(
                        "Граф: процессный путь недоступен (%s), "
                        "строю в текущем потоке" % exc
                    )
            finally:
                if monitor_stop is not None:
                    monitor_stop.set()
                if monitor is not None:
                    monitor.join(timeout=1.0)
                try:
                    Path(cancel_path).unlink(missing_ok=True)
                except OSError:
                    pass
        if graph is None:
            graph = self._provider.graph.build_section_graph(
                forest,
                section_name,
                vfs_mode=vfs_mode,
                log=log,
                overlay=overlay,
                cancel_check=cancel_check,
            )
        return _to_section_graph_view(graph)

    def register_section_graph_contributor(self, contributor):
        if not callable(contributor):
            raise TypeError("contributor должен быть вызываемым")
        entry = (self._owner, contributor)
        if entry not in self._section_graph_contributors:
            self._section_graph_contributors.append(entry)
        handle = RegistrationHandle(
            lambda: self._remove_contributor(contributor, self._owner),
            self._owner,
        )
        if self._scope is not None:
            self._scope.track(handle)
        return handle

    def unregister_section_graph_contributor(self, contributor, owner=None):
        return self._remove_contributor(
            contributor,
            self._owner if owner is None else owner,
        )

    def _remove_contributor(self, contributor, owner=None):
        wanted = None if owner is None else str(owner)
        for entry in tuple(self._section_graph_contributors):
            entry_owner, entry_contributor = entry
            if entry_contributor is not contributor:
                continue
            if wanted is not None and entry_owner != wanted:
                continue
            return remove_identity(
                self._section_graph_contributors,
                entry,
            )
        return False

    def collect_section_graph_contribution(self, request, log=None):
        children = []
        lost_children = []
        edge_styles = {}
        openers = {}
        for _owner, contributor in tuple(self._section_graph_contributors):
            try:
                result = contributor(request)
            except Exception as exc:
                if log is not None:
                    log("section graph contributor: %s" % exc)
                continue
            if not result:
                continue

            if isinstance(result, SectionGraphContribution):
                children.extend(result.children)
                lost_children.extend(result.lost_children)
                edge_styles.update(result.edge_styles)
                openers.update(result.openers)
                continue

            for node in result:
                if isinstance(node, GraphNode):
                    children.append(node)

        return SectionGraphContribution(
            children=tuple(children),
            lost_children=tuple(lost_children),
            edge_styles=edge_styles,
            openers=openers,
        )

    def collect_section_graph_nodes(self, request, log=None):
        return self.collect_section_graph_contribution(
            request,
            log=log,
        ).children

    def open_external_editor(self, path):
        return self._provider.resolve.open_external_editor(path)

    def open_with_shell(self, path):
        return self._provider.resolve.open_with_shell(path)

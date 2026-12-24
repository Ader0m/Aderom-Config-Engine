# -*- coding: utf-8 -*-
"""DocumentApiAdapter: текст проекта и resolved-документы."""

from __future__ import annotations

from sdk.contracts.events import Events
from sdk.features.documents.models import ResolvedLineEdit

from .common import _SDK_API_MARKER


class DocumentApiAdapter:
    """Реализация :class:`sdk.features.documents.DocumentApi`."""

    _sdk_api_kind = "documents"

    def __init__(self, platform, events=None):
        self._platform = platform
        self._events = events
        self._owner = ""
        self._scope = None

    def bind_owner(self, owner, scope=None):
        self._owner = str(owner or "")
        self._scope = scope

    @classmethod
    def wrap(cls, platform, events=None):
        if getattr(platform, _SDK_API_MARKER, None) == cls._sdk_api_kind:
            return platform
        return cls(platform, events=events)

    def _track(self, handle):
        if self._scope is not None:
            self._scope.track(handle)
        return handle

    def read_effective_text(self, path):
        return self._platform.read_effective_text(path)

    def read_effective_bytes(self, path):
        return self._platform.read_effective_bytes(path)

    def apply(self, tab_id, edit: ResolvedLineEdit):
        return self._platform.apply_resolved_line_edit(
            tab_id,
            edit.action,
            edit.line_number,
            edit.text,
            owner=self._owner,
        )

    def subscribe(self, handler):
        if self._events is None:
            raise RuntimeError("DocumentApi: шина событий недоступна")
        return self._track(
            self._events.subscribe(Events.RESOLVED_DOCUMENT_CHANGED, handler)
        )

    def save_text_draft(
        self,
        path,
        text=None,
        *,
        on_done=None,
        original_text=None,
    ):
        return bool(
            self._platform.save_text_draft(
                path,
                text,
                on_done=on_done,
                original_text=original_text,
            )
        )

    def resolved_draft(self, tab_id):
        return self._platform.resolved_draft(tab_id)

    def has_resolved_document(self, tab_id):
        return self._platform.has_resolved_document(tab_id)

    def resolved_document_title(self, tab_id):
        return self._platform.resolved_document_title(tab_id)

    def apply_resolved_line_edit(self, tab_id, action, line_number, text=""):
        return self._platform.apply_resolved_line_edit(
            tab_id,
            action,
            line_number,
            text,
            owner=self._owner,
        )

    def apply_resolved_line_edit_async(
        self,
        tab_id,
        action,
        line_number,
        text="",
        section="",
        on_done=None,
    ):
        return self._platform.apply_resolved_line_edit_async(
            tab_id,
            action,
            line_number,
            text,
            section=section,
            on_done=on_done,
            owner=self._owner,
        )

    def apply_resolved_field_edit(
        self,
        tab_id,
        section,
        key,
        value,
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        return self._platform.apply_resolved_field_edit(
            tab_id,
            section,
            key,
            value,
            owner=self._owner,
            inheritance_mode=inheritance_mode,
            blocking_value=blocking_value,
        )

    def rename_resolved_field(
        self,
        tab_id,
        section,
        old_key,
        new_key,
        value,
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        return self._platform.rename_resolved_field(
            tab_id,
            section,
            old_key,
            new_key,
            value,
            owner=self._owner,
            inheritance_mode=inheritance_mode,
            blocking_value=blocking_value,
        )

    def apply_resolved_field_edit_async(
        self,
        tab_id,
        section,
        key,
        value,
        on_done=None,
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        return self._platform.apply_resolved_field_edit_async(
            tab_id,
            section,
            key,
            value,
            on_done=on_done,
            owner=self._owner,
            inheritance_mode=inheritance_mode,
            blocking_value=blocking_value,
        )

    def rename_resolved_field_async(
        self,
        tab_id,
        section,
        old_key,
        new_key,
        value,
        on_done=None,
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        return self._platform.rename_resolved_field_async(
            tab_id,
            section,
            old_key,
            new_key,
            value,
            on_done=on_done,
            owner=self._owner,
            inheritance_mode=inheritance_mode,
            blocking_value=blocking_value,
        )

    def apply_resolved_edits_async(
        self,
        tab_id,
        edits,
        *,
        on_done=None,
        on_progress=None,
    ):
        return self._platform.apply_resolved_edits_async(
            tab_id,
            edits,
            on_done=on_done,
            on_progress=on_progress,
            owner=self._owner,
        )

    def analyze_resolved_edits_async(
        self,
        tab_id,
        edits,
        *,
        on_done=None,
    ):
        return self._platform.analyze_resolved_edits_async(
            tab_id,
            edits,
            on_done=on_done,
            owner=self._owner,
        )

    def undo_resolved_document(self, tab_id):
        return self._platform.undo_resolved_document(
            tab_id,
            owner=self._owner,
        )

    def redo_resolved_document(self, tab_id):
        return self._platform.redo_resolved_document(
            tab_id,
            owner=self._owner,
        )

    def resolved_section_at_line(self, tab_id, line_number):
        return self._platform.resolved_section_at_line(tab_id, line_number)

    def retain_resolved_document(self, tab_id):
        return self._platform.retain_resolved_document(
            tab_id,
            owner=self._owner,
        )

    def release_resolved_document(self, tab_id):
        return self._platform.release_resolved_document(
            tab_id,
            owner=self._owner,
        )

    def update_resolved_draft(
        self,
        tab_id,
        root_path,
        title,
        original_text,
        current_text,
        line_sources=(),
        line_edit=None,
        sections=(),
    ):
        return self._platform.update_resolved_draft(
            tab_id,
            root_path,
            title,
            original_text,
            current_text,
            line_sources,
            line_edit=line_edit,
            owner=self._owner,
            sections=sections,
        )

    def sync_resolved_tab(self, tab_id, text, line_sources, root_path):
        return self._platform.sync_resolved_tab(
            tab_id,
            text,
            line_sources,
            root_path,
            owner=self._owner,
        )

    def open_resolved_tab(self, tab_id, title, text, line_sources, root_path,
                          line_number=None, request_id=None,
                          document_format=None, sections=()):
        return bool(
            self._platform.open_resolved_tab(
                tab_id,
                title,
                text,
                line_sources,
                root_path,
                line_number,
                request_id=request_id,
                document_format=document_format,
                owner=self._owner,
                sections=sections,
            )
        )

    def open_resolved_document(self, tab_id, line_number=None):
        return bool(
            self._platform.open_resolved_document(
                tab_id,
                line_number,
                owner=self._owner,
            )
        )

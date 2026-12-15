# -*- coding: utf-8 -*-
"""Подсказки секций и родителей LTX/DLTX."""

from __future__ import annotations

from sdk.ui.hints import (
    KIND_SECTION,
    LANGUAGE_LTX,
    HintItem,
    HintResult,
)
from ui.platform.hints.helpers import (
    DESCRIPTION_DELETED_SECTION,
    DESCRIPTION_LOCAL_SECTION,
    LTX_SURFACES,
    section_description,
)
from ui.platform.hints.triggers import (
    parent_trigger,
    section_trigger,
    token_end,
)

from .flags import LTX_HINTS_ENABLED


class SectionProvider:
    id = "ui.ltx_section"
    priority = 80
    surfaces = LTX_SURFACES
    languages = frozenset({LANGUAGE_LTX})
    allow_in_comment = False
    enabled = LTX_HINTS_ENABLED

    def __init__(self, catalogs):
        self._catalogs = catalogs

    def on_catalogs_changed(self):
        return None

    def matches(self, context):
        trigger = section_trigger(context.prefix)
        if trigger is None:
            return None

        prefix = trigger.prefix.lower()
        catalog = self._catalogs.sections
        local = set(context.local_sections)
        items = []
        seen = set()

        for name in context.local_sections:
            if prefix and not name.startswith(prefix):
                continue
            if name in seen:
                continue
            seen.add(name)
            items.append(
                HintItem(
                    label=name,
                    insert_text=name,
                    description=DESCRIPTION_LOCAL_SECTION,
                    kind=KIND_SECTION,
                    sort_key=name,
                )
            )

        if catalog is not None:
            for info in catalog.prefix(prefix, limit=200):
                name = info.name
                if name in seen:
                    continue
                seen.add(name)
                items.append(
                    HintItem(
                        label=name,
                        insert_text=name,
                        description=section_description(
                            info,
                            DESCRIPTION_LOCAL_SECTION,
                        ),
                        kind=KIND_SECTION,
                        sort_key=name,
                    )
                )
                if len(items) >= 200:
                    break

        items.sort(
            key=lambda item: (
                1 if item.description == DESCRIPTION_DELETED_SECTION else 0,
                0 if item.description == DESCRIPTION_LOCAL_SECTION else 1,
                item.sort_key,
            )
        )
        closing = context.suffix.find("]")
        replace_after = closing + 1 if closing >= 0 else 0
        return HintResult(
            provider_id=self.id,
            items=tuple(items),
            handled=True,
            replace_before=len(trigger.prefix),
            replace_after=replace_after,
            prefix=trigger.prefix,
            suffix="]",
            kind=KIND_SECTION,
            total=len(items),
        )


class ParentProvider:
    id = "ui.ltx_parent"
    priority = 75
    surfaces = LTX_SURFACES
    languages = frozenset({LANGUAGE_LTX})
    allow_in_comment = False
    enabled = LTX_HINTS_ENABLED

    def __init__(self, catalogs):
        self._catalogs = catalogs

    def on_catalogs_changed(self):
        return None

    def matches(self, context):
        trigger = parent_trigger(context.prefix)
        if trigger is None:
            return None

        prefix = trigger.prefix.lower()
        excluded = set(trigger.exclude)
        if context.section:
            excluded.add(str(context.section).lower())
        catalog = self._catalogs.sections
        items = []
        seen = set()

        for name in context.local_sections:
            if name in excluded or name in seen:
                continue
            if prefix and not name.startswith(prefix):
                continue
            seen.add(name)
            items.append(
                HintItem(
                    label=name,
                    insert_text=name,
                    description=DESCRIPTION_LOCAL_SECTION,
                    kind=KIND_SECTION,
                    sort_key=name,
                )
            )

        if catalog is not None:
            for info in catalog.prefix(prefix, limit=200):
                name = info.name
                if name in excluded or name in seen:
                    continue
                seen.add(name)
                items.append(
                    HintItem(
                        label=name,
                        insert_text=name,
                        description=section_description(
                            info,
                            DESCRIPTION_LOCAL_SECTION,
                        ),
                        kind=KIND_SECTION,
                        sort_key=name,
                    )
                )
                if len(items) >= 200:
                    break

        return HintResult(
            provider_id=self.id,
            items=tuple(items),
            handled=True,
            replace_before=len(trigger.prefix),
            replace_after=token_end(context.suffix, (",", ";", "//")),
            prefix=trigger.prefix,
            kind=KIND_SECTION,
            total=len(items),
        )

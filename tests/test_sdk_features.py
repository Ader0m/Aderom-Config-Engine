# -*- coding: utf-8 -*-
"""Тесты доменных контрактов SDK: documents и patches."""

import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401

from sdk.contracts.events import Events
from sdk.features.documents import (
    DocumentApi,
    EffectiveBytes,
    EffectiveText,
    ResolvedLineEdit,
    make_tab_id,
    normalize_document_format,
)
from sdk.features.graph import SectionGraphApi
from sdk.features.items import (
    ItemCatalogApi,
    ItemSectionDropApi,
)
from sdk.features.ogg import OggEditorApi
from sdk.features.patches import PatchRequest, PatchUnavailableError
from sdk.features.projects import ProjectAssetsApi
from sdk.kernel.levels import ApiLevel, api_level
from ui.bus import EventBus
from ui.platform.sdk_bridge import (
    DocumentApiAdapter,
    EventApiAdapter,
    PatchApiAdapter,
)


class _Commands:
    def __init__(self):
        self.calls = []

    def execute(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))


class _Platform:
    def __init__(self):
        self.commands = _Commands()
        self.applied = []

    def read_effective_text(self, path):
        return EffectiveText(
            text="text:%s" % Path(path).name,
            has_draft=False,
            exists=True,
        )

    def read_effective_bytes(self, path):
        return EffectiveBytes(
            data=("bytes:%s" % Path(path).name).encode("utf-8"),
            has_draft=False,
            exists=True,
        )

    def apply_resolved_line_edit(self, tab_id, action, line_number, text="",
                                 owner=None):
        self.applied.append((tab_id, action, line_number, text))
        return True

    def apply_resolved_line_edit_async(
        self,
        tab_id,
        action,
        line_number,
        text="",
        section="",
        on_done=None,
        owner=None,
    ):
        self.applied.append((tab_id, action, line_number, text))
        if on_done is not None:
            on_done(True, None)
        return True


class DocumentApiAdapterTest(unittest.TestCase):
    def _adapter(self):
        platform = _Platform()
        events = EventApiAdapter(EventBus())
        adapter = DocumentApiAdapter(platform, events=events)
        return platform, events, adapter

    def test_read_and_apply_without_old_open_entry(self):
        platform, _events, adapter = self._adapter()

        self.assertFalse(hasattr(adapter, "open"))
        self.assertNotIn("open", DocumentApi.__dict__)
        self.assertFalse(hasattr(DocumentApi, "open"))
        for name in (
            "ensure_resolved_document",
            "open_xml_resolved_tab",
            "read",
            "read_project_text",
        ):
            self.assertFalse(hasattr(adapter, name), name)
            self.assertFalse(hasattr(DocumentApi, name), name)
        self.assertEqual(
            adapter.read_effective_text(Path("a.ltx")),
            EffectiveText(text="text:a.ltx", has_draft=False, exists=True),
        )
        self.assertEqual(
            adapter.read_effective_bytes(Path("a.ltx")),
            EffectiveBytes(
                data=b"bytes:a.ltx",
                has_draft=False,
                exists=True,
            ),
        )
        edit = ResolvedLineEdit(action="replace", line_number=2, text="x")
        self.assertTrue(adapter.apply("tab", edit))
        self.assertEqual(
            platform.applied,
            [("tab", "replace", 2, "x")],
        )

    def test_tab_id_factory_and_format_normalization(self):
        self.assertEqual(
            make_tab_id("resolved", "system.ltx", document_format="ltx"),
            "base.resolved:system.ltx",
        )
        self.assertEqual(
            make_tab_id("resolved", "items.xml"),
            "base.resolved_xml:items.xml",
        )
        self.assertEqual(
            make_tab_id("raw", "mod_items.ltx"),
            "base.raw:mod_items.ltx",
        )
        self.assertEqual(
            make_tab_id("item", "Wpn", parent="base.resolved:system.ltx"),
            "base.resolved:system.ltx#item:wpn",
        )
        self.assertEqual(
            normalize_document_format("items.xml"),
            "xml",
        )
        self.assertEqual(
            normalize_document_format(Path("system.ltx"), "xml"),
            "xml",
        )
        self.assertEqual(
            normalize_document_format("system.ltx", "ltx"),
            "ltx",
        )

    def test_async_line_edit_is_delegated(self):
        platform, _events, adapter = self._adapter()
        done = []

        self.assertTrue(
            adapter.apply_resolved_line_edit_async(
                "tab",
                "replace",
                2,
                "x = 1",
                on_done=lambda ok, error: done.append((ok, error)),
            )
        )

        self.assertEqual(
            platform.applied,
            [("tab", "replace", 2, "x = 1")],
        )
        self.assertEqual(done, [(True, None)])

    def test_subscribe_receives_document_changes(self):
        _platform, events, adapter = self._adapter()
        seen = []
        adapter.subscribe(lambda payload: seen.append(payload))

        events.publish(Events.RESOLVED_DOCUMENT_CHANGED, "changed")

        self.assertEqual(seen, ["changed"])


class PatchApiAdapterTest(unittest.TestCase):
    def test_propose_is_unavailable_until_stage_five(self):
        adapter = PatchApiAdapter()
        with self.assertRaises(PatchUnavailableError):
            adapter.propose(PatchRequest(target=Path("a.ltx")))


class CapabilityProtocolsTest(unittest.TestCase):
    def test_domain_capability_protocols_are_importable(self):
        expected = {
            SectionGraphApi: {
                "register_contributor",
                "unregister_contributor",
                "show",
                "request",
            },
            ItemCatalogApi: {
                "item_catalog_root",
                "build_item_catalog",
                "build_item_entry",
                "build_item_entry_from_block",
                "edit_localization_text",
                "read_texture_region",
                "load_item_icons",
                "item_entry",
                "plan_item_creation",
                "creation_paths",
                "item_text_edit_path",
                "plan_item_text_edit",
                "parent_fields",
            },
            ItemSectionDropApi: {"accept_item_section"},
            ProjectAssetsApi: {
                "register_project_asset_type",
                "unregister_project_asset_type",
                "project_asset_types",
                "update_project_asset",
                "save_project_asset",
            },
            OggEditorApi: {"open_file", "add_file"},
        }

        for protocol, methods in expected.items():
            for name in methods:
                self.assertTrue(
                    hasattr(protocol, name),
                    "%s.%s" % (protocol.__name__, name),
                )

    def test_item_api_is_not_kept_as_alias(self):
        import sdk.features.items as items

        self.assertFalse(hasattr(items, "ItemApi"))
        self.assertTrue(hasattr(items, "ItemCatalogApi"))

    def test_capability_protocols_have_explicit_api_levels(self):
        for name in (
            "SectionGraphApi",
            "ItemCatalogApi",
            "ItemSectionDropApi",
            "ProjectAssetsApi",
            "OggEditorApi",
        ):
            self.assertIs(
                api_level(name),
                ApiLevel.EXPERIMENTAL,
                name,
            )
        self.assertIs(api_level("CapabilitiesApi"), ApiLevel.STABLE)


if __name__ == "__main__":
    unittest.main()

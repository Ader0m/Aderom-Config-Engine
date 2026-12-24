# -*- coding: utf-8 -*-
"""Доменные тесты прицельных вариантов оружия."""

import pathlib
import tempfile
import unittest
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from modules.item_browser.domain.catalog import ItemCatalogService
from modules.item_browser.domain.scope_variants import (
    build_weapon_scope_groups,
    build_weapon_scope_model,
    build_weapon_scope_variant,
)
from tests.item_domain_support import make_domain_ctx
from core.cache.service import CacheService
from sdk.features.items import ItemEntry, ItemField


def _entry(section, *fields):
    return ItemEntry(section=section, fields=tuple(fields))


def _sample_entries():
    base = _entry(
        "wpn_saiga12s_isg",
        ItemField("kind", "w_shotgun", 10),
        ItemField("parent_section", "wpn_saiga12s_isg", 11),
        ItemField("inv_weight", "3.200", 12),
        ItemField("hud", "wpn_saiga12s_isg_hud", 13),
        ItemField("inv_name", "st_wpn_saiga12s_isg", 14),
        ItemField("inv_grid_x", "2", 15),
        ItemField("inv_grid_y", "22", 16),
        ItemField("inv_grid_width", "10", 17),
        ItemField("inv_grid_height", "4", 18),
        ItemField("icons_texture", r"ui\ui_raid_hd_shotguns", 19),
    )
    scope = _entry(
        "0kp2",
        ItemField("kind", "w_misc", 40),
        ItemField("class", "WP_SCOPE", 41),
        ItemField("repair_type", "scope", 42),
        ItemField("inv_name", "st_addon_scope_0kp2", 43),
        ItemField("inv_grid_x", "28", 44),
        ItemField("inv_grid_y", "10", 45),
        ItemField("inv_grid_width", "2", 46),
        ItemField("inv_grid_height", "2", 47),
        ItemField("icons_texture", r"ui\ui_raid_hd_aattachments", 48),
    )
    variant = _entry(
        "wpn_saiga12s_isg_0kp2",
        ItemField("kind", "w_shotgun", 30),
        ItemField("parent_section", "wpn_saiga12s_isg", 31),
        ItemField("inv_weight", "3.400", 32),
        ItemField("hud", "wpn_saiga12s_isg_0kp2_hud", 33),
        ItemField("1icon_layer", "0kp2_x", 34),
        ItemField("1icon_layer_x", "120", 35),
        ItemField("1icon_layer_y", "-18", 36),
        ItemField("inv_name", "st_wpn_saiga12s_isg", 37),
    )
    custom_base = _entry(
        "wpn_ak12_custom",
        ItemField("kind", "w_rifle", 50),
        ItemField("parent_section", "wpn_ak12_custom", 51),
        ItemField("inv_grid_x", "1", 52),
        ItemField("inv_grid_y", "1", 53),
    )
    custom_variant = _entry(
        "wpn_ak12_custom_susat",
        ItemField("kind", "w_rifle", 60),
        ItemField("parent_section", "wpn_ak12_custom", 61),
        ItemField("1icon_layer", "susat", 62),
        ItemField("inv_grid_x", "1", 63),
        ItemField("inv_grid_y", "1", 64),
    )
    return (base, scope, variant, custom_base, custom_variant)


class WeaponScopeVariantsTest(unittest.TestCase):
    def test_groups_scope_variants_and_keeps_custom_separate(self):
        groups = build_weapon_scope_groups(_sample_entries())

        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual(group.base_section, "wpn_saiga12s_isg")
        self.assertEqual(len(group.variants), 1)
        variant = group.variants[0]
        self.assertEqual(variant.section, "wpn_saiga12s_isg_0kp2")
        self.assertEqual(variant.scope_section, "0kp2")
        self.assertEqual(
            [field.key for field in variant.fields],
            [
                "1icon_layer",
                "1icon_layer_x",
                "1icon_layer_y",
                "hud",
                "inv_weight",
            ],
        )
        values = {field.key: field.value for field in variant.fields}
        self.assertEqual(values["1icon_layer"], "0kp2_x")
        self.assertEqual(values["hud"], "wpn_saiga12s_isg_0kp2_hud")
        self.assertEqual(values["inv_weight"], "3.400")
        self.assertNotIn("kind", values)
        self.assertNotIn("inv_name", values)
        self.assertTrue(all(field.line_number > 0 for field in variant.fields))

    def test_variant_without_scope_section_is_not_hidden(self):
        groups = build_weapon_scope_groups(_sample_entries())
        hidden = {
            variant.section
            for group in groups
            for variant in group.variants
        }
        self.assertNotIn("wpn_ak12_custom_susat", hidden)

    def test_variant_delta_recomputes_after_field_edit(self):
        base, scope, variant, _custom_base, _custom_variant = (
            _sample_entries()
        )
        field_keys = (
            "1icon_layer",
            "1icon_layer_x",
            "1icon_layer_y",
            "hud",
            "inv_weight",
        )
        edited = _entry(
            variant.section,
            *[
                ItemField(
                    "inv_weight" if field.key == "inv_weight" else field.key,
                    "3.200" if field.key == "inv_weight" else field.value,
                    field.line_number,
                )
                for field in variant.fields
            ],
        )

        delta = build_weapon_scope_variant(
            base,
            edited,
            scope.section,
            field_keys,
        )

        values = {field.key: field.value for field in delta.fields}
        self.assertEqual(values["inv_weight"], "3.200")
        self.assertEqual(values["hud"], "wpn_saiga12s_isg_0kp2_hud")
        self.assertEqual(delta.scope_section, "0kp2")

    def test_fixed_model_keeps_unchanged_weight_and_blank_absent_keys(self):
        base = _entry(
            "wpn_rife",
            ItemField("kind", "w_rifle", 1),
            ItemField("parent_section", "wpn_rife", 2),
            ItemField("inv_weight", "3.200", 3),
            ItemField("hud", "wpn_rife_hud", 4),
        )
        scope_a = _entry(
            "0kp2",
            ItemField("kind", "w_misc", 10),
            ItemField("class", "WP_SCOPE", 11),
        )
        scope_b = _entry(
            "1p29",
            ItemField("kind", "w_misc", 12),
            ItemField("class", "WP_SCOPE", 13),
        )
        heavy = _entry(
            "wpn_rife_0kp2",
            ItemField("kind", "w_rifle", 20),
            ItemField("parent_section", "wpn_rife", 21),
            ItemField("1icon_layer", "0kp2", 22),
            ItemField("inv_weight", "3.900", 23),
            ItemField("hud", "wpn_rife_hud", 24),
            ItemField("scope_texture", "heavy_reticle", 25),
        )
        light = _entry(
            "wpn_rife_1p29",
            ItemField("kind", "w_rifle", 30),
            ItemField("parent_section", "wpn_rife", 31),
            ItemField("1icon_layer", "1p29", 32),
            ItemField("inv_weight", "3.200", 33),
            ItemField("hud", "wpn_rife_light_hud", 34),
        )

        groups, field_keys = build_weapon_scope_model(
            (base, scope_a, scope_b, heavy, light)
        )

        self.assertIn("inv_weight", field_keys)
        self.assertIn("scope_texture", field_keys)
        group = groups[0]
        by_section = {
            variant.section: {
                field.key: field for field in variant.fields
            }
            for variant in group.variants
        }
        light_fields = by_section["wpn_rife_1p29"]
        self.assertEqual(light_fields["inv_weight"].value, "3.200")
        self.assertGreater(light_fields["inv_weight"].line_number, 0)
        self.assertEqual(light_fields["scope_texture"].value, "")
        self.assertEqual(light_fields["scope_texture"].line_number, 0)
        heavy_fields = by_section["wpn_rife_0kp2"]
        self.assertEqual(
            heavy_fields["scope_texture"].value,
            "heavy_reticle",
        )

    def test_catalog_build_stores_scope_groups(self):
        text = """
[wpn_saiga12s_isg]
kind = w_shotgun
inv_name = Base
inv_grid_x = 2
inv_grid_y = 22
inv_grid_width = 10
inv_grid_height = 4
icons_texture = ui\\test

[0kp2]
kind = w_misc
class = WP_SCOPE
repair_type = scope
inv_name = Scope
inv_grid_x = 28
inv_grid_y = 10

[wpn_saiga12s_isg_0kp2]
kind = w_shotgun
parent_section = wpn_saiga12s_isg
1icon_layer = 0kp2_x
1icon_layer_x = 120
1icon_layer_y = -18
inv_name = Base
inv_grid_x = 2
inv_grid_y = 22
inv_grid_width = 10
inv_grid_height = 4
icons_texture = ui\\test
inv_weight = 3.400
"""
        with tempfile.TemporaryDirectory() as tmp:
            root_dir = pathlib.Path(tmp)
            configs = root_dir / "configs"
            configs.mkdir()
            root = configs / "system.ltx"
            root.write_text(text, encoding="utf-8")
            resolver = SimpleNamespace(
                assemble_resolved=lambda *args, **kwargs: (text, []),
            )
            ctx = make_domain_ctx(
                root_dir,
                cache_service=CacheService(),
                resolver=resolver,
            )
            service = ItemCatalogService(ctx)
            forest = SimpleNamespace(
                scan_dir=str(configs),
                files=[root],
                rel_paths={root: "system.ltx"},
                system_root=root,
            )

            catalog = service.build(forest)

        self.assertEqual(len(catalog.scope_groups), 1)
        group = catalog.scope_groups[0]
        self.assertEqual(group.base_section, "wpn_saiga12s_isg")
        self.assertEqual(len(group.variants), 1)
        self.assertEqual(group.variants[0].scope_section, "0kp2")
        self.assertIn("inv_weight", catalog.scope_field_keys)


if __name__ == "__main__":
    unittest.main()

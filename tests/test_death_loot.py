# -*- coding: utf-8 -*-
"""Доменная модель «Лут из трупов» (death_loot)."""

import json
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401

from sdk.features.documents import (
    ResolvedLtxResult,
    ResolvedSection,
    ResolvedSectionValue,
)
from modules.death_loot.domain import (
    build_loot_model,
    item_base_section,
    search_loot_model,
    section_exists_for_item,
    validate_chance,
    validate_count,
)


def _val(key, value, source="", parent="", chain=()):
    return ResolvedSectionValue(
        key=key,
        value=value,
        source_section=source or "",
        parent=parent,
        chain=tuple(chain),
    )


def _section(name, parents=(), values=()):
    return ResolvedSection(
        name=name,
        parents=tuple(parents),
        values=tuple(values),
    )


class DeathLootModelTest(unittest.TestCase):
    def _model(self):
        sections = (
            _section(
                "item_count",
                values=(
                    _val("bandage", "1, 2", "item_count"),
                    _val("medkit", "1, 1", "item_count"),
                ),
            ),
            _section(
                "clean_body",
                values=(
                    _val("bandage", "0.0", "clean_body"),
                ),
            ),
            _section(
                "base",
                values=(
                    _val("bandage", "0.05", "base", chain=("base",)),
                    _val("hidden_item", "0.0", "base", chain=("base",)),
                ),
            ),
            _section(
                "alt",
                values=(
                    _val("medkit", "0.2", "alt", chain=("alt",)),
                ),
            ),
            _section(
                "bandit",
                parents=("base",),
                values=(
                    _val(
                        "bandage",
                        "0.05",
                        "base",
                        "base",
                        ("base",),
                    ),
                    _val("bandit_only", "0.1", "bandit", "", ("bandit",)),
                ),
            ),
            _section(
                "bandit_novice",
                parents=("bandit",),
                values=(
                    _val(
                        "bandage",
                        "0.05",
                        "base",
                        "bandit",
                        ("base", "bandit"),
                    ),
                    _val("bandit_only", "0.1", "bandit", "bandit", ("bandit",)),
                ),
            ),
            _section(
                "bandit_private_legend",
                parents=("bandit",),
                values=(
                    _val("hidden_item", "0.0", "base", "bandit", ("base",)),
                ),
            ),
            _section(
                "army",
                parents=("base", "alt"),
                values=(
                    _val(
                        "bandage",
                        "0.05",
                        "base",
                        "base",
                        ("base",),
                    ),
                    _val(
                        "medkit",
                        "0.2",
                        "alt",
                        "alt",
                        ("alt",),
                    ),
                    _val(
                        "hidden_item",
                        "0.0",
                        "base",
                        "base",
                        ("base",),
                    ),
                ),
            ),
            _section(
                "army_novice",
                parents=("army",),
                values=(
                    _val(
                        "medkit",
                        "0.2",
                        "alt",
                        "army",
                        ("alt", "army"),
                    ),
                ),
            ),
        )
        return build_loot_model(sections)

    def test_groups_and_sort_order(self):
        model = self._model()
        base = [s for s in model.sections if s.group == "base"]
        loot = [s for s in model.sections if s.group == "loot"]
        service = [s for s in model.sections if s.group == "service"]
        self.assertEqual(base[0].name, "base")
        self.assertEqual(service[0].name, "item_count")
        names = [s.name for s in loot]
        self.assertEqual(
            names,
            [
                "alt",
                "army",
                "army_novice",
                "bandit",
                "bandit_novice",
                "bandit_private_legend",
            ],
        )
        self.assertTrue(loot[-1].private)
        self.assertEqual(loot[-1].rank_index, 8)

    def test_hidden_zero_entries_are_marked_and_counted(self):
        model = self._model()
        army = model.section("army")
        self.assertEqual(army.hidden_count, 1)
        self.assertNotIn(
            "hidden_item",
            [entry.item_id for entry in army.visible_entries],
        )
        base = model.section("base")
        self.assertEqual(base.hidden_count, 1)
        self.assertEqual(len(base.visible_entries), 1)

    def test_badges_local_inherited_override(self):
        model = self._model()
        bandit = model.section("bandit")
        entries = {entry.item_id: entry for entry in bandit.entries}
        self.assertEqual(entries["bandage"].badge_kind, "inherited")
        self.assertEqual(entries["bandage"].badge_target, "base")
        self.assertEqual(entries["bandit_only"].badge_kind, "local")
        # Значение из alt пришло через army: бейдж ведёт в источник alt.
        novice = model.section("army_novice")
        medkit = {
            entry.item_id: entry for entry in novice.entries
        }["medkit"]
        self.assertEqual(medkit.source_section, "alt")
        self.assertEqual(medkit.parent, "army")
        self.assertEqual(medkit.badge_target, "alt")

        override_model = build_loot_model(
            (
                _section(
                    "base",
                    values=(_val("bandage", "0.05", "base", chain=("base",)),),
                ),
                _section(
                    "child",
                    parents=("base",),
                    values=(
                        _val(
                            "bandage",
                            "0.9",
                            "child",
                            "base",
                            ("base", "child"),
                        ),
                    ),
                ),
            )
        )
        entry = override_model.section("child").entries[0]
        self.assertEqual(entry.badge_kind, "override")
        self.assertEqual(entry.badge_target, "base")

    def test_item_section_suffix_resolution(self):
        self.assertEqual(
            item_base_section("drug_coagulant__1"),
            "drug_coagulant",
        )
        self.assertEqual(item_base_section("bandage"), "bandage")
        known = {"drug_coagulant", "bandage"}
        self.assertTrue(
            section_exists_for_item("drug_coagulant__1", known)
        )
        self.assertTrue(section_exists_for_item("bandage", known))
        self.assertFalse(section_exists_for_item("ghost__1", known))
        self.assertFalse(section_exists_for_item("ghost", set()))

    def test_chance_and_count_validation(self):
        self.assertEqual(validate_chance("0.05"), ("0.05", None))
        self.assertEqual(validate_chance("1"), ("1", None))
        self.assertIsNotNone(validate_chance("1.5")[1])
        self.assertIsNotNone(validate_chance("-0.1")[1])
        self.assertIsNotNone(validate_chance("abc")[1])
        self.assertEqual(validate_count("1, 2"), ("1, 2", None))
        self.assertEqual(validate_count("1;2"), ("1, 2", None))
        self.assertIsNotNone(validate_count("2, 1")[1])
        self.assertIsNotNone(validate_count("x")[1])

    def test_global_search_finds_item_in_all_sections(self):
        model = self._model()
        meta = (
            ("bandage", "Бинт", "i_medical", 0),
            ("medkit", "Медкит", "i_medical", 0),
        )
        known = (
            "base",
            "alt",
            "bandit",
            "bandit_novice",
            "bandit_private_legend",
            "army",
            "army_novice",
        )
        results = search_loot_model(
            model,
            meta,
            "бинт",
            ("i_medical",),
            known,
        )
        self.assertEqual(
            [(r.section, r.item_id) for r in results],
            [
                ("base", "bandage"),
                ("army", "bandage"),
                ("bandit", "bandage"),
                ("bandit_novice", "bandage"),
            ],
        )
        by_section = {result.section: result for result in results}
        self.assertEqual(
            by_section["bandit"].badge_kind,
            "inherited",
        )
        self.assertEqual(by_section["bandit"].badge_target, "base")
        self.assertEqual(by_section["bandit"].section, "bandit")
        # Скрытые (0.0) не попадают в результаты.
        self.assertNotIn(
            "hidden_item",
            [result.item_id for result in results],
        )

    def test_global_search_kind_filter_and_missing_section(self):
        model = self._model()
        meta = (
            ("bandage", "Бинт", "i_medical", 0),
        )
        results = search_loot_model(
            model,
            meta,
            "bandage",
            ("i_food",),
            ("base", "army", "bandit"),
        )
        self.assertEqual(results, ())
        missing = search_loot_model(
            model,
            meta,
            "bandage",
            (),
            ("base",),
        )
        self.assertTrue(missing)
        self.assertTrue(all(result.missing_section for result in missing))

    def test_removed_cascade_symbols_are_absent(self):
        module_dir = Path(SRC) / "modules" / "death_loot"
        forbidden = (
            "descendant_sections",
            "affected_inheritors",
            "_winning_parent",
            "effective_map",
            "_add_plan",
            "add_sections_plan",
            "sections_after_add",
            "build_add_edits",
            "ParentEditDialog",
            "prompt_parent_edit",
            "PARENT_EDIT_KEY",
            "death_loot.parent_edit",
        )
        for path in sorted(module_dir.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            for symbol in forbidden:
                self.assertNotIn(
                    symbol,
                    source,
                    "%s still contains %s" % (path.name, symbol),
                )
        windows_path = (
            Path(SRC).parent / "docs" / "architecture" / "windows.json"
        )
        windows = json.loads(windows_path.read_text(encoding="utf-8"))
        registry_text = json.dumps(windows, ensure_ascii=False)
        self.assertNotIn("ParentEditDialog", registry_text)
        self.assertNotIn("death_loot.parent_edit", registry_text)


if __name__ == "__main__":
    unittest.main()

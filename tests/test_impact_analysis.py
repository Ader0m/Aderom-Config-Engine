# -*- coding: utf-8 -*-
"""Тесты ядрового семантического impact-анализа и стратегий наследования."""

import pickle
import time
import unittest
from pathlib import Path

from core.api.impact import (
    IMPACT_DEFAULT_MODE,
    IMPACT_MODES,
    IMPACT_MODE_ASK,
    IMPACT_MODE_PRESERVE_CHILDREN,
    IMPACT_MODE_PROPAGATE_CHILDREN,
    ImpactEdit,
    ImpactEntry,
    ImpactPlan,
    ImpactUnavailableError,
    analyze_edit,
    analyze_edits,
    apply_impact_edits,
    plan_edit,
    plan_edits,
    refresh_resolved_sections,
)
from core.resolver.ltx import ResolvedSection, ResolvedSectionValue


def make_section(name, parents=(), values=()):
    """Собрать ResolvedSection из кортежей (key, value, source, parent, chain)."""
    items = []
    for row in values:
        key, value, source, parent, chain = row
        items.append(
            ResolvedSectionValue(
                key=key,
                value=value,
                source_section=source,
                parent=parent,
                chain=tuple(chain),
            )
        )
    return ResolvedSection(
        name=name,
        parents=tuple(parents),
        values=tuple(items),
    )


def values_map(section):
    return {
        value.key.lower(): (
            value.value,
            value.source_section,
            value.parent,
            tuple(value.chain),
        )
        for value in section.values
    }


class RefreshSectionsTest(unittest.TestCase):
    def test_preserves_provenance_and_detects_raw_local_edit(self):
        base = make_section(
            "base",
            values=[("a", "1", "base", "", ("base",))],
        )
        child = make_section(
            "child",
            parents=("base",),
            values=[
                ("a", "1", "base", "base", ("base", "child")),
                ("b", "2", "child", "", ("child",)),
            ],
        )
        original = (base, child)
        text = (
            "[base]\n"
            "a = 1\n"
            "\n"
            "[child]\n"
            "a = 1\n"
            "b = 9\n"
            "c = 5\n"
        )

        refreshed = refresh_resolved_sections(original, text)
        self.assertEqual(tuple(s.name for s in refreshed), ("base", "child"))

        base_map = values_map(refreshed[0])
        self.assertEqual(
            base_map["a"],
            ("1", "base", "", ("base",)),
        )

        child_map = values_map(refreshed[1])
        # Неизменённое наследуемое значение сохраняет происхождение.
        self.assertEqual(
            child_map["a"],
            ("1", "base", "base", ("base", "child")),
        )
        # Изменённая сырой правкой локальная строка стала override.
        self.assertEqual(child_map["b"][0], "9")
        self.assertEqual(child_map["b"][1], "child")
        self.assertEqual(child_map["b"][3], ("child",))
        # Новый ключ текста — локальное объявление.
        self.assertEqual(
            child_map["c"],
            ("5", "child", "", ("child",)),
        )
        # Входная модель не мутирована.
        self.assertEqual(values_map(original[1])["b"][0], "2")
        self.assertNotIn("c", values_map(original[1]))

    def test_changed_parent_turns_unchanged_child_line_into_override(self):
        base = make_section(
            "base",
            values=[("a", "1", "base", "", ("base",))],
        )
        child = make_section(
            "child",
            parents=("base",),
            values=[
                ("a", "1", "base", "base", ("base", "child")),
            ],
        )
        text = "[base]\na = 5\n\n[child]\na = 1\n"
        refreshed = refresh_resolved_sections((base, child), text)

        base_map = values_map(refreshed[0])
        child_map = values_map(refreshed[1])
        self.assertEqual(base_map["a"][0], "5")
        self.assertEqual(base_map["a"][1], "base")
        # Родитель изменился, строка ребёнка осталась прежней — это
        # локальный override, а не устаревшее наследование.
        self.assertEqual(child_map["a"][0], "1")
        self.assertEqual(child_map["a"][1], "child")
        self.assertEqual(child_map["a"][3], ("child",))

    def test_header_change_and_empty_model_are_unavailable(self):
        base = make_section(
            "base",
            values=[("a", "1", "base", "", ("base",))],
        )
        child = make_section(
            "child",
            parents=("base",),
            values=[("a", "1", "base", "base", ("base", "child"))],
        )
        with self.assertRaises(ImpactUnavailableError):
            refresh_resolved_sections(
                (base, child),
                "[base]\na = 1\n[renamed]\na = 1\n",
            )
        with self.assertRaises(ImpactUnavailableError):
            refresh_resolved_sections((base, child), "[base]\na = 1\n")
        with self.assertRaises(ImpactUnavailableError):
            refresh_resolved_sections((), "")
        with self.assertRaises(ImpactUnavailableError):
            refresh_resolved_sections((base,), "")


class AnalyzeEditTest(unittest.TestCase):
    def setUp(self):
        self.base = make_section(
            "base",
            values=[("k", "1", "base", "", ("base",))],
        )
        self.mid = make_section(
            "mid",
            parents=("base",),
            values=[("k", "1", "base", "base", ("base", "mid"))],
        )
        self.leaf = make_section(
            "leaf",
            parents=("mid",),
            values=[
                ("k", "1", "base", "mid", ("base", "mid", "leaf")),
            ],
        )
        self.other = make_section(
            "other",
            values=[("k", "3", "other", "", ("other",))],
        )
        self.multi_shadow = make_section(
            "multi_shadow",
            parents=("base", "other"),
            values=[
                (
                    "k",
                    "3",
                    "other",
                    "other",
                    ("other", "multi_shadow"),
                ),
            ],
        )
        self.multi_last = make_section(
            "multi_last",
            parents=("other", "base"),
            values=[
                ("k", "1", "base", "base", ("base", "multi_last")),
            ],
        )
        self.shield = make_section(
            "shield",
            parents=("base",),
            values=[("k", "7", "shield", "base", ("shield",))],
        )
        self.unrelated = make_section(
            "unrelated",
            values=[("k", "9", "unrelated", "", ("unrelated",))],
        )
        self.sections = (
            self.base,
            self.mid,
            self.leaf,
            self.other,
            self.multi_shadow,
            self.multi_last,
            self.shield,
            self.unrelated,
        )

    def test_direct_transitive_multi_parent_and_local_override(self):
        entries = analyze_edit(
            self.sections,
            ImpactEdit("base", "k", "set", "2"),
        )
        by_section = {entry.section: entry for entry in entries}

        target = by_section["base"]
        self.assertTrue(target.target)
        self.assertEqual(target.kind, "direct")
        self.assertEqual(target.old_value, "1")
        self.assertEqual(target.new_value, "2")
        self.assertEqual(target.source_section, "base")
        self.assertFalse(target.needs_decision)

        mid = by_section["mid"]
        self.assertEqual(mid.kind, "inherited")
        self.assertEqual((mid.old_value, mid.new_value), ("1", "2"))
        self.assertEqual(mid.source_section, "base")
        self.assertEqual(mid.parent, "base")
        self.assertEqual(mid.chain, ("base", "mid"))
        self.assertFalse(mid.target)

        leaf = by_section["leaf"]
        self.assertEqual(leaf.kind, "inherited")
        self.assertEqual(leaf.chain, ("base", "mid", "leaf"))
        self.assertEqual(leaf.parent, "mid")

        multi_last = by_section["multi_last"]
        self.assertEqual(multi_last.kind, "inherited")
        self.assertEqual((multi_last.old_value, multi_last.new_value), ("1", "2"))
        self.assertEqual(multi_last.parent, "base")

        # Поздний другой родитель затеняет base: эффективное значение не
        # меняется, строки нет.
        self.assertNotIn("multi_shadow", by_section)
        self.assertNotIn("unrelated", by_section)

        shield = by_section["shield"]
        self.assertEqual(shield.kind, "local_override")
        self.assertEqual((shield.old_value, shield.new_value), ("7", "7"))
        self.assertFalse(shield.needs_decision)
        self.assertFalse(shield.target)

    def test_delete_falls_back_to_other_parent(self):
        child = make_section(
            "child",
            parents=("base", "other"),
            values=[("k", "5", "child", "other", ("child",))],
        )
        sections = (self.base, self.other, child)
        entries = analyze_edit(
            sections,
            ImpactEdit("child", "k", "delete"),
        )
        by_section = {entry.section: entry for entry in entries}
        target = by_section["child"]
        self.assertEqual(target.kind, "fallback")
        self.assertEqual(target.action, "delete")
        self.assertEqual(target.old_value, "5")
        self.assertEqual(target.new_value, "3")
        self.assertEqual(target.source_section, "other")
        self.assertEqual(target.parent, "other")
        self.assertEqual(target.chain, ("other", "child"))

    def test_delete_disappears_without_fallback(self):
        entries = analyze_edit(
            self.sections,
            ImpactEdit("base", "k", "delete"),
        )
        by_section = {entry.section: entry for entry in entries}
        self.assertEqual(by_section["base"].kind, "deleted")
        self.assertIsNone(by_section["base"].new_value)
        self.assertEqual(by_section["mid"].kind, "deleted")
        self.assertIsNone(by_section["mid"].new_value)
        self.assertEqual(by_section["leaf"].kind, "deleted")
        self.assertEqual(by_section["leaf"].old_value, "1")
        self.assertIsNone(by_section["leaf"].new_value)
        # multi_last: остаётся другой родитель other со значением 3.
        self.assertEqual(by_section["multi_last"].kind, "fallback")
        self.assertEqual(by_section["multi_last"].new_value, "3")
        # Локальный override не меняется.
        self.assertEqual(by_section["shield"].kind, "local_override")

    def test_new_key_inherited_by_descendants(self):
        entries = analyze_edit(
            self.sections,
            ImpactEdit("base", "alpha", "set", "5"),
        )
        by_section = {entry.section: entry for entry in entries}
        self.assertEqual(by_section["base"].kind, "direct")
        self.assertIsNone(by_section["base"].old_value)
        self.assertEqual(by_section["base"].new_value, "5")
        for name in ("mid", "leaf", "shield", "multi_shadow", "multi_last"):
            self.assertEqual(by_section[name].kind, "new_inherited")
            self.assertIsNone(by_section[name].old_value)
            self.assertEqual(by_section[name].new_value, "5")
            self.assertEqual(by_section[name].source_section, "base")
        self.assertNotIn("unrelated", by_section)

    def test_analyze_edits_is_sequential(self):
        entries = analyze_edits(
            self.sections,
            (
                ImpactEdit("base", "k", "set", "2"),
                ImpactEdit("mid", "k", "set", "4"),
            ),
        )
        # Вторая правка видит виртуальное состояние после первой.
        mid_entries = [
            entry
            for entry in entries
            if entry.target and entry.section == "mid"
        ]
        self.assertEqual(len(mid_entries), 1)
        self.assertEqual(mid_entries[0].old_value, "2")
        self.assertEqual(mid_entries[0].new_value, "4")


class PlanEditTest(unittest.TestCase):
    def setUp(self):
        self.base = make_section(
            "base",
            values=[("k", "1", "base", "", ("base",))],
        )
        self.mid = make_section(
            "mid",
            parents=("base",),
            values=[("k", "1", "base", "base", ("base", "mid"))],
        )
        self.leaf = make_section(
            "leaf",
            parents=("mid",),
            values=[
                ("k", "1", "base", "mid", ("base", "mid", "leaf")),
            ],
        )
        self.shield = make_section(
            "shield",
            parents=("base",),
            values=[("k", "5", "shield", "base", ("shield",))],
        )
        self.sections = (self.base, self.mid, self.leaf, self.shield)

    def test_preserve_children_keeps_old_values(self):
        plan = plan_edit(
            self.sections,
            ImpactEdit("base", "k", "set", "2"),
            mode=IMPACT_MODE_PRESERVE_CHILDREN,
        )
        self.assertFalse(plan.needs_decision)
        self.assertEqual(
            [(e.section, e.action, e.value) for e in plan.edits],
            [
                ("base", "set", "2"),
                ("mid", "set", "1"),
                ("leaf", "set", "1"),
            ],
        )
        by_section = {e.section: e for e in plan.entries}
        self.assertEqual(by_section["base"].kind, "direct")
        self.assertEqual(by_section["mid"].kind, "preserved")
        self.assertEqual(
            (by_section["mid"].old_value, by_section["mid"].new_value),
            ("1", "1"),
        )
        self.assertEqual(by_section["leaf"].kind, "preserved")
        self.assertEqual(by_section["shield"].kind, "local_override")

        sections = {s.name: values_map(s) for s in plan.sections}
        self.assertEqual(sections["base"]["k"][0], "2")
        self.assertEqual(sections["mid"]["k"][0], "1")
        self.assertEqual(sections["leaf"]["k"][0], "1")
        self.assertEqual(sections["shield"]["k"][0], "5")

    def test_propagate_children_updates_inheritors_only(self):
        plan = plan_edit(
            self.sections,
            ImpactEdit("base", "k", "set", "2"),
            mode=IMPACT_MODE_PROPAGATE_CHILDREN,
        )
        self.assertFalse(plan.needs_decision)
        self.assertEqual(
            [(e.section, e.action, e.value) for e in plan.edits],
            [
                ("base", "set", "2"),
                ("mid", "set", "2"),
                ("leaf", "set", "2"),
            ],
        )
        by_section = {e.section: e for e in plan.entries}
        self.assertEqual(by_section["mid"].kind, "inherited")
        self.assertEqual(by_section["leaf"].kind, "inherited")
        self.assertEqual(by_section["shield"].kind, "local_override")
        sections = {s.name: values_map(s) for s in plan.sections}
        self.assertEqual(sections["mid"]["k"][0], "2")
        self.assertEqual(sections["leaf"]["k"][0], "2")
        self.assertEqual(sections["shield"]["k"][0], "5")

    def test_ask_marks_decisions_and_does_not_generate_children(self):
        plan = plan_edit(
            self.sections,
            ImpactEdit("base", "k", "set", "2"),
            mode=IMPACT_MODE_ASK,
        )
        self.assertTrue(plan.needs_decision)
        self.assertEqual(
            [(e.section, e.value) for e in plan.edits],
            [("base", "2")],
        )
        by_section = {e.section: e for e in plan.entries}
        self.assertTrue(by_section["mid"].needs_decision)
        self.assertTrue(by_section["leaf"].needs_decision)
        self.assertFalse(by_section["shield"].needs_decision)
        self.assertEqual(by_section["shield"].kind, "local_override")

    def test_ask_without_inheritors_needs_no_decision(self):
        top = make_section(
            "top",
            values=[("k", "9", "top", "", ("top",))],
        )
        plan = plan_edit(
            (top,),
            ImpactEdit("top", "k", "set", "10"),
            mode=IMPACT_MODE_ASK,
        )
        self.assertFalse(plan.needs_decision)
        self.assertEqual(len(plan.edits), 1)

    def test_new_key_blocking_value_and_missing_value(self):
        plan = plan_edit(
            self.sections,
            ImpactEdit(
                "base",
                "newkey",
                "set",
                "5",
                blocking_value="0.0",
            ),
            mode=IMPACT_MODE_PRESERVE_CHILDREN,
        )
        self.assertFalse(plan.needs_decision)
        self.assertEqual(
            [(e.section, e.action, e.value) for e in plan.edits],
            [
                ("base", "set", "5"),
                ("mid", "set", "0.0"),
                ("leaf", "set", "0.0"),
                ("shield", "set", "0.0"),
            ],
        )
        sections = {s.name: values_map(s) for s in plan.sections}
        for name in ("mid", "leaf", "shield"):
            self.assertEqual(sections[name]["newkey"][0], "0.0")

        missing = plan_edit(
            self.sections,
            ImpactEdit("base", "newkey", "set", "5"),
            mode=IMPACT_MODE_PRESERVE_CHILDREN,
        )
        self.assertTrue(missing.needs_decision)
        self.assertEqual(
            [(e.section, e.action) for e in missing.edits],
            [("base", "set")],
        )
        by_section = {e.section: e for e in missing.entries}
        self.assertTrue(by_section["mid"].needs_decision)
        self.assertEqual(by_section["mid"].kind, "new_inherited")

    def test_individual_decisions_resolve_ask(self):
        plan = plan_edit(
            self.sections,
            ImpactEdit("base", "k", "set", "2"),
            mode=IMPACT_MODE_ASK,
            decisions={
                ("mid", "k"): "1",
                ("leaf", "k"): None,
            },
        )
        self.assertFalse(plan.needs_decision)
        self.assertEqual(
            [(e.section, e.action, e.value) for e in plan.edits],
            [
                ("base", "set", "2"),
                ("mid", "set", "1"),
                ("leaf", "delete", ""),
            ],
        )
        by_section = {e.section: e for e in plan.entries}
        self.assertFalse(by_section["mid"].needs_decision)
        self.assertEqual(by_section["mid"].new_value, "1")
        self.assertEqual(by_section["leaf"].new_value, None)
        sections = {s.name: values_map(s) for s in plan.sections}
        self.assertEqual(sections["mid"]["k"][0], "1")
        self.assertNotIn("k", sections["leaf"])

    def test_batch_parent_and_child_has_no_duplicate_edits(self):
        plan = plan_edits(
            self.sections,
            (
                ImpactEdit("base", "k", "set", "2"),
                ImpactEdit("mid", "k", "set", "9"),
            ),
            default_mode=IMPACT_MODE_PRESERVE_CHILDREN,
        )
        self.assertFalse(plan.needs_decision)
        markers = [
            (e.section.lower(), e.key.lower()) for e in plan.edits
        ]
        self.assertEqual(len(markers), len(set(markers)))
        edits = {
            (e.section, e.key): (e.action, e.value) for e in plan.edits
        }
        self.assertEqual(edits[("base", "k")], ("set", "2"))
        self.assertEqual(edits[("mid", "k")], ("set", "9"))
        self.assertEqual(edits[("leaf", "k")], ("set", "1"))
        sections = {s.name: values_map(s) for s in plan.sections}
        self.assertEqual(sections["base"]["k"][0], "2")
        self.assertEqual(sections["mid"]["k"][0], "9")
        self.assertEqual(sections["leaf"]["k"][0], "1")

        # Применение плана к исходной модели даёт ту же семантику.
        reapplied = apply_impact_edits(self.sections, plan.edits)
        reapplied_map = {s.name: values_map(s) for s in reapplied}
        self.assertEqual(reapplied_map["base"]["k"][0], "2")
        self.assertEqual(reapplied_map["mid"]["k"][0], "9")
        self.assertEqual(reapplied_map["leaf"]["k"][0], "1")

    def test_modes_constants_and_pickle(self):
        self.assertEqual(
            IMPACT_MODES,
            (
                IMPACT_MODE_PRESERVE_CHILDREN,
                IMPACT_MODE_PROPAGATE_CHILDREN,
                IMPACT_MODE_ASK,
            ),
        )
        self.assertEqual(IMPACT_DEFAULT_MODE, IMPACT_MODE_PRESERVE_CHILDREN)
        plan = plan_edit(
            self.sections,
            ImpactEdit("base", "k", "set", "2"),
        )
        restored = pickle.loads(pickle.dumps(plan))
        self.assertEqual(restored, plan)
        self.assertIsInstance(plan, ImpactPlan)
        self.assertIsInstance(plan.entries[0], ImpactEntry)

    def test_unknown_mode_and_missing_section_raise(self):
        with self.assertRaises(ValueError):
            plan_edit(
                self.sections,
                ImpactEdit("base", "k", "set", "2"),
                mode="unknown",
            )
        with self.assertRaises(ValueError):
            analyze_edit(
                self.sections,
                ImpactEdit("missing", "k", "set", "2"),
            )
        with self.assertRaises(ValueError):
            analyze_edit(
                self.sections,
                ImpactEdit("base", "k", "rename", "2"),
            )


class LayeringAndPerformanceTest(unittest.TestCase):
    def test_core_impact_has_no_sdk_imports(self):
        root = Path(__file__).resolve().parents[1]
        for relative in (
            "src/core/semantic/impact.py",
            "src/core/api/impact.py",
        ):
            text = (root / relative).read_text(encoding="utf-8")
            self.assertNotRegex(
                text,
                r"(?m)^\s*(?:from|import)\s+sdk\b",
            )
            self.assertNotRegex(
                text,
                r"(?m)^\s*(?:from|import)\s+"
                r"(?:app|ui|platform|modules)\b",
            )

    def test_linear_inheritance_analysis_is_fast(self):
        sections = [
            make_section(
                "sec0",
                values=[("k", "1", "sec0", "", ("sec0",))],
            )
        ]
        previous = "sec0"
        for index in range(1, 400):
            name = "sec%d" % index
            sections.append(
                make_section(
                    name,
                    parents=(previous,),
                    values=[
                        (
                            "k",
                            "1",
                            "sec0",
                            previous,
                            (previous, name),
                        )
                    ],
                )
            )
            previous = name

        started = time.perf_counter()
        entries = analyze_edit(
            tuple(sections),
            ImpactEdit("sec0", "k", "set", "2"),
        )
        elapsed = time.perf_counter() - started
        self.assertEqual(len(entries), 400)
        self.assertLess(elapsed, 5.0)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Структура resolved-секций: родители, каскад и происхождение (ADR-67)."""

import tempfile
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401
from tests.semantic_support import build_service, write_ltx

from core.resolver.ltx import LtxResolverAdapter


class ResolvedSectionsStructureTest(unittest.TestCase):
    def _fixture(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        config_dir = Path(temp.name) / "configs"
        config_dir.mkdir(parents=True)
        write_ltx(
            config_dir / "system.ltx",
            "[base]\n"
            "item = 0.05\n"
            "only_base = 1\n"
            "[alt]\n"
            "item = 0.2\n"
            "[child]:base,alt\n"
            "local = 3\n"
            "[leaf]:child\n"
            "[override_leaf]:base\n"
            "item = 0.9\n",
        )
        forest, service, cache = build_service(config_dir)
        self.addCleanup(cache.clear)
        return config_dir, forest, service

    def test_assemble_resolved_returns_sections_additively(self):
        cfg, forest, service = self._fixture()
        text, sources = service.assemble_resolved(
            cfg / "system.ltx",
            forest,
            cfg,
        )
        self.assertIsInstance(text, str)
        self.assertEqual(len(text.split("\n")), len(sources))

        result = service.assemble_resolved(
            cfg / "system.ltx",
            forest,
            cfg,
            include_sections=True,
        )
        self.assertEqual(result.text, text)
        self.assertEqual(len(result.sections), 5)
        base = result.section("base")
        self.assertEqual(base.parents, ())
        child = result.section("child")
        self.assertEqual(child.parents, ("base", "alt"))
        leaf = result.section("leaf")
        self.assertEqual(leaf.parents, ("child",))

    def test_multi_parent_cascade_wins_last_parent_then_local(self):
        cfg, forest, service = self._fixture()
        result = service.assemble_resolved(
            cfg / "system.ltx",
            forest,
            cfg,
            include_sections=True,
        )
        values = {
            value.key: value
            for value in result.section("child").values
        }
        # alt правее base в каскаде.
        self.assertEqual(values["item"].value, "0.2")
        self.assertEqual(values["item"].source_section, "alt")
        self.assertEqual(values["item"].parent, "alt")
        # only_base остаётся от более раннего родителя.
        self.assertEqual(values["only_base"].source_section, "base")
        self.assertEqual(values["only_base"].parent, "base")
        # Собственный ключ секции не имеет родителя.
        self.assertEqual(values["local"].value, "3")
        self.assertEqual(values["local"].source_section, "child")
        self.assertEqual(values["local"].parent, "")

        leaf_values = {
            value.key: value
            for value in result.section("leaf").values
        }
        self.assertEqual(leaf_values["item"].value, "0.2")
        self.assertEqual(leaf_values["item"].source_section, "alt")
        self.assertEqual(leaf_values["item"].parent, "child")

        override = {
            value.key: value
            for value in result.section("override_leaf").values
        }
        self.assertEqual(override["item"].value, "0.9")
        self.assertEqual(override["item"].source_section, "override_leaf")
        self.assertEqual(override["item"].parent, "base")

    def test_adapter_include_sections_keeps_legacy_unpack(self):
        cfg, _forest, _service = self._fixture()
        adapter = LtxResolverAdapter()
        text, sources = adapter.assemble_resolved(cfg / "system.ltx")
        self.assertIsInstance(text, str)
        self.assertTrue(sources)
        structured = adapter.assemble_resolved(
            cfg / "system.ltx",
            include_sections=True,
        )
        self.assertEqual(structured.text, text)
        self.assertGreaterEqual(len(structured.sections), 4)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Сортировка дерева файлов: по умолчанию по имени."""

import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.qt_support import qapp
from tests.support import SRC  # noqa: F401

from PyQt5.QtCore import Qt

from ui.file_tree import FileTreeWidget

_app = qapp()


class FileTreeSortingTest(unittest.TestCase):
    def _tree(self):
        projection = SimpleNamespace(
            title="VFS",
            paths=(
                Path("system.ltx"),
                Path("small") / "a.ltx",
                Path("big") / "a.ltx",
                Path("big") / "b.ltx",
                Path("big") / "c.ltx",
                Path("mid") / "a.ltx",
                Path("mid") / "b.ltx",
            ),
        )
        tree = FileTreeWidget()
        self.addCleanup(tree.close)
        tree.load_projection(projection)
        return tree

    def _root_children(self, tree):
        root = tree.topLevelItem(0)
        return [root.child(i).text(0) for i in range(root.childCount())]

    def test_default_sort_is_by_name_ascending(self):
        tree = self._tree()

        self.assertEqual(tree.sortColumn(), 0)
        self.assertEqual(tree.header().sortIndicatorOrder(), Qt.AscendingOrder)
        self.assertEqual(
            self._root_children(tree),
            ["big", "mid", "small", "system.ltx"],
        )

    def test_files_desc_sort_action_is_still_explicit(self):
        tree = self._tree()

        tree.sort_by_files_desc()

        self.assertEqual(tree.sortColumn(), 1)
        self.assertEqual(tree.header().sortIndicatorOrder(), Qt.DescendingOrder)
        self.assertEqual(self._root_children(tree)[:2], ["big", "mid"])


if __name__ == "__main__":
    unittest.main()

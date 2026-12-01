# -*- coding: utf-8 -*-
"""Дерево файлов — проекция базового дерева ядра (LtxForest).

UI-слой НЕ меняет базовое дерево: он строит презентационную проекцию.
Плоские списки детей каждого узла группируются в виртуальные папки по
путям детей ОТНОСИТЕЛЬНО ДИРЕКТОРИИ РОДИТЕЛЯ:
- дети, лежащие рядом с родителем (DLTX-патчи mod_*.ltx), прилипают
  к нему напрямую, не создавая ложных цепочек папок;
- дети из подкаталогов родителя группируются в папки как в реальной ФС;
- дети из других мест сохраняют полный путь от корня скана.
"""

from pathlib import Path

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QBrush, QColor
from PyQt5.QtWidgets import QStyle, QTreeWidget, QTreeWidgetItem

from .platform.theme import theme_service

DRIVE_KEY = "::drive::"
FOLDER_PREFIX = "::folder::"

def _segments(forest, path):
    """Сегменты относительного пути узла (нормализовано к '/')."""
    rel = forest.rel_paths.get(path, str(path)).replace("\\", "/")
    return tuple(s for s in rel.split("/") if s)


def _child_segments(forest, parent_path, child_path):
    """Сегменты пути ребёнка, видимые из родителя.

    Совпадающая с директорией родителя часть пути ребёнка отрезается.
    Если ребёнок лежит вне директории родителя — остаётся полный путь
    от корня скана (честно показываем, что файл из другого места).
    """
    segs = _segments(forest, child_path)
    if parent_path is None:          # уровень драйва: корень скана
        return segs
    psegs = _segments(forest, parent_path)[:-1]   # директория родителя
    if psegs and segs[:len(psegs)] == psegs:
        return segs[len(psegs):]
    return segs


def patch_sort_name(name, parent_path):
        """Ключ сортировки имени mod файла.

        Для DLTX-патчей mod_<имя родителя>_* ключом является только "*" часть
        (сортировка по алфавиту хвоста). Для обычных файлов — полное имя, как раньше.
        Имя родителя берём из базового дерева (node_parent), а не из видимого
        родителя в UI, т.к. видимым родителем может быть виртуальная папка.
        """
        low = name.lower()
        if parent_path is not None:
            stem = parent_path.stem                      # parts.ltx -> parts
            for base in (stem.replace(".", "_"), stem):  # wpn.ak74.ltx -> wpn_ak74
                prefix = "mod_%s_" % base.lower()
                if low.startswith(prefix) and len(low) > len(prefix):
                    return low[len(prefix):]
        return low

class SortableTreeWidgetItem(QTreeWidgetItem):
    def _sort_key(self):
        return self.text(0).lower()

    def _is_leaf(self):
        try:
            return int(self.text(2)) == 0
        except ValueError:
            return False

    @staticmethod
    def _alpha_lt(tree, a, b):
        # алфавит всегда по возрастанию: компенсируем инверсию Descending
        if tree.header().sortIndicatorOrder() == Qt.DescendingOrder:
            return a > b
        return a < b

    def __lt__(self, other):
        tree = self.treeWidget()
        if tree is not None and tree.isSortingEnabled():
            col = tree.sortColumn()

            if col in (1, 2):
                # оба листа: числовой фильтр их не тасует, порядок алфавитный
                if self._is_leaf() and other._is_leaf():
                    return self._alpha_lt(tree, self._sort_key(), other._sort_key())
                try:
                    a, b = int(self.text(col)), int(other.text(col))
                    if a != b:
                        return a < b
                except ValueError:
                    pass
                return self._alpha_lt(tree, self._sort_key(), other._sort_key())

            if col == 0:
                return self._sort_key() < other._sort_key()

        return super().__lt__(other)
    
class FileTreeWidget(QTreeWidget):
    file_opened = pyqtSignal(str)

    HL_COLOR = QColor(theme_service().palette.tree_highlight)

    def __init__(self, sort_fn=None, parent=None):
        super().__init__(parent)

        self.setHeaderLabels(["Имя", "Файлов в дереве", "Прямых детей"])
        self.setColumnWidth(0, 520)
        self._dir_icon = self.style().standardIcon(QStyle.SP_DirIcon)
        self._file_icon = self.style().standardIcon(QStyle.SP_FileIcon)

        self.setSortingEnabled(True)
        self.sortByColumn(1, Qt.DescendingOrder)

        self._sort = sort_fn or (
            lambda forest, nodes, col="path", reverse=False: sorted(nodes)
        )

        self.forest = None
        self._projection = None
        self._drive_item = None
        self._path_to_item = {}     # str(Path) реального узла -> item
        self._folder_items = {}     # key виртуальной папки -> item
        self._child_index = {}      # (parent_key, имя) -> item
        self._group_children = {}   # key виртуальной папки -> список entries
        self._populated = set()
        self._highlight = set()
        self._changed = set()
        self._changed_brush = QBrush(
            QColor(theme_service().palette.syn_comment)
        )

        self.itemDoubleClicked.connect(self._on_double_clicked)
        self.itemExpanded.connect(self._on_expanded)

    # -------------------------------------------------- группировка по путям
    def _build_folder(self, parent_key, name, members, depth):
        """Виртуальная папка. members — пары (segs, path), проходящие через
        неё; depth — индекс сегмента имени внутри этих segs."""
        sub_buckets = {}
        sub_files = []
        total = 0

        for segs, p in members:
            total += self.forest.subtree_counts.get(p, 1)
            if len(segs) == depth + 1:
                sub_files.append(p)
            else:
                sub_buckets.setdefault(segs[depth], []).append((segs, p))

        folder_key = FOLDER_PREFIX + parent_key + ">::" + name

        sub_entries = [
            self._build_folder(folder_key, sub_name, sub_members, depth + 1)
            for sub_name, sub_members in sub_buckets.items()
        ]
        sub_entries += [("file", p) for p in sub_files]

        self._group_children[folder_key] = sub_entries
        return ("folder", name, folder_key, total, len(sub_entries))

    def _group_entries(self, parent_key, parent_path, kids):
        """Группирует плоский список детей в entries уровня родителя.
        parent_path=None — уровень драйва (корень скана)."""
        buckets = {}
        files = []

        for p in kids:
            segs = _child_segments(self.forest, parent_path, p)
            if not segs:
                continue
            if len(segs) == 1:
                files.append(p)          # лежит рядом — лист без папок
            else:
                buckets.setdefault(segs[0], []).append((segs, p))

        entries = [
            self._build_folder(parent_key, name, members, 1)
            for name, members in buckets.items()
        ]
        entries += [("file", p) for p in files]
        return entries

    # -------------------------------------------------- загрузка проекции
    def load_forest(self, forest):
        self.forest = forest
        self._projection = None
        self.clear()
        self._path_to_item.clear()
        self._folder_items.clear()
        self._child_index.clear()
        self._group_children.clear()
        self._populated.clear()

        xml_count = int(getattr(forest, "total_xml_files", 0) or 0)
        total_count = int(forest.total_files or 0) + xml_count

        self._drive_item = SortableTreeWidgetItem(
            self,
            [
                "%s (LTX+XML VFS)" % Path(forest.scan_dir).name,
                str(total_count),
                "",
            ],
        )
        self._drive_item.setData(0, Qt.UserRole, DRIVE_KEY)
        self._drive_item.setIcon(0, self.style().standardIcon(QStyle.SP_DirIcon))
        self._drive_item.addChild(SortableTreeWidgetItem())
        self._drive_item.setExpanded(True)  # ленивая группировка корней

        if forest.system_root:
            item = self._path_to_item.get(str(Path(forest.system_root)))
            if item is not None:
                item.setExpanded(True)

    def load_projection(self, projection):
        """Загрузить лёгкую проекцию путей без построения ``LtxForest``."""
        self.forest = None
        self._projection = projection
        self.clear()
        self._path_to_item.clear()
        self._folder_items.clear()
        self._child_index.clear()
        self._group_children.clear()
        self._populated.clear()

        paths = [
            Path(path)
            for path in (getattr(projection, "paths", ()) or ())
        ]
        self._drive_item = SortableTreeWidgetItem(
            self,
            [
                str(getattr(projection, "title", "Проекция")),
                str(len(paths)),
                "",
            ],
        )
        self._drive_item.setData(0, Qt.UserRole, DRIVE_KEY)
        self._drive_item.setIcon(
            0,
            self.style().standardIcon(QStyle.SP_DirIcon),
        )
        self._drive_item.setExpanded(True)

        tree = {"dirs": {}, "files": []}
        for path in paths:
            parts = path.parts
            if not parts:
                continue
            node = tree
            for part in parts[:-1]:
                node = node["dirs"].setdefault(
                    part,
                    {"dirs": {}, "files": []},
                )
            node["files"].append(path)

        self._populate_projection(self._drive_item, DRIVE_KEY, tree)
        self.sortByColumn(
            self.sortColumn(),
            self.header().sortIndicatorOrder(),
        )

    @staticmethod
    def _projection_count(node):
        return len(node["files"]) + sum(
            FileTreeWidget._projection_count(child)
            for child in node["dirs"].values()
        )

    def _populate_projection(self, parent_item, parent_key, node):
        sorting_was = self.isSortingEnabled()
        self.setSortingEnabled(False)
        self.setUpdatesEnabled(False)
        try:
            for name in sorted(node["dirs"], key=str.casefold):
                child = node["dirs"][name]
                folder_key = (
                    FOLDER_PREFIX + parent_key + ">::" + name
                )
                total = self._projection_count(child)
                direct = len(child["dirs"]) + len(child["files"])
                item = SortableTreeWidgetItem(
                    [name, str(total), str(direct)]
                )
                item.setData(0, Qt.UserRole, folder_key)
                item.setIcon(0, self._dir_icon)
                self._folder_items[folder_key] = item
                self._child_index[(parent_key, name)] = item
                parent_item.addChild(item)
                self._populate_projection(item, folder_key, child)

            for path in sorted(node["files"], key=lambda p: str(p).lower()):
                key = str(path)
                item = SortableTreeWidgetItem([path.name, "1", "0"])
                item.setData(0, Qt.UserRole, key)
                item.setIcon(0, self._file_icon)
                self._path_to_item[key] = item
                self._child_index[(parent_key, path.name)] = item
                parent_item.addChild(item)
        finally:
            self.setUpdatesEnabled(True)
            if sorting_was:
                self.setSortingEnabled(True)

    # -------------------------------------------------- наполнение узлов
    def _populate(self, parent_item, parent_key, entries):
        entries = list(entries or ())
        if not entries:
            return

        # Массовая вставка: отключаем сортировку и перерисовку, иначе Qt
        # пересортировывает детей на КАЖДОМ addChild -> O(N^2) на 3k узлов.
        sorting_was = self.isSortingEnabled()
        self.setSortingEnabled(False)
        self.setUpdatesEnabled(False)
        state = {"index": 0}

        def finish():
            try:
                self.setUpdatesEnabled(True)
                if sorting_was:
                    self.setSortingEnabled(True)
                # ОДИН проход сортировки на всё наполненное событие
                self.sortByColumn(
                    self.sortColumn(),
                    self.header().sortIndicatorOrder(),
                )
            except RuntimeError:
                pass

        def step():
            try:
                end = min(len(entries), state["index"] + 100)
                for e in entries[state["index"]:end]:
                    if e[0] == "folder":
                        _, name, fkey, total, direct = e
                        item = SortableTreeWidgetItem(
                            [name, str(total), str(direct)]
                        )
                        item.setData(0, Qt.UserRole, fkey)
                        item.setIcon(0, self._dir_icon)
                        self._folder_items[fkey] = item
                        self._child_index[(parent_key, name)] = item
                        item.addChild(SortableTreeWidgetItem())
                        parent_item.addChild(item)
                    else:
                        self._add_node(parent_item, e[1], parent_key)
            except RuntimeError:
                # Дерево пересобрано, пока пачка ещё добавлялась.
                return
            state["index"] = end
            if end < len(entries):
                QTimer.singleShot(0, step)
            else:
                finish()

        step()
    
    def _add_node(self, parent_item, path, parent_key=None):
        key = str(path)

        if key in self._path_to_item:
            return self._path_to_item[key]

        f = self.forest
        kids = f.display_children.get(path, [])
        segs = _segments(f, path)
        name = segs[-1] if segs else f.rel_paths.get(path, str(path))

        if kids:
            top_names = set()
            for c in kids:
                cs = _child_segments(f, path, c)
                if cs:
                    top_names.add(cs[0])
            direct = len(top_names)
        else:
            direct = 0

        item = SortableTreeWidgetItem(          # ← БЕЗ parent_item
            [name, str(f.subtree_counts.get(path, 1)), str(direct)],
        )
        item.setData(0, Qt.UserRole, key)
        item.setIcon(0, self._file_icon)
        if key in self._changed:
            item.setForeground(0, self._changed_brush)
        self._path_to_item[key] = item
        if parent_key is not None:
            self._child_index[(parent_key, name)] = item

        if key in self._highlight:
            item.setBackground(0, self.HL_COLOR)

        if kids:
            item.addChild(SortableTreeWidgetItem())

        parent_item.addChild(item)   # ← вставка ПОСЛЕДНИМ шагом: сортировка видит готовый ключ
        return item

    def _on_expanded(self, item):
        key = item.data(0, Qt.UserRole)

        if not key or self.forest is None or key in self._populated:
            return

        if key.startswith(FOLDER_PREFIX):
            entries = self._group_children.get(key, [])
        elif key == DRIVE_KEY:
            entries = self._group_entries(DRIVE_KEY, None, list(self.forest.roots))
            self._drive_item.setText(2, str(len(entries)))
        else:
            node = Path(key)
            kids = self.forest.display_children.get(node, [])
            if not kids:
                return
            entries = self._group_entries(key, node, kids)

        if not entries:
            return

        item.takeChildren()
        self._populated.add(key)
        self._populate(item, key, entries)

    # -------------------------------------------------- изменения проекта
    def set_changed_paths(self, paths):
        """Подсветить названия файлов, изменённых в проекте.

        Набор хранится на всё время жизни дерева: файлы добавляются
        лениво, и цвет должен примениться при создании их элементов.
        Перекрашиваются только изменившие флаг узлы, а не всё дерево.
        """
        changed = {
            str(Path(path))
            for path in (paths or ())
            if path is not None
        }
        if changed == self._changed:
            return
        previous = self._changed
        self._changed = changed
        self._apply_changed_colors(previous)

    def _apply_changed_colors(self, previous=None, force=False):
        if force or previous is None:
            added = set(self._changed)
            removed = set()
        else:
            added = self._changed - previous
            removed = previous - self._changed

        for key in added:
            item = self._path_to_item.get(key)
            if item is not None:
                item.setForeground(0, self._changed_brush)
        for key in removed:
            item = self._path_to_item.get(key)
            if item is not None:
                item.setForeground(0, QBrush())

    # -------------------------------------------------- поиск: подсветка
    def highlight(self, paths, force=False):
        wanted = {str(p) for p in paths}
        if not force and wanted == self._highlight:
            return
        previous = self._highlight
        self._highlight = wanted
        added = wanted if force else wanted - previous
        removed = set() if force else previous - wanted

        for key in added:
            item = self._path_to_item.get(key)
            if item is not None:
                item.setBackground(0, self.HL_COLOR)
        for key in removed:
            item = self._path_to_item.get(key)
            if item is not None:
                item.setBackground(0, QBrush())

    def clear_highlight(self):
        previous = self._highlight
        self._highlight = set()
        for key in previous:
            item = self._path_to_item.get(key)
            if item is not None:
                item.setBackground(0, QBrush())

    def refresh_theme(self):
        self.HL_COLOR = QColor(
            theme_service().token("tree_highlight")
        )
        self._changed_brush = QBrush(
            QColor(theme_service().palette.syn_comment)
        )
        self.highlight(self._highlight, force=True)
        self._apply_changed_colors(force=True)
        self.viewport().update()

    # -------------------------------------------------- поиск: показать узел
    def _walk_down(self, item, key, segs):
        """Спуск сквозь виртуальные папки по сегментам пути."""
        cur_item, cur_key = item, key

        for seg in segs:
            if not cur_item.isExpanded():
                cur_item.setExpanded(True)
            child = self._child_index.get((cur_key, seg))
            if child is None:
                return None
            cur_item = child
            cur_key = child.data(0, Qt.UserRole)

        return cur_item

    def reveal_path(self, path):
        """Раскрыть цепочку реальных родителей и виртуальных папок, выделить узел."""
        if self._projection is not None:
            item = self._path_to_item.get(str(Path(path)))
            if item is None:
                return
            parent = item.parent()
            while parent is not None:
                parent.setExpanded(True)
                parent = parent.parent()
            self.setCurrentItem(item)
            self.scrollToItem(item)
            return

        if self.forest is None or self._drive_item is None:
            return

        path = Path(path)

        chain = []
        cur = path
        while cur is not None:
            chain.append(cur)
            cur = self.forest.node_parent.get(cur)
        chain.reverse()  # от корня к цели

        item, key = self._drive_item, DRIVE_KEY

        for i, node in enumerate(chain):
            parent = chain[i - 1] if i > 0 else None
            segs = _child_segments(self.forest, parent, node)
            item = self._walk_down(item, key, segs)
            if item is None:
                return
            key = item.data(0, Qt.UserRole)
            if node != path and not item.isExpanded():
                item.setExpanded(True)

        self.setCurrentItem(item)
        self.scrollToItem(item)

    # -------------------------------------------------- действия
    def _on_double_clicked(self, item, column):
        key = item.data(0, Qt.UserRole)
        if key and not key.startswith("::"):
            self.file_opened.emit(key)

    def item_for_path(self, path):
        """Вернуть уже созданный элемент реального пути (или ``None``)."""
        return self._path_to_item.get(str(Path(path)))

    def path_at(self, pos):
        item = self.itemAt(pos)
        if item is None:
            return None
        key = item.data(0, Qt.UserRole)
        if not key or key.startswith("::"):  # драйв и виртуальные папки
            return None
        return Path(key)

    # -------------------------------------------------- сортировка
    def sort_by_files_desc(self):
        self.setSortingEnabled(True)
        self.sortByColumn(1, Qt.DescendingOrder)
# -*- coding: utf-8 -*-
"""Контракт UI-потока для модуля предметов.

Тест работает как детектор: он не чинит код, а собирает все известные
нарушения в одном отчёте — файл, строка, функция и вызов. Пока в отчёте
есть blocker-строки, тест красный.

Правила, на которые опирается проверка:

- ``AGENTS.md`` §4: I/O, резолв, XML/DXML, DDS, граф, предпросмотр, diff
  и патч — вне UI-потока;
- ``docs/Целевая архитектура приложения.md`` 8.1: UI-поток — виджеты,
  ``dispatch`` и короткие операции; worker — I/O и разбор;
- ``docs/Целевая архитектура модулей.md`` 8.1/8.3: UI-поток — только
  виджеты и короткие операции, файловый I/O в UI запрещён.
"""

from __future__ import annotations

import ast
import time
import unittest
from pathlib import Path

from tests.support import ROOT  # noqa: F401  (добавляет src в sys.path)
from tests.qt_support import qapp

from PyQt5.QtGui import QImage

from sdk.features.items import (
    ItemCatalog,
    ItemEntry,
    ItemField,
    ItemSection,
)
from modules.item_browser.item_viewer import (
    ItemViewerWindow,
    build_item_rows,
)

MODULE_ROOT = ROOT / "src" / "modules" / "item_browser"

# Вызовы, которые обязаны выполняться в фоновой задаче. Ключ — хвост
# цепочки атрибутов: ``ctx.documents.read_effective_text`` ->
# ``documents.read_effective_text``.
BLOCKERS = frozenset(
    {
        "documents.read_effective_text",
        "documents.read_effective_bytes",
        "documents.update_resolved_draft",
        "domain.item_entry",
        "domain.build_item_entry",
        "domain.build_item_entry_from_block",
        "domain.build_item_catalog",
        "domain.load_item_icons",
        "domain.read_texture_region",
        "domain.edit_localization_text",
        "domain.plan_item_creation",
        "domain.item_text_edit_path",
        "domain.plan_item_text_edit",
        "domain.parent_fields",
        "services.assemble_resolved",
        "services.color_definitions",
        "services.ltx_declared_sections",
        "services.ltx_section_at_line",
        "services.ltx_section_bounds",
        "services.ltx_edit_section",
    }
)

# Не блокируют сами по себе, но стоят O(числа строк) или строят
# семантический индекс. Их место — тоже фоновая задача.
WARNINGS = frozenset(
    {
        "documents.resolved_draft",
        "documents.resolved_section_at_line",
        "documents.apply_resolved_line_edit",
    }
)

# Известные долги, которые нельзя закрыть без изменения публичного
# контракта. Тест печатает их отдельным списком и не считает blocker'ом.
CONTRACT_GAPS = frozenset()

# Синхронные fallback'и, которые существуют только для минимальных
# тестовых контекстов без ctx.tasks.
TEST_FALLBACKS = frozenset()


def _source_files():
    return sorted(
        path
        for path in MODULE_ROOT.glob("*.py")
        if path.name != "__init__.py"
    )


def _parse(path):
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _parents(tree):
    result = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            result[child] = node
    return result


def _enclosing_function(node, parents):
    current = node
    while current in parents:
        current = parents[current]
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return current
    return None


def _chain(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _matches(chain, target):
    return chain == target or chain.endswith("." + target)


def _worker_function_ids(tree):
    """Функции, переданные первым аргументом в ``ctx.tasks.run``."""
    by_name = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            by_name.setdefault(node.name, []).append(node)

    workers = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        chain = _chain(node.func)
        if not (
            chain == "run"
            or chain.endswith(".tasks.run")
            or chain.endswith("._run_task")
        ):
            continue
        if not node.args:
            continue
        first = node.args[0]
        name = None
        if isinstance(first, ast.Name):
            name = first.id
        elif isinstance(first, ast.Attribute):
            name = first.attr
        for definition in by_name.get(name, ()):
            workers.add(id(definition))
    return workers


def _diagnose_module():
    blockers = []
    warnings = []
    for path in _source_files():
        tree = _parse(path)
        parents = _parents(tree)
        workers = _worker_function_ids(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            chain = _chain(node.func)
            level = None
            target = None
            for candidate in BLOCKERS:
                if _matches(chain, candidate):
                    level = "blocker"
                    target = candidate
                    break
            if level is None:
                for candidate in WARNINGS:
                    if _matches(chain, candidate):
                        level = "warning"
                        target = candidate
                        break
            if level is None:
                continue

            function = _enclosing_function(node, parents)
            if function is not None and id(function) in workers:
                # Это тело задачи: тяжёлый вызов здесь разрешён.
                continue
            function_name = (
                function.name if function is not None else "<module>"
            )
            if target in CONTRACT_GAPS:
                level = "contract"
            elif function_name in TEST_FALLBACKS:
                level = "test-fallback"
            record = (
                path.name,
                int(node.lineno),
                function_name,
                chain,
                level,
            )
            if level == "blocker":
                blockers.append(record)
            else:
                warnings.append(record)

    blockers.sort(key=lambda item: (item[0], item[1]))
    warnings.sort(key=lambda item: (item[0], item[1]))
    return blockers, warnings


def _format_report(blockers, warnings):
    lines = []
    if blockers:
        lines.append("UI-поток: тяжёлые вызовы вне фоновой задачи:")
        for name, line, function, chain, _level in blockers:
            lines.append(
                "  %s:%d %s -> %s" % (name, line, function, chain)
            )
    if warnings:
        lines.append("UI-поток: остальные вызовы для отдельного решения:")
        for name, line, function, chain, level in warnings:
            lines.append(
                "  [%s] %s:%d %s -> %s"
                % (level, name, line, function, chain)
            )
    return "\n".join(lines)


class HeavyPortsInUiTest(unittest.TestCase):
    def test_module_does_not_call_heavy_ports_from_ui(self):
        blockers, warnings = _diagnose_module()
        report = _format_report(blockers, warnings)
        if report:
            print(report)
        self.assertEqual(
            blockers,
            [],
            "Тяжёлые операции должны уйти в ctx.tasks.run.\n" + report,
        )


def _item(index):
    return ItemEntry(
        section="item_%05d" % index,
        fields=(
            ItemField("kind", "i_food"),
            ItemField("inv_name", "st_name_%d" % index),
            ItemField("description", "st_desc_%d" % index),
            ItemField("cost", "100"),
            ItemField("inv_weight", "1.2"),
            ItemField("icons_texture", r"ui\ui_icon_equipment"),
            ItemField("inv_grid_x", str(index % 20)),
            ItemField("inv_grid_y", str(index // 20)),
            ItemField("inv_grid_width", "1"),
            ItemField("inv_grid_height", "1"),
        ),
        icon_texture=r"ui\ui_icon_equipment",
        name_text="Name %d" % index,
        description_text="Desc %d" % index,
    )


SET_CATALOG_BUDGET_MS = 50.0
INTERACTION_BUDGET_MS = 16.0


class TimingReport:
    """Список операций, которые вышли за желаемый бюджет.

    Бюджет — стремление, а не закон. Тест не падает из-за секундомера:
    он печатает список, по которому потом принимается отдельное решение.
    """

    def __init__(self):
        self.records = []

    def measure(self, name, callback, budget_ms):
        started = time.perf_counter()
        callback()
        elapsed = (time.perf_counter() - started) * 1000.0
        self.records.append((name, elapsed, budget_ms))
        return elapsed

    def over_budget(self):
        return [
            record
            for record in self.records
            if record[1] > record[2]
        ]

    def format(self, title):
        lines = [title]
        for name, elapsed, budget in self.records:
            marker = "SLOW" if elapsed > budget else "ok"
            lines.append(
                "  %-28s %8.1f ms  (budget %.1f, %s)"
                % (name, elapsed, budget, marker)
            )
        slow = self.over_budget()
        if slow:
            lines.append("  Итого сверх бюджета: %d" % len(slow))
        else:
            lines.append("  Всё в пределах желаемого бюджета")
        return "\n".join(lines)


class UiThreadBudgetTest(unittest.TestCase):
    """Измеряет UI-операции и печатает список медленных.

    Пороговые значения — ориентир из AGENTS/архитектуры, а не жёсткий
    gate: тест всегда зелёный, пока список не пуст, но и не красный.
    """

    @classmethod
    def setUpClass(cls):
        cls.app = qapp()

    def setUp(self):
        self.count = 10000
        self.items = tuple(_item(index) for index in range(self.count))
        self.catalog = ItemCatalog(
            items=self.items,
            sections=tuple(
                ItemSection(item.section) for item in self.items
            ),
        )
        image = QImage(50, 50, QImage.Format_RGBA8888)
        image.fill(0xFF0000FF)
        self.images = {item.section: image for item in self.items}
        # Строки собирает фоновая задача; в тесте имитируем этот шаг
        # вне UI-замера, как в production.
        self.rows = build_item_rows(self.items)
        self.window = ItemViewerWindow()
        self.window.resize(1200, 800)
        self.addCleanup(self.window.close)

    def test_collect_ui_thread_timings(self):
        report = TimingReport()

        report.measure(
            "set_catalog(%d)" % self.count,
            lambda: self.window.set_catalog(
                self.catalog,
                self.images,
                self.rows,
            ),
            SET_CATALOG_BUDGET_MS,
        )
        report.measure(
            "show+processEvents",
            self._show,
            SET_CATALOG_BUDGET_MS,
        )
        report.measure(
            "filter needle",
            self._filter,
            SET_CATALOG_BUDGET_MS,
        )
        report.measure(
            "refresh_theme",
            self.window.refresh_theme,
            INTERACTION_BUDGET_MS,
        )
        report.measure(
            "preview rename",
            self._preview_rename,
            INTERACTION_BUDGET_MS,
        )

        worst_name = ""
        worst = 0.0
        for index in range(100):
            started = time.perf_counter()
            self.window.card.set_section(
                self.items[index].section,
                self.items[index],
            )
            elapsed = (time.perf_counter() - started) * 1000.0
            if elapsed > worst:
                worst = elapsed
                worst_name = self.items[index].section
        report.records.append(
            (
                "selection (worst of 100)",
                worst,
                INTERACTION_BUDGET_MS,
            )
        )
        if worst:
            print(
                "Худшее переключение: %s — %.1f ms"
                % (worst_name, worst)
            )

        text = report.format("UI-поток: замеры на 10 000 предметов")
        print(text)
        path = ROOT / "generated" / "ui-thread-budget.txt"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text + "\n", encoding="utf-8")
            print("Отчёт: %s" % path)
        except OSError:
            pass
        # Это отчёт, а не приговор: тест зелёный при любом времени.
        self.assertTrue(report.records)

    def _show(self):
        self.window.show()
        self.app.processEvents()

    def _filter(self):
        self.window.filter_edit.setText("item_00")
        self.window._filter_timer.stop()
        self.window._apply_filter_now()
        self.app.processEvents()

    def _preview_rename(self):
        card = self.window.card
        card._can_edit = lambda: True
        card._on_text_edit = (
            lambda section, field, value: True
        )
        card.name_label.setText("Renamed item")
        card._apply_name_text()
        card._schedule_after_field_change()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()

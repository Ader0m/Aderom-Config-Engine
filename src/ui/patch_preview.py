# -*- coding: utf-8 -*-
"""Окно предпросмотра патча.

Окно живёт столько же, сколько платформа: закрытие пользователем только
скрывает его, а повторное открытие не пересобирает данные. Слева показана
VFS-проекция только тех файлов, которые попали в патч; справа — их
итоговый текст в read-only QScintilla; снизу — отдельный лог патча.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QBrush, QColor, QKeySequence
from PyQt5.QtWidgets import (
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QShortcut,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.patching.models import (
    ProjectPatchPreview,
    ProjectPatchPreviewView,
    patch_display_path,
)
from .diagnostics import DiagnosticsLog
from .editor import CodeEditor
from .file_tree import FileTreeWidget
from .platform.theme import theme_service


def _actual_patch_path(path):
    return Path("gamedata") / Path(path)


@dataclass
class _PatchFileEntry:
    """Один итоговый файл патч-мода и элементы, которые его создают."""

    path: Path
    item_indices: list = field(default_factory=list)
    files: list = field(default_factory=list)


class ProjectPreviewDialog(QMainWindow):
    """Предпросмотр всех патчей проекта."""

    def __init__(
        self,
        preview: ProjectPatchPreview,
        parent=None,
        on_write: Optional[Callable] = None,
        on_rollback: Optional[Callable] = None,
        on_cancel: Optional[Callable] = None,
        # Fail-safe: запись разрешается только явным write_enabled=True.
        write_enabled: bool = False,
        log_lines=None,
        view=None,
        risk_provider=None,
        paths=None,
    ):
        super().__init__(parent)
        if paths is None:
            raise ValueError("ProjectPreviewDialog требует ctx.paths")
        self.paths = paths
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.preview = preview
        self._view = view if view is not None else preview.view
        self._on_write = on_write
        self._on_rollback = on_rollback
        self._on_cancel = on_cancel
        self._write_enabled = bool(write_enabled)
        self._writing = False
        self._cancel_requested = False
        self._allow_close = False
        self._stale = False
        self._stale_reason = ""
        # Провайдер опасных изменений — app-функция; окно только
        # показывает готовые ключи и не считает доменный diff.
        self._risk_provider = risk_provider
        self._risks = ()
        self._write_risks = ()

        self._items = list(preview.items)
        self._path_entries = {}
        self._selected_path = None
        self._planner_log_lines = []
        self._file_log_lines = []

        self.setWindowTitle(
            "Предпросмотр патча — %s" % self._view.project_name
        )
        self.resize(1400, 900)

        central = QWidget()
        central.setObjectName("patchPreviewCentral")
        central.setStyleSheet(
            "#patchPreviewCentral { background-color: %s; }"
            % theme_service().palette.bg_main
        )
        layout = QVBoxLayout(central)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)

        self._header = QLabel()
        layout.addWidget(self._header)

        self.stale_label = QLabel()
        self.stale_label.setWordWrap(True)
        self.stale_label.setProperty("role", "accent")
        self.stale_label.setVisible(False)
        layout.addWidget(self.stale_label)

        if not self._write_enabled:
            status = QLabel(
                "Запись патчей отключена: доступен только предпросмотр."
            )
            status.setWordWrap(True)
            layout.addWidget(status)

        self._top_splitter = QSplitter(Qt.Horizontal)

        self.tree = FileTreeWidget()
        self.tree.setMinimumWidth(320)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(
            self._tree_context_menu
        )
        self.tree.currentItemChanged.connect(self._on_tree_current_changed)
        self._top_splitter.addWidget(self.tree)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(4)

        self.file_info = QLabel("Выберите файл патча")
        self.file_info.setWordWrap(True)
        self.file_info.setProperty("role", "muted")
        right_layout.addWidget(self.file_info)

        self.code = CodeEditor()
        self.code.setMinimumHeight(320)
        right_layout.addWidget(self.code, 1)

        self._top_splitter.addWidget(right)
        self._top_splitter.setStretchFactor(0, 0)
        self._top_splitter.setStretchFactor(1, 1)
        self._top_splitter.setSizes([380, 1020])

        layout.addWidget(self._top_splitter, 1)
        self.setCentralWidget(central)

        self.log_view = DiagnosticsLog()
        self.log_dock = QDockWidget("Диагностика", self)
        self.log_dock.setObjectName("patchPreviewLogDock")
        self.log_dock.setWidget(self.log_view)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.log_dock)
        self.resizeDocks([self.log_dock], [170], Qt.Vertical)

        status_bar = self.statusBar()
        status_bar.showMessage("Предпросмотр патча")

        self.write_button = QPushButton("Записать в патч-мод...")
        # Синий фон — базовое отображение основного действия, а не
        # индикатор фокуса/кнопки по умолчанию.
        self.write_button.setProperty("role", "primary")
        self.write_button.setAutoDefault(True)
        self.write_button.setDefault(True)
        self.write_button.clicked.connect(self._write)
        if not self._write_enabled:
            self.write_button.setToolTip(
                "Запись патчей отключена: доступен только предпросмотр."
            )
        status_bar.addPermanentWidget(self.write_button)

        self.cancel_button = QPushButton("Отменить запись")
        self.cancel_button.clicked.connect(self._cancel_write)
        self.cancel_button.setVisible(False)
        status_bar.addPermanentWidget(self.cancel_button)

        self.close_button = QPushButton("Закрыть")
        self.close_button.clicked.connect(self.close)
        status_bar.addPermanentWidget(self.close_button)

        QShortcut(
            QKeySequence("Esc"),
            self,
            activated=self.reject,
        )

        self.set_preview(preview, log_lines=log_lines, view=self._view)

    # -------------------------------------------------- данные
    def set_preview(self, preview, log_lines=None, view=None,
                    risk_provider=None):
        """Заменить содержимое окна, сохранив сам экземпляр окна."""
        self.preview = preview
        self._view = view if view is not None else preview.view
        self._items = list(preview.items)
        if risk_provider is not None:
            self._risk_provider = risk_provider
        self._stale = False
        self._stale_reason = ""
        self.stale_label.clear()
        self.stale_label.setVisible(False)
        self.setWindowTitle(
            "Предпросмотр патча — %s" % self._view.project_name
        )
        self._mode_text, self._xml_mode_text = self._mode_labels(
            self._view
        )
        if log_lines is not None:
            self._planner_log_lines = [str(line) for line in log_lines]
        self._refresh_risks()
        if self._risks:
            self._planner_log_lines.append(
                "Опасные изменения: %d (подтверждаются кнопкой "
                "«Записать в патч-мод»)" % len(self._risks)
            )
            self._planner_log_lines.extend(
                "  - %s" % risk for risk in self._risks
            )
        self._append_item_errors()
        self._rebuild_view()
        self._render_log()
        self._refresh_write_button()

    def set_stale(self, stale=True, reason=""):
        """Пометить предпросмотр устаревшим и запретить запись."""
        self._stale = bool(stale)
        self._stale_reason = str(reason or "") if self._stale else ""
        self.stale_label.setText(self._stale_reason)
        self.stale_label.setVisible(
            self._stale and bool(self._stale_reason)
        )
        if self._stale:
            self.statusBar().showMessage(
                self._stale_reason or "Предпросмотр устарел"
            )
        self._refresh_write_button()

    def _append_item_errors(self):
        for item in self._view.items:
            if item.error:
                self._planner_log_lines.append(
                    "Патч: %s — %s" % (item.title, item.error)
                )
                continue
            if item.verification_ok is False:
                self._planner_log_lines.append(
                    "Патч: %s — проверка не пройдена" % item.title
                )

    def _current_preview(self):
        """Предпросмотр с текущими исключениями файлов."""
        return replace(self.preview, items=self._selector_items())

    def _refresh_risks(self):
        """Пересчитать готовые ключи опасных изменений через app."""
        if self._risk_provider is None:
            self._risks = ()
        else:
            try:
                self._risks = tuple(
                    self._risk_provider(self._current_preview()) or ()
                )
            except Exception:
                self._risks = ()

    def confirmed_risks(self):
        """Опасные изменения, показанные в момент нажатия «Записать»."""
        return tuple(self._write_risks or ())

    @staticmethod
    def _mode_labels(view: ProjectPatchPreviewView):
        mode = {
            "root": "Root",
            "on_file": "On-file",
            "override": "Override",
        }.get(view.save_mode, view.save_mode)
        xml_mode = {
            "dxml_lua": "DXML-Lua",
            "xml": "XML",
            "xml_override": "Override",
        }.get(
            view.xml_patch_mode,
            view.xml_patch_mode,
        )
        return mode, xml_mode

    def _collect_file_entries(self):
        entries = {}

        def add(path, item_index, patch_file=None):
            display = patch_display_path(path)
            key = self._path_key(display)
            entry = entries.get(key)
            if entry is None:
                entry = _PatchFileEntry(path=display)
                entries[key] = entry
            if item_index not in entry.item_indices:
                entry.item_indices.append(item_index)
            if patch_file is not None and patch_file not in entry.files:
                entry.files.append(patch_file)

        for index, item in enumerate(self._view.items):
            if item.patch_files:
                for patch_file in item.patch_files:
                    add(
                        patch_file.relative_path,
                        index,
                        patch_file,
                    )
                continue

            for path in item.patch_paths:
                add(path, index)

        return entries

    def _rebuild_view(self, keep_path=None):
        if keep_path is None:
            keep_path = self._selected_path
            current = self._item_path(self.tree.currentItem())
            if current is not None:
                keep_path = current

        self._path_entries = self._collect_file_entries()
        self.tree.load_projection(self._view.tree_projection)

        self._update_header()

        if not self._path_entries:
            self._selected_path = None
            self._file_log_lines = []
            self.file_info.setText("Патч не создаёт файлов")
            self.code.show_text(
                "В предпросмотре нет файлов, которые попадут в патч-мод.",
                "Патч",
                readonly=True,
                syntax=False,
            )
            self._render_log()
            return

        target = keep_path
        if (
            target is None
            or self._path_key(target) not in self._path_entries
        ):
            target = next(iter(self._path_entries.values())).path
        self.tree.reveal_path(Path(target))
        self.tree.expandAll()
        self._apply_tree_styles()
        item = self.tree.currentItem()
        path = self._item_path(item)
        if path is None:
            path = Path(target)
            self.tree.reveal_path(path)
        self._show_patch_path(Path(path))

    def _apply_tree_styles(self):
        disabled = QBrush(
            QColor(theme_service().palette.text_disabled)
        )
        error = QBrush(QColor(theme_service().palette.accent_red))
        normal = QBrush()

        for entry in self._path_entries.values():
            item = self.tree.item_for_path(entry.path)
            if item is None:
                continue
            items = self._entries_for_item(entry)
            details = []
            for preview_item in items:
                details.extend(self._item_detail_lines(preview_item))
            item.setToolTip(0, "\n".join(details))
            if items and all(preview_item.excluded for preview_item in items):
                item.setForeground(0, disabled)
            elif any(not preview_item.ok for preview_item in items):
                item.setForeground(0, error)
            else:
                item.setForeground(0, normal)

    def patch_paths(self):
        return tuple(entry.path for entry in self._path_entries.values())

    def _path_key(self, path):
        return self.paths.key(path)

    def select_patch_path(self, path):
        path = Path(path)
        if self._path_key(path) not in self._path_entries:
            return False
        self.tree.reveal_path(path)
        self._show_patch_path(path)
        return True

    @staticmethod
    def _item_path(item):
        if item is None:
            return None
        key = item.data(0, Qt.UserRole)
        if not key or str(key).startswith("::"):
            return None
        return Path(key)

    def _entries_for_item(self, entry):
        return [
            self._view.items[index]
            for index in entry.item_indices
            if 0 <= index < len(self._view.items)
        ]

    # -------------------------------------------------- отображение
    def _on_tree_current_changed(self, current, _previous):
        path = self._item_path(current)
        if path is None:
            return
        self._show_patch_path(path)

    def _show_patch_path(self, path):
        entry = self._path_entries.get(self._path_key(path))
        if entry is None:
            return
        self._selected_path = entry.path
        items = self._entries_for_item(entry)
        if not items:
            return

        primary = items[0]
        status = self._entry_status(items)
        details = []
        for item in items:
            details.extend(self._item_detail_lines(item))
        tooltip = "\n".join(details)
        self.file_info.setText(
            "Файл: %s   •   Статус: %s"
            % (_actual_patch_path(entry.path), status)
        )
        self.file_info.setToolTip(tooltip)
        self.statusBar().showMessage(
            "Файл: %s   •   Статус: %s"
            % (_actual_patch_path(entry.path), status)
        )

        self._file_log_lines = [
            "",
            "Лог файла: %s" % _actual_patch_path(entry.path),
            "Статус: %s" % status,
        ] + details
        self._render_log()

        text, label = self._entry_text(entry, primary)
        self.code.show_text(
            text,
            label,
            readonly=True,
            source_path=entry.path,
            change_ranges=self._entry_change_ranges(entry, primary),
        )
        self.code.setToolTip(tooltip)

    @staticmethod
    def _entry_change_ranges(entry, primary):
        """Готовые диапазоны изменений из app для показанного файла."""
        for patch_file in entry.files:
            if patch_file.text:
                return patch_file.change_ranges
        return primary.fallback_change_ranges

    def _entry_status(self, items):
        if all(item.excluded for item in items):
            return "исключён"
        if any(not item.ok for item in items):
            return "ОШИБКА"
        return "OK"

    @staticmethod
    def _entry_text(entry, primary):
        label = "Патч: %s" % _actual_patch_path(entry.path)
        for patch_file in entry.files:
            if patch_file.text:
                return str(patch_file.text), label
            if patch_file.data is not None:
                return (
                    "Двоичный файл: %d байт" % len(patch_file.data),
                    label,
                )

        return str(primary.fallback_text), label

    def _item_detail_lines(self, item):
        lines = [
            "Файл: %s" % item.source_path,
            "Режим: %s"
            % {
                "resolved": "resolved",
                "root": "Root",
                "script": "скрипт",
                "info": "информация",
                "new_file": "новый файл",
                "asset": "двоичный ресурс",
            }.get(item.kind, "исходный файл"),
            "Изменений: %d" % item.changes_count,
        ]
        if item.excluded:
            lines.append(
                "Файл исключён из патча: в патч-мод не попадёт. "
                "Правки проекта и сам файл не затрагиваются."
            )
        if item.notes:
            lines.append("Изменённые строки и победители:")
            lines.extend("  " + note for note in item.notes)
        if item.has_plan:
            target = item.target_root
            lines.append("Корень: %s" % (target or "не определён"))
            patch_rel = item.patch_file_rel
            lines.append(
                "Патч-файл: %s"
                % (
                    Path("gamedata")
                    / item.patch_target_dir
                    / (patch_rel or "не определён")
                    if patch_rel is not None
                    else "не определён"
                )
            )
            for issue in item.plan_errors:
                lines.append("Ошибка: %s" % issue)
            for issue in item.plan_warnings:
                lines.append("Предупреждение: %s" % issue)
        if item.verification_ok is not None:
            lines.append(
                "Проверка: %s"
                % ("успешно" if item.verification_ok else "ошибка")
            )
            important = {
                "full_diff",
                "source",
                "dltx_artifacts",
                "parents",
                "roundtrip",
            }
            for check in item.verification_checks:
                if check.ok and check.name not in important:
                    continue
                lines.append(
                    "  %s: %s"
                    % ("OK" if check.ok else "ОШИБКА", check.name)
                )
                if check.detail:
                    lines.append("    " + str(check.detail))
            for issue in item.verification_errors:
                lines.append("  %s" % issue)
        if item.roundtrip_ok is not None:
            lines.append(
                "Полная проверка root: %s"
                % ("успешно" if item.roundtrip_ok else "ошибка")
            )
            for check in item.roundtrip_checks:
                if check.ok and check.name not in {
                    "full_diff",
                    "source",
                    "dltx_artifacts",
                    "parents",
                    "roundtrip",
                }:
                    continue
                lines.append(
                    "  %s: %s"
                    % ("OK" if check.ok else "ОШИБКА", check.name)
                )
                if check.detail:
                    lines.append("    " + str(check.detail))
            for issue in item.roundtrip_errors:
                lines.append("  %s" % issue)
        if item.error:
            lines.append("Ошибка подготовки: %s" % item.error)
        return lines

    # -------------------------------------------------- лог
    def append_log(self, message):
        text = str(message)
        self._planner_log_lines.append(text)
        self.log_view.append_message(text)

    def set_log_lines(self, lines):
        self._planner_log_lines = [str(line) for line in lines or ()]
        self._file_log_lines = []
        self._render_log()

    def _render_log(self):
        """Показать общий лог патча, затем лог выбранного файла."""
        self.log_view.set_lines(
            list(self._planner_log_lines) + list(self._file_log_lines)
        )

    # -------------------------------------------------- заголовок/запись
    def _selector_items(self):
        return tuple(self._items)

    def _update_header(self):
        items = self._view.items
        included = [item for item in items if not item.excluded]
        ok_included = [
            item for item in included if item.is_patch and item.ok
        ]
        excluded = sum(1 for item in items if item.excluded)
        text = (
            "Проект: %s. DLTX: %s. DXML: %s. Файлов к патчу: %d. "
            "Успешно: %d."
            % (
                self._view.project_name,
                self._mode_text,
                self._xml_mode_text,
                len(included),
                len(ok_included),
            )
        )
        if excluded:
            text += " Исключено: %d." % excluded
        self._header.setText(text)

    def _has_verified_items(self):
        return any(
            item.is_patch and item.ok and not item.excluded
            for item in self._view.items
        )

    def _refresh_write_button(self):
        has_ok = self._has_verified_items()
        self.write_button.setEnabled(
            self._write_enabled
            and has_ok
            and self._on_write is not None
            and not self._writing
            and not self._stale
        )
        if not self._write_enabled:
            self.write_button.setToolTip(
                "Запись патчей отключена: доступен только предпросмотр."
            )
        elif self._stale:
            self.write_button.setToolTip(
                self._stale_reason or "Предпросмотр устарел."
            )
        elif not has_ok:
            self.write_button.setToolTip(
                "Нет проверенных файлов для записи."
            )
        else:
            self.write_button.setToolTip("")

    # -------------------------------------------------- контекст файла
    def _tree_context_menu(self, pos):
        entry_item = self.tree.itemAt(pos)
        path = self._item_path(entry_item)
        if path is None:
            return
        entry = self._path_entries.get(self._path_key(path))
        if entry is None:
            return
        items = self._entries_for_item(entry)
        if not items:
            return
        rollback_item = next(
            (
                item
                for item in items
                if item.can_rollback and self._on_rollback is not None
            ),
            None,
        )
        can_toggle = all(item.is_patch for item in items)
        if rollback_item is None and not can_toggle:
            return

        self.tree.setCurrentItem(entry_item)

        menu = QMenu(self.tree)
        if rollback_item is not None:
            rollback = menu.addAction("Откатить изменения")
            rollback.triggered.connect(
                lambda _checked=False, item=entry_item: (
                    self._rollback_entry(item)
                )
            )
            if can_toggle:
                menu.addSeparator()
        if can_toggle:
            if all(item.excluded for item in items):
                action = menu.addAction("Включить файл в патч")
            else:
                action = menu.addAction("Не включать файл в патч")
            action.triggered.connect(
                lambda _checked=False, item=entry_item: (
                    self._toggle_excluded(item)
                )
            )
        menu.exec_(self.tree.viewport().mapToGlobal(pos))

    def _toggle_excluded(self, entry_item):
        path = self._item_path(entry_item)
        entry = (
            self._path_entries.get(self._path_key(path))
            if path
            else None
        )
        if entry is None:
            return
        items = self._entries_for_item(entry)
        if not items or not all(item.is_patch for item in items):
            return

        excluded = not all(item.excluded for item in items)
        for index in list(entry.item_indices):
            if 0 <= index < len(self._items):
                item = self._items[index]
                if item.is_patch:
                    self._items[index] = replace(
                        item,
                        excluded=excluded,
                    )
        view_items = list(self._view.items)
        for index in entry.item_indices:
            if 0 <= index < len(view_items) and view_items[index].is_patch:
                view_items[index] = replace(
                    view_items[index],
                    excluded=excluded,
                )
        self.preview = replace(
            self.preview,
            items=tuple(self._items),
            view_cache=None,
        )
        self._view = replace(self._view, items=tuple(view_items))
        self._refresh_risks()
        self._rebuild_view(keep_path=entry.path)
        self._refresh_write_button()

    def _rollback_targets(self, item):
        paths = {
            self._path_key(path)
            for path in getattr(item, "rollback_paths", ())
        }
        resolved = {
            str(key)
            for key in getattr(item, "rollback_resolved_ids", ())
        }
        return paths, resolved

    def _rollback_name(self, item) -> str:
        if item.kind == "root":
            return item.title
        name = Path(item.source_path).name
        return name or item.title

    def _rollback_entry(self, entry_item):
        path = self._item_path(entry_item)
        entry = (
            self._path_entries.get(self._path_key(path))
            if path
            else None
        )
        if entry is None:
            return
        items = self._entries_for_item(entry)
        position = next(
            (
                index
                for index, candidate in enumerate(items)
                if candidate.can_rollback
            ),
            None,
        )
        if position is None or self._on_rollback is None:
            return
        item = items[position]
        raw_index = entry.item_indices[position]
        if not (0 <= raw_index < len(self._items)):
            return
        raw_item = self._items[raw_index]

        answer = QMessageBox.question(
            self,
            "Откат изменений",
            "Вы уверены, что хотите потерять все изменения в файле %s?"
            % self._rollback_name(item),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        try:
            ok = bool(self._on_rollback(raw_item))
        except Exception:
            ok = False
        if not ok:
            return

        removed_paths, removed_resolved = self._rollback_targets(item)
        remaining = []
        for candidate in self._items:
            paths, resolved = self._rollback_targets(candidate)
            if paths & removed_paths or resolved & removed_resolved:
                continue
            remaining.append(candidate)
        view_remaining = []
        for candidate in self._view.items:
            paths, resolved = self._rollback_targets(candidate)
            if paths & removed_paths or resolved & removed_resolved:
                continue
            view_remaining.append(candidate)

        self._items = remaining
        self.preview = replace(
            self.preview,
            items=tuple(remaining),
            view_cache=None,
        )
        self._view = replace(
            self._view,
            items=tuple(view_remaining),
        )
        self._refresh_risks()
        self._rebuild_view()
        self._refresh_write_button()

    # -------------------------------------------------- запись
    def _write(self):
        if (
            not self._write_enabled
            or self._on_write is None
            or self._writing
            or self._stale
        ):
            return
        if not self._has_verified_items():
            return
        updated = replace(
            self.preview,
            items=self._selector_items(),
        )
        # Нажатие «Записать» — явное подтверждение показанных рисков.
        self._write_risks = tuple(self._risks)
        try:
            started = bool(self._on_write(updated))
        finally:
            self._write_risks = ()
        if started:
            self._writing = True
            self._cancel_requested = False
            self.write_button.setEnabled(False)
            self.close_button.setEnabled(False)
            self.cancel_button.setVisible(True)
            self.cancel_button.setEnabled(True)
            self.setWindowTitle(
                "Запись патча — %s" % self._view.project_name
            )

    def _cancel_write(self):
        if not self._writing or self._cancel_requested:
            return
        self._cancel_requested = True
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("Отмена запрошена…")
        if self._on_cancel is not None:
            self._on_cancel()

    def finish_write(self, result=None, error=None):
        """Завершить фоновую запись и вернуть диалог в обычное состояние."""
        self._writing = False
        self.cancel_button.setVisible(False)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Отменить запись")
        self.close_button.setEnabled(True)
        self._refresh_write_button()
        if error is not None:
            self.append_log("Патч: запись не выполнена: %s" % error)
            return
        if result is not None:
            self.append_log("Патч: запись завершена: %s" % result.mod_dir)
        self.accept()

    # -------------------------------------------------- жизненный цикл
    def force_close(self):
        """Закрыть окно по-настоящему (завершение приложения)."""
        self._allow_close = True
        self.close()
        self.deleteLater()

    def closeEvent(self, event):
        if self._allow_close:
            super().closeEvent(event)
            return
        event.ignore()
        if not self._writing:
            self.hide()

    def accept(self):
        self.hide()

    def reject(self):
        if self._writing:
            return
        self.hide()

    def refresh_theme(self):
        central = self.centralWidget()
        if central is not None:
            central.setStyleSheet(
                "#patchPreviewCentral { background-color: %s; }"
                % theme_service().palette.bg_main
            )
        self.code.refresh_theme()
        self.log_view.refresh_theme()
        self.tree.refresh_theme()
        self.update()

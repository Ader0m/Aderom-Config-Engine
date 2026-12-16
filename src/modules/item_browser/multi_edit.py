# -*- coding: utf-8 -*-
"""Мультиредактирование полей предметов в основном каталоге.

Модуль владеет только UI-моделью выбора/накопления правок и диалогом.
Запись выполняет платформа через ``ctx.documents.apply_resolved_edits_async``
одной атомарной пакетной операцией.
"""

from __future__ import annotations

from dataclasses import dataclass

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QPalette
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from sdk.features.documents import ResolvedFieldEdit, split_csv


EXCLUDED_FIELDS = frozenset(
    ("inv_name", "inv_name_short", "description")
)
PROTECTED_FIELDS = frozenset(
    (
        "kind",
        "parent_section",
        "inv_grid_x",
        "inv_grid_y",
        "inv_grid_width",
        "inv_grid_height",
    )
)

STATUS_COMMON = "common"
STATUS_MIXED = "mixed"
STATUS_MISSING = "missing"

STATUS_LABELS = {
    STATUS_COMMON: "общее значение",
    STATUS_MIXED: "разные значения",
    STATUS_MISSING: "отсутствует у части",
}

ACTION_SET = "set"
ACTION_ADD_MISSING = "add_missing"
ACTION_DELETE = "delete"
ACTION_LIST_ADD = "list_add"
ACTION_LIST_REMOVE = "list_remove"


def field_key(key) -> str:
    return str(key or "").strip().lower()


def is_protected_field(key) -> bool:
    return field_key(key) in PROTECTED_FIELDS


def is_excluded_field(key) -> bool:
    return field_key(key) in EXCLUDED_FIELDS


def is_editable_field(key) -> bool:
    return not is_protected_field(key) and not is_excluded_field(key)


def summary_text(pending_count: int, item_count: int) -> str:
    return "%d полей × %d предметов" % (
        int(pending_count),
        int(item_count),
    )


class ItemMultiEditSet:
    """Набор выбранных предметов, привязанный к проекту/документу.

    Хранится в ``ItemViewerFeature`` и переживает смену вида/фильтра;
    очищается при смене проекта/resolved-документа.
    """

    def __init__(self):
        self._items = {}
        self._project_id = ""
        self._tab_id = ""
        self._kinds_locked = False
        self._locked_kinds = None

    def bind(self, project_id, tab_id) -> bool:
        project_id = str(project_id or "")
        tab_id = str(tab_id or "")
        if (
            project_id != self._project_id
            or tab_id != self._tab_id
        ):
            self.clear()
            self._project_id = project_id
            self._tab_id = tab_id
            return True
        return False

    def clear(self):
        self._items.clear()
        self._kinds_locked = False
        self._locked_kinds = None

    @property
    def kinds_locked(self) -> bool:
        return bool(self._kinds_locked)

    @property
    def locked_kinds(self):
        return self._locked_kinds

    def lock_kinds(self, kinds):
        """Зафиксировать текущий набор kind (``None`` — все виды)."""
        self._kinds_locked = True
        if kinds is None:
            self._locked_kinds = None
        else:
            self._locked_kinds = frozenset(
                str(kind or "") for kind in kinds
            )

    def unlock_kinds(self):
        self._kinds_locked = False
        self._locked_kinds = None

    def allows_kind(self, kind) -> bool:
        if not self._kinds_locked or self._locked_kinds is None:
            return True
        return str(kind or "") in self._locked_kinds

    def add(self, section) -> bool:
        section = str(section or "").strip()
        if not section:
            return False
        key = section.lower()
        if key in self._items:
            return False
        self._items[key] = section
        return True

    def discard(self, section) -> bool:
        key = str(section or "").strip().lower()
        return self._items.pop(key, None) is not None

    def toggle(self, section) -> bool:
        if self.contains(section):
            self.discard(section)
            return False
        self.add(section)
        return True

    def contains(self, section) -> bool:
        return (
            str(section or "").strip().lower() in self._items
        )

    def count(self) -> int:
        return len(self._items)

    def __len__(self):
        return len(self._items)

    def sections(self):
        return tuple(
            sorted(
                self._items.values(),
                key=lambda value: value.lower(),
            )
        )

    def prune(self, available_sections):
        available = {
            str(section or "").strip().lower()
            for section in (available_sections or ())
        }
        removed = []
        for key in list(self._items):
            if key not in available:
                removed.append(self._items.pop(key))
        return tuple(removed)


@dataclass(frozen=True)
class MultiEditFieldStatus:
    """Сводка одного поля по выбранным предметам."""

    key: str
    status: str
    present_count: int
    missing_count: int
    total_count: int
    distribution: tuple = ()
    deletable_count: int = 0
    is_protected: bool = False
    is_list: bool = False

    @property
    def common_value(self) -> str:
        if self.status == STATUS_COMMON and self.distribution:
            return self.distribution[0][0]
        return ""

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def display_values(self) -> str:
        if not self.distribution:
            return "—"
        parts = []
        for value, count in self.distribution:
            shown = value if value != "" else "(пусто)"
            parts.append(
                shown if len(self.distribution) == 1
                else "%s × %d" % (shown, count)
            )
        text = "; ".join(parts)
        if self.missing_count:
            text = "%s; отсутствует: %d" % (text, self.missing_count)
        return text


def _entry_field(entry, lower_key):
    for field in tuple(getattr(entry, "fields", ()) or ()):
        if field_key(field.key) == lower_key:
            return field
    return None


def build_field_statuses(entries) -> tuple:
    """Построить статусы common/mixed/missing по эффективным полям."""
    entries = list(entries or ())
    total = len(entries)
    order = []
    acc = {}
    for entry in entries:
        seen = set()
        for field in tuple(getattr(entry, "fields", ()) or ()):
            key = str(getattr(field, "key", "") or "").strip()
            lower = key.lower()
            if not lower or lower in EXCLUDED_FIELDS:
                continue
            if lower in seen:
                continue
            seen.add(lower)
            record = acc.get(lower)
            if record is None:
                record = {
                    "key": key,
                    "counts": {},
                    "present": 0,
                    "deletable": 0,
                }
                acc[lower] = record
                order.append(lower)
            record["present"] += 1
            record["deletable"] += 1
            value = getattr(field, "value", "")
            value = "" if value is None else str(value)
            counts = record["counts"]
            counts[value] = counts.get(value, 0) + 1

    result = []
    for lower in order:
        record = acc[lower]
        present = int(record["present"])
        missing = max(0, total - present)
        counts = dict(record["counts"])
        distribution = tuple(
            sorted(
                counts.items(),
                key=lambda item: (-item[1], item[0].lower()),
            )
        )
        if missing:
            status = STATUS_MISSING
        elif len(counts) == 1:
            status = STATUS_COMMON
        else:
            status = STATUS_MIXED
        is_list = any(
            ("," in value) or (";" in value)
            for value in counts
        )
        result.append(
            MultiEditFieldStatus(
                key=record["key"],
                status=status,
                present_count=present,
                missing_count=missing,
                total_count=total,
                distribution=distribution,
                deletable_count=int(record["deletable"]),
                is_protected=is_protected_field(record["key"]),
                is_list=is_list,
            )
        )
    return tuple(result)


def _normalize_list_text(value) -> str:
    """Заменить точки с запятой вне кавычек на запятые."""
    text = str(value or "")
    if ";" not in text:
        return text
    out = []
    inside = False
    for char in text:
        if char == '"':
            inside = not inside
            out.append(char)
        elif char == ";" and not inside:
            out.append(",")
        else:
            out.append(char)
    return "".join(out)


def split_list_value(value):
    """Разделить значение списка по запятым/точкам с запятой."""
    text = _normalize_list_text(value)
    parts = split_csv(text)
    return tuple(part.strip() for part in parts if part.strip())


def join_list_value(parts) -> str:
    return ", ".join(
        str(part).strip()
        for part in parts
        if str(part).strip()
    )


@dataclass(frozen=True)
class MultiEditPending:
    """Накопленная правка одного поля до нажатия «Применить»."""

    key: str
    action: str
    value: str = ""

    @property
    def label(self) -> str:
        if self.action == ACTION_SET:
            return "Заменить → %s" % self.value
        if self.action == ACTION_ADD_MISSING:
            return "Добавить отсутствующим = %s" % self.value
        if self.action == ACTION_DELETE:
            return "Удалить поле"
        if self.action == ACTION_LIST_ADD:
            return "Добавить элемент «%s»" % self.value
        if self.action == ACTION_LIST_REMOVE:
            return "Убрать элемент «%s»" % self.value
        return self.action


def build_batch_edits(entries, pending_edits):
    """Преобразовать накопленные операции в пакет ``ResolvedFieldEdit``.

    Возвращает кортеж уникальных правок ``(section, field)``. Операции
    над защищёнными/исключёнными полями запрещены и поднимают
    ``ValueError``.
    """
    entries = list(entries or ())
    latest = {}
    for pending in tuple(pending_edits or ()):
        lower = field_key(pending.key)
        if not lower:
            raise ValueError("Не задано имя поля")
        latest[lower] = pending
    result = []
    seen = set()
    for pending in latest.values():
        key = str(pending.key or "").strip()
        lower = field_key(key)
        if not lower:
            raise ValueError("Не задано имя поля")
        if is_excluded_field(lower):
            raise ValueError(
                "Поле %s исключено из мультиредактирования" % key
            )
        if is_protected_field(lower):
            raise ValueError(
                "Поле %s защищено от редактирования" % key
            )
        action = str(pending.action or "").lower()
        if action not in (
            ACTION_SET,
            ACTION_ADD_MISSING,
            ACTION_DELETE,
            ACTION_LIST_ADD,
            ACTION_LIST_REMOVE,
        ):
            raise ValueError("Неизвестная операция правки: %r" % action)
        element = str(pending.value or "").strip()
        if action in (ACTION_LIST_ADD, ACTION_LIST_REMOVE) and not element:
            raise ValueError("Не указан элемент списка для поля %s" % key)
        for entry in entries:
            section = str(getattr(entry, "section", "") or "")
            if not section:
                continue
            target = (section.lower(), lower)
            if target in seen:
                continue
            field = _entry_field(entry, lower)
            if action == ACTION_SET:
                if field is None:
                    continue
                new_value = str(pending.value or "")
                if str(field.value if field.value is not None else "") == new_value:
                    continue
                result.append(
                    ResolvedFieldEdit(section, key, "set", new_value)
                )
                seen.add(target)
            elif action == ACTION_ADD_MISSING:
                if field is not None:
                    continue
                result.append(
                    ResolvedFieldEdit(
                        section,
                        key,
                        "set",
                        str(pending.value or ""),
                    )
                )
                seen.add(target)
            elif action == ACTION_DELETE:
                if field is None:
                    continue
                result.append(
                    ResolvedFieldEdit(section, key, "delete", "")
                )
                seen.add(target)
            elif action == ACTION_LIST_ADD:
                if field is None:
                    continue
                current = str(field.value or "")
                parts = list(split_list_value(current))
                if element in parts:
                    continue
                parts.append(element)
                new_value = join_list_value(parts)
                if new_value == current:
                    continue
                result.append(
                    ResolvedFieldEdit(section, key, "set", new_value)
                )
                seen.add(target)
            elif action == ACTION_LIST_REMOVE:
                if field is None:
                    continue
                current = str(field.value or "")
                parts = list(split_list_value(current))
                remaining = [
                    part for part in parts if part.strip() != element
                ]
                if len(remaining) == len(parts):
                    continue
                if remaining:
                    result.append(
                        ResolvedFieldEdit(
                            section,
                            key,
                            "set",
                            join_list_value(remaining),
                        )
                    )
                else:
                    result.append(
                        ResolvedFieldEdit(section, key, "delete", "")
                    )
                seen.add(target)
    return tuple(result)


class ItemMultiEditDialog(QDialog):
    """Окно мультиредактирования полей выбранных предметов."""

    def __init__(
        self,
        entries=(),
        theme_color=None,
        on_apply=None,
        on_cancel_apply=None,
        parent=None,
    ):
        super().__init__(parent)
        self._theme_color = theme_color or (
            lambda name, fallback=None: fallback or ""
        )
        self._on_apply = on_apply
        self._on_cancel_apply = on_cancel_apply
        self._entries = sorted(
            list(entries or ()),
            key=lambda entry: str(entry.section or "").lower(),
        )
        self._statuses = []
        self._status_by_key = {}
        self._row_by_key = {}
        self._pending = {}
        self._current_key = ""
        self._busy = False

        self.setObjectName("itemMultiEditDialog")
        self.setWindowTitle("Мультиредактирование предметов")
        _configure_dialog_window(self)
        self.resize(1080, 700)
        self._apply_dialog_theme()
        self._build_ui()
        self.set_entries(self._entries)

    # -------------------------------------------------- тема
    def _apply_dialog_theme(self):
        palette = self.palette()
        background = palette.color(QPalette.Window).name()
        foreground = palette.color(QPalette.WindowText).name()
        muted = palette.color(QPalette.Mid).name()
        border = palette.color(QPalette.Mid).name()
        selection = palette.color(QPalette.Highlight).name()
        accent = self._theme_color("accent_amber") or ""

        def color(name, fallback):
            value = self._theme_color(name)
            return value or fallback

        background = color("bg_main", background)
        foreground = color("text", foreground)
        muted = color("text_muted", muted)
        border = color("border", border)
        selection = color("selection", selection)
        self._colors = {
            "background": background,
            "foreground": foreground,
            "muted": muted,
            "border": border,
            "selection": selection,
            "accent": accent or selection,
        }
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setStyleSheet(
            "QDialog#itemMultiEditDialog { background-color: %s; }"
            "QLabel { color: %s; background: transparent; }"
            "QLineEdit, QListWidget, QTableWidget, QProgressBar {"
            " background-color: %s; color: %s;"
            " border: 1px solid %s;"
            "}"
            "QTableWidget { gridline-color: %s; }"
            "QPushButton {"
            " background-color: %s; color: %s;"
            " border: 1px solid %s; padding: 4px 10px;"
            "}"
            "QPushButton:disabled { color: %s; border-color: %s; }"
            "QPushButton:hover:!disabled { border-color: %s; }"
            % (
                background,
                foreground,
                background,
                foreground,
                border,
                border,
                background,
                foreground,
                border,
                muted,
                border,
                self._colors["accent"],
            )
        )
        accent_button = (
            "QPushButton {"
            " background-color: %s; color: %s;"
            " border: 1px solid %s; font-weight: 600;"
            " padding: 6px 14px;"
            "}"
            "QPushButton:hover { border-color: %s; }"
            "QPushButton:disabled {"
            " background-color: %s; color: %s; border-color: %s;"
            "}"
            % (
                self._colors["accent"],
                background,
                self._colors["accent"],
                foreground,
                background,
                muted,
                border,
            )
        )
        self._accent_button_style = accent_button

    # -------------------------------------------------- UI
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        self.info_label = QLabel("")
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)

        splitter = QSplitter(Qt.Horizontal)
        self.sections_list = QListWidget()
        self.sections_list.setSelectionMode(QAbstractItemView.NoSelection)
        for entry in self._entries:
            self.sections_list.addItem(
                "[%s]" % str(entry.section or "")
            )
        splitter.addWidget(self.sections_list)

        right = QFrame()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Фильтр полей:"))
        self.field_filter_edit = QLineEdit()
        self.field_filter_edit.setPlaceholderText(
            "имя поля…"
        )
        self.field_filter_edit.setClearButtonEnabled(True)
        self.field_filter_edit.textChanged.connect(
            self._apply_field_filter
        )
        filter_row.addWidget(self.field_filter_edit, 1)
        right_layout.addLayout(filter_row)

        self.fields_table = QTableWidget(0, 4)
        self.fields_table.setHorizontalHeaderLabels(
            ["Поле", "Статус", "Значения", "Правка"]
        )
        self.fields_table.verticalHeader().setVisible(False)
        self.fields_table.setSelectionBehavior(
            QAbstractItemView.SelectRows
        )
        self.fields_table.setSelectionMode(
            QAbstractItemView.SingleSelection
        )
        self.fields_table.setEditTriggers(
            QAbstractItemView.NoEditTriggers
        )
        self.fields_table.setAlternatingRowColors(True)
        header = self.fields_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        self.fields_table.itemSelectionChanged.connect(
            self._on_field_selected
        )
        right_layout.addWidget(self.fields_table, 1)

        editor = QFrame()
        editor_layout = QVBoxLayout(editor)
        editor_layout.setContentsMargins(6, 6, 6, 6)
        editor_layout.setSpacing(4)
        self.selected_field_label = QLabel("Поле не выбрано")
        editor_layout.addWidget(self.selected_field_label)

        value_row = QHBoxLayout()
        value_row.addWidget(QLabel("Значение:"))
        self.value_edit = QLineEdit()
        self.value_edit.setPlaceholderText(
            "Новое значение поля"
        )
        value_row.addWidget(self.value_edit, 1)
        self.replace_btn = QPushButton("Заменить значение")
        self.replace_btn.clicked.connect(self._stage_replace)
        value_row.addWidget(self.replace_btn)
        self.add_missing_btn = QPushButton("Добавить отсутствующим")
        self.add_missing_btn.clicked.connect(self._stage_add_missing)
        value_row.addWidget(self.add_missing_btn)
        self.delete_btn = QPushButton("Удалить поле")
        self.delete_btn.clicked.connect(self._stage_delete)
        value_row.addWidget(self.delete_btn)
        editor_layout.addLayout(value_row)

        list_row = QHBoxLayout()
        list_row.addWidget(QLabel("Элемент списка:"))
        self.list_value_edit = QLineEdit()
        self.list_value_edit.setPlaceholderText(
            "Элемент для спискового значения"
        )
        list_row.addWidget(self.list_value_edit, 1)
        self.list_add_btn = QPushButton("Добавить элемент")
        self.list_add_btn.clicked.connect(self._stage_list_add)
        list_row.addWidget(self.list_add_btn)
        self.list_remove_btn = QPushButton("Убрать элемент")
        self.list_remove_btn.clicked.connect(self._stage_list_remove)
        list_row.addWidget(self.list_remove_btn)
        editor_layout.addLayout(list_row)

        self.hint_label = QLabel(
            "Защищённые поля (kind, parent_section, inv_grid_*) "
            "показаны только для просмотра; названия и описания "
            "исключены."
        )
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet(
            "color: %s;" % self._colors["muted"]
        )
        editor_layout.addWidget(self.hint_label)
        right_layout.addWidget(editor)

        pending_row = QHBoxLayout()
        self.pending_label = QLabel("")
        pending_row.addWidget(self.pending_label, 1)
        self.reset_pending_btn = QPushButton("Сбросить правки")
        self.reset_pending_btn.clicked.connect(self._reset_pending)
        pending_row.addWidget(self.reset_pending_btn)
        right_layout.addLayout(pending_row)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([220, 820])
        layout.addWidget(splitter, 1)

        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        layout.addWidget(self.error_label)

        progress_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_label = QLabel("")
        self.progress_label.setVisible(False)
        progress_row.addWidget(self.progress_bar, 1)
        progress_row.addWidget(self.progress_label)
        layout.addLayout(progress_row)

        buttons = QHBoxLayout()
        self.cancel_apply_btn = QPushButton("Отмена")
        self.cancel_apply_btn.setVisible(False)
        self.cancel_apply_btn.clicked.connect(self.cancel_apply)
        buttons.addWidget(self.cancel_apply_btn)
        buttons.addStretch(1)
        self.close_btn = QPushButton("Закрыть")
        self.close_btn.clicked.connect(self.reject)
        buttons.addWidget(self.close_btn)
        self.apply_btn = QPushButton("Применить изменения")
        self.apply_btn.setStyleSheet(self._accent_button_style)
        self.apply_btn.clicked.connect(self._apply_clicked)
        buttons.addWidget(self.apply_btn)
        layout.addLayout(buttons)
        self._update_pending_ui()
        self._on_field_selected()

    # -------------------------------------------------- данные
    def set_entries(self, entries):
        self._entries = sorted(
            list(entries or ()),
            key=lambda entry: str(entry.section or "").lower(),
        )
        self._pending.clear()
        self._statuses = build_field_statuses(self._entries)
        self._status_by_key = {
            field_key(status.key): status
            for status in self._statuses
        }
        self._rebuild_sections_list()
        self._rebuild_fields_table()
        self.info_label.setText(
            "Выбрано предметов: %d. Накопленные правки применяются "
            "одной фоновой пакетной операцией." % len(self._entries)
        )
        self._update_pending_ui()

    def _rebuild_sections_list(self):
        self.sections_list.clear()
        for entry in self._entries:
            self.sections_list.addItem(
                "[%s]" % str(entry.section or "")
            )

    def _rebuild_fields_table(self):
        current = self._current_key
        self.fields_table.blockSignals(True)
        self.fields_table.clearContents()
        self.fields_table.setRowCount(len(self._statuses))
        self._row_by_key = {}
        needle = str(self.field_filter_edit.text() or "").strip().lower()
        for row, status in enumerate(self._statuses):
            self._row_by_key[field_key(status.key)] = row
            items = [
                QTableWidgetItem(status.key),
                QTableWidgetItem(status.status_label),
                QTableWidgetItem(status.display_values),
                QTableWidgetItem(""),
            ]
            for item in items:
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            if status.is_protected:
                for item in items:
                    font = item.font()
                    font.setItalic(True)
                    item.setFont(font)
            self.fields_table.setItem(row, 0, items[0])
            self.fields_table.setItem(row, 1, items[1])
            self.fields_table.setItem(row, 2, items[2])
            self.fields_table.setItem(row, 3, items[3])
            self.fields_table.setRowHidden(
                row,
                bool(needle) and needle not in status.key.lower(),
            )
        self.fields_table.blockSignals(False)
        if current and current in self._row_by_key:
            self._select_field_row(self._row_by_key[current])
        elif self._row_by_key:
            self._select_field_row(0)
        else:
            self._current_key = ""
        self._refresh_pending_cells()
        self._on_field_selected()

    def _select_field_row(self, row):
        if row < 0 or row >= self.fields_table.rowCount():
            return
        self.fields_table.blockSignals(True)
        self.fields_table.selectRow(row)
        self.fields_table.blockSignals(False)
        item = self.fields_table.item(row, 0)
        self._current_key = (
            field_key(item.text()) if item is not None else ""
        )

    def _apply_field_filter(self, _text=""):
        needle = str(self.field_filter_edit.text() or "").strip().lower()
        for row in range(self.fields_table.rowCount()):
            item = self.fields_table.item(row, 0)
            key = str(item.text() if item is not None else "").lower()
            self.fields_table.setRowHidden(
                row,
                bool(needle) and needle not in key,
            )

    def _current_status(self):
        return self._status_by_key.get(self._current_key)

    def _on_field_selected(self):
        selection = self.fields_table.selectionModel()
        rows = selection.selectedRows() if selection is not None else []
        row = rows[0].row() if rows else self.fields_table.currentRow()
        if 0 <= row < self.fields_table.rowCount():
            item = self.fields_table.item(row, 0)
            self._current_key = (
                field_key(item.text()) if item is not None else ""
            )
        else:
            self._current_key = ""
        status = self._current_status()
        busy = self._busy
        if status is None:
            self.selected_field_label.setText("Поле не выбрано")
            for widget in (
                self.value_edit,
                self.replace_btn,
                self.add_missing_btn,
                self.delete_btn,
                self.list_value_edit,
                self.list_add_btn,
                self.list_remove_btn,
            ):
                widget.setEnabled(False)
            return
        suffix = " (защищённое — только просмотр)" if status.is_protected else ""
        self.selected_field_label.setText(
            "Поле: %s — %s%s"
            % (status.key, status.status_label, suffix)
        )
        editable = (not status.is_protected) and not busy
        self.value_edit.setEnabled(editable)
        self.replace_btn.setEnabled(editable and status.present_count > 0)
        self.add_missing_btn.setEnabled(
            editable and status.missing_count > 0
        )
        self.delete_btn.setEnabled(
            editable and status.deletable_count > 0
        )
        list_enabled = editable and status.is_list
        self.list_value_edit.setEnabled(list_enabled)
        self.list_add_btn.setEnabled(list_enabled)
        self.list_remove_btn.setEnabled(list_enabled and status.present_count > 0)
        if editable:
            self.value_edit.setText(status.common_value)

    # -------------------------------------------------- накопление
    def _stage(self, action, value=""):
        status = self._current_status()
        if status is None or status.is_protected or self._busy:
            return
        key = field_key(status.key)
        self._pending[key] = MultiEditPending(
            key=status.key,
            action=action,
            value=str(value or ""),
        )
        self.error_label.setVisible(False)
        self._refresh_pending_cells()
        self._update_pending_ui()

    def _stage_replace(self):
        self._stage(ACTION_SET, self.value_edit.text())

    def _stage_add_missing(self):
        self._stage(ACTION_ADD_MISSING, self.value_edit.text())

    def _stage_delete(self):
        self._stage(ACTION_DELETE, "")

    def _stage_list_add(self):
        value = self.list_value_edit.text().strip()
        if not value:
            self.set_error("Укажите элемент списка.")
            return
        self._stage(ACTION_LIST_ADD, value)

    def _stage_list_remove(self):
        value = self.list_value_edit.text().strip()
        if not value:
            self.set_error("Укажите элемент списка.")
            return
        self._stage(ACTION_LIST_REMOVE, value)

    def _reset_pending(self):
        if self._busy or not self._pending:
            return
        self._pending.clear()
        self.error_label.setVisible(False)
        self._refresh_pending_cells()
        self._update_pending_ui()

    def _refresh_pending_cells(self):
        for key, row in self._row_by_key.items():
            item = self.fields_table.item(row, 3)
            if item is None:
                continue
            pending = self._pending.get(key)
            item.setText(pending.label if pending is not None else "")

    def _update_pending_ui(self):
        count = len(self._pending)
        self.pending_label.setText(
            "Накоплено: %s" % summary_text(count, len(self._entries))
        )
        self.reset_pending_btn.setEnabled(
            bool(count) and not self._busy
        )
        self.apply_btn.setEnabled(bool(count) and not self._busy)

    def pending_edits(self):
        return tuple(self._pending.values())

    def build_edits(self):
        return build_batch_edits(
            self._entries,
            tuple(self._pending.values()),
        )

    # -------------------------------------------------- применение
    def set_error(self, message):
        self.error_label.setText(str(message or ""))
        self.error_label.setStyleSheet(
            "color: %s;" % (
                self._theme_color("accent_red")
                or self._colors["accent"]
            )
        )
        self.error_label.setVisible(bool(str(message or "")))

    def _apply_clicked(self):
        if self._busy or not self._pending:
            return
        try:
            edits = self.build_edits()
        except ValueError as exc:
            self.set_error(str(exc))
            return
        if not edits:
            self.set_error("Нет изменений для применения.")
            return
        if not callable(self._on_apply):
            self.set_error("Применение недоступно.")
            return
        self.error_label.setVisible(False)
        started = self._on_apply(edits)
        if started is False:
            self.set_error("Не удалось запустить пакетную правку.")

    def set_busy(self, busy, message=""):
        self._busy = bool(busy)
        for widget in (
            self.field_filter_edit,
            self.fields_table,
            self.reset_pending_btn,
            self.close_btn,
            self.value_edit,
            self.replace_btn,
            self.add_missing_btn,
            self.delete_btn,
            self.list_value_edit,
            self.list_add_btn,
            self.list_remove_btn,
        ):
            widget.setEnabled(not self._busy)
        self.cancel_apply_btn.setVisible(self._busy)
        self.progress_bar.setVisible(self._busy)
        self.progress_label.setVisible(self._busy)
        if self._busy:
            self.progress_bar.setRange(0, 0)
            self.progress_label.setText(message or "Выполняется…")
        else:
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(0)
            self.progress_label.setText("")
            self._on_field_selected()
        self._update_pending_ui()

    def set_progress(self, done, total, message=""):
        if not self._busy:
            return
        total = max(1, int(total or 1))
        done = max(0, min(int(done or 0), total))
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(done)
        self.progress_label.setText(
            str(message or "") or "%d / %d" % (done, total)
        )

    def cancel_apply(self):
        if not self._busy or not callable(self._on_cancel_apply):
            return
        self.progress_label.setText("Отмена…")
        self.cancel_apply_btn.setEnabled(False)
        self._on_cancel_apply()

    def detach_callbacks(self):
        """Отвязать колбэки фичи перед закрытием/удалением окна."""
        self._on_apply = None
        self._on_cancel_apply = None

    def finish_apply(self, ok, error=None):
        self._busy = False
        self.cancel_apply_btn.setVisible(False)
        self.progress_bar.setVisible(False)
        self.progress_label.setVisible(False)
        if ok:
            self._pending.clear()
            self._refresh_pending_cells()
            self.error_label.setVisible(False)
        else:
            self.set_error(str(error or "Пакетная правка не выполнена"))
        self.set_busy(False)

    def closeEvent(self, event):
        if self._busy:
            event.ignore()
            return
        super().closeEvent(event)


def _configure_dialog_window(widget):
    """Стандартные кнопки заголовка без «?»."""
    flags = (
        widget.windowFlags()
        & ~Qt.WindowContextHelpButtonHint
    )
    flags |= (
        Qt.WindowMinimizeButtonHint
        | Qt.WindowMaximizeButtonHint
        | Qt.WindowCloseButtonHint
    )
    widget.setWindowFlags(flags)

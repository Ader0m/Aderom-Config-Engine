# -*- coding: utf-8 -*-
"""Окно «Лут из трупов»."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

from PyQt5.QtCore import (
    QAbstractTableModel,
    QEvent,
    QMimeData,
    QModelIndex,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt5.QtGui import (
    QColor,
    QIcon,
    QImage,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
)
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sdk.features.items import ITEM_SECTION_MIME, decode_item_section

from .domain import (
    DeathLootModel,
    LootEntry,
    LootSearchResult,
    LootSection,
    affected_inheritors,
    item_base_section,
    item_key_for_uses,
    parse_chance,
    add_sections_plan,
    section_exists_for_item,
    split_item_uses,
    validate_chance,
    validate_count,
    validate_uses,
)

WINDOW_KEY = "death_loot.window"
PARENT_EDIT_KEY = "death_loot.parent_edit"
PICKER_KEY = "death_loot.item_picker"
FILTER_DELAY_MS = 200


@dataclass(frozen=True)
class PickerItem:
    section: str
    name: str
    kind: str
    max_uses: int = 0


def _view_mode_icon(mode, color=None):
    """Иконки переключателя вида 1-в-1 как в окне просмотра предметов."""
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    tint = QColor(color) if color else QColor(0, 0, 0)
    painter.setPen(QPen(tint, 2))
    painter.setBrush(Qt.NoBrush)
    if str(mode) == "table":
        for top in (4, 13, 22):
            painter.drawRect(4, top, 6, 6)
            center_y = top + 3
            painter.drawLine(14, center_y, 28, center_y)
    else:
        for x, y in ((3, 3), (18, 3), (3, 18), (18, 18)):
            painter.drawRect(x, y, 11, 11)
            painter.drawPoint(x + 4, y + 4)
    painter.end()
    return QIcon(pixmap)


def _configure_floating_window(widget):
    flags = widget.windowFlags()
    flags |= Qt.WindowMinimizeButtonHint | Qt.WindowMaximizeButtonHint
    flags &= ~Qt.WindowContextHelpButtonHint
    widget.setWindowFlags(flags)


def _style_action_button(button, color_token, theme_color):
    """Единый стиль акцентной/переключаемой кнопки в диалогах модуля."""
    color = str(theme_color(color_token, "") or "")
    if not color:
        return
    hover_token = "accent_hover" if color_token == "accent" else color_token
    hover = str(theme_color(hover_token, "") or color)
    text = str(theme_color("text_bright", "") or "")
    text_css = ("color: %s; " % text) if text else ""
    button.setStyleSheet(
        "QPushButton { background-color: %s; border: 1px solid %s; "
        "%spadding: 6px 14px; }"
        "QPushButton:hover { background-color: %s; border-color: %s; }"
        "QPushButton:checked { background-color: %s; border-color: %s; }"
        % (color, color, text_css, hover, hover, hover, hover)
    )


def _image_from_rgba(width, height, rgba):
    if width <= 0 or height <= 0 or not rgba:
        return None
    image = QImage(
        bytes(rgba),
        int(width),
        int(height),
        int(width) * 4,
        QImage.Format_RGBA8888,
    )
    return image.copy()


class DropScrollArea(QScrollArea):
    """Область прокрутки, принимающая drag-and-drop предметов."""

    dropped = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setWidgetResizable(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(ITEM_SECTION_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(ITEM_SECTION_MIME):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasFormat(ITEM_SECTION_MIME):
            data = decode_item_section(
                bytes(event.mimeData().data(ITEM_SECTION_MIME))
            )
            if data is not None:
                self.dropped.emit(data)
                event.acceptProposedAction()
                return
        super().dropEvent(event)


class ParentEditDialog(QDialog):
    """«Редактирование родителя»: значения наследников и их применение."""

    def __init__(
        self,
        parent,
        section_name,
        item_id,
        parent_value,
        inheritors,
        theme_color=None,
    ):
        super().__init__(parent)
        self._theme_color = theme_color or (
            lambda name, fallback=None: fallback
        )
        self._parent_value = str(parent_value)
        self._not_apply_mode = False
        self.setWindowTitle("Редактирование родителя")
        self.setModal(True)
        self._inheritors = tuple(inheritors or ())
        self._rows = []
        layout = QVBoxLayout(self)

        header = QLabel(
            "Секция <b>[%s]</b>, предмет <b>%s</b><br>"
            "Новое значение родителя: <b>%s</b>"
            % (section_name, item_id, parent_value)
        )
        header.setTextFormat(Qt.RichText)
        header.setWordWrap(True)
        layout.addWidget(header)

        hint = QLabel(
            "Справа показан конечный результат для наследников. По "
            "умолчанию новое значение применяется ко всем; «НЕ применять "
            "к наследникам» вернёт старые значения (в наследниках будет "
            "создано переопределение), ручные правки сохраняются."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setAlignment(Qt.AlignTop)
        grid.addWidget(QLabel("Секция"), 0, 0)
        grid.addWidget(QLabel("Было"), 0, 1)
        grid.addWidget(QLabel("Станет"), 0, 2)
        for row_index, (name, old_value) in enumerate(self._inheritors, 1):
            name_label = QLabel("[%s]" % name)
            old_label = QLabel(str(old_value))
            edit = QLineEdit(str(parent_value))
            edit._manual = False
            edit.textEdited.connect(
                lambda _text, field=edit: setattr(field, "_manual", True)
            )
            grid.addWidget(name_label, row_index, 0)
            grid.addWidget(old_label, row_index, 1)
            grid.addWidget(edit, row_index, 2)
            self._rows.append((name, str(old_value), edit))
        self.scroll.setWidget(grid_host)
        layout.addWidget(self.scroll, 1)

        controls = QHBoxLayout()
        self.not_apply_btn = QPushButton("НЕ применять к наследникам")
        self.not_apply_btn.setCheckable(True)
        self.not_apply_btn.clicked.connect(self._on_not_apply_toggled)
        _style_action_button(self.not_apply_btn, "accent", self._theme_color)
        controls.addWidget(self.not_apply_btn)
        controls.addStretch(1)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.clicked.connect(self.reject)
        controls.addWidget(self.cancel_btn)
        self.apply_btn = QPushButton("Применить")
        self.apply_btn.clicked.connect(self.accept)
        controls.addWidget(self.apply_btn)
        self._update_apply_button()
        layout.addLayout(controls)
        self.resize(640, 460)

    def _update_apply_button(self):
        token = "accent" if self._not_apply_mode else "accent_red"
        _style_action_button(self.apply_btn, token, self._theme_color)

    def _on_not_apply_toggled(self, checked):
        self._not_apply_mode = bool(checked)
        for _name, old_value, edit in self._rows:
            if not edit._manual:
                edit.setText(
                    old_value
                    if self._not_apply_mode
                    else self._parent_value
                )
        self._update_apply_button()

    def values(self):
        return [
            (name, old_value, edit.text().strip())
            for name, old_value, edit in self._rows
        ]


class SearchResultsModel(QAbstractTableModel):
    """Таблица результатов общего поиска по всем секциям."""

    HEADERS = (
        "Предмет",
        "Секция",
        "Шанс",
        "Кол-во",
        "Исп.",
        "Источник",
    )

    def __init__(self, icon_provider=None, missing_color="", parent=None):
        super().__init__(parent)
        self._results = ()
        self._icon_provider = icon_provider
        self._missing_color = str(missing_color or "")

    def set_missing_color(self, color):
        self._missing_color = str(color or "")
        if self._results:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(self.rowCount() - 1, 0),
                [Qt.ForegroundRole],
            )

    def set_results(self, results):
        self.beginResetModel()
        self._results = tuple(results or ())
        self.endResetModel()

    def result_at(self, row):
        if 0 <= int(row) < len(self._results):
            return self._results[int(row)]
        return None

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self._results)

    def columnCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if (
            role == Qt.DisplayRole
            and orientation == Qt.Horizontal
            and 0 <= section < len(self.HEADERS)
        ):
            return self.HEADERS[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = int(index.row())
        column = int(index.column())
        if row < 0 or row >= len(self._results):
            return None
        result = self._results[row]
        if role == Qt.DisplayRole:
            if column == 0:
                return result.display_name
            if column == 1:
                return result.section
            if column == 2:
                return result.raw_value
            if column == 3:
                return result.count_text
            if column == 4:
                return (
                    "" if result.uses is None else str(result.uses)
                )
            if column == 5:
                return _result_badge_text(result)
        if role == Qt.DecorationRole and column == 0:
            if self._icon_provider is not None:
                return self._icon_provider(result.item_id)
            return None
        if role == Qt.ForegroundRole and column == 0:
            if result.missing_section and self._missing_color:
                return QColor(self._missing_color)
            return None
        if role == Qt.TextAlignmentRole and column in (2, 3, 4):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ToolTipRole:
            tooltip = result.item_id
            if result.chain:
                tooltip += "\nЦепочка: " + " → ".join(result.chain)
            return tooltip
        return None


def _result_badge_text(result: LootSearchResult):
    if result.badge_kind == "override":
        return "переопределено"
    if result.badge_kind == "local":
        return "локально"
    return "← %s" % (result.badge_target or result.source_section)


class ItemPickerDialog(QDialog):
    """Выбор предмета из каталога для добавления в секцию."""

    def __init__(self, parent, items):
        super().__init__(parent)
        self.setWindowTitle("Добавить предмет")
        self.setModal(True)
        self._items = tuple(items or ())
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по имени, ID или kind…")
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())
        layout.addWidget(self.list, 1)
        controls = QHBoxLayout()
        controls.addStretch(1)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        controls.addWidget(cancel)
        ok = QPushButton("Добавить")
        ok.clicked.connect(self.accept)
        controls.addWidget(ok)
        layout.addLayout(controls)
        self.resize(520, 520)
        self._fill()

    def _fill(self):
        needle = self.search.text().strip().lower()
        self.list.clear()
        for item in self._items:
            haystack = " ".join(
                [item.section, item.name, item.kind]
            ).lower()
            if needle and needle not in haystack:
                continue
            label = item.section
            if item.name and item.name.lower() != item.section.lower():
                label = "%s — %s" % (item.name, item.section)
            if item.kind:
                label += " [%s]" % item.kind
            entry = QListWidgetItem(label)
            entry.setData(Qt.UserRole, item.section)
            self.list.addItem(entry)

    def _filter(self, _text):
        self._fill()

    def selected_item(self) -> str:
        current = self.list.currentItem()
        if current is None:
            return ""
        return str(current.data(Qt.UserRole) or "")


class AddItemDialog(QDialog):
    """Маленькое окно добавления перенесённого/выбранного предмета."""

    def __init__(
        self,
        parent,
        item,
        section_name,
        model,
        images=None,
        theme_color=None,
    ):
        super().__init__(parent)
        self._item = item
        self._section_name = str(section_name or "")
        self._target_low = self._section_name.strip().lower()
        self._model = model
        self._images = dict(images or {})
        self._theme_color = theme_color or (
            lambda name, fallback=None: fallback
        )
        self._result = None
        self._excluded = set()
        self._candidates = ()
        self._included_values = {}
        self.setWindowTitle("Добавление предмета")
        self.setModal(True)
        layout = QVBoxLayout(self)

        header = QHBoxLayout()
        icon_label = QLabel()
        icon_label.setFixedSize(64, 64)
        icon_label.setAlignment(Qt.AlignCenter)
        image = self._images.get(item_base_section(item.section))
        if isinstance(image, QImage) and not image.isNull():
            icon_label.setPixmap(
                QPixmap.fromImage(image).scaled(
                    60,
                    60,
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
            )
        else:
            icon_label.setText("—")
        header.addWidget(icon_label)
        names = QVBoxLayout()
        name_label = QLabel(item.name or item.section)
        name_label.setWordWrap(True)
        font = name_label.font()
        font.setBold(True)
        name_label.setFont(font)
        names.addWidget(name_label)
        id_label = QLabel(item.section)
        id_label.setToolTip(item.section)
        names.addWidget(id_label)
        if item.kind:
            names.addWidget(QLabel(item.kind))
        header.addLayout(names, 1)
        layout.addLayout(header)

        target = QLabel("Секция назначения: <b>[%s]</b>" % self._section_name)
        target.setTextFormat(Qt.RichText)
        layout.addWidget(target)

        form = QGridLayout()
        form.addWidget(QLabel("Шанс:"), 0, 0)
        self.chance_edit = QLineEdit("1.0")
        self.chance_edit.textChanged.connect(self._update_preview)
        form.addWidget(self.chance_edit, 0, 1)
        form.addWidget(QLabel("Кол-во:"), 1, 0)
        self.count_edit = QLineEdit("1, 1")
        self.count_edit.setPlaceholderText("1, 1")
        self.count_edit.textChanged.connect(self._update_preview)
        form.addWidget(self.count_edit, 1, 1)
        self.uses_edit = None
        if item.max_uses > 1:
            form.addWidget(QLabel("Исп.:"), 2, 0)
            self.uses_edit = QLineEdit(str(item.max_uses))
            self.uses_edit.setToolTip(
                "Количество использований (1..%d)" % item.max_uses
            )
            self.uses_edit.textChanged.connect(self._update_preview)
            form.addWidget(self.uses_edit, 2, 1)
        layout.addLayout(form)

        self.preview_title = QLabel("Предмет появится в секциях:")
        layout.addWidget(self.preview_title)
        self.section_search = QLineEdit()
        self.section_search.setPlaceholderText("Поиск по имени секции…")
        self.section_search.setClearButtonEnabled(True)
        self.section_search.textChanged.connect(self._render_sections)
        layout.addWidget(self.section_search)
        self.preview_list = QListWidget()
        self.preview_list.setMaximumHeight(180)
        self.preview_list.itemClicked.connect(self._on_section_clicked)
        layout.addWidget(self.preview_list, 1)
        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)

        controls = QHBoxLayout()
        self.no_others_btn = QPushButton("Не добавлять в другие секции")
        self.no_others_btn.setCheckable(True)
        self.no_others_btn.clicked.connect(self._on_no_others_toggled)
        _style_action_button(
            self.no_others_btn,
            "accent",
            self._theme_color,
        )
        controls.addWidget(self.no_others_btn)
        controls.addStretch(1)
        cancel_btn = QPushButton("Отмена")
        cancel_btn.clicked.connect(self.reject)
        controls.addWidget(cancel_btn)
        add_btn = QPushButton("Добавить")
        add_btn.clicked.connect(self._accept_clicked)
        controls.addWidget(add_btn)
        layout.addLayout(controls)
        self.resize(560, 540)
        self._update_preview()

    def _current_key(self):
        base = item_base_section(self._item.section)
        if self._item.max_uses <= 1:
            return base, None
        uses_text = (
            self.uses_edit.text().strip()
            if self.uses_edit is not None
            else str(self._item.max_uses)
        )
        uses_value, error = validate_uses(
            uses_text,
            self._item.max_uses,
        )
        if error:
            return None, error
        return (
            item_key_for_uses(
                base,
                uses_value,
                self._item.max_uses,
            ),
            None,
        )

    def _candidate_lows(self):
        return [name.lower() for name, _value in self._candidates]

    def _sync_no_others_button(self):
        others = [
            low
            for low in self._candidate_lows()
            if low != self._target_low
        ]
        all_excluded = bool(others) and all(
            low in self._excluded for low in others
        )
        self.no_others_btn.blockSignals(True)
        self.no_others_btn.setEnabled(bool(others))
        self.no_others_btn.setChecked(all_excluded)
        self.no_others_btn.setText(
            "Добавить во все секции"
            if all_excluded
            else "Не добавлять в другие секции"
        )
        self.no_others_btn.blockSignals(False)

    def _on_no_others_toggled(self, checked):
        if checked:
            self._excluded = {
                low
                for low in self._candidate_lows()
                if low != self._target_low
            }
        else:
            self._excluded.clear()
        self._update_preview()

    def _on_section_clicked(self, item):
        low = str(item.data(Qt.UserRole) or "").lower()
        if not low or low == self._target_low:
            return
        if low in self._excluded:
            self._excluded.discard(low)
        else:
            self._excluded.add(low)
        self._update_preview()

    def _render_sections(self, *_args):
        if not hasattr(self, "preview_list"):
            return
        scroll = self.preview_list.verticalScrollBar().value()
        self.preview_list.clear()
        if not self._candidates:
            if self.preview_title.text().endswith(":"):
                entry = QListWidgetItem(
                    "Ни в одной секции (шанс 0.0)."
                )
                entry.setFlags(Qt.NoItemFlags)
                self.preview_list.addItem(entry)
            return
        needle = self.section_search.text().strip().lower()
        for name, base_value in self._candidates:
            if needle and needle not in name.lower():
                continue
            low = name.lower()
            excluded = low in self._excluded
            if excluded:
                text = "[%s] — не добавлять (0.0)" % name
            else:
                value = self._included_values.get(low, base_value)
                text = "[%s] — %s" % (name, value)
            entry = QListWidgetItem(text)
            entry.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            entry.setCheckState(Qt.Unchecked if excluded else Qt.Checked)
            entry.setData(Qt.UserRole, low)
            if low == self._target_low:
                font = entry.font()
                font.setBold(True)
                entry.setFont(font)
                entry.setToolTip(
                    "Секция назначения — всегда включается."
                )
            else:
                entry.setToolTip(
                    "Нажмите, чтобы исключить или включить секцию."
                )
            self.preview_list.addItem(entry)
        if self.preview_list.count() == 0:
            entry = QListWidgetItem("Секции не найдены.")
            entry.setFlags(Qt.NoItemFlags)
            self.preview_list.addItem(entry)
        self.preview_list.verticalScrollBar().setValue(scroll)

    def _update_preview(self, *_args):
        self.error_label.setText("")
        key, key_error = self._current_key()
        if key_error:
            self._candidates = ()
            self._included_values = {}
            self.preview_title.setText("Предмет появится в секциях:")
            self._sync_no_others_button()
            self.preview_list.clear()
            entry = QListWidgetItem(key_error)
            entry.setFlags(Qt.NoItemFlags)
            self.preview_list.addItem(entry)
            return
        chance_text = str(self.chance_edit.text() or "").strip()
        if parse_chance(chance_text) is None:
            self._candidates = ()
            self._included_values = {}
            self.preview_title.setText("Предмет появится в секциях:")
            self._sync_no_others_button()
            self.preview_list.clear()
            entry = QListWidgetItem("Укажите корректный шанс.")
            entry.setFlags(Qt.NoItemFlags)
            self.preview_list.addItem(entry)
            return
        plan = add_sections_plan(
            self._model,
            self._section_name,
            key or "",
            chance_text,
            tuple(self._excluded),
        )
        self._candidates = plan.candidates
        candidate_lows = set(self._candidate_lows())
        self._excluded &= candidate_lows
        self._included_values = {
            name.lower(): value for name, value in plan.sections
        }
        hidden = len(plan.candidates) - len(plan.sections)
        if hidden:
            self.preview_title.setText(
                "Предмет появится в секциях (%d из %d, исключено %d):"
                % (len(plan.sections), len(plan.candidates), hidden)
            )
        else:
            self.preview_title.setText(
                "Предмет появится в секциях (%d):"
                % len(plan.sections)
            )
        self._sync_no_others_button()
        self._render_sections()

    def _excluded_names(self):
        return tuple(
            name
            for name, _value in self._candidates
            if name.lower() in self._excluded
            and name.lower() != self._target_low
        )

    def _accept_clicked(self):
        _key, key_error = self._current_key()
        if key_error:
            self.error_label.setText(key_error)
            return
        chance, error = validate_chance(self.chance_edit.text())
        if error:
            self.error_label.setText(error)
            return
        count, error = validate_count(self.count_edit.text())
        if error:
            self.error_label.setText(error)
            return
        uses_value = None
        if self._item.max_uses > 1:
            uses_text = (
                self.uses_edit.text().strip()
                if self.uses_edit is not None
                else str(self._item.max_uses)
            )
            uses_value, error = validate_uses(
                uses_text,
                self._item.max_uses,
            )
            if error:
                self.error_label.setText(error)
                return
        self._result = (
            self._item.section,
            chance,
            count,
            uses_value,
            self._excluded_names(),
        )
        self.accept()

    def values(self):
        return self._result


class DeathLootWindow(QDialog):
    """Просмотр и правка таблицы дропа лута."""

    def __init__(
        self,
        *,
        on_refresh=None,
        on_chance_edit=None,
        on_count_edit=None,
        on_uses_edit=None,
        on_delete_item=None,
        on_add_item=None,
        on_global_search=None,
        on_window_closed=None,
        on_copy_text=None,
        theme_color=None,
        parent=None,
    ):
        super().__init__(parent)
        self._theme_color = theme_color or (
            lambda name, fallback=None: fallback
        )
        self._on_refresh = on_refresh
        self._on_chance_edit = on_chance_edit
        self._on_count_edit = on_count_edit
        self._on_uses_edit = on_uses_edit
        self._on_delete_item = on_delete_item
        self._on_add_item = on_add_item
        self._on_global_search = on_global_search
        self._on_window_closed = on_window_closed
        self._on_copy_text = on_copy_text

        self._model = None
        self._current_section_name = ""
        self._catalog_items = ()
        self._catalog_by_section = {}
        self._known_sections = set()
        self._images = {}
        self._updating = False
        self._field_height_cache = -1
        self._view_mode = "icons"
        self._tiles = []
        self._tile_natural_heights = []
        self._table_rows = []
        self._visible_entries = []
        self._service_rows = []
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(FILTER_DELAY_MS)
        self._filter_timer.timeout.connect(self._apply_filter)

        self.setWindowTitle("Лут из трупов")
        _configure_floating_window(self)
        self.setAcceptDrops(True)
        self.resize(1280, 820)
        self.setWindowState(self.windowState() | Qt.WindowMaximized)

        layout = QVBoxLayout(self)

        top = QHBoxLayout()
        self.info_label = QLabel("Загрузка…")
        self.info_label.setWordWrap(True)
        top.addWidget(self.info_label, 1)
        self.icons_btn = QToolButton()
        self.icons_btn.setText("Обычные значки")
        self.icons_btn.setToolTip("Обычные значки")
        self.icons_btn.setAutoRaise(True)
        self.icons_btn.setCheckable(True)
        self.icons_btn.setChecked(True)
        self.icons_btn.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self.icons_btn.setIconSize(QSize(20, 20))
        self.icons_btn.clicked.connect(self._show_icons_view)
        top.addWidget(self.icons_btn)
        self.table_btn = QToolButton()
        self.table_btn.setText("Таблица")
        self.table_btn.setToolTip("Таблица")
        self.table_btn.setAutoRaise(True)
        self.table_btn.setCheckable(True)
        self.table_btn.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self.table_btn.setIconSize(QSize(20, 20))
        self.table_btn.clicked.connect(self._show_table_view)
        top.addWidget(self.table_btn)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_group.addButton(self.icons_btn)
        self._mode_group.addButton(self.table_btn)
        self._update_view_mode_icons()
        layout.addLayout(top)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Режим поиска:"))
        self.search_mode_combo = QComboBox()
        self.search_mode_combo.addItem("Общий", "global")
        self.search_mode_combo.addItem("По секции", "section")
        self.search_mode_combo.setCurrentIndex(
            self.search_mode_combo.findData("section")
        )
        self.search_mode_combo.currentIndexChanged.connect(
            self._on_search_mode_changed
        )
        mode_row.addWidget(self.search_mode_combo)
        mode_row.addStretch(1)
        layout.addLayout(mode_row)

        search_row = QHBoxLayout()
        search_row.addWidget(QLabel("Поиск предметов:"))
        self.item_search = QLineEdit()
        self.item_search.setPlaceholderText(
            "ID, название, kind…"
        )
        self.item_search.setClearButtonEnabled(True)
        self.item_search.textChanged.connect(self._schedule_filter)
        self.item_search.returnPressed.connect(self._apply_filter)
        search_row.addWidget(self.item_search, 1)
        layout.addLayout(search_row)

        splitter = QSplitter(Qt.Horizontal)

        section_panel = QWidget()
        section_layout = QVBoxLayout(section_panel)
        section_layout.setContentsMargins(0, 0, 0, 0)
        section_layout.addWidget(QLabel("Секции"))
        self.section_search = QLineEdit()
        self.section_search.setPlaceholderText("Поиск секции…")
        self.section_search.setClearButtonEnabled(True)
        self.section_search.textChanged.connect(self._filter_sections)
        section_layout.addWidget(self.section_search)
        self.section_list = QListWidget()
        self.section_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.section_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.section_list.customContextMenuRequested.connect(
            self._section_context_menu
        )
        self.section_list.currentItemChanged.connect(
            self._on_section_changed
        )
        section_layout.addWidget(self.section_list, 1)
        splitter.addWidget(section_panel)

        kind_panel = QWidget()
        kind_layout = QVBoxLayout(kind_panel)
        kind_layout.setContentsMargins(0, 0, 0, 0)
        kind_layout.addWidget(QLabel("kind"))
        self.kind_list = QListWidget()
        self.kind_list.setSelectionMode(QAbstractItemView.MultiSelection)
        self.kind_list.itemSelectionChanged.connect(
            self._schedule_filter
        )
        kind_layout.addWidget(self.kind_list, 1)
        select_all = QPushButton("Выбрать все")
        select_all.clicked.connect(self.kind_list.selectAll)
        kind_layout.addWidget(select_all)
        clear_all = QPushButton("Снять все")
        clear_all.clicked.connect(self.kind_list.clearSelection)
        kind_layout.addWidget(clear_all)
        splitter.addWidget(kind_panel)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.section_header = QLabel("Выберите секцию")
        self.section_header.setTextFormat(Qt.RichText)
        self.section_header.setWordWrap(True)
        self.section_header.linkActivated.connect(self._on_header_link)
        right_layout.addWidget(self.section_header)

        self.stack = QStackedWidget()
        self.icons_scroll = DropScrollArea()
        self.icons_scroll.dropped.connect(self._on_drop_data)
        self.icons_host = QWidget()
        self.icons_grid = QGridLayout(self.icons_host)
        self.icons_grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.icons_scroll.setWidget(self.icons_host)
        self.icons_scroll.viewport().installEventFilter(self)
        self.stack.addWidget(self.icons_scroll)

        self.table_scroll = DropScrollArea()
        self.table_scroll.dropped.connect(self._on_drop_data)
        self.table_host = QWidget()
        self.table_grid = QGridLayout(self.table_host)
        self.table_grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.table_scroll.setWidget(self.table_host)
        self.table_scroll.viewport().installEventFilter(self)
        self.stack.addWidget(self.table_scroll)

        self.results_page = QWidget()
        results_layout = QVBoxLayout(self.results_page)
        results_layout.setContentsMargins(0, 0, 0, 0)
        self.results_model = SearchResultsModel(
            icon_provider=self._search_result_icon,
            missing_color=self._missing_item_color(),
            parent=self,
        )
        self.results_view = QTableView()
        self.results_view.setModel(self.results_model)
        self.results_view.setSelectionBehavior(
            QAbstractItemView.SelectRows
        )
        self.results_view.setSelectionMode(
            QAbstractItemView.SingleSelection
        )
        self.results_view.setEditTriggers(
            QAbstractItemView.NoEditTriggers
        )
        self.results_view.verticalHeader().setVisible(False)
        self.results_view.setAlternatingRowColors(True)
        header = self.results_view.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(True)
        self.results_view.setColumnWidth(0, 240)
        self.results_view.setColumnWidth(1, 160)
        self.results_view.setColumnWidth(2, 90)
        self.results_view.setColumnWidth(3, 90)
        self.results_view.setColumnWidth(4, 60)
        self.results_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.results_view.customContextMenuRequested.connect(
            self._results_context_menu
        )
        self.results_view.doubleClicked.connect(
            self._open_search_result
        )
        results_layout.addWidget(self.results_view)
        self.stack.addWidget(self.results_page)

        right_layout.addWidget(self.stack, 1)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 0)
        splitter.setStretchFactor(2, 1)
        splitter.setSizes([260, 180, 900])
        layout.addWidget(splitter, 1)

        bottom = QHBoxLayout()
        self.add_btn = QPushButton("Добавить предмет…")
        self.add_btn.clicked.connect(self._open_picker)
        bottom.addWidget(self.add_btn)
        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.clicked.connect(self._refresh_requested)
        bottom.addWidget(self.refresh_btn)
        bottom.addStretch(1)
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.close)
        bottom.addWidget(close_btn)
        layout.addLayout(bottom)

    # -------------------------------------------------- данные
    def set_loading(self, message="Загрузка…"):
        self.info_label.setText(str(message or ""))

    def set_error(self, message):
        self.info_label.setText("Ошибка: %s" % message)

    def set_catalog(self, items, images=None, known_sections=None):
        self._catalog_items = tuple(items or ())
        self._catalog_by_section = {
            str(item.section).lower(): item for item in self._catalog_items
        }
        self._known_sections = {
            str(name or "").strip().lower()
            for name in (known_sections or ())
            if str(name or "").strip()
        }
        self._images = dict(images or {})
        self._fill_kinds()

    def _is_missing_section(self, item_id):
        if not self._known_sections:
            return False
        return not section_exists_for_item(item_id, self._known_sections)

    def _item_meta(self, item_id):
        if item_id is None:
            return None
        return self._catalog_by_section.get(item_base_section(item_id))

    def _entry_uses(self, item_id):
        meta = self._item_meta(item_id)
        if meta is None or meta.max_uses <= 1:
            return None, 0
        _base, suffix_uses = split_item_uses(item_id)
        current = suffix_uses if suffix_uses is not None else meta.max_uses
        return current, meta.max_uses

    def _entry_display_name(self, item_id, missing_section=False):
        if missing_section:
            return item_id
        meta = self._item_meta(item_id)
        if meta is not None and meta.name:
            return meta.name
        return item_base_section(item_id)

    def set_model(self, model: DeathLootModel):
        self._model = model
        previous = self._current_section_name
        self._fill_sections()
        sections = model.sections
        loot_sections = [
            section for section in sections
            if section.group in ("base", "loot")
        ]
        visible_items = sum(
            len(section.visible_entries)
            for section in loot_sections
        )
        self.info_label.setText(
            "Лут из трупов: загружено • секций: %d • предметов: %d"
            % (len(loot_sections), visible_items)
        )
        target = previous
        if not target or model.section(target) is None:
            target = loot_sections[0].name if loot_sections else ""
        if target:
            self.select_section(target)
        else:
            self._current_section_name = ""
            self._rebuild_entries()
        if self._search_mode() == "global":
            self._request_global_search()

    def selected_section_name(self):
        return self._current_section_name

    def select_section(self, name):
        wanted = str(name or "").lower()
        for index in range(self.section_list.count()):
            item = self.section_list.item(index)
            section_name = str(item.data(Qt.UserRole) or "")
            if section_name.lower() == wanted:
                self.section_list.setCurrentItem(item)
                return True
        return False

    def _missing_item_color(self):
        return str(self._theme_color("accent", "") or "")

    def _update_view_mode_icons(self):
        color = self._theme_color("text", "") or None
        self.icons_btn.setIcon(_view_mode_icon("icons", color))
        self.table_btn.setIcon(_view_mode_icon("table", color))

    def _search_result_icon(self, item_id):
        image = self._images.get(item_base_section(item_id))
        if not isinstance(image, QImage) or image.isNull():
            return None
        return QIcon(
            QPixmap.fromImage(image).scaled(
                24,
                24,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        )

    def refresh_theme(self):
        self._update_view_mode_icons()
        self.results_model.set_missing_color(
            self._missing_item_color()
        )
        self.refresh_current_section()

    def refresh_current_section(self):
        self._rebuild_entries()

    def _search_mode(self):
        return str(self.search_mode_combo.currentData() or "section")

    def _on_search_mode_changed(self, *_args):
        if self._updating:
            return
        if self._search_mode() == "global":
            self.icons_btn.setEnabled(False)
            self.table_btn.setEnabled(False)
            self.add_btn.setEnabled(False)
            self.stack.setCurrentWidget(self.results_page)
            self._request_global_search()
            return
        self.icons_btn.setEnabled(True)
        self.table_btn.setEnabled(True)
        if self._on_global_search is not None:
            self._on_global_search("", ())
        self.results_model.set_results(())
        self.stack.setCurrentWidget(
            self.icons_scroll
            if self._view_mode == "icons"
            else self.table_scroll
        )
        self._rebuild_entries()

    def _apply_filter(self):
        if self._search_mode() == "global":
            self._request_global_search()
            return
        self._rebuild_entries()

    def _request_global_search(self):
        query = self.item_search.text().strip()
        if self._search_mode() != "global":
            return
        self.stack.setCurrentWidget(self.results_page)
        if not query:
            self.results_model.set_results(())
            self.section_header.setText(
                "Общий поиск: введите запрос по предмету"
            )
            return
        if self._on_global_search is not None:
            self._on_global_search(
                query,
                tuple(sorted(self._selected_kinds())),
            )

    def set_search_loading(self, query):
        if self._search_mode() != "global":
            return
        self.stack.setCurrentWidget(self.results_page)
        self.results_model.set_results(())
        self.section_header.setText(
            "Общий поиск: «%s» • поиск…" % str(query or "")
        )

    def set_search_results(self, query, results, error=None):
        if self._search_mode() != "global":
            return
        self.stack.setCurrentWidget(self.results_page)
        results = tuple(results or ())
        self.results_model.set_results(results)
        query = str(query or "").strip()
        if error:
            self.section_header.setText(
                "Общий поиск: ошибка: %s" % error
            )
        elif not query:
            self.section_header.setText(
                "Общий поиск: введите запрос по предмету"
            )
        else:
            self.section_header.setText(
                "Общий поиск: «%s» • найдено: %d"
                % (query, len(results))
            )

    def _open_search_result(self, index):
        if index is None or not index.isValid():
            return
        result = self.results_model.result_at(index.row())
        if result is None:
            return
        section_index = self.search_mode_combo.findData("section")
        if section_index >= 0:
            self.search_mode_combo.setCurrentIndex(section_index)
        self.select_section(result.section)

    def _results_context_menu(self, pos):
        index = self.results_view.indexAt(pos)
        if not index.isValid():
            return
        result = self.results_model.result_at(index.row())
        if result is None:
            return
        menu = QMenu(self)
        copy_action = menu.addAction("Скопировать имя секции")
        copy_action.triggered.connect(
            lambda _checked=False, name=result.section: (
                self._copy_text(name)
            )
        )
        menu.exec_(self.results_view.viewport().mapToGlobal(pos))

    # -------------------------------------------------- секции
    def _fill_sections(self):
        if self._model is None:
            return
        self._updating = True
        self.section_list.clear()
        groups = (
            ("base", "Базовые секции"),
            ("loot", "Лут-секции"),
            ("service", "Служебные секции"),
        )
        for group, title in groups:
            sections = [
                section for section in self._model.sections
                if section.group == group
            ]
            if not sections:
                continue
            header = QListWidgetItem(title)
            header.setFlags(Qt.NoItemFlags)
            header.setData(Qt.UserRole, "")
            header_font = header.font()
            header_font.setBold(True)
            header_font.setUnderline(True)
            header.setFont(header_font)
            color = str(self._theme_color("text_bright", "") or "")
            if color:
                header.setForeground(QColor(color))
            self.section_list.addItem(header)
            for section in sections:
                label = section.name
                if group == "loot":
                    label = self._section_label(section)
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, section.name)
                item.setToolTip(
                    "[%s]%s"
                    % (
                        section.name,
                        (
                            "\nРодители: "
                            + ", ".join(section.parents)
                        )
                        if section.parents
                        else "",
                    )
                )
                self.section_list.addItem(item)
        self.section_search.setText(self.section_search.text())
        self._filter_sections()
        self._updating = False

    @staticmethod
    def _section_label(section):
        if section.faction:
            rank_names = {
                0: "base",
                1: "novice",
                2: "trainee",
                3: "experienced",
                4: "professional",
                5: "veteran",
                6: "expert",
                7: "master",
                8: "legend",
            }
            label = "%s — %s" % (
                section.faction,
                rank_names.get(section.rank_index, ""),
            )
            if section.private:
                label += " (private)"
            return label
        return section.name

    def _filter_sections(self, _text=None):
        needle = self.section_search.text().strip().lower()
        visible_any = False
        last_header = None
        header_visible = False
        for index in range(self.section_list.count()):
            item = self.section_list.item(index)
            name = str(item.data(Qt.UserRole) or "")
            if not name:
                if last_header is not None:
                    last_header.setHidden(not header_visible)
                last_header = item
                header_visible = False
                continue
            matches = not needle or needle in name.lower() or needle in item.text().lower()
            item.setHidden(not matches)
            if matches:
                visible_any = True
                header_visible = True
        if last_header is not None:
            last_header.setHidden(not header_visible)

    def _on_section_changed(self, current, _previous):
        if self._updating or current is None:
            return
        name = str(current.data(Qt.UserRole) or "")
        if not name:
            return
        self._current_section_name = name
        self._rebuild_entries()

    def _fill_kinds(self):
        current = self._selected_kinds()
        kinds = sorted(
            {
                item.kind for item in self._catalog_items
            } | {""},
            key=lambda value: (value == "", value.lower()),
        )
        self._updating = True
        self.kind_list.clear()
        for kind in kinds:
            item = QListWidgetItem(kind or "(без kind)")
            item.setData(Qt.UserRole, kind)
            self.kind_list.addItem(item)
            if not current or kind in current:
                item.setSelected(True)
        if not current:
            self.kind_list.selectAll()
        self._updating = False

    def _selected_kinds(self):
        kinds = set()
        for item in self.kind_list.selectedItems():
            kinds.add(str(item.data(Qt.UserRole) or ""))
        return kinds

    # -------------------------------------------------- вид
    def _show_icons_view(self, *_args):
        self._view_mode = "icons"
        self.stack.setCurrentWidget(self.icons_scroll)
        self._rebuild_entries()

    def _show_table_view(self, *_args):
        self._view_mode = "table"
        self.stack.setCurrentWidget(self.table_scroll)
        self._rebuild_entries()

    def _schedule_filter(self, *_args):
        if self._updating:
            return
        self._filter_timer.start()

    def _entry_visible(self, entry: LootEntry):
        if entry.hidden:
            return False
        kinds = self._selected_kinds()
        catalog_item = self._item_meta(entry.item_id)
        kind = catalog_item.kind if catalog_item is not None else ""
        if kinds and kind not in kinds:
            return False
        needle = self.item_search.text().strip().lower()
        if needle:
            name = catalog_item.name if catalog_item is not None else ""
            haystack = " ".join(
                [
                    entry.item_id,
                    item_base_section(entry.item_id),
                    name,
                    kind,
                ]
            ).lower()
            if needle not in haystack:
                return False
        return True

    def _clear_layout(self, layout):
        while layout.count():
            child = layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _rebuild_entries(self):
        if self._model is None:
            return
        if self._search_mode() == "global":
            self.stack.setCurrentWidget(self.results_page)
            return
        section = self._model.section(self._current_section_name)
        self._clear_layout(self.icons_grid)
        self._clear_layout(self.table_grid)
        self._tiles = []
        self._tile_natural_heights = []
        self._table_rows = []
        self._service_rows = []
        if section is None:
            self.section_header.setText("Секция не выбрана")
            return
        self._update_header(section)
        if section.group == "service":
            self._view_mode = "table"
            self.stack.setCurrentWidget(self.table_scroll)
            self._table_btn.setChecked(True)
            self._build_service_rows(section)
            return
        self._visible_entries = sorted(
            (
                entry
                for entry in section.entries
                if self._entry_visible(entry)
            ),
            key=lambda entry: (
                self._entry_display_name(
                    entry.item_id,
                    self._is_missing_section(entry.item_id),
                ).lower(),
                entry.item_id.lower(),
            ),
        )
        self.add_btn.setEnabled(True)
        if self._view_mode == "icons":
            self._build_icon_tiles(section)
        else:
            self._build_table_rows(section)

    def _update_header(self, section: LootSection):
        count = len(section.visible_entries)
        parts = [
            "<b>[%s]</b>" % section.name,
            "предметов: %d" % count,
        ]
        if section.hidden_count:
            parts.append("скрыто удалённых: %d" % section.hidden_count)
        self._apply_header_link_color()
        if section.parents:
            links = []
            for parent in section.parents:
                links.append(self._section_link_html(parent))
            parts.append("родители: " + ", ".join(links))
        children = []
        if self._model is not None:
            for other in self._model.sections:
                if any(
                    str(parent).lower() == section.name.lower()
                    for parent in other.parents
                ):
                    children.append(other.name)
        if children:
            links = [
                self._section_link_html(child) for child in children
            ]
            parts.append(
                "наследники (%d): %s" % (len(children), ", ".join(links))
            )
        self.section_header.setText(" • ".join(parts))

    def _link_color(self):
        return str(self._theme_color("link", "") or "")

    def _apply_header_link_color(self):
        color = self._link_color()
        if not color:
            return
        palette = self.section_header.palette()
        palette.setColor(QPalette.Link, QColor(color))
        palette.setColor(QPalette.LinkVisited, QColor(color))
        self.section_header.setPalette(palette)

    def _section_link_html(self, name):
        color = self._link_color()
        if color:
            return (
                '<a href="sec:%s" style="color: %s; '
                'text-decoration: none;">%s</a>' % (name, color, name)
            )
        return '<a href="sec:%s">%s</a>' % (name, name)

    def _on_header_link(self, link):
        prefix = "sec:"
        if str(link).startswith(prefix):
            self.select_section(str(link)[len(prefix):])

    def _badge_text(self, entry: LootEntry):
        if entry.badge_kind == "inherited":
            return "← %s" % (entry.badge_target or entry.source_section)
        if entry.badge_kind == "override":
            return "переопределено"
        return "локально"

    def _wire_badge(self, button, entry):
        if entry.badge_target and not entry.is_local:
            button.clicked.connect(
                lambda _checked=False, target=entry.badge_target: (
                    self.select_section(target)
                )
            )
        elif entry.is_override and entry.badge_target:
            button.clicked.connect(
                lambda _checked=False, target=entry.badge_target: (
                    self.select_section(target)
                )
            )
        else:
            button.setEnabled(False)

    def _make_entry_fields(self, section, entry):
        missing_section = self._is_missing_section(entry.item_id)
        base_id = item_base_section(entry.item_id)
        display_id = entry.item_id if missing_section else base_id
        name = self._entry_display_name(
            entry.item_id,
            missing_section,
        )
        chance_edit = QLineEdit(entry.raw_value)
        chance_edit.setFixedWidth(72)
        chance_edit.setToolTip("Шанс выпадения (0..1)")
        chance_edit.editingFinished.connect(
            lambda sec=section.name, item=entry.item_id,
            old=entry.raw_value, field=chance_edit: (
                self._commit_chance(sec, item, old, field)
            )
        )
        count_text = (
            self._model.count_for(entry.item_id)
            if self._model is not None else ""
        )
        count_edit = QLineEdit(count_text)
        count_edit.setFixedWidth(72)
        count_edit.setPlaceholderText("1, 1")
        count_edit.setToolTip(
            "Количество из [item_count] (общее для всех секций)"
        )
        count_edit.editingFinished.connect(
            lambda item=entry.item_id, old=count_text,
            field=count_edit: self._commit_count(item, old, field)
        )
        uses_edit = None
        uses_current, max_uses = self._entry_uses(entry.item_id)
        if max_uses > 1 and uses_current is not None:
            uses_edit = QLineEdit(str(uses_current))
            uses_edit.setFixedWidth(52)
            uses_edit.setToolTip(
                "Количество использований (1..%d)" % max_uses
            )
            uses_edit.editingFinished.connect(
                lambda sec=section.name, item=entry.item_id,
                old=str(uses_current), field=uses_edit: (
                    self._commit_uses(sec, item, old, field)
                )
            )
        badge = QPushButton(self._badge_text(entry))
        badge.setFlat(True)
        source = entry.source_section or section.name
        tooltip = "Источник: %s" % source
        if entry.is_override and entry.parent:
            tooltip += "\nПереопределяет: %s" % entry.parent
        elif (
            entry.parent
            and entry.parent.lower() != source.lower()
        ):
            tooltip += "\nЧерез родителя: %s" % entry.parent
        tooltip += "\nЦепочка: %s" % (
            " → ".join(entry.chain) or source
        )
        if uses_edit is not None:
            tooltip += "\nИспользований: %s из %d" % (
                uses_current,
                max_uses,
            )
        if missing_section:
            tooltip += "\nСекция [%s] отсутствует в system.ltx" % entry.item_id
        badge.setToolTip(tooltip)
        self._wire_badge(badge, entry)
        return (
            name,
            display_id,
            chance_edit,
            count_edit,
            uses_edit,
            badge,
            missing_section,
        )

    def _style_name_label(self, label, entry, missing_section):
        if not missing_section:
            return
        color = str(self._theme_color("accent", "") or "")
        if color:
            label.setStyleSheet("color: %s;" % color)
        label.setToolTip(
            "%s\nСекция отсутствует в system.ltx" % entry.item_id
        )

    def _compact_field_height(self):
        if self._field_height_cache <= 0:
            self._field_height_cache = QLineEdit().sizeHint().height()
        return self._field_height_cache

    def _build_icon_tiles(self, section):
        for entry in self._visible_entries:
            (
                name,
                display_id,
                chance_edit,
                count_edit,
                uses_edit,
                badge,
                missing_section,
            ) = self._make_entry_fields(section, entry)
            tile = QFrame()
            tile.setFrameShape(QFrame.StyledPanel)
            tile.setFixedWidth(210)
            tile.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            tile.setContextMenuPolicy(Qt.CustomContextMenu)
            tile.customContextMenuRequested.connect(
                lambda pos, item=entry.item_id, sec=section.name,
                widget=tile: self._context_menu(widget, pos, sec, item)
            )
            tile_layout = QVBoxLayout(tile)
            icon_label = QLabel()
            icon_label.setAlignment(Qt.AlignCenter)
            icon_label.setFixedSize(100, 100)
            image = self._images.get(item_base_section(entry.item_id))
            if isinstance(image, QImage) and not image.isNull():
                icon_label.setPixmap(
                    QPixmap.fromImage(image).scaled(
                        96, 96, Qt.KeepAspectRatio, Qt.SmoothTransformation
                    )
                )
            else:
                icon_label.setText("—")
            tile_layout.addWidget(icon_label)
            tile_layout.addStretch(1)
            title = QLabel(name)
            title.setWordWrap(True)
            title.setToolTip(display_id)
            self._style_name_label(title, entry, missing_section)
            tile_layout.addWidget(title)
            fields = QHBoxLayout()
            fields.addWidget(QLabel("Шанс"))
            fields.addWidget(chance_edit)
            tile_layout.addLayout(fields)
            counts = QHBoxLayout()
            counts.addWidget(QLabel("Кол-во"))
            counts.addWidget(count_edit)
            tile_layout.addLayout(counts)
            if uses_edit is not None:
                uses_row = QHBoxLayout()
                uses_row.addWidget(QLabel("Исп."))
                uses_row.addWidget(uses_edit)
                tile_layout.addLayout(uses_row)
            tile_layout.addWidget(badge)
            self._tiles.append(tile)
            self._tile_natural_heights.append(tile.sizeHint().height())
        self._relayout_icons()

    def _relayout_icons(self):
        if self._view_mode != "icons" or not self._tiles:
            return
        width = max(1, self.icons_scroll.viewport().width())
        columns = max(1, width // 220)
        while self.icons_grid.count():
            self.icons_grid.takeAt(0)
        for row_start in range(0, len(self._tiles), columns):
            row_tiles = self._tiles[row_start:row_start + columns]
            row_heights = self._tile_natural_heights[
                row_start:row_start + columns
            ]
            row_height = max(row_heights) if row_heights else 0
            for tile in row_tiles:
                if (
                    tile.minimumHeight() != row_height
                    or tile.maximumHeight() != row_height
                ):
                    tile.setFixedHeight(row_height)
        for index, tile in enumerate(self._tiles):
            row = index // columns
            column = index % columns
            self.icons_grid.addWidget(tile, row, column)

    def _build_table_rows(self, section):
        field_height = self._compact_field_height()
        for entry in self._visible_entries:
            (
                name,
                display_id,
                chance_edit,
                count_edit,
                uses_edit,
                badge,
                missing_section,
            ) = self._make_entry_fields(section, entry)
            row = QFrame()
            row.setFrameShape(QFrame.StyledPanel)
            row.setMinimumWidth(360)
            row.setContextMenuPolicy(Qt.CustomContextMenu)
            row.customContextMenuRequested.connect(
                lambda pos, item=entry.item_id, sec=section.name,
                widget=row: self._context_menu(widget, pos, sec, item)
            )
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(4, 2, 4, 2)
            name_label = QLabel(name)
            name_label.setToolTip(display_id)
            self._style_name_label(name_label, entry, missing_section)
            row_layout.addWidget(name_label, 1)
            row_layout.addWidget(chance_edit)
            row_layout.addWidget(count_edit)
            if uses_edit is not None:
                row_layout.addWidget(uses_edit)
            else:
                placeholder = QWidget()
                placeholder.setFixedSize(52, field_height)
                row_layout.addWidget(placeholder)
            row_layout.addWidget(badge)
            self._table_rows.append(row)
        self._relayout_table()

    def _relayout_table(self):
        if not self._table_rows:
            return
        width = max(1, self.table_scroll.viewport().width())
        columns = max(1, width // 380)
        columns = min(columns, len(self._table_rows))
        rows_per_column = int(
            math.ceil(len(self._table_rows) / float(columns))
        )
        while self.table_grid.count():
            self.table_grid.takeAt(0)
        for index, row in enumerate(self._table_rows):
            column = index // rows_per_column
            row_index = index % rows_per_column
            self.table_grid.addWidget(row, row_index, column, Qt.AlignTop)

    def _build_service_rows(self, section):
        self.add_btn.setEnabled(False)
        for key, value in section.raw_values:
            row = QFrame()
            row.setFrameShape(QFrame.StyledPanel)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(4, 2, 4, 2)
            key_label = QLabel(str(key))
            value_label = QLabel(str(value))
            value_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            layout.addWidget(key_label, 1)
            layout.addWidget(value_label)
            self._table_rows.append(row)
        self._relayout_table()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            if obj is self.icons_scroll.viewport():
                self._relayout_icons()
            elif obj is self.table_scroll.viewport():
                self._relayout_table()
        return super().eventFilter(obj, event)

    # -------------------------------------------------- правки
    def _commit_chance(self, section, item, old, field):
        if self._updating:
            return
        text = field.text().strip()
        if text == old:
            return
        if self._on_chance_edit is not None:
            self._on_chance_edit(section, item, text)

    def _commit_count(self, item, old, field):
        if self._updating:
            return
        text = field.text().strip()
        if text == old:
            return
        if self._on_count_edit is not None:
            self._on_count_edit(item, text)

    def _commit_uses(self, section, item, old, field):
        if self._updating:
            return
        text = field.text().strip()
        if text == old:
            return
        if self._on_uses_edit is not None:
            self._on_uses_edit(section, item, text)

    def _copy_text(self, text):
        if self._on_copy_text is not None:
            self._on_copy_text(str(text or ""))

    def _section_context_menu(self, pos):
        item = self.section_list.itemAt(pos)
        if item is None:
            return
        section_name = str(item.data(Qt.UserRole) or "")
        if not section_name:
            return
        menu = QMenu(self)
        copy_action = menu.addAction("Скопировать имя секции")
        copy_action.triggered.connect(
            lambda _checked=False, name=section_name: self._copy_text(name)
        )
        menu.exec_(self.section_list.viewport().mapToGlobal(pos))

    def _context_menu(self, widget, pos, section, item):
        menu = QMenu(self)
        copy_action = menu.addAction("Скопировать имя секции")
        copy_action.triggered.connect(
            lambda _checked=False, name=item: self._copy_text(name)
        )
        action = menu.addAction("Удалить предмет")
        action.triggered.connect(
            lambda _checked=False, sec=section, name=item: (
                self._on_delete_item(sec, name)
                if self._on_delete_item is not None else None
            )
        )
        menu.exec_(widget.mapToGlobal(pos))

    def _open_picker(self):
        section = (
            self._model.section(self._current_section_name)
            if self._model is not None else None
        )
        if section is None or section.group == "service":
            return
        dialog = ItemPickerDialog(self, self._catalog_items)
        if dialog.exec_() == QDialog.Accepted:
            item_id = dialog.selected_item()
            if item_id:
                self._open_add_dialog(item_id)

    def _open_add_dialog(self, item_id, section_name=None):
        if self._model is None or self._search_mode() == "global":
            return
        section = self._model.section(
            section_name or self._current_section_name
        )
        if section is None or section.group == "service":
            return
        meta = self._item_meta(item_id)
        if meta is None:
            item = PickerItem(
                section=str(item_id),
                name=str(item_id),
                kind="",
            )
        else:
            item = PickerItem(
                section=meta.section,
                name=meta.name,
                kind=meta.kind,
                max_uses=meta.max_uses,
            )
        dialog = AddItemDialog(
            self,
            item,
            section.name,
            self._model,
            images=self._images,
            theme_color=self._theme_color,
        )
        if dialog.exec_() == QDialog.Accepted:
            values = dialog.values()
            if values is None or self._on_add_item is None:
                return
            item_section, chance, count, uses, excluded = values
            self._on_add_item(
                section.name,
                item_section,
                chance,
                count,
                uses,
                excluded,
            )

    def _refresh_requested(self):
        if self._on_refresh is not None:
            self._on_refresh()

    # -------------------------------------------------- drag-and-drop
    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(ITEM_SECTION_MIME):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasFormat(ITEM_SECTION_MIME):
            data = decode_item_section(
                bytes(event.mimeData().data(ITEM_SECTION_MIME))
            )
            if data is not None:
                self._on_drop_data(data)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _on_drop_data(self, data):
        section = (
            self._model.section(self._current_section_name)
            if self._model is not None else None
        )
        if section is None or section.group == "service":
            return
        self._open_add_dialog(str(data.section))

    # -------------------------------------------------- диалог родителя
    def prompt_parent_edit(
        self,
        section_name,
        item_id,
        parent_value,
        inheritors,
    ):
        dialog = ParentEditDialog(
            self,
            section_name,
            item_id,
            parent_value,
            inheritors,
            theme_color=self._theme_color,
        )
        if dialog.exec_() != QDialog.Accepted:
            return None
        return dialog.values()

    def closeEvent(self, event):
        if self._on_window_closed is not None:
            self._on_window_closed()
        super().closeEvent(event)

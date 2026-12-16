# -*- coding: utf-8 -*-
"""Просмотр игровых предметов (модуль ``item_browser``).

Возможность модуля:

- ``Инструменты → Просмотр игровых предметов``;
- каталог собирается ядром из резолва ``system.ltx`` (с учётом
  ``mod_system_*.ltx``) через ``ctx.services``;
- иконки вырезаются из атласа ``icons_texture`` по ``inv_grid_*``;
- если текстура не найдена, показывается серый зачёркнутый круг 50×50.

Модуль не импортирует ``core``, ``ui`` и другие модули: только SDK и
PyQt для своего окна. Тяжёлая работа (резолв, разбор LTX, декодирование
DDS) выполняется в ``ctx.tasks``.
"""

from __future__ import annotations

import base64
import logging
import re
import time
from dataclasses import replace
from pathlib import Path

from sdk import (
    DEFAULT_SEARCH_DELAY_MS,
    HintTargetInfo,
    LANGUAGE_LOCALIZATION_TEXT,
    LANGUAGE_PLAIN,
    SURFACE_ENGINE_TEXT,
    SURFACE_PLAIN,
    TabSpec,
    WindowSpec,
)
from sdk.features.items import (
    ITEM_SECTION_MIME,
    ItemEntry,
    encode_item_section,
)
from sdk.features.documents import (
    engine_source_text,
    make_tab_id,
    parse_engine_text,
    section_at_line,
    section_block,
)
from sdk.contracts.events import Events

from PyQt5.QtCore import (
    QAbstractListModel,
    QMimeData,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QRectF,
    QSize,
    QSortFilterProxyModel,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt5.QtGui import (
    QColor,
    QDrag,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QTextCharFormat,
    QTextCursor,
)
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QShortcut,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

WINDOW_KEY = "item_browser.item_viewer"
WEAPON_SCOPES_WINDOW_KEY = "item_browser.weapon_scopes"
WEAPON_AMMO_WINDOW_KEY = "item_browser.weapon_ammo"

GRID_SIZE = 50
GALLERY_ICON_SIZE = 100
PLACEHOLDER_SIZE = 50

# Силуэт прицела из четвёртого изображения: чёрные пиксели превращены
# в альфа-маску 64×64, цвет задаёт тема приложения.
_SCOPE_ICON_MASK_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAACXBIWXMAAA7EAAAOxAGVKw4b"
    "AAACpUlEQVR4nO2YTUgVURTHf8ePTMHSokVugqgsSCorCyII2rRo28ZdEERLd0kUYev2"
    "LYN2QRCtA7GiRRL0AdHCKFokEhGRqVT2bzGjXaZ5+nwzb/Q55wcP5p57555z/3fuxzvg"
    "OI7jOI7jOI7jOE6pkbRFUvtqx5FE0oDyYyLsuynh6wCwS1K7pGZJHZL2S+qR1FLckIsj"
    "OagB4AjwFZgBBLQDs8AYcD9sLOkcsKNKX/fM7H2maOtAUoA+4DjRl/ET+AS0Ap3AVMr7"
    "F4HTVfqaknSnQt24mQ1V2U+uLAogyYBeotluA34DzcAG4A/wI6OvDcCJCnUzGfuumXAP"
    "2AS8BD4TiTAPdAMdwEbACo+uABYFMLNvZnaBaPAtRDPWGj8r/mXhFzBdoS5teRVC2s4+"
    "DPQAN4lm/TIwCXwAkNQPXAe2AftW4GuYaCml0SRpq5l9CY2SuoHdwJkV+FmOubAQ7gG"
    "XgK642Bk/G3CU6FQ4KakNuMr/x2c17F2ibhDolfQ9sG0H9sQxZP36Qh6EhcV1LekdsD"
    "NHR2uVU2Y2tlAIZ7KWWW00ZoHx0BAOel3u8gkmgMOhIRRgXV51E/QB10JDGT77EAEjo"
    "aFsAoyZ2ePQULYlMJI0lOkUeGJmo0ljmQS4kmYMBz1fUCCrwaiZPUqrKIsANypVhALke"
    "d9eKzwDzqat/QXCnX+uUqMGZRo4b2ZvlmoUCnCX6C8uwGbgWPz8FvgYtBskyhPWm3Hg"
    "FVFO4mAN7w8tN3io4f4vaZJ/QjXV0keV3AJuB+XXZpZ76ixT8JKeA/05xbIch8zsRd6d"
    "Zj37syZKV8LDenSaVYCnuURRHV2SmvPutKFuf2aW+12lkQSoyz0lqwBFZpHqclPNKkC"
    "RSdS2OE3uOI7jOI7jOI7jOI7jZOEvig3l7LMTWzoAAAAASUVORK5CYII="
)
_SCOPE_ICON_MASK = None

# Силуэт трёх патронов из изображения-маски: чёрные пиксели превращены
# в альфа-маску 64×64, цвет задаёт тема приложения.
_AMMO_ICON_MASK_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAACXBIWXMAAA9hAAAPYQGoP6dpAAAE"
    "jklEQVR4nN2bO48cRRSFv5kdv5HsNeZhzJpdr8zDL2zAGAsJLEsg4RxBQAARCQGJI/8DfgIEJnGC"
    "nDpxBhKSARFBRoCQkIUlIEFCgGAPQXdpe3qrum5NVffs+CS71X361u3T9bj3TjcUhKTdkr6XdNnA"
    "fVnS15KWjLavS3oz38seIeltVbhu4N6suRaxTkrakHS7jKc9QdKN+qbuRni7JP1Rcz8y2L1Wc/+S"
    "tLecxwUhaSzpnjZxvIN7ucG7Y7D9eYMfHTEpGBe0tQ483Gi/1MG92Pj/nKTdIaKkHcALgWuzUVKA"
    "C63280buTuB0B/cM0Bz2XXaTUVKA51rtcz1x2+0slBTg2Vbb+1QlHQKOWLg1zrbaK5L2J/oWREkB"
    "Trbay5Ie8/BOGa7tOjcGnklxrAtFBJD0INMLoMOTnmMnPMee6jDv4z9t8cuCUiPgODDyHPcJ4Nse"
    "D0va1z4o6QBwyGhjJpQSYC1wfNXIHQWOH8Mv7DGbW3GUEmA9cHw1gftEAvdozCErSgngW+xg62rf"
    "xX3ceD3AStQjI0oJEHJ06klJ2gMsB7i+ERAUy5pFxlBKgEcDxw96eL45DX5hDge4I+CAwa8o+p4C"
    "e4w8mA53HUICAGzZNWZBtgCSRsBDRnpopITQJUARlBoBoWGdi5KRam8djKkyOgvaUyKGXYn8ZJQQ"
    "YEcCd5JoO5WfjBICBIsZHqSOgN7LXyUEmAD/FrAzF5QQYJnwIjhqBSxdefxUYFMXP7v8K7JAljDy"
    "Gi3nG5gAlxrt1zvsXGq1LwAPdPBfiTlmQQkB3o2cfwNA0hrwagfviKRmVekduhfYKybvIighgK9g"
    "0YSr6J429Hfec10IL0bOm5AlQB0FxlZqlxBZQtfVxv8xu2uSsh9groEl4lGgO2/Z05triYU/dwEs"
    "+/RG/dcSA/w3o+2ZkStASg6Q2ldf+cUUek82MrAQAqRUZVIrOIM8nNxOUmL7lJwh1fbMGHIKpA7p"
    "hZgCKVDP/Jkw5Bpgzu3rAKtI1TeGXAEsT8ndiGXPXgIYjUYy2s6eJrkCWEphLqCxcPdB9boNthHQ"
    "lS2akCtASjnMWjeE6uYXYgqkDMFU7kLsAmPsq3WqAAuxC4D9xu7LOKCvSDA1apwZQ2yDs3AHw7YM"
    "hBLtZmHIXWA72N2CIQTYWYe2lr5cXGH1K/uns1wBLA7sp7oxy7B2P7Nb/fK9mpeEobJB65x2POsU"
    "mHtR1Hr9XmwiuNK5VbC55wLWJzUx9nVfj4AUnlWA7PeEtlsc4HYBq9257wKlMfgLFNstHXbvBFn9"
    "SqkxeDHkFLD05ZIgq1/ZSdMQgVAK192QVdjs3w6GLIlZuI5jHdop/Xsx1CIobGvApM4brGvL3KfA"
    "t8CfEc5t4CfgK4O9q3VJ/GfgXoT7I/CxwWYncgW4SPxpHQUewf/xRBvnJR2k+nbgbwO//UXZsJD0"
    "i2x4v/742YIPJX1j5P6eew+5kdRZ4D2qkbDK5juDG8CvwA/AF8CnVNPgLarP5lbYXMH/Ae4C3wG3"
    "gM+Am8AHVG+VrVN9d+B2ht+ohv+XwCeZ/vM/obiVQ++pLe4AAAAASUVORK5CYII="
)
_AMMO_ICON_MASK = None


def _tinted_mask_icon(mask, color=None):
    if mask.isNull():
        return QIcon()
    image = mask.copy()
    painter = QPainter(image)
    painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
    painter.fillRect(
        image.rect(),
        QColor(color) if color else QColor(0, 0, 0),
    )
    painter.end()
    return QIcon(QPixmap.fromImage(image))


def _scope_icon_mask():
    global _SCOPE_ICON_MASK
    if _SCOPE_ICON_MASK is None:
        image = QImage()
        image.loadFromData(
            base64.b64decode(_SCOPE_ICON_MASK_B64),
            "PNG",
        )
        _SCOPE_ICON_MASK = image
    return _SCOPE_ICON_MASK


def _scope_icon(color=None):
    """Иконка прицела: альфа-маска, окрашенная цветом темы."""
    return _tinted_mask_icon(_scope_icon_mask(), color)


def _ammo_icon_mask():
    global _AMMO_ICON_MASK
    if _AMMO_ICON_MASK is None:
        image = QImage()
        image.loadFromData(
            base64.b64decode(_AMMO_ICON_MASK_B64),
            "PNG",
        )
        _AMMO_ICON_MASK = image
    return _AMMO_ICON_MASK


def _ammo_icon(color=None):
    """Иконка трёх патронов: альфа-маска, окрашенная цветом темы."""
    return _tinted_mask_icon(_ammo_icon_mask(), color)

ENTRY_ROLE = Qt.UserRole + 1
SEARCH_ROLE = Qt.UserRole + 2
KIND_ROLE = Qt.UserRole + 3

_MISSING = object()
_PENDING_FETCH = object()

from .tasks import TaskRunnerMixin
from .weapon_ammo import (
    AMMO_CLASS_KEY,
    add_ammo_class_section,
    is_ammo_entry,
    is_selectable_ammo_entry,
    is_weapon_entry,
    remove_ammo_class_section,
    weapon_ammo_sections,
)

log = logging.getLogger(__name__)

_RESOLVED_TITLE_PREFIX = "[Res]"


def _document_display_title(title):
    """Имя исходного файла без визуального тега resolved-вкладки."""
    text = str(title or "").strip()
    if text.startswith(_RESOLVED_TITLE_PREFIX):
        return text[len(_RESOLVED_TITLE_PREFIX):].lstrip()
    return text


class KindListWidget(QListWidget):
    """Список kind, который не сбрасывает выбор по клику в пустоте."""

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.itemAt(event.pos()) is None:
            event.accept()
            return
        super().mousePressEvent(event)


class ItemGalleryView(QListView):
    """Галерея, из которой предмет можно перетащить другим модулям."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drag_start = None
        # Индекс под курсором должен пережить пересборку модели
        # (``set_catalog``/``clear``): обычный ``QModelIndex`` хранит
        # указатель на внутренние данные модели и после сброса становится
        # висячим — обращение к нему в mouseMoveEvent может уронить
        # процесс в Qt. ``QPersistentModelIndex`` сам инвалидируется.
        self._drag_index = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_start = event.pos()
            index = self.indexAt(event.pos())
            self._drag_index = (
                QPersistentModelIndex(index) if index.isValid() else None
            )
        else:
            self._drag_start = None
            self._drag_index = None
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        index = self._drag_index
        if (
            self._drag_start is not None
            and index is not None
            and index.isValid()
            and event.buttons() & Qt.LeftButton
            and (event.pos() - self._drag_start).manhattanLength()
            >= QApplication.startDragDistance()
        ):
            self._drag_start = None
            self._drag_index = None
            self._start_drag(index)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def startDrag(self, supportedActions):
        self._start_drag(self.currentIndex())

    def _start_drag(self, index):
        if index is None or not index.isValid():
            return

        entry = index.data(ENTRY_ROLE)
        if entry is None:
            return

        mime = QMimeData()
        mime.setData(
            ITEM_SECTION_MIME,
            encode_item_section(entry.section, entry.fields),
        )
        mime.setText(entry.section)

        drag = QDrag(self)
        drag.setMimeData(mime)

        icon = index.data(Qt.DecorationRole)
        if isinstance(icon, QIcon):
            pixmap = icon.pixmap(96, 96)
            if not pixmap.isNull():
                drag.setPixmap(pixmap)
                drag.setHotSpot(
                    QPoint(pixmap.width() // 2, pixmap.height() // 2)
                )

        drag.exec_(Qt.CopyAction)


class ItemFilterProxy(QSortFilterProxyModel):
    """Фильтр по тексту и набору выбранных kind."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._needle = ""
        self._kinds = None

    def set_filters(self, needle, kinds):
        needle = str(needle or "").strip().lower()
        new_kinds = None if kinds is None else set(kinds)

        if needle == self._needle and new_kinds == self._kinds:
            return

        self._needle = needle
        self._kinds = new_kinds
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        if not self._needle and self._kinds is None:
            return True

        model = self.sourceModel()
        if isinstance(model, ItemListModel):
            item = model.row_at(row)
            if item is None:
                return False
            if self._needle and self._needle not in item.search_text:
                return False
            if self._kinds is not None and item.kind not in self._kinds:
                return False
            return True

        index = model.index(row, 0, parent)
        if not index.isValid():
            return False

        if self._needle:
            haystack = str(index.data(SEARCH_ROLE) or "").lower()
            if self._needle not in haystack:
                return False

        if self._kinds is not None:
            kind = str(index.data(KIND_ROLE) or "")
            if kind not in self._kinds:
                return False

        return True


class _ItemRow:
    """Готовая строка каталога без Qt-объектов.

    Строки собирает фоновая задача; UI-поток только отдаёт их модели.
    ``icon`` создаётся лениво при первом обращении видимой строки.
    """

    __slots__ = (
        "entry",
        "label",
        "tooltip",
        "search_text",
        "kind",
        "icon",
        "scope_section",
    )

    def __init__(
        self,
        entry,
        label,
        tooltip,
        search_text,
        kind,
        scope_section="",
    ):
        self.entry = entry
        self.label = label
        self.tooltip = tooltip
        self.search_text = search_text
        self.kind = kind
        self.icon = None
        self.scope_section = scope_section


def _item_label(entry):
    """Короткая сводка полей прямо в списке предметов."""
    parts = []
    kind = entry.field("kind")
    weight = entry.field("inv_weight")
    cost = entry.field("cost")
    if kind:
        parts.append(str(kind))
    if weight:
        parts.append("вес %s" % weight)
    if cost:
        parts.append("цена %s" % cost)

    if not parts:
        return entry.section
    return "%s\n%s" % (entry.section, " • ".join(parts))


def _entry_tooltip(entry):
    parts = [entry.section]
    if entry.name_text:
        parts.append(entry.name_text)
    icon_texture = entry.field("icons_texture") or entry.icon_texture
    parts.append("icons_texture: %s" % icon_texture)
    parts.append(
        "inv_grid: x=%d, y=%d, %d×%d"
        % (
            entry.icon_x,
            entry.icon_y,
            entry.icon_width,
            entry.icon_height,
        )
    )
    if entry.icon_path is None:
        parts.append("Текстура не найдена")
    else:
        parts.append(str(entry.icon_path))
    return "\n".join(parts)


def _search_text(entry):
    """Строка для прокси-фильтра: секция и основные поля."""
    return " ".join(
        [
            entry.section,
            entry.field("kind") or "",
            entry.field("inv_name") or "",
            entry.field("description") or "",
            entry.field("$spawn") or "",
            getattr(entry, "name_text", "") or "",
            getattr(entry, "description_text", "") or "",
        ]
    ).lower()


def build_item_rows(entries, scope_groups=()):
    """Собрать строки каталога в фоне, без создания Qt-объектов.

    Прицельные варианты оружия не попадают в список отдельными строками:
    они ищутся через поисковую строку базового оружия и открываются в его
    окне прицелов.
    """
    entries = list(entries or ())
    by_section = {
        str(entry.section).lower(): entry for entry in entries
    }
    hidden_variants = set()
    extra_search = {}
    for group in scope_groups or ():
        base_key = str(group.base_section).lower()
        extras = extra_search.setdefault(base_key, [])
        for variant in group.variants:
            variant_key = str(variant.section).lower()
            hidden_variants.add(variant_key)
            extras.append(str(variant.section))
            extras.append(str(variant.scope_section))
            scope_entry = by_section.get(str(variant.scope_section).lower())
            if scope_entry is not None:
                extras.append(str(scope_entry.name_text or ""))
                extras.append(str(scope_entry.field("inv_name") or ""))

    rows = []
    for entry in sorted(entries, key=lambda item: item.section.lower()):
        entry_key = str(entry.section).lower()
        if entry_key in hidden_variants:
            continue
        search_text = _search_text(entry)
        extras = extra_search.get(entry_key)
        if extras:
            search_text = (
                search_text + " " + " ".join(extras)
            ).lower()
        rows.append(
            _ItemRow(
                entry=entry,
                label=_item_label(entry),
                tooltip=_entry_tooltip(entry),
                search_text=search_text,
                kind=(entry.field("kind") or "").strip(),
            )
        )
    return rows


def _scope_display_entry(variant, scope_entry):
    """Плоская проекция прицела для карточки в окне прицелов.

    Секция остаётся секцией варианта оружия (по ней идут правки), а
    название, иконка и мета берутся у секции прицела. В таблицу полей
    попадают только изменённые относительно базового оружия поля.
    """
    fields = tuple(variant.fields or ())
    if scope_entry is not None:
        return replace(
            scope_entry,
            section=variant.section,
            fields=fields,
            name_source=None,
            description_source=None,
            description_text="",
            description_key="",
            text_sources={},
        )
    return ItemEntry(
        section=variant.section,
        fields=fields,
        name_text=variant.scope_section,
    )


def build_scope_rows(variants, entries_by_section):
    """Строки окна прицелов: иконка и имя прицела, поля варианта."""
    rows = []
    for variant in variants or ():
        scope_key = str(variant.scope_section).lower()
        scope_entry = (entries_by_section or {}).get(scope_key)
        if scope_entry is not None:
            scope_name = (
                scope_entry.name_text
                or scope_entry.field("inv_name")
                or variant.scope_section
            )
            scope_id = scope_entry.section
        else:
            scope_name = variant.scope_section
            scope_id = variant.scope_section
        scope_name = str(scope_name or scope_id)
        if scope_name.lower() == str(scope_id).lower():
            label = "[%s]" % scope_id
        else:
            label = "%s\n[%s]" % (scope_name, scope_id)
        tooltip = "Прицел: [%s]\nВариант: [%s]" % (
            scope_id,
            variant.section,
        )
        if scope_name and scope_name.lower() != str(scope_id).lower():
            tooltip += "\n%s" % scope_name
        entry = _scope_display_entry(variant, scope_entry)
        search_text = " ".join(
            [
                str(variant.section),
                str(variant.scope_section),
                scope_name,
                label,
            ]
        ).lower()
        rows.append(
            _ItemRow(
                entry=entry,
                label=label,
                tooltip=tooltip,
                search_text=search_text,
                kind="",
                scope_section=str(scope_id),
            )
        )
    return rows


def _ammo_display_entry(section, entry):
    if entry is not None:
        return entry
    section = str(section or "")
    return ItemEntry(section=section, name_text=section)


def build_ammo_rows(
    ammo_entries,
    active_sections,
    entries_by_section=None,
    only_active=False,
):
    """Строки окна патронов оружия.

    ``ammo_entries`` — доступные для добавления патроны каталога.
    Текущие патроны оружия берутся из ``active_sections``; если секция
    патрона отсутствует в каталоге, строка всё равно показывается, чтобы
    её можно было удалить. Иконка и карточка переиспользуют уже
    загруженные секции/изображения окна просмотра предметов.
    """
    by_section = {}
    for key, entry in (entries_by_section or {}).items():
        if entry is not None:
            by_section[str(key or "").strip().lower()] = entry
    for entry in ammo_entries or ():
        if entry is not None and str(entry.section or "").strip():
            by_section.setdefault(str(entry.section).lower(), entry)

    active_tokens = []
    seen_active = set()
    for raw in active_sections or ():
        token = str(raw or "").strip()
        key = token.lower()
        if not key or key in seen_active:
            continue
        seen_active.add(key)
        active_tokens.append(token)

    if only_active:
        ordered_entries = [
            _ammo_display_entry(
                token,
                by_section.get(token.lower()),
            )
            for token in active_tokens
        ]
    else:
        ordered_entries = sorted(
            (
                entry
                for entry in (ammo_entries or ())
                if entry is not None
                and str(entry.section or "").strip()
            ),
            key=lambda item: str(item.section).lower(),
        )
        known = {
            str(entry.section).lower() for entry in ordered_entries
        }
        for token in active_tokens:
            key = token.lower()
            if key in known:
                continue
            ordered_entries.append(
                _ammo_display_entry(token, by_section.get(key))
            )
            known.add(key)

    rows = []
    for entry in ordered_entries:
        section = str(entry.section or "")
        entry_key = section.lower()
        name = (
            entry.name_text
            or entry.field("inv_name")
            or section
        )
        name = str(name or section)
        if name.lower() == entry_key:
            label = "[%s]" % section
        else:
            label = "%s\n[%s]" % (name, section)
        active = entry_key in seen_active
        if active:
            label += "\n• в оружии"
        tooltip_parts = [
            "Патрон: [%s]" % section,
            "В оружии: %s" % ("да" if active else "нет"),
        ]
        if name and name.lower() != entry_key:
            tooltip_parts.insert(1, name)
        label_text = str(label or "")
        search_text = " ".join(
            [
                _search_text(entry),
                section,
                name,
                label_text,
                "в оружии" if active else "",
            ]
        ).lower()
        rows.append(
            _ItemRow(
                entry=entry,
                label=label_text,
                tooltip="\n".join(tooltip_parts),
                search_text=search_text,
                kind=(entry.field("kind") or "").strip(),
            )
        )
    return rows


class ItemListModel(QAbstractListModel):
    """Лёгкая модель каталога: O(1) на применение готовых строк.

    В отличие от ``QStandardItemModel`` не создаёт по объекту на каждый
    предмет. Иконка строится только для видимой строки.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = []
        self._row_by_section = {}
        self._icon_provider = None

    def set_icon_provider(self, provider):
        self._icon_provider = provider

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row_index = index.row()
        if row_index < 0 or row_index >= len(self._rows):
            return None
        row = self._rows[row_index]

        if role == Qt.DisplayRole:
            return row.label
        if role == Qt.ToolTipRole:
            return row.tooltip
        if role == ENTRY_ROLE:
            return row.entry
        if role == SEARCH_ROLE:
            return row.search_text
        if role == KIND_ROLE:
            return row.kind
        if role == Qt.DecorationRole:
            if row.icon is None:
                if self._icon_provider is None:
                    return None
                row.icon = self._icon_provider(row.entry.section)
            return row.icon
        return None

    def set_rows(self, rows):
        self.beginResetModel()
        self._rows = list(rows or ())
        self._row_by_section = {
            str(row.entry.section).lower(): index
            for index, row in enumerate(self._rows)
        }
        self.endResetModel()

    def index_of(self, section):
        return self._row_by_section.get(str(section or "").lower(), -1)

    def entry_at(self, row_index):
        if row_index < 0 or row_index >= len(self._rows):
            return None
        return self._rows[row_index].entry

    def row_at(self, row_index):
        if row_index < 0 or row_index >= len(self._rows):
            return None
        return self._rows[row_index]

    def update_entry(self, section, entry):
        row_index = self.index_of(section)
        if row_index < 0:
            return False
        row = self._rows[row_index]
        old_section = str(row.entry.section)
        old_label = row.label
        old_tooltip = row.tooltip
        old_search = row.search_text
        old_kind = row.kind
        old_icon_path = row.entry.icon_path
        row.entry = entry
        row.label = _item_label(entry)
        row.tooltip = _entry_tooltip(entry)
        row.search_text = _search_text(entry)
        row.kind = (entry.field("kind") or "").strip()
        row.icon = None
        if old_section.lower() != str(entry.section).lower():
            self._row_by_section.pop(old_section.lower(), None)
            self._row_by_section[str(entry.section).lower()] = row_index
        roles = []
        if row.label != old_label:
            roles.append(Qt.DisplayRole)
        if row.tooltip != old_tooltip:
            roles.append(Qt.ToolTipRole)
        if row.search_text != old_search:
            roles.append(SEARCH_ROLE)
        if row.kind != old_kind:
            roles.append(KIND_ROLE)
        if entry.icon_path != old_icon_path:
            roles.append(Qt.DecorationRole)
        if roles:
            model_index = self.index(row_index, 0)
            self.dataChanged.emit(model_index, model_index, roles)
        return True

    def append_entry(self, entry):
        row_index = len(self._rows)
        self.beginInsertRows(QModelIndex(), row_index, row_index)
        self._rows.append(
            _ItemRow(
                entry=entry,
                label=_item_label(entry),
                tooltip=_entry_tooltip(entry),
                search_text=_search_text(entry),
                kind=(entry.field("kind") or "").strip(),
            )
        )
        self._row_by_section[str(entry.section).lower()] = row_index
        self.endInsertRows()
        return True

    def remove_section(self, section):
        row_index = self.index_of(section)
        if row_index < 0:
            return False
        self.beginRemoveRows(QModelIndex(), row_index, row_index)
        self._rows.pop(row_index)
        self._row_by_section = {
            str(row.entry.section).lower(): index
            for index, row in enumerate(self._rows)
        }
        self.endRemoveRows()
        return True

    def clear_icons(self):
        for row in self._rows:
            row.icon = None


def _image_from_region(region) -> QImage | None:
    """Превратить SDK-регион RGBA в самостоятельный QImage."""
    if region is None:
        return None
    if region.width <= 0 or region.height <= 0 or not region.rgba:
        return None

    image = QImage(
        region.rgba,
        region.width,
        region.height,
        region.width * 4,
        QImage.Format_RGBA8888,
    )
    if image.isNull():
        return None
    return image.copy()


def _placeholder_pixmap(color: str, size: int = PLACEHOLDER_SIZE) -> QPixmap:
    """Серый зачёркнутый круг — заглушка отсутствующей иконки."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)

    pen = QPen(QColor(color))
    pen.setWidth(2)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)

    margin = 6
    painter.drawEllipse(margin, margin, size - margin * 2, size - margin * 2)
    painter.drawLine(
        margin + 4,
        size - margin - 4,
        size - margin - 4,
        margin + 4,
    )
    painter.end()

    return pixmap


class CreateItemDialog(QDialog):
    """Выбор имени нового предмета и его родителя."""

    def __init__(
        self,
        parent_candidates=(),
        parent=None,
        attach_hints=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Создать предмет")
        self.resize(560, 240)
        self._attach_hints = attach_hints
        self._hints = None

        self._all_parents = sorted(
            {
                str(value).strip()
                for value in (parent_candidates or ())
                if str(value).strip()
            },
            key=str.lower,
        )

        layout = QVBoxLayout(self)

        layout.addWidget(QLabel("Имя секции предмета:"))
        self.section_edit = QLineEdit()
        self.section_edit.setPlaceholderText(
            "например, my_custom_medkit"
        )
        layout.addWidget(self.section_edit)

        self.no_parent = QCheckBox("Нет родителя")
        layout.addWidget(self.no_parent)

        layout.addWidget(QLabel("Родитель:"))
        self.parent_combo = QComboBox()
        self.parent_combo.setEditable(True)
        self.parent_combo.setInsertPolicy(QComboBox.NoInsert)
        self.parent_combo.addItems(self._all_parents)
        self.parent_combo.setMinimumContentsLength(28)
        self.parent_combo.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )

        line_edit = self.parent_combo.lineEdit()
        if line_edit is not None:
            line_edit.setPlaceholderText(
                "Выберите из списка или введите вручную"
            )
            completer = self.parent_combo.completer()
            if completer is not None:
                completer.setCompletionMode(QCompleter.InlineCompletion)
            if callable(self._attach_hints):
                self._hints = self._attach_hints(
                    line_edit,
                    target=HintTargetInfo(
                        surface=SURFACE_PLAIN,
                        language=LANGUAGE_PLAIN,
                        role="item.parent",
                    ),
                )
        layout.addWidget(self.parent_combo)

        hint = QLabel(
            "Все поля родителя будут добавлены в новую секцию "
            "с пустыми значениями. Родителя можно ввести вручную."
        )
        hint.setWordWrap(True)
        hint.setProperty("role", "muted")
        layout.addWidget(hint)

        self.no_parent.toggled.connect(self._on_no_parent_toggled)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel
        )
        buttons.button(QDialogButtonBox.Ok).setText("Создать")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.finished.connect(self._detach_hints)

    def _detach_hints(self, *_args):
        handle = self._hints
        self._hints = None
        if handle is not None:
            try:
                handle.detach()
            except Exception:
                log.exception("Не удалось отцепить подсказки родителя")

    def _on_no_parent_toggled(self, checked):
        self.parent_combo.setEnabled(not checked)
        if self._hints is not None:
            try:
                self._hints.set_enabled(not checked)
            except Exception:
                log.exception("Не удалось переключить подсказки родителя")

    def values(self):
        section = self.section_edit.text().strip()
        if self.no_parent.isChecked():
            return section, None
        parent = self.parent_combo.currentText().strip()
        return section, (parent or None)

    def accept(self):
        section = self.section_edit.text().strip()
        if not section:
            QMessageBox.warning(
                self,
                "Создать предмет",
                "Введите имя секции предмета.",
            )
            return

        if re.search(r"[\[\]:\r\n]", section):
            QMessageBox.warning(
                self,
                "Создать предмет",
                "Имя секции не должно содержать [ ], : или перевод строки.",
            )
            return

        if not self.no_parent.isChecked():
            parent = self.parent_combo.currentText().strip()
            if not parent:
                QMessageBox.warning(
                    self,
                    "Создать предмет",
                    "Выберите родителя, впишите его вручную "
                    "или отметьте «Нет родителя».",
                )
                return

        super().accept()

    def reject(self):
        super().reject()


class ItemViewerFeature(TaskRunnerMixin):
    """Запрашивает каталог у ядра и показывает окно модуля."""

    WINDOW_KEY = WINDOW_KEY

    def __init__(self, ctx, session, attach_hints=None):
        self.ctx = ctx
        self.session = session
        self._attach_hints = attach_hints
        self._window = None
        self._catalog = None
        self._images = {}
        self._entry_by_section = {}
        self._scope_groups = {}
        self._scope_field_keys = ()
        self._variant_to_base = {}
        self._variant_to_scope = {}
        self._scope_windows = {}
        self._ammo_windows = {}
        # Цвета ``%c[name]`` читаются в фоне вместе с каталогом.
        self._colors = {}
        # Каталог пересобирается лениво: после инвалидации system.ltx
        # окно остаётся живым, а данные обновляются при повторном
        # открытии или по кнопке «Обновить».
        self._catalog_stale = False
        self._project_id = ""
        self._show_on_done = False

        # Контекст редактирования system.ltx. Текст, источники и dirty
        # принадлежат живому resolved-документу; модуль хранит только
        # идентификаторы и заголовок для представления.
        self._root_path = None
        self._tab_id = ""
        self._title = ""

        # Открытые карточки и удержанные документы.
        self._cards = {}
        self._card_retains = set()
        self._retained = set()

        # Недавние XML-сохранения этого окна. Их текст уже применён к
        # карточке точечно; PROJECT_SAVED не должен помечать весь
        # каталог устаревшим только из-за перевода.
        self._own_text_paths = {}
        self._disposed = False

        # Пересборки карточки: single-flight обеспечивает TaskService по
        # operation_key; локальных in-flight-токенов и поколений нет.

        self._pending_sections = set()
        self._pending_cards = set()
        self._pending_full = False
        self._pending_focus_line = 0
        self._pending_drop_section = ""
        self._refresh_timer = (
            QTimer() if QApplication.instance() is not None else None
        )
        if self._refresh_timer is not None:
            self._refresh_timer.setSingleShot(True)
            self._refresh_timer.setInterval(250)
            self._refresh_timer.timeout.connect(self._flush_refresh)

        events = ctx.events
        self._doc_sub = events.subscribe(
            Events.RESOLVED_DOCUMENT_CHANGED,
            self._on_document_changed,
        )
        self._tab_sub = events.subscribe(
            Events.UI_TAB_CLOSED,
            self._on_tab_closed,
        )
        self._tree_sub = events.subscribe(
            Events.TREE_READY,
            self._on_tree_ready,
        )
        self._project_sub = events.subscribe(
            Events.PROJECT_CHANGED,
            self._on_project_changed,
            priority=-100,
        )
        self._project_saved_sub = events.subscribe(
            Events.PROJECT_SAVED,
            self._on_project_saved,
        )
        self._card_req_sub = self.ctx.ui.register_action_handler(
            Events.ITEM_CARD_REQUESTED,
            self._on_card_requested,
        )
        self._tab_req_sub = self.ctx.ui.register_action_handler(
            Events.UI_TAB_REQUESTED,
            self._on_tab_requested,
        )

    def _project_overlay(self):
        return self.ctx.ui.project_overlay()

    def _root_snapshot(
        self,
        draft,
        original_text,
        sources,
        overlay,
        resolved=False,
    ):
        """Собрать снимок корневого system.ltx из черновика и резолва."""
        has_overlay = bool(
            getattr(overlay, "source_files", None)
            or getattr(overlay, "resolved_edits", None)
        )
        if draft is not None:
            text = draft.text
            line_sources = tuple(draft.line_sources or sources or ())
            original = draft.original_text or original_text
            saved = draft.saved_text
        else:
            text = original_text
            line_sources = tuple(sources or ())
            original = original_text
            saved = original_text

        return {
            "text": text,
            "line_sources": tuple(line_sources),
            "original_text": original,
            "saved_text": saved,
            "has_overlay": has_overlay,
            "has_draft": draft is not None,
            "resolved": resolved,
        }

    def _color_definitions(self):
        """Уже прочитанные цвета ``%c[name]`` без I/O в UI-потоке."""
        return self._colors

    # -------------------------------------------------- жизненный цикл
    def show(self):
        """Показать окно; повторное открытие не пересобирает каталог."""
        self._disposed = False
        if self._window is not None:
            if self._catalog_stale and not self._window.isVisible():
                self._show_on_done = True
                self._start_catalog_build()
                return
            self._present_window()
            return
        self._show_on_done = True
        self._start_catalog_build()

    def refresh(self):
        """Принудительно пересобрать каталог по кнопке «Обновить»."""
        self._disposed = False
        self._show_on_done = False
        self._start_catalog_build()

    def _present_window(self):
        if self._window is None:
            return False
        self._window.set_refresh_pending(self._catalog_stale)
        return self.ctx.ui.open_window(
            WindowSpec(
                key=self.WINDOW_KEY,
                title="Просмотр предметов",
                kind="floating",
                state_key="item_browser.item_viewer",
            ),
            self._window,
        )

    def _start_catalog_build(self):
        if self.ctx.tasks.operation_active("items.catalog"):
            self.ctx.ui.log("Просмотр предметов уже выполняется.")
            if self._window is not None:
                self._present_window()
                self._show_on_done = False
            return

        dependencies = self._vfs_dependencies()
        waiting_for_vfs = "vfs.rebuild" in dependencies
        waiting_for_prebuild = "vfs.prebuild" in dependencies
        if waiting_for_vfs:
            self.ctx.ui.set_status("Предметы: ожидание сборки VFS…")
            self.ctx.ui.log(
                "Просмотр предметов: ожидание сборки VFS."
            )
        elif waiting_for_prebuild:
            self.ctx.ui.set_status("Предметы: ожидание предсборки VFS…")
            self.ctx.ui.log(
                "Просмотр предметов: ожидание предсборки VFS."
            )
        elif not self.session.has_tree:
            self.ctx.ui.show_error(
                "Дерево не построено: дождитесь окончания сборки."
            )
            return

        if not waiting_for_vfs and not waiting_for_prebuild:
            self.ctx.ui.set_status("Предметы: сборка каталога…")
            self.ctx.ui.log("Просмотр игровых предметов: сборка каталога…")

        overlay = self._project_overlay()
        overlay_token = str(self.ctx.ui.workspace_generation())
        project_id = self._project_id
        self._catalog_stale = False
        config_dir = getattr(self.session, "config_dir", None)
        build_started = time.perf_counter()
        self.ctx.ui.log(
            "Предметы: старт каталога (deps=%s, tree=%s)"
            % (
                ", ".join(dependencies) or "нет",
                "есть" if self.session.has_tree else "нет",
            )
        )

        def phase(log, label, started, details=""):
            elapsed = time.perf_counter() - started
            suffix = (": " + details) if details else ""
            log(
                "Предметы: %s — %.3f с%s"
                % (label, elapsed, suffix)
            )

        def work(log):
            forest = self.session.forest
            # Каталог только дожидается уже идущей предсборки VFS:
            # запускать фоновую предсборку при открытии окна нельзя.
            # Если кэш system.ltx устарел, assemble_resolved ниже сам
            # посчитает и закэширует нужный корень.
            wait_started = time.perf_counter()
            self.ctx.services.wait_prebuild(log, timeout=300)
            phase(log, "prebuild wait", wait_started)

            root = self.ctx.items.item_catalog_root(forest)
            rel = (
                self.ctx.services.relative_path(forest, root)
                if root is not None
                else ""
            )
            tab_id = make_tab_id("resolved", rel) if rel else ""
            title = "[Res]%s" % rel if rel else ""

            draft = (
                self.ctx.documents.resolved_draft(tab_id)
                if tab_id
                else None
            )
            original_text = ""
            sources = ()
            resolved = False
            if (
                draft is None
                and root is not None
                and forest is not None
            ):
                assemble_started = time.perf_counter()
                try:
                    original_text, sources = (
                        self.ctx.services.assemble_resolved(
                            root,
                            forest,
                            config_dir,
                            log=log,
                            overlay=overlay,
                        )
                    )
                    resolved = True
                except Exception as exc:
                    log("Предметы: резолв system.ltx недоступен: %s" % exc)
                phase(
                    log,
                    "assemble_resolved",
                    assemble_started,
                    "root=%s, строк=%d"
                    % (
                        Path(root).name if root is not None else "—",
                        str(original_text or "").count("\n") + 1,
                    ),
                )
            snapshot = self._root_snapshot(
                draft,
                original_text,
                sources,
                overlay,
                resolved=resolved,
            )
            text = snapshot["text"]
            line_sources = snapshot["line_sources"]
            original = snapshot["original_text"]
            saved = snapshot["saved_text"]

            catalog_started = time.perf_counter()
            if snapshot["has_draft"]:
                catalog = self.ctx.items.build_item_catalog(
                    forest,
                    log=log,
                    resolved_text=text,
                    overlay=overlay,
                )
            elif original:
                catalog = self.ctx.items.build_item_catalog(
                    forest,
                    log=log,
                    resolved_text=original,
                    reuse_snapshot_cache=not snapshot["has_overlay"],
                    overlay=overlay,
                )
            else:
                catalog = self.ctx.items.build_item_catalog(
                    forest,
                    log=log,
                    overlay=overlay,
                )
            phase(
                log,
                "build_item_catalog",
                catalog_started,
                "items=%d, sections=%d"
                % (
                    len(getattr(catalog, "items", ()) or ()),
                    len(getattr(catalog, "sections", ()) or ()),
                ),
            )

            # Ядро декодирует иконки пакетно: кэш регионов + пул процессов.
            # Модуль только превращает готовые RGBA в QImage.
            icons_started = time.perf_counter()
            icons = self.ctx.items.load_item_icons(
                catalog,
                log=log,
                progress=self.ctx.tasks.progress,
            )
            images = {
                icon.section: _image_from_region(icon)
                for icon in icons
            }
            phase(
                log,
                "icons",
                icons_started,
                "icons=%d" % len(images),
            )

            colors_started = time.perf_counter()
            try:
                colors = self.ctx.services.color_definitions(
                    forest,
                    overlay=overlay,
                    config_dir=config_dir,
                ) or {}
            except Exception as exc:
                log("Цвета движка недоступны: %s" % exc)
                colors = {}
            phase(
                log,
                "colors",
                colors_started,
                "colors=%d" % len(colors),
            )

            context = {
                "root_path": root,
                "tab_id": tab_id,
                "title": title,
                "text": text,
                "original_text": original,
                "saved_text": saved,
                "line_sources": line_sources,
            }
            phase(
                log,
                "catalog work",
                build_started,
                "tab=%s" % (tab_id or "—"),
            )
            # Строки списка строятся в ProcessExecutor (см. _on_done).
            return catalog, images, colors, context

        self._run_task(
            work,
            lambda result, err: self._on_done(
                result,
                err,
                project_id,
                overlay_token,
            ),
            operation_key="items.catalog",
            title="Каталог предметов",
            on_log=self._on_log,
            depends_on=self._vfs_dependencies,
            on_error=lambda exc: self.ctx.ui.log(
                "Предметы: не удалось запустить сборку каталога: %s" % exc
            ),
        )

    def refresh_theme(self):
        if self._window is not None:
            try:
                self._window.refresh_theme()
            except Exception:
                log.exception("Не удалось обновить тему окна предметов")
        for _tab_id, _section, card in list(self._cards.values()):
            try:
                card.refresh_theme()
            except Exception:
                log.exception("Не удалось обновить тему карточки предмета")
        for window in list(self._scope_windows.values()):
            try:
                window.refresh_theme()
            except Exception:
                log.exception("Не удалось обновить тему окна прицелов")
        for window in list(self._ammo_windows.values()):
            try:
                window.refresh_theme()
            except Exception:
                log.exception("Не удалось обновить тему окна патронов")

    def _mark_catalog_stale(self, reason=""):
        """Отметить каталог устаревшим без пересборки в UI-потоке."""
        self._catalog_stale = True
        if self._window is not None:
            self._window.set_refresh_pending(True)
        if reason:
            log.debug("Каталог предметов устарел: %s", reason)

    def _on_tree_ready(self, _payload=None):
        """Новый снимок VFS мог изменить резолв system.ltx."""
        self._mark_catalog_stale("готово новое дерево VFS")

    def _on_window_closed(self):
        """Пользователь скрыл окно: завершённая сборка его не откроет."""
        self._show_on_done = False

    def close(self):
        self._disposed = True
        self._show_on_done = False
        self._own_text_paths.clear()

        if self._window is not None:
            self.ctx.ui.close_module_window(self.WINDOW_KEY)
            self._window = None

        for base_key, window in list(self._scope_windows.items()):
            self._scope_windows.pop(base_key, None)
            try:
                self.ctx.ui.close_module_window(window.window_key)
            except Exception:
                pass
        for base_key, window in list(self._ammo_windows.items()):
            self._ammo_windows.pop(base_key, None)
            try:
                self.ctx.ui.close_module_window(window.window_key)
            except Exception:
                pass
        self._entry_by_section.clear()
        self._scope_groups.clear()
        self._scope_field_keys = ()
        self._variant_to_base.clear()
        self._variant_to_scope.clear()

        for tab_id in list(self._card_retains):
            card_tab_id = tab_id
            record = self._cards.get(card_tab_id)
            if record is not None:
                self.ctx.documents.release_resolved_document(record[0])
        self._cards.clear()
        self._card_retains.clear()

        for tab_id in list(self._retained):
            self.ctx.documents.release_resolved_document(tab_id)
        self._retained.clear()

        for sub in (
            getattr(self, "_doc_sub", None),
            getattr(self, "_tab_sub", None),
            getattr(self, "_card_req_sub", None),
            getattr(self, "_tab_req_sub", None),
            getattr(self, "_project_sub", None),
            getattr(self, "_project_saved_sub", None),
            getattr(self, "_tree_sub", None),
        ):
            if sub is not None and hasattr(sub, "unsubscribe"):
                try:
                    sub.unsubscribe()
                except Exception:
                    pass
        self._doc_sub = None
        self._tab_sub = None
        self._card_req_sub = None
        self._tab_req_sub = None
        self._tree_sub = None

    # -------------------------------------------------- фоновая задача
    def _on_log(self, message):
        self.ctx.ui.log(str(message))

    def _on_done(self, result, err, project_id, overlay_token):
        if self._disposed:
            return
        self._project_overlay()
        current_overlay_token = str(self.ctx.ui.workspace_generation())
        if (
            project_id != self._project_id
            or overlay_token != current_overlay_token
        ):
            # Результат собран для прежнего проекта/overlay: не создаём
            # из него resolved-документ и каталог.
            if self._window is None or self._show_on_done:
                self._start_catalog_build()
            else:
                self._mark_catalog_stale("смена проекта")
            return

        if err is not None:
            self._catalog_stale = True
            self._show_on_done = False
            self.ctx.ui.set_status("Ошибка")
            self.ctx.ui.log(
                "Ошибка просмотра предметов: %s" % err
            )
            self.ctx.ui.show_error(
                "Не удалось собрать список предметов:\n%s" % err
            )
            return

        catalog, images, colors, context = result
        self._start_catalog_rows(
            catalog,
            images,
            colors,
            context,
            project_id,
            overlay_token,
        )

    def _start_catalog_rows(
        self,
        catalog,
        images,
        colors,
        context,
        project_id,
        overlay_token,
    ):
        """Построить строки каталога вне UI/потока TaskService."""
        scope_groups = tuple(getattr(catalog, "scope_groups", ()) or ())
        items = tuple(getattr(catalog, "items", ()) or ())
        rows_started = time.perf_counter()

        def done(rows, error):
            if self._disposed:
                return
            self._project_overlay()
            if (
                project_id != self._project_id
                or overlay_token != str(self.ctx.ui.workspace_generation())
            ):
                if self._window is None or self._show_on_done:
                    self._start_catalog_build()
                else:
                    self._mark_catalog_stale("смена проекта")
                return
            if error is not None:
                self.ctx.ui.log(
                    "Предметы: не удалось построить строки каталога: %s"
                    % error
                )
                rows = build_item_rows(items, scope_groups)
            self.ctx.ui.log(
                "Предметы: строки каталога — %.3f с (rows=%d)"
                % (
                    time.perf_counter() - rows_started,
                    len(rows or ()),
                )
            )
            self._apply_catalog_ready(
                catalog,
                images,
                rows,
                colors,
                context,
            )

        launched = self._run_process(
            build_item_rows,
            items,
            scope_groups,
            on_done=done,
            operation_key="items.catalog:rows",
            title="Строки каталога предметов",
            on_error=lambda exc: self.ctx.ui.log(
                "Предметы: процессный сбор строк недоступен: %s" % exc
            ),
        )
        if launched is not False:
            return

        # Хост без ProcessExecutor (standalone/тесты): строим строки
        # здесь же, не создавая вторую задачу TaskService.
        try:
            rows = build_item_rows(items, scope_groups)
        except Exception as exc:
            done(None, exc)
        else:
            done(rows, None)

    def _apply_catalog_ready(self, catalog, images, rows, colors, context):
        self._catalog = catalog
        self._images = images or {}
        self._colors = colors or {}
        self._install_catalog_index(catalog)
        previous_tab = self._tab_id
        self._apply_context(context)
        self._ensure_root_document(context, previous_tab)

        self.ctx.ui.set_status(
            "Предметы: %d" % len(catalog.items),
            5000,
        )
        self.ctx.ui.log(
            "Предметы: %d секций из %s"
            % (
                len(catalog.items),
                catalog.source_path or "—",
            )
        )
        for warning in catalog.warnings:
            self.ctx.ui.log("Предметы: %s" % warning)

        if self._window is None:
            self._window = ItemViewerWindow(
                theme_color=self.ctx.ui.theme_color,
                color_defs=self._color_definitions,
                attach_hints=self._attach_hints,
                on_refresh=self.refresh,
                on_closed=self._on_window_closed,
                can_edit=self._can_edit,
                on_replace_line=lambda line, text: self._replace_line(
                    self._tab_id,
                    line,
                    text,
                ),
                on_delete_line=lambda line: self._delete_line(
                    self._tab_id,
                    line,
                ),
                on_insert_line=lambda line, text: self._insert_line(
                    self._tab_id,
                    line,
                    text,
                ),
                on_field_edit=lambda section, key, value: self._apply_field(
                    self._tab_id,
                    section,
                    key,
                    value,
                ),
                on_field_rename=lambda section, old_key, new_key, value: (
                    self._rename_field(
                        self._tab_id,
                        section,
                        old_key,
                        new_key,
                        value,
                    )
                ),
                on_text_edit=lambda section, field, value: (
                    self._apply_item_text(
                        self._tab_id,
                        section,
                        field,
                        value,
                    )
                ),
                on_go_to_line=lambda line: self._go_to_line(
                    self._tab_id,
                    line,
                ),
                on_save=self._save_now,
                on_create_item=self._create_item,
                on_open_card=lambda section: self.open_card(
                    self._tab_id,
                    section,
                ),
                on_open_text_source=self._open_text_source,
                on_undo=lambda: self.ctx.documents.undo_resolved_document(
                    self._tab_id
                ),
                on_redo=lambda: self.ctx.documents.redo_resolved_document(
                    self._tab_id
                ),
                document_title=self._title,
                defer_field_refresh=True,
                defer_entry_refresh=self._background_available(),
                on_request_entry=lambda section: self._request_entry_refresh(
                    self._tab_id,
                    section,
                ),
                has_scopes=self._has_weapon_scopes,
                on_open_scopes=lambda section: self._open_weapon_scopes(
                    self._tab_id,
                    section,
                ),
                has_ammo=self._has_weapon_ammo,
                on_open_ammo=lambda section: self._open_weapon_ammo(
                    self._tab_id,
                    section,
                ),
            )

        self._window.set_catalog(catalog, images, rows)
        self._sync_all_scope_windows()
        self._sync_all_ammo_windows()
        pending = self._pending_drop_section
        if pending:
            self._pending_drop_section = ""
            if self._window.select_section(pending):
                self.ctx.ui.log(
                    "Просмотр предметов: выбрана секция %s" % pending
                )
        # Инвалидация, пришедшая во время сборки, уже выставила
        # _catalog_stale; актуальные данные будут собраны при следующем
        # открытии/обновлении.
        self._window.set_refresh_pending(self._catalog_stale)
        if self._show_on_done:
            self._show_on_done = False
            self._present_window()

    # -------------------------------------------------- прицелы оружия
    def _install_catalog_index(self, catalog):
        entries = {}
        for entry in (getattr(catalog, "items", ()) or ()):
            entries[str(entry.section).lower()] = entry
        groups = {}
        variant_to_base = {}
        variant_to_scope = {}
        for group in (getattr(catalog, "scope_groups", ()) or ()):
            base = str(group.base_section or "")
            base_key = base.lower()
            if not base_key:
                continue
            groups[base_key] = group
            for variant in group.variants:
                variant_key = str(variant.section or "").lower()
                if not variant_key:
                    continue
                variant_to_base[variant_key] = base
                variant_to_scope[variant_key] = str(
                    variant.scope_section or ""
                )
        self._entry_by_section = entries
        self._scope_groups = groups
        self._scope_field_keys = tuple(
            str(key)
            for key in (getattr(catalog, "scope_field_keys", ()) or ())
        )
        self._variant_to_base = variant_to_base
        self._variant_to_scope = variant_to_scope

    def _canonical_section(self, section):
        section = str(section or "").strip()
        if not section:
            return ""
        mapping = getattr(self, "_variant_to_base", {}) or {}
        return mapping.get(section.lower(), section)

    def _has_weapon_scopes(self, section):
        return (
            str(section or "").strip().lower() in self._scope_groups
        )

    def _scope_image_for(self, section):
        key = str(section or "").strip().lower()
        scope_key = self._variant_to_scope.get(key, key)
        return self._images.get(scope_key)

    def _scope_window_key(self, base_section):
        return "%s:%s" % (
            WEAPON_SCOPES_WINDOW_KEY,
            str(base_section or "").strip().lower(),
        )

    def _scope_rows_for_group(self, group):
        return build_scope_rows(
            group.variants,
            self._entry_by_section,
        )

    def _scope_window_callbacks(self, tab_id):
        return {
            "get_image": self._scope_image_for,
            "can_edit": lambda: self._can_edit_tab(tab_id),
            "on_field_edit": lambda section, key, value: self._apply_field(
                tab_id,
                section,
                key,
                value,
            ),
            "on_refresh": self.refresh,
        }

    def _open_weapon_scopes(self, tab_id, base_section):
        base_section = self._canonical_section(base_section)
        base_key = base_section.lower()
        group = self._scope_groups.get(base_key)
        if group is None:
            return False
        window = self._scope_windows.get(base_key)
        if window is None:
            from_scope_callback = lambda: self._on_scope_window_closed(
                base_key
            )
            window = WeaponScopesWindow(
                base_section=base_section,
                theme_color=self.ctx.ui.theme_color,
                color_defs=self._color_definitions,
                attach_hints=self._attach_hints,
                on_closed=from_scope_callback,
                **self._scope_window_callbacks(tab_id),
            )
            self._scope_windows[base_key] = window
        window.set_scope_rows(
            base_section,
            self._entry_by_section.get(base_key),
            self._scope_rows_for_group(group),
        )
        spec = WindowSpec(
            key=self._scope_window_key(base_section),
            title="Прицелы: %s" % base_section,
            kind="floating",
            state_key=WEAPON_SCOPES_WINDOW_KEY,
        )
        if not self.ctx.ui.open_window(spec, window):
            self._scope_windows.pop(base_key, None)
            return False
        return True

    def _on_scope_window_closed(self, base_key):
        self._scope_windows.pop(str(base_key or "").lower(), None)

    def _sync_scope_window(self, base_key):
        base_key = str(base_key or "").lower()
        window = self._scope_windows.get(base_key)
        if window is None:
            return
        group = self._scope_groups.get(base_key)
        if group is None:
            self._scope_windows.pop(base_key, None)
            try:
                self.ctx.ui.close_module_window(window.window_key)
            except Exception:
                pass
            return
        window.set_scope_rows(
            group.base_section,
            self._entry_by_section.get(base_key),
            self._scope_rows_for_group(group),
        )

    def _sync_all_scope_windows(self):
        for base_key in list(self._scope_windows):
            self._sync_scope_window(base_key)

    def _recompute_scope_group(self, base_key):
        base_key = str(base_key or "").lower()
        group = self._scope_groups.get(base_key)
        base_entry = self._entry_by_section.get(base_key)
        if group is None or base_entry is None:
            return group
        updated_variants = []
        changed = False
        for variant in group.variants:
            variant_entry = self._entry_by_section.get(
                str(variant.section).lower()
            )
            if variant_entry is None:
                updated_variants.append(variant)
                continue
            try:
                updated = self.ctx.items.build_weapon_scope_variant(
                    base_entry,
                    variant_entry,
                    variant.scope_section,
                    self._scope_field_keys,
                )
            except Exception:
                updated = None
            if updated is None:
                updated_variants.append(variant)
                continue
            if updated != variant:
                changed = True
            updated_variants.append(updated)
        if changed:
            group = replace(group, variants=tuple(updated_variants))
            self._scope_groups[base_key] = group
        return group

    def _refresh_scopes_for_section(self, section, entry):
        section_key = str(section or "").strip().lower()
        if not section_key:
            return
        affected = set()
        if section_key in self._variant_to_base:
            affected.add(self._variant_to_base[section_key].lower())
        if section_key in self._scope_groups:
            affected.add(section_key)
        for base_key, group in list(self._scope_groups.items()):
            if any(
                str(variant.scope_section).lower() == section_key
                for variant in group.variants
            ):
                affected.add(base_key)
        for base_key in affected:
            self._recompute_scope_group(base_key)
            self._sync_scope_window(base_key)

    # -------------------------------------------------- патроны оружия
    def _has_weapon_ammo(self, section):
        canonical = self._canonical_section(section)
        key = str(canonical or "").strip().lower()
        if not key:
            return False
        return is_weapon_entry(self._entry_by_section.get(key))

    def _ammo_image_for(self, section):
        text = str(section or "")
        image = self._images.get(text)
        if image is None:
            image = self._images.get(text.lower())
        return image

    def _catalog_ammo_entries(self):
        entries = [
            entry
            for entry in self._entry_by_section.values()
            if is_selectable_ammo_entry(entry)
        ]
        entries.sort(key=lambda item: str(item.section).lower())
        return tuple(entries)

    def _ammo_window_key(self, base_section):
        return "%s:%s" % (
            WEAPON_AMMO_WINDOW_KEY,
            str(base_section or "").strip().lower(),
        )

    def _ammo_rows_for_weapon(self, base_entry, only_active):
        if base_entry is None:
            return ()
        return build_ammo_rows(
            self._catalog_ammo_entries(),
            weapon_ammo_sections(base_entry),
            entries_by_section=self._entry_by_section,
            only_active=bool(only_active),
        )

    def _ammo_window_callbacks(self, tab_id, base_section):
        return {
            "get_image": self._ammo_image_for,
            "can_edit": lambda: self._can_edit_tab(tab_id),
            "on_add_ammo": lambda section: self._change_weapon_ammo(
                tab_id,
                base_section,
                section,
                add=True,
            ),
            "on_remove_ammo": lambda section: self._change_weapon_ammo(
                tab_id,
                base_section,
                section,
                add=False,
            ),
            "on_refresh": self.refresh,
        }

    def _open_weapon_ammo(self, tab_id, base_section):
        base_section = self._canonical_section(base_section)
        base_key = str(base_section or "").strip().lower()
        base_entry = self._entry_by_section.get(base_key)
        if not self._has_weapon_ammo(base_section):
            return False
        window = self._ammo_windows.get(base_key)
        if window is None:
            closed_callback = lambda: self._on_ammo_window_closed(
                base_key
            )
            window = WeaponAmmoWindow(
                base_section=str(base_entry.section or base_section),
                theme_color=self.ctx.ui.theme_color,
                color_defs=self._color_definitions,
                attach_hints=self._attach_hints,
                on_closed=closed_callback,
                **self._ammo_window_callbacks(tab_id, base_section),
            )
            self._ammo_windows[base_key] = window
        self._sync_ammo_window(base_key, base_entry)
        spec = WindowSpec(
            key=self._ammo_window_key(base_section),
            title="Патроны: %s" % base_section,
            kind="floating",
            state_key=WEAPON_AMMO_WINDOW_KEY,
        )
        if not self.ctx.ui.open_window(spec, window):
            self._ammo_windows.pop(base_key, None)
            return False
        return True

    def _on_ammo_window_closed(self, base_key):
        self._ammo_windows.pop(str(base_key or "").lower(), None)

    def _sync_ammo_window(self, base_key, base_entry=None):
        base_key = str(base_key or "").strip().lower()
        window = self._ammo_windows.get(base_key)
        if window is None:
            return
        if base_entry is None:
            base_entry = self._entry_by_section.get(base_key)
        if base_entry is None or not is_weapon_entry(base_entry):
            self._ammo_windows.pop(base_key, None)
            try:
                self.ctx.ui.close_module_window(window.window_key)
            except Exception:
                pass
            return
        active = weapon_ammo_sections(base_entry)
        window.set_ammo_data(
            str(base_entry.section or window.base_section),
            base_entry,
            active,
            self._ammo_rows_for_weapon(base_entry, True),
            self._ammo_rows_for_weapon(base_entry, False),
        )

    def _sync_all_ammo_windows(self):
        for base_key in list(self._ammo_windows):
            self._sync_ammo_window(base_key)

    def _refresh_ammo_for_section(self, section, entry):
        section_key = str(section or "").strip().lower()
        if not section_key:
            return
        window = self._ammo_windows.get(section_key)
        if window is not None:
            self._sync_ammo_window(section_key, entry)
            return
        if entry is not None and is_ammo_entry(entry):
            self._sync_all_ammo_windows()

    def _change_weapon_ammo(
        self,
        tab_id,
        base_section,
        ammo_section,
        add=True,
    ):
        if not self._can_edit_tab(tab_id):
            return False
        base_entry = self._entry_by_section.get(
            str(base_section or "").strip().lower()
        )
        if base_entry is None or not is_weapon_entry(base_entry):
            return False
        current = base_entry.field(AMMO_CLASS_KEY) or ""
        if add:
            new_value, changed = add_ammo_class_section(
                current,
                ammo_section,
            )
        else:
            new_value, changed = remove_ammo_class_section(
                current,
                ammo_section,
            )
        if not changed:
            return False
        return bool(
            self._apply_field(
                tab_id,
                str(base_entry.section or base_section),
                AMMO_CLASS_KEY,
                new_value,
            )
        )

    # -------------------------------------------------- редактирование
    def _apply_context(self, context):
        self._root_path = context.get("root_path")
        self._tab_id = str(context.get("tab_id") or "")
        self._title = str(context.get("title") or "")

    @staticmethod
    def _saved_event_invalidates_catalog(event):
        """Сохранение LTX/XML может изменить резолв system.ltx."""
        path = getattr(event, "path", None)
        if path is None:
            return False
        path = Path(path)
        if path.name.lower() == "system.ltx":
            return True
        return path.suffix.lower() in (".ltx", ".xml")

    def _saved_event_matches_root(self, saved) -> bool:
        """Относится ли сохранение к текущему resolved-корню каталога."""
        if not self._tab_id:
            return False
        if getattr(saved, "kind", "") == "resolved":
            return str(getattr(saved, "key", "") or "") == self._tab_id
        path = getattr(saved, "path", None)
        if path is None or self._root_path is None:
            return False
        try:
            return self._same_path(path, self._root_path)
        except Exception:
            return False

    def _saved_event_covered_by_scope(self, saved) -> bool:
        """Частичное сохранение корня уже применено точечно по секциям."""
        if not self._saved_event_matches_root(saved):
            return False
        if bool(getattr(saved, "full", True)):
            return False
        return bool(getattr(saved, "sections", ()) or ())

    def _apply_saved_scope(self, saved_events):
        """Применить ``SavedDraft.sections/full`` к открытым карточкам."""
        root_events = [
            saved
            for saved in saved_events
            if self._saved_event_matches_root(saved)
        ]
        if not root_events:
            return
        full = any(bool(getattr(saved, "full", True)) for saved in root_events)
        sections = set()
        if not full:
            for saved in root_events:
                for section in getattr(saved, "sections", ()) or ():
                    section = str(section or "").strip().lower()
                    if section:
                        sections.add(section)
        if full:
            self._pending_full = True
            self.ctx.ui.log(
                "Предметы: сохранение требует полной пересборки"
            )
        elif sections:
            self._pending_sections.update(sections)
            self.ctx.ui.log(
                "Предметы: сохранение затронуло секции: %s"
                % ", ".join(sorted(sections))
            )
            for card_tab_id, record in list(self._cards.items()):
                root_tab, section, _card = record
                if root_tab == self._tab_id and section.lower() in sections:
                    self._pending_cards.add(card_tab_id)
        else:
            return

        if self._pending_sections or self._pending_full or self._pending_cards:
            if self._refresh_timer is not None:
                self._refresh_timer.start()
            else:
                self._flush_refresh()

    def _on_project_saved(self, event):
        """Отметить каталог устаревшим и обновить цвета после сохранения."""
        saved_events = (
            event if isinstance(event, (list, tuple)) else (event,)
        )
        now = time.monotonic()
        expired = [
            key
            for key, stamp in self._own_text_paths.items()
            if now - stamp > 30.0
        ]
        for key in expired:
            self._own_text_paths.pop(key, None)
        external = []
        for saved in saved_events:
            path = getattr(saved, "path", None)
            key = self._path_key(path) if path is not None else ""
            saved_at = self._own_text_paths.get(key)
            if saved_at is not None:
                self._own_text_paths.pop(key, None)
                if now - saved_at <= 30.0:
                    # Это наш XML-черновик: карточка уже обновляется
                    # точечно через RESOLVED_DOCUMENT_CHANGED.
                    continue
            external.append(saved)
        self._apply_saved_scope(external)
        if any(
            self._saved_event_invalidates_catalog(saved)
            and not self._saved_event_covered_by_scope(saved)
            for saved in external
        ):
            self._mark_catalog_stale("сохранён LTX/XML проекта")

        forest = self.session.forest if self.session is not None else None
        if forest is None:
            return
        overlay = self._project_overlay()
        config_dir = getattr(self.session, "config_dir", None)

        def work(_log):
            try:
                return self.ctx.services.color_definitions(
                    forest,
                    overlay=overlay,
                    config_dir=config_dir,
                ) or {}
            except Exception:
                return {}

        def done(colors, error):
            if error is not None or not colors:
                return
            self._colors = colors
            cards = []
            if self._window is not None:
                cards.append(getattr(self._window, "card", None))
            cards.extend(
                card for _tab, _section, card in self._cards.values()
            )
            for card in cards:
                refresh = getattr(card, "refresh_color_suggestions", None)
                if callable(refresh):
                    refresh()

        self._run_task(
            work,
            done,
            operation_key="items.colors",
            title="Цвета предметов",
        )

    def _on_project_changed(self, project):
        """Перерезолвить корневой документ каталога для нового проекта.

        Платформа освобождает все живые resolved-документы при смене
        проекта. Модуль не хранит текст документа сам: он заново
        резолвит system.ltx с overlay нового проекта в фоновой задаче и
        передаёт свежий снимок в общий реестр документов. Если документ
        уже восстановлен другим владельцем, второй не создаётся.
        """
        # Смена проекта меняет overlay, а значит и резолв system.ltx.
        self._project_id = str(
            getattr(project, "project_id", "") or ""
        )
        self._mark_catalog_stale("смена проекта")
        # Удержания относились к освобождённым документам.
        self._retained.clear()
        if self._disposed or not self._tab_id or self._root_path is None:
            return
        if not self.ctx.ui.is_project_active():
            return
        if self.ctx.documents.has_resolved_document(self._tab_id):
            return
        self._reload_root_document(project)

    def _reload_root_document(self, project):
        """Перерезолвить корневой resolved-документ после смены проекта."""
        tab_id = self._tab_id
        root_path = self._root_path
        title = self._title
        session = self.session
        forest = session.forest if session is not None else None
        config_dir = (
            getattr(session, "config_dir", None)
            if session is not None
            else None
        )
        overlay = self._project_overlay()
        overlay_token = str(self.ctx.ui.workspace_generation())
        project_id = str(getattr(project, "project_id", "") or "")

        def work(log):
            if root_path is None or forest is None:
                return None
            draft = (
                self.ctx.documents.resolved_draft(tab_id)
                if tab_id
                else None
            )
            original_text = ""
            sources = ()
            resolved = False
            try:
                original_text, sources = self.ctx.services.assemble_resolved(
                    root_path,
                    forest,
                    config_dir,
                    log=log,
                    overlay=overlay,
                )
                resolved = True
            except Exception as exc:
                log("Предметы: резолв system.ltx недоступен: %s" % exc)
            snapshot = self._root_snapshot(
                draft,
                original_text,
                sources,
                overlay,
                resolved=resolved,
            )
            if not snapshot["resolved"] and not snapshot["has_draft"]:
                return None
            return snapshot

        def done(snapshot, error):
            if self._disposed:
                return
            self._project_overlay()
            current_overlay_token = str(
                self.ctx.ui.workspace_generation()
            )
            if (
                project_id != self._project_id
                or overlay_token != current_overlay_token
            ):
                return
            if error is not None:
                self.ctx.ui.log(
                    "Предметы: не удалось перерезолвить system.ltx: %s"
                    % error
                )
                return
            if snapshot is None or not self.ctx.ui.is_project_active():
                return
            if self.ctx.documents.has_resolved_document(tab_id):
                # Документ уже восстановлен платформой/base: не создаём
                # второго владельца и не перезаписываем его.
                self._retain(tab_id)
                return
            self._ensure_root_document(
                {
                    "root_path": root_path,
                    "tab_id": tab_id,
                    "title": title,
                    "text": snapshot["text"],
                    "original_text": snapshot["original_text"],
                    "line_sources": snapshot["line_sources"],
                },
                None,
            )

        operation_key = "items.root-resolve:%s:%s:%s" % (
            self._path_key(root_path),
            project_id,
            overlay_token,
        )
        self._run_task(
            work,
            done,
            operation_key=operation_key,
            title="Резолв system.ltx",
            on_error=lambda exc: self.ctx.ui.log(
                "Предметы: не удалось запустить резолв system.ltx: %s"
                % exc
            ),
        )

    # -------------------------------------------------- документ и карточки
    def _ensure_root_document(self, context, previous_tab):
        tab_id = str(context.get("tab_id") or "")
        root_path = context.get("root_path")
        if not tab_id or root_path is None:
            return
        if not self.ctx.documents.has_resolved_document(tab_id):
            update_document = self.ctx.documents.update_resolved_draft
            applied = update_document(
                tab_id,
                root_path,
                self._title,
                str(context.get("original_text") or ""),
                str(context.get("text") or ""),
                tuple(context.get("line_sources") or ()),
            )
            if not applied:
                self.ctx.ui.log(
                    "Предметы: не удалось применить resolved-документ %s"
                    % tab_id
                )
        if previous_tab and previous_tab != tab_id:
            self._release(previous_tab)
        self._retain(tab_id)

    def _retain(self, tab_id):
        tab_id = str(tab_id or "")
        if not tab_id or tab_id in self._retained:
            return
        if self.ctx.documents.retain_resolved_document(tab_id):
            self._retained.add(tab_id)

    def _release(self, tab_id):
        tab_id = str(tab_id or "")
        if tab_id not in self._retained:
            return
        self.ctx.documents.release_resolved_document(tab_id)
        self._retained.discard(tab_id)

    def _background_available(self):
        """Есть ли штатный TaskService для фоновых пересборок."""
        return self.ctx.tasks is not None

    def _path_key(self, path):
        return self.ctx.paths.key(path)

    def _known_entry(self, tab_id, section):
        """Уже показанная проекция без обращения к документу."""
        tab_id = str(tab_id or "")
        wanted = str(section or "").lower()
        if not tab_id or not wanted:
            return None

        if self._window is not None and tab_id == self._tab_id:
            entry = self._window.entry_for_section(wanted)
            if entry is not None:
                return entry

        for root_tab, card_section, card in list(self._cards.values()):
            if root_tab != tab_id:
                continue
            if str(card_section).lower() != wanted:
                continue
            try:
                entry = card.entry()
            except Exception:
                entry = None
            if entry is not None:
                return entry
        return None

    def _has_card_view(self, tab_id, section):
        """Есть ли для секции настоящая карточка (а не тестовый дублёр)."""
        tab_id = str(tab_id or "")
        wanted = str(section or "").lower()
        if self._window is not None and tab_id == self._tab_id:
            return True
        for root_tab, card_section, card in self._cards.values():
            if root_tab != tab_id:
                continue
            if str(card_section).lower() != wanted:
                continue
            if isinstance(card, ItemCardView):
                return True
        return False

    def _request_entry_refresh(self, tab_id, section):
        """Пересобрать проекцию предмета без блокировки UI-потока.

        Single-flight по ``operation_key`` выполняет ``TaskService``:
        повторный запрос на ту же пару (вкладка, секция) не создаёт
        дубль и подписывает свой ``on_done`` на активную операцию.
        """
        tab_id = str(tab_id or "")
        section = str(section or "")
        if not tab_id or not section or self._disposed:
            return

        if self._start_entry_build(tab_id, section):
            return

        if self._background_available():
            # В production не возвращаемся к синхронной сборке: лучше
            # оставить последнюю показанную проекцию, чем блокировать UI.
            self.ctx.ui.log(
                "Предметы: фоновая пересборка карточки [%s] недоступна"
                % section
            )
            entry = self._known_entry(tab_id, section)
            if entry is not None:
                self._apply_entry_refresh(tab_id, section, entry)
            return

    def _start_entry_build(self, tab_id, section):
        forest = self.session.forest if self.session else None
        overlay = self._project_overlay()
        project_id = self._project_id
        snapshot = self.ctx.documents.resolved_draft(tab_id)

        def finish(entry, error):
            if self._disposed or project_id != self._project_id:
                return
            if error is not None:
                self.ctx.ui.log(
                    "Предметы: не удалось обновить карточку [%s]: %s"
                    % (section, error)
                )
                entry = self._known_entry(tab_id, section)
            self._apply_entry_refresh(tab_id, section, entry)

        def build_from_block(block_text, offset):
            def work(_log):
                return self.ctx.items.build_item_entry_from_block(
                    forest,
                    block_text,
                    section,
                    offset,
                    overlay=overlay,
                )

            return self._run_task(
                work,
                finish,
                operation_key="items.entry-build:%s:%s" % (
                    tab_id,
                    section.lower(),
                ),
                title="Карточка предмета: %s" % section,
                on_error=lambda exc: self.ctx.ui.log(
                    "Предметы: фоновая пересборка карточки недоступна: %s"
                    % exc
                ),
            )

        if snapshot is not None:
            text = snapshot.text

            def section_done(found, error):
                if self._disposed or project_id != self._project_id:
                    return
                if error is not None or found is None:
                    if error is not None:
                        self.ctx.ui.log(
                            "Предметы: не удалось найти секцию [%s]: %s"
                            % (section, error)
                        )
                    finish(None, error)
                    return
                build_from_block(found[0], found[1])

            launched = self._run_process(
                section_block,
                text,
                section,
                on_done=section_done,
                operation_key="items.entry:%s:%s" % (
                    tab_id,
                    section.lower(),
                ),
                title="Карточка предмета: %s" % section,
                on_error=lambda exc: self.ctx.ui.log(
                    "Предметы: процессный поиск секции недоступен: %s" % exc
                ),
            )
            if launched is not False:
                return True

        def work(_log):
            if snapshot is None:
                return None
            found = section_block(snapshot.text, section)
            if found is None:
                return None
            return self.ctx.items.build_item_entry_from_block(
                forest,
                found[0],
                section,
                found[1],
                overlay=overlay,
            )

        launched = self._run_task(
            work,
            finish,
            operation_key="items.entry:%s:%s" % (
                tab_id,
                section.lower(),
            ),
            title="Карточка предмета: %s" % section,
            on_error=lambda exc: self.ctx.ui.log(
                "Предметы: фоновая пересборка карточки недоступна: %s"
                % exc
            ),
        )
        return launched is not False

    def _apply_entry_refresh(self, tab_id, section, entry):
        if self._disposed:
            return

        tab_id = str(tab_id or "")
        section = str(section or "")
        if entry is not None and section:
            self._entry_by_section[section.lower()] = entry
        self._refresh_scopes_for_section(section, entry)
        self._refresh_ammo_for_section(section, entry)
        if (
            self._window is not None
            and section.lower() not in self._variant_to_base
        ):
            try:
                self._window.update_section(section, entry)
            except Exception:
                pass

        for record in list(self._cards.values()):
            root_tab, card_section, card = record
            if (
                root_tab == tab_id
                and str(card_section).lower() == section.lower()
            ):
                try:
                    card.refresh(entry)
                except Exception:
                    pass

    def _image(self, section):
        return self._images.get(section)

    def _document_title(self, tab_id):
        title = self.ctx.documents.resolved_document_title(tab_id)
        if title:
            return title
        if str(tab_id) == self._tab_id:
            return self._title
        return ""

    def _go_to_section(self, tab_id, section):
        entry = self._known_entry(tab_id, section)
        if entry is None:
            if self._background_available():
                self.ctx.ui.set_status(
                    "Карточка [%s] ещё загружается" % section,
                    3000,
                )
                self._request_entry_refresh(tab_id, section)
                return
            self.ctx.ui.set_status(
                "Карточка [%s] ещё загружается" % section,
                3000,
            )
            return
        line = entry.line_number if entry is not None else None
        self.ctx.documents.open_resolved_document(tab_id, line)

    def _on_document_changed(self, change):
        tab_id = str(getattr(change, "tab_id", "") or "")
        if not tab_id:
            return

        sections = tuple(
            str(section).lower()
            for section in (getattr(change, "sections", ()) or ())
        )
        full = bool(getattr(change, "full", False))
        if tab_id == self._tab_id:
            focus_line = int(getattr(change, "focus_line", 0) or 0)
            if focus_line:
                self._pending_focus_line = focus_line
            if full:
                self._pending_full = True
                self._mark_catalog_stale("system.ltx")
            elif sections:
                # Правка одной секции обновляется точечно через
                # _request_entry_refresh/_apply_entry_refresh; полный
                # каталог не пересобираем.
                self._pending_sections.update(sections)
            elif not focus_line:
                self._pending_full = True
                self._mark_catalog_stale("system.ltx")

        for card_tab_id, record in list(self._cards.items()):
            root_tab, section, _card = record
            if root_tab != tab_id:
                continue
            if full or not sections or section.lower() in sections:
                self._pending_cards.add(card_tab_id)

        if self._pending_sections or self._pending_full or self._pending_cards:
            if self._refresh_timer is not None:
                self._refresh_timer.start()
            else:
                self._flush_refresh()

    def _flush_refresh(self):
        full = self._pending_full
        sections = set(self._pending_sections)
        cards = set(self._pending_cards)
        focus_line = self._pending_focus_line

        self._pending_full = False
        self._pending_sections.clear()
        self._pending_cards.clear()
        self._pending_focus_line = 0

        if (
            not full
            and not sections
            and focus_line
            and self._tab_id
        ):
            # Разбор «какая секция под курсором» может построить
            # LTX-индекс на десятки мегабайт. Делаем это в фоне и
            # возвращаемся в _flush_refresh после готовности секции.
            self._pending_cards.update(cards)
            self._request_focus_section(focus_line)
            return

        requested = set()

        if (
            (self._window is not None or self._scope_windows)
            and self._tab_id
        ):
            if not full:
                for section in sections:
                    requested.add((self._tab_id, section.lower()))
                    self._request_entry_refresh(
                        self._tab_id,
                        section,
                    )

        for card_tab_id in cards:
            record = self._cards.get(card_tab_id)
            if record is None:
                continue
            root_tab, section, _card = record
            if (
                not full
                and sections
                and section.lower() not in sections
            ):
                continue
            if not full and not sections:
                continue
            key = (root_tab, str(section).lower())
            if key in requested:
                continue
            requested.add(key)
            # Пересборка идёт в фоне; карточка получит готовую
            # проекцию через _apply_entry_refresh.
            self._request_entry_refresh(root_tab, section)

    def _request_focus_section(self, focus_line):
        tab_id = self._tab_id
        if not tab_id:
            return

        def done(section, error):
            if error is not None or not section:
                return
            self._pending_sections.add(str(section).lower())
            self._flush_refresh()

        draft = self.ctx.documents.resolved_draft(tab_id)
        if draft is not None:
            # Разбор большого resolved-текста — в ProcessExecutor, а не
            # в потоке TaskService: иначе GIL блокирует UI.
            launched = self._run_process(
                section_at_line,
                draft.text,
                int(focus_line),
                on_done=done,
                operation_key="items.focus-section:%s:%d"
                % (tab_id, int(focus_line)),
                title="Секция под курсором",
                on_error=lambda exc: self.ctx.ui.log(
                    "Предметы: поиск секции не запущен: %s" % exc
                ),
            )
            if launched is not False:
                return

        def work(_log):
            return self.ctx.documents.resolved_section_at_line(
                tab_id,
                int(focus_line),
            )

        self._run_task(
            work,
            done,
            operation_key="items.focus-section:%s:%d"
            % (tab_id, int(focus_line)),
            title="Секция под курсором",
        )

    def _on_tab_closed(self, tab_id):
        record = self._cards.pop(str(tab_id), None)
        if record is None:
            return
        root_tab, _section, _card = record
        self.ctx.documents.release_resolved_document(root_tab)
        self._card_retains.discard(str(tab_id))

    def _on_card_requested(self, request):
        tab_id = str(getattr(request, "tab_id", "") or "")
        section = str(getattr(request, "section", "") or "")
        if not tab_id or not section:
            return False
        self.open_card(tab_id, section)
        return True

    def _on_tab_requested(self, tab_id):
        root_tab, separator, section = str(tab_id or "").partition(
            "#item:"
        )
        if not separator or not root_tab or not section:
            return False
        section = self._canonical_section(section)
        if not section:
            return False
        self.open_card(root_tab, section)
        return True

    @staticmethod
    def _card_title(section):
        return "[item]%s" % str(section)

    def open_card(self, tab_id, section):
        """Открыть карточку предмета как вкладку основного окна."""
        section = self._canonical_section(section)
        if not section:
            return

        card_tab_id = make_tab_id("item", section, parent=tab_id)
        title = self._card_title(section)
        existing = self._cards.get(card_tab_id)
        if existing is not None:
            self.ctx.ui.open_tab(
                TabSpec(
                    id=card_tab_id,
                    title=title,
                    kind="tool_tab",
                    close_policy="owner",
                ),
                existing[2],
            )
            entry = self._known_entry(tab_id, section)
            if entry is not None:
                existing[2].refresh(entry)
            else:
                existing[2].refresh()
            return

        self.ctx.documents.retain_resolved_document(tab_id)
        self._card_retains.add(card_tab_id)
        background = self._background_available()

        def current_entry():
            entry = self._known_entry(tab_id, section)
            if entry is not None:
                return entry
            return self.entry_for_section(section)

        card = ItemCardView(
            get_entry=current_entry,
            get_image=self._image,
            can_edit=lambda: self._can_edit_tab(tab_id),
            on_replace_line=lambda line, text: self._replace_line(
                tab_id,
                line,
                text,
            ),
            on_delete_line=lambda line: self._delete_line(
                tab_id,
                line,
            ),
            on_insert_line=lambda line, text: self._insert_line(
                tab_id,
                line,
                text,
            ),
            on_field_edit=lambda section, key, value: self._apply_field(
                tab_id,
                section,
                key,
                value,
            ),
            on_field_rename=lambda section, old_key, new_key, value: (
                self._rename_field(
                    tab_id,
                    section,
                    old_key,
                    new_key,
                    value,
                )
            ),
            on_text_edit=lambda section, field, value: (
                self._apply_item_text(
                    tab_id,
                    section,
                    field,
                    value,
                )
            ),
            on_go_to_line=lambda line: self._go_to_line(tab_id, line),
            on_save=self._save_now,
            on_undo=lambda: self.ctx.documents.undo_resolved_document(tab_id),
            on_redo=lambda: self.ctx.documents.redo_resolved_document(tab_id),
            on_open_document=lambda: self._go_to_section(
                tab_id,
                section,
            ),
            on_open_text_source=self._open_text_source,
            theme_color=self.ctx.ui.theme_color,
            color_defs=self._color_definitions,
            attach_hints=self._attach_hints,
            section=section,
            document_title=self._document_title(tab_id),
            preview=False,
            defer_field_refresh=True,
            on_request_entry=lambda value: self._request_entry_refresh(
                tab_id,
                value,
            ),
            sync_fetch=not background,
            has_scopes=self._has_weapon_scopes,
            on_open_scopes=lambda value: self._open_weapon_scopes(
                tab_id,
                value,
            ),
            has_ammo=self._has_weapon_ammo,
            on_open_ammo=lambda value: self._open_weapon_ammo(
                tab_id,
                value,
            ),
        )
        self._cards[card_tab_id] = (tab_id, section, card)
        self.ctx.ui.open_tab(
            TabSpec(
                id=card_tab_id,
                title=title,
                kind="tool_tab",
                close_policy="owner",
            ),
            card,
        )
        entry = self._known_entry(tab_id, section)
        if entry is not None:
            card.refresh(entry)
        else:
            card.refresh()

    def accept_item_section(self, data) -> bool:
        """Принять предметную секцию в viewer (capability dragdrop)."""
        section = self._canonical_section(
            str(getattr(data, "section", "") or "").strip()
        )
        if not section:
            return False
        if not self.session.has_tree:
            return False
        self.show()
        if self._tab_id:
            self.open_card(self._tab_id, section)
            return True
        self._pending_drop_section = section
        if self._window is not None and self._window.select_section(section):
            self._pending_drop_section = ""
        return True

    def _can_edit_tab(self, tab_id):
        if not self.ctx.ui.is_project_active():
            return False
        if self.ctx.documents.has_resolved_document(tab_id):
            return True
        return bool(
            str(tab_id) == self._tab_id
            and self._root_path is not None
        )

    # -------------------------------------------------- правка
    def _same_path(self, left, right):
        return self.ctx.paths.same(left, right)

    def _new_file_for_line(
        self,
        tab_id,
        line_number,
        snapshot=None,
        overlay=None,
    ):
        if overlay is None:
            overlay = self._project_overlay()
        if overlay is None or snapshot is None:
            return None
        text = snapshot.text
        sources = tuple(snapshot.line_sources or ())

        new_files = {
            Path(path) for path in (overlay.new_files or ())
        }
        if not new_files:
            return None

        index = int(line_number) - 1
        if 0 <= index < len(sources):
            source = sources[index]
            source_path = getattr(source, "path", None)
            if source_path is not None:
                for candidate in new_files:
                    if self._same_path(candidate, source_path):
                        return candidate
        return None

    def _start_line_edit(self, tab_id, action, line_number, new_line=None):
        """Правка строки: поиск нового файла и разбор — в фоне."""
        overlay = self._project_overlay()
        outcome = {"ok": True}

        def work(_log):
            snapshot = self.ctx.documents.resolved_draft(tab_id)
            if snapshot is None:
                return {"error": "Resolved-документ не найден"}
            text = snapshot.text
            if overlay is None:
                return {"resolved": True, "section": ""}
            path = self._new_file_for_line(
                tab_id,
                line_number,
                snapshot=snapshot,
                overlay=overlay,
            )
            section = self.ctx.services.ltx_section_at_line(
                text,
                line_number,
            )
            if path is None:
                if not section:
                    return {"resolved": True, "section": ""}
                new_files = {
                    Path(item) for item in (overlay.new_files or ())
                }
                for candidate_path, candidate_text in (
                    overlay.source_files or {}
                ).items():
                    candidate = Path(candidate_path)
                    if candidate not in new_files:
                        continue
                    if (
                        self.ctx.services.ltx_section_bounds(
                            str(candidate_text or ""),
                            section,
                        )
                        is not None
                    ):
                        path = candidate
                        break
                if path is None:
                    return {"resolved": True, "section": section}

            if not section:
                return {"error": "Секция строки не найдена"}

            lines = text.split("\n")
            index = int(line_number) - 1
            old_line = lines[index] if 0 <= index < len(lines) else ""
            key = self.ctx.services.ltx_key_from_line(old_line)

            current = self.ctx.documents.read_effective_text(path).text
            updated = self.ctx.services.ltx_edit_section(
                current,
                section,
                key,
                action,
                new_line=new_line,
            )
            if updated is None:
                return {
                    "error": "Не удалось изменить секцию [%s] в %s"
                    % (section, Path(path).name)
                }
            return {
                "path": Path(path),
                "current": current,
                "updated": updated,
                "section": section,
            }

        def done(result, error):
            if error is not None:
                outcome["ok"] = False
                self.ctx.ui.show_error(
                    "Не удалось изменить строку %s:\n%s"
                    % (line_number, error)
                )
                return
            if not result:
                outcome["ok"] = False
                return
            if result.get("error"):
                outcome["ok"] = False
                self.ctx.ui.show_error(str(result["error"]))
                return
            if result.get("resolved"):
                def resolved_saved(ok, edit_error):
                    if ok:
                        return
                    outcome["ok"] = False
                    if edit_error:
                        self.ctx.ui.log(
                            "Предметы: правка строки %s не применена: %s"
                            % (line_number, edit_error)
                        )
                    self.ctx.ui.show_error(
                        "Не удалось изменить строку %s в "
                        "resolved-документе." % line_number
                    )

                started = (
                    self.ctx.documents.apply_resolved_line_edit_async(
                        tab_id,
                        action,
                        line_number,
                        str(new_line or "").rstrip("\r\n"),
                        section=str(result.get("section") or ""),
                        on_done=resolved_saved,
                    )
                )
                if not started:
                    outcome["ok"] = False
                    self.ctx.ui.show_error(
                        "Не удалось изменить строку %s в "
                        "resolved-документе." % line_number
                    )
                return

            path = result["path"]

            def saved(ok, save_error):
                if not ok:
                    outcome["ok"] = False
                    if save_error:
                        self.ctx.ui.log(
                            "Предметы: не удалось сохранить %s: %s"
                            % (Path(path).name, save_error)
                        )
                    return
                self.ctx.ui.log(
                    "Проект: изменён новый файл %s (секция [%s])"
                    % (Path(path).name, result["section"])
                )
                self.ctx.ui.set_status(
                    "Изменения записаны в %s" % Path(path).name,
                    5000,
                )
                if str(tab_id) == self._tab_id:
                    self.show()

            self.ctx.documents.save_text_draft(
                path,
                result["updated"],
                on_done=saved,
                original_text=result.get("current"),
            )

        started = self._run_task(
            work,
            done,
            operation_key="items.line-edit:%s:%s:%d"
            % (tab_id, action, int(line_number)),
            title="Правка строки предмета: %s" % line_number,
        )
        return bool(started and outcome["ok"])

    def _can_edit(self):
        return bool(
            self.ctx.ui.is_project_active()
            and self._root_path is not None
            and self._tab_id
            and self.ctx.documents.has_resolved_document(self._tab_id)
        )

    def _field_line(self, tab_id, section, key):
        """Номер строки поля по уже показанной проекции предмета."""
        entry = self._known_entry(tab_id, section)
        if entry is None:
            entry = self._entry_by_section.get(str(section or "").lower())
        if entry is None:
            return 0
        wanted = str(key or "").lower()
        for field in entry.fields:
            if field.key.lower() == wanted:
                return int(field.line_number or 0)
        return 0

    def _apply_field(self, tab_id, section, key, value):
        """Поставить правку поля в общую очередь SDK, не блокируя UI.

        Если строка поля уже известна из карточки, правится ровно одна
        строка resolved-документа. Полный разбор ``system.ltx`` (и
        передача его карты источников через ProcessExecutor) нужен
        только при неизвестном адресе поля.
        """
        line_number = self._field_line(tab_id, section, key)
        if line_number > 0:
            return self._queue_field_edit(
                {
                    "kind": "line",
                    "line_number": line_number,
                    "tab_id": str(tab_id or ""),
                    "section": str(section or ""),
                    "key": str(key or ""),
                    "value": str(value),
                }
            )
        return self._queue_field_edit(
            {
                "kind": "field",
                "tab_id": str(tab_id or ""),
                "section": str(section or ""),
                "key": str(key or ""),
                "value": str(value),
            }
        )

    def _rename_field(self, tab_id, section, old_key, new_key, value):
        """Поставить переименование поля в общую очередь SDK."""
        line_number = self._field_line(tab_id, section, old_key)
        if line_number > 0:
            return self._queue_field_edit(
                {
                    "kind": "line",
                    "line_number": line_number,
                    "tab_id": str(tab_id or ""),
                    "section": str(section or ""),
                    "key": str(new_key or ""),
                    "value": str(value),
                }
            )
        return self._queue_field_edit(
            {
                "kind": "rename",
                "tab_id": str(tab_id or ""),
                "section": str(section or ""),
                "key": str(old_key or ""),
                "new_key": str(new_key or ""),
                "value": str(value),
            }
        )

    def _queue_field_edit(self, job):
        """Передать правку поля платформенной очереди ``ctx.documents``.

        Модуль не держит собственной очереди и не сериализует правки:
        порядок и single-flight обеспечивает платформа.
        """
        if self._disposed:
            return False

        tab_id = job.get("tab_id", "")
        section = job.get("section", "")
        key = job.get("key", "")
        if not tab_id or not section or not key:
            return False

        def done(ok, error=None):
            self._finish_field_job(job, bool(ok), error)

        try:
            if job.get("kind") == "line":
                new_line = "%s = %s" % (
                    job.get("key", ""),
                    job.get("value", ""),
                )
                started = self.ctx.documents.apply_resolved_line_edit_async(
                    tab_id,
                    "replace",
                    int(job.get("line_number", 0)),
                    new_line,
                    section=section,
                    on_done=done,
                )
            elif job.get("kind") == "rename":
                started = self.ctx.documents.rename_resolved_field_async(
                    tab_id,
                    section,
                    job.get("key", ""),
                    job.get("new_key", ""),
                    job.get("value", ""),
                    on_done=done,
                )
            else:
                started = self.ctx.documents.apply_resolved_field_edit_async(
                    tab_id,
                    section,
                    job.get("key", ""),
                    job.get("value", ""),
                    on_done=done,
                )
        except Exception as exc:
            self.ctx.ui.log(
                "Предметы: не удалось запустить фоновую правку [%s]: %s"
                % (section, exc)
            )
            self._finish_field_job(job, False, str(exc))
            return False
        if not started and not job.get("finished"):
            self._finish_field_job(
                job,
                False,
                "правка не поставлена в очередь",
            )
        return bool(started)

    def _finish_field_job(self, job, ok, error=None):
        if job.get("finished"):
            return
        job["finished"] = True

        if self._disposed:
            return

        if not ok:
            if error:
                self.ctx.ui.log(
                    "Предметы: правка [%s] не применена: %s"
                    % (job.get("section", ""), error)
                )
            self._report_field_job_failed(job)
        else:
            # Документ уже изменён; проекция пересобирается в фоне.
            self._request_entry_refresh(
                job.get("tab_id", ""),
                job.get("section", ""),
            )
        self.ctx.ui.set_status(
            "Изменения применены" if ok else "Изменения не применены",
            4000,
        )

    def _report_field_job_failed(self, job):
        if job.get("kind") == "rename":
            self.ctx.ui.show_error(
                "Не удалось переименовать поле %s в секции [%s]."
                % (job.get("key", ""), job.get("section", ""))
            )
        else:
            self.ctx.ui.show_error(
                "Не удалось изменить поле %s в секции [%s]."
                % (job.get("key", ""), job.get("section", ""))
            )
        # Вернуть отрисованное значение: правка не попала в документ.
        self._request_entry_refresh(
            job.get("tab_id", ""),
            job.get("section", ""),
        )

    def _apply_item_text(self, tab_id, section, field, value):
        """Изменить название/описание предмета.

        Текст всегда попадает в проектный XML строковой таблицы. Если
        ключ уже принадлежит проектному XML, он правится на месте. Для
        чужого ключа создаётся собственная пара ключей проекта и поля
        ``inv_name``/``description`` переводятся на неё через
        resolved-документ.

        Иначе в XML-режиме «подмена ключей» новый ключ и правка
        ``system.ltx`` создавались бы только в предпросмотре патча, а
        resolved-документ и подсветка изменённых строк оставались бы
        исходными.
        """
        if not self._can_edit_tab(tab_id):
            self.ctx.ui.show_error(
                "Создайте проект, чтобы изменять название и описание."
            )
            return False

        field = str(field).lower()
        label = "названия" if field == "name" else "описания"
        operation_key = "items.text-plan:%s:%s" % (
            tab_id,
            section.lower(),
        )
        known_entry = self._known_entry(tab_id, section)
        context = self._item_text_edit_context()
        overlay = self._project_overlay()
        new_files = {
            self.ctx.paths.key(item)
            for item in (getattr(overlay, "new_files", ()) or ())
        }
        outcome = {"ok": True}

        def work(_log):
            entry = known_entry
            if entry is None:
                entry = self.ctx.items.item_entry(tab_id, section)
            if entry is None:
                return {
                    "error": "Секция [%s] не является предметом." % section
                }

            source = (
                entry.name_source
                if field == "name"
                else entry.description_source
            )
            if source is None or source.path is None:
                return {
                    "error": (
                        "Не найден ключ локализации для %s секции [%s]."
                        % (label, section)
                    )
                }

            path = Path(source.path)
            key = str(source.key or "")
            if not key:
                return {"error": "У строки локализации отсутствует id."}

            owned = (
                context is not None
                and self.ctx.paths.key(path) in new_files
            )
            if context is not None and not owned:
                project_name, scan_dir = context
                try:
                    xml_path = self.ctx.items.item_text_edit_path(
                        entry,
                        field,
                        project_name,
                        scan_dir,
                    )
                except ValueError as exc:
                    return {"error": str(exc)}
                if xml_path is None:
                    return {
                        "error": (
                            "Не найден ключ локализации для %s секции [%s]."
                            % (label, section)
                        )
                    }

                current = self.ctx.documents.read_effective_text(xml_path).text
                try:
                    plan = self.ctx.items.plan_item_text_edit(
                        entry,
                        field,
                        value,
                        project_name,
                        xml_path,
                        current,
                    )
                except ValueError as exc:
                    return {"error": str(exc)}
                except Exception as exc:
                    return {
                        "error": (
                            "Не удалось подготовить текст предмета [%s]: %s"
                            % (section, exc)
                        )
                    }

                plan_key_value = (
                    plan.field_edits[0].key
                    if plan.field_edits
                    else field
                )
                return {
                    "entry": entry,
                    "path": plan.xml_path,
                    "key": plan_key_value,
                    "current": current,
                    "updated": plan.xml_text,
                    "fields": plan.field_edits,
                }

            current = self.ctx.documents.read_effective_text(path).text
            updated = self.ctx.items.edit_localization_text(
                current,
                key,
                str(value or ""),
            )
            if updated is None:
                return {
                    "error": (
                        "Не удалось найти строку %s в %s."
                        % (key, Path(path).name)
                    )
                }
            return {
                "entry": entry,
                "path": path,
                "key": key,
                "current": current,
                "updated": updated,
                "fields": (),
            }

        def done(result, error):
            if error is not None:
                outcome["ok"] = False
                self.ctx.ui.show_error(
                    "Не удалось подготовить текст предмета [%s]:\n%s"
                    % (section, error)
                )
                return
            if not result:
                outcome["ok"] = False
                return
            if result.get("error"):
                outcome["ok"] = False
                self.ctx.ui.show_error(str(result["error"]))
                return
            if result["updated"] == result["current"]:
                return
            if not self._write_item_text(
                tab_id,
                section,
                result["path"],
                result["key"],
                label,
                result["current"],
                result["updated"],
                fields=result.get("fields", ()),
                entry=result.get("entry"),
            ):
                outcome["ok"] = False

        started = self._run_task(
            work,
            done,
            operation_key=operation_key,
            title="Текст предмета: %s" % section,
        )
        if not started:
            return False
        return bool(outcome["ok"])

    def _item_text_edit_context(self):
        """Проект и каталог конфигов для правки текста предмета."""
        if self.session is None:
            return None

        project_name = str(self.ctx.ui.project_name() or "").strip()
        if not project_name:
            return None

        forest = self.session.forest
        if forest is None:
            return None

        scan_dir = self.ctx.services.forest_scan_dir(forest)
        if scan_dir is None:
            return None
        return project_name, Path(scan_dir)

    def _write_item_text(
        self,
        tab_id,
        section,
        path,
        key,
        label,
        current,
        updated,
        fields=(),
        entry=None,
    ):
        """Записать XML-черновик и затем, при необходимости, поля предмета."""
        return self._start_item_text_save(
            tab_id,
            section,
            Path(path),
            key,
            label,
            current,
            updated,
            fields=fields,
            entry=entry,
        )

    def _text_save_cards(self, tab_id, section):
        """Карточки, которые показывают сохраняемый предмет."""
        wanted = str(section or "").lower()
        cards = []

        for card_tab_id, record in list(self._cards.items()):
            root_tab, card_section, card = record
            if (
                root_tab == tab_id
                and card_section.lower() == wanted
            ):
                cards.append((card_tab_id, card))

        if (
            self._window is not None
            and self._window.card.section().lower() == wanted
        ):
            cards.append((None, self._window.card))

        return cards

    def _set_save_busy(self, job, busy):
        """Показать/снять «часы» и блокировку ввода на карточках."""
        for card_tab_id, card in job.get("cards", ()):
            try:
                card.set_saving(busy)
            except Exception:
                pass

            if card_tab_id:
                try:
                    self.ctx.ui.set_editor_tab_busy(
                        card_tab_id,
                        bool(busy),
                    )
                except Exception:
                    pass

    def _item_text_job(
        self,
        tab_id,
        section,
        path,
        key,
        label,
        text,
        fields=(),
        entry=None,
    ):
        """Снимок операции записи текста предмета (без очереди модуля)."""
        return {
            "tab_id": str(tab_id or ""),
            "section": str(section or ""),
            "path": Path(path),
            "key": str(key or ""),
            "label": str(label or ""),
            "text": str(text or ""),
            "fields": tuple(fields or ()),
            "entry": entry,
            "cards": self._text_save_cards(tab_id, section),
            "finished": False,
        }

    def _start_item_text_save(
        self,
        tab_id,
        section,
        path,
        key,
        label,
        current,
        updated,
        fields=(),
        entry=None,
    ):
        """Поставить запись XML в общую очередь SDK и заблокировать UI."""
        path = Path(path)
        path_key = self.ctx.paths.key(path)
        for _card_tab_id, card in self._text_save_cards(tab_id, section):
            if card.is_saving():
                self.ctx.ui.set_status(
                    "Файл уже сохраняется: %s" % path.name,
                    5000,
                )
                return False
        job = self._item_text_job(
            tab_id,
            section,
            path,
            key,
            label,
            updated,
            fields=fields,
            entry=entry,
        )
        self._own_text_paths[path_key] = time.monotonic()
        self._set_save_busy(job, True)
        self.ctx.ui.set_status(
            "Сохранение текста: %s…" % path.name,
        )

        def done(ok, error):
            self._on_item_text_saved(job, bool(ok), error)

        try:
            started = self.ctx.documents.save_text_draft(
                path,
                updated,
                on_done=done,
                original_text=current,
            )
        except Exception as exc:
            started = False
            self.ctx.ui.log(
                "Предметы: не удалось запустить сохранение %s: %s"
                % (path.name, exc)
            )

        if not started:
            self._own_text_paths.pop(path_key, None)
            self._set_save_busy(job, False)
            self.ctx.ui.show_error(
                "Не удалось запустить сохранение XML %s." % path.name
            )
            return False
        return True

    def _on_item_text_saved(self, job, ok, error):
        if self._disposed:
            return

        path = Path(job["path"])
        if not ok:
            self._own_text_paths.pop(self._path_key(path), None)
            if error:
                self.ctx.ui.show_error(
                    "Не удалось сохранить XML %s:\n%s"
                    % (path.name, error)
                )
            self.ctx.ui.set_status(
                "Ошибка сохранения текста: %s" % path.name,
                5000,
            )
            self._finish_item_text_save(job)
            self._request_entry_refresh(
                job["tab_id"],
                job["section"],
            )
            return

        self.ctx.ui.log(
            "Проект: изменён текст %s (%s) в %s"
            % (job["key"], job["label"], path.name)
        )
        self.ctx.ui.set_status(
            "Текст предмета сохранён в XML: %s" % path.name,
            5000,
        )
        if job.get("fields"):
            self._apply_item_field_edits(job)
            return
        self._refresh_item_text_async(job)

    def _apply_item_field_edits(self, job):
        """Перевести поля resolved-документа на ключи из плана."""
        edits = list(job.get("fields") or ())
        if not edits:
            self._refresh_item_text_async(job)
            return

        def fail(message):
            self._finish_item_text_save(job)
            self.ctx.ui.show_error(
                "Текст сохранён, но не удалось обновить поля предмета "
                "[%s]:\n%s" % (job["section"], message)
            )
            self.ctx.ui.set_status(
                "Ошибка обновления полей предмета",
                6000,
            )
            self._request_entry_refresh(
                job["tab_id"],
                job["section"],
            )

        def complete():
            self.ctx.ui.log(
                "Проект: предмет [%s] переведён на проектные ключи"
                % job["section"]
            )
            self.ctx.ui.set_status(
                "Текст предмета обновлён: %s"
                % Path(job["path"]).name,
                5000,
            )
            self._refresh_item_text_async(job)

        def process(index):
            if index >= len(edits):
                complete()
                return

            edit = edits[index]
            key = edit.key
            value = edit.value
            state = {"called": False}

            def done(ok, error=None):
                if state["called"]:
                    return
                state["called"] = True
                if not ok:
                    fail(error or "правка не применена")
                    return
                process(index + 1)

            # Если строка поля уже известна из карточки, правим её
            # точечно: не строим LTX-индекс на весь system.ltx.
            line_number = 0
            entry = job.get("entry")
            if entry is not None:
                wanted = str(key).lower()
                for field in entry.fields:
                    if field.key.lower() == wanted:
                        line_number = int(field.line_number or 0)
                        break

            if line_number > 0:
                new_line = "%s = %s" % (key, value)
                try:
                    started = (
                        self.ctx.documents.apply_resolved_line_edit_async(
                            job["tab_id"],
                            "replace",
                            line_number,
                            new_line,
                            section=job.get("section", ""),
                            on_done=done,
                        )
                    )
                except Exception as exc:
                    self.ctx.ui.log(
                        "Предметы: строка %s не поставлена в очередь: %s"
                        % (line_number, exc)
                    )
                    started = False
                if started or state["called"]:
                    return
                fail("строка не поставлена в очередь")
                return

            try:
                started = (
                    self.ctx.documents.apply_resolved_field_edit_async(
                        job["tab_id"],
                        job["section"],
                        key,
                        value,
                        on_done=done,
                    )
                )
            except Exception as exc:
                self.ctx.ui.log(
                    "Предметы: поле %s не поставлено в очередь: %s"
                    % (key, exc)
                )
                started = False
            if started or state["called"]:
                return
            fail("поле не поставлено в очередь")

        process(0)

    def _refresh_item_text_async(self, job):
        """Пересобрать карточку без блокировки UI-потока."""
        self._finish_item_text_save(job)
        self._request_entry_refresh(job["tab_id"], job["section"])

    def _finish_item_text_save(self, job):
        if job.get("finished"):
            return
        job["finished"] = True
        self._set_save_busy(job, False)

    def _refresh_item_text(self, tab_id, section):
        self._request_entry_refresh(tab_id, section)

    def _replace_line(self, tab_id, line_number, new_line):
        return self._start_line_edit(
            tab_id,
            "replace",
            line_number,
            new_line=new_line,
        )

    def _delete_line(self, tab_id, line_number):
        return self._start_line_edit(tab_id, "delete", line_number)

    def _insert_line(self, tab_id, line_number, new_line):
        return self._start_line_edit(
            tab_id,
            "insert",
            line_number,
            new_line=new_line,
        )

    def _open_text_source(self, source):
        """Открыть XML-файл на строке объявления строки локализации."""
        path = getattr(source, "path", None)
        if path is None:
            return False

        line = int(getattr(source, "line", 0) or 0)
        self.ctx.ui.open_document(
            path,
            context="edit",
            raw=True,
            line=line if line > 0 else None,
        )
        return True

    def _go_to_line(self, tab_id, line_number):
        self.ctx.documents.open_resolved_document(tab_id, int(line_number))

    def _save_now(self):
        # Запись идёт фоновой задачей: итоговый статус покажет платформа.
        self.ctx.ui.save_project_now()

    # -------------------------------------------------- создание предмета
    def _create_item(self, section, parent):
        """Добавить новый предмет в файлы проекта."""
        if not self._can_edit():
            self.ctx.ui.show_error(
                "Создайте проект, чтобы добавлять предметы."
            )
            return False

        forest = self.session.forest
        if forest is None:
            self.ctx.ui.show_error(
                "Дерево не построено: дождитесь окончания сборки."
            )
            return False

        scan_dir = self.ctx.services.forest_scan_dir(forest)
        if scan_dir is None:
            self.ctx.ui.show_error(
                "Не удалось определить каталог gamedata\\configs."
            )
            return False

        project_name = self.ctx.ui.project_name() or "project"
        catalog = self._catalog
        outcome = {"ok": True}

        def work(_log):
            item_path, xml_path = self.ctx.items.creation_paths(
                scan_dir,
                project_name,
            )
            item_text = self.ctx.documents.read_effective_text(item_path).text
            xml_text = self.ctx.documents.read_effective_text(xml_path).text

            known_sections = set(
                self.ctx.services.ltx_declared_sections(item_text)
            )
            known_sections.update(
                section_info.name.lower()
                for section_info in (
                    getattr(catalog, "sections", ()) or ()
                )
            )

            try:
                plan = self.ctx.items.plan_item_creation(
                    item_text,
                    xml_text,
                    known_sections,
                    section,
                    parent,
                    self.ctx.items.parent_fields(catalog, parent),
                    project_name,
                )
            except ValueError as exc:
                return {"error": str(exc)}
            return {
                "item_path": item_path,
                "xml_path": xml_path,
                "plan": plan,
            }

        def done(result, error):
            if error is not None:
                outcome["ok"] = False
                self.ctx.ui.show_error(
                    "Не удалось создать предмет [%s]:\n%s"
                    % (section, error)
                )
                return
            if not result:
                outcome["ok"] = False
                return
            if result.get("error"):
                outcome["ok"] = False
                self.ctx.ui.show_error(str(result["error"]))
                return

            item_path = result["item_path"]
            xml_path = result["xml_path"]
            plan = result["plan"]

            def saved(ok, save_error):
                if not ok:
                    outcome["ok"] = False
                    self.ctx.ui.show_error(
                        "Не удалось записать файлы предмета [%s]:\n%s"
                        % (
                            section,
                            save_error or "неизвестная ошибка",
                        )
                    )
                    return
                self.ctx.ui.log(
                    "Проект: создан предмет [%s] (%s, %s)"
                    % (plan.section, item_path.name, xml_path.name)
                )
                self.ctx.ui.set_status(
                    "Предмет [%s] добавлен в проект" % plan.section,
                    6000,
                )
                self._mark_catalog_stale("создан предмет")
                self._register_virtual_files(
                    (item_path, plan.item_text),
                    (xml_path, plan.xml_text),
                )

            started = self.ctx.documents.save_text_draft(
                (
                    (item_path, plan.item_text),
                    (xml_path, plan.xml_text),
                ),
                on_done=saved,
            )
            if not started:
                outcome["ok"] = False

        started = self._run_task(
            work,
            done,
            operation_key="items.create:%s" % str(section).lower(),
            title="Создание предмета: %s" % section,
        )
        return bool(started and outcome["ok"])

    def _register_virtual_files(self, *files):
        """Обновить VFS после создания файлов проекта.

        Само добавление файлов в лес — ответственность WorkspaceSession
        платформы: модуль не мутирует LtxForest напрямую.
        """
        if self.session is None or not getattr(
            self.session,
            "has_tree",
            False,
        ):
            return
        self.ctx.ui.refresh_workspace()
        self.show()


class ClickToEditLineEdit(QLineEdit):
    """Название выглядит как подпись, пока не кликнули двойным кликом."""

    editing_changed = pyqtSignal(bool)

    _IDLE_STYLE = (
        "QLineEdit { background: transparent; border: none; "
        "padding: 0; font-weight: 600; }"
    )
    _DEFAULT_BORDER = ""
    _DEFAULT_ACCENT = ""
    _EDIT_STYLE_TEMPLATE = (
        "QLineEdit { background: transparent; "
        "border: 1px solid %(border)s; padding: 2px; "
        "font-weight: 600; }"
        "QLineEdit:focus { border-color: %(accent)s; }"
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self._edit_allowed = False
        self._editing = False
        self._edit_style = self._EDIT_STYLE_TEMPLATE % {
            "border": self._DEFAULT_BORDER,
            "accent": self._DEFAULT_ACCENT,
        }
        self.setFrame(False)
        self.setReadOnly(True)
        self.setStyleSheet(self._IDLE_STYLE)

    def set_theme_colors(self, border=None, accent=None):
        """Цвета рамки поля в режиме правки под текущую тему."""
        self._edit_style = self._EDIT_STYLE_TEMPLATE % {
            "border": border or self._DEFAULT_BORDER,
            "accent": accent or self._DEFAULT_ACCENT,
        }
        if self._editing:
            self.setStyleSheet(self._edit_style)

    def set_edit_allowed(self, allowed):
        """Разрешение на правку: ``bool`` или предикат.

        Предикат проверяется в момент клика, а не в момент отрисовки:
        проект может появиться уже после открытия карточки, и право на
        правку не должно «застывать» до следующего refresh.
        """
        self._edit_allowed = allowed if callable(allowed) else bool(allowed)
        if not callable(allowed):
            self.end_editing()
        self._update_cursor()

    def _is_edit_allowed(self):
        allowed = self._edit_allowed
        if callable(allowed):
            try:
                return bool(allowed())
            except Exception:
                return False
        return bool(allowed)

    def _update_cursor(self):
        self.setCursor(
            Qt.IBeamCursor if self._is_edit_allowed() else Qt.ArrowCursor
        )

    def enterEvent(self, event):
        self._update_cursor()
        super().enterEvent(event)

    def is_editing(self):
        return self._editing

    def begin_editing(self):
        if not self._is_edit_allowed():
            return False
        self._editing = True
        self.setReadOnly(False)
        self.setStyleSheet(self._edit_style)
        self.setFocus(Qt.MouseFocusReason)
        self.editing_changed.emit(True)
        return True

    def end_editing(self):
        was_editing = self._editing
        self._editing = False
        self.setReadOnly(True)
        self.setStyleSheet(self._IDLE_STYLE)
        if was_editing:
            self.editing_changed.emit(False)

    def mouseDoubleClickEvent(self, event):
        if (
            not self._editing
            and event.button() == Qt.LeftButton
            and self._is_edit_allowed()
        ):
            self.begin_editing()
        super().mouseDoubleClickEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if self._editing:
            self.end_editing()


class LocalizedDescriptionEdit(QPlainTextEdit):
    """Описание выглядит как подпись, пока не кликнули двойным кликом.

    ``QPlainTextEdit`` не имеет ``editingFinished``; карточке нужно
    зафиксировать правку при потере фокуса или по Ctrl+Enter, не записывая
    XML на каждый символ.
    """

    editing_finished = pyqtSignal()
    editing_changed = pyqtSignal(bool)

    _IDLE_STYLE = (
        "QPlainTextEdit { background: transparent; border: none; }"
    )
    _DEFAULT_BORDER = ""
    _DEFAULT_ACCENT = ""
    _EDIT_STYLE_TEMPLATE = (
        "QPlainTextEdit { background: transparent; "
        "border: 1px solid %(border)s; }"
        "QPlainTextEdit:focus { border-color: %(accent)s; }"
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self._edit_allowed = False
        self._editing = False
        self._edit_style = self._EDIT_STYLE_TEMPLATE % {
            "border": self._DEFAULT_BORDER,
            "accent": self._DEFAULT_ACCENT,
        }
        # Исходная строка с ``\n`` и ``%c[...]``. В обычном состоянии
        # виджет рисует её как движок, в режиме правки — как XML.
        self._raw_text = ""
        self._engine_colors = {}
        self._engine_default = None

        self.setFrameShape(QFrame.NoFrame)
        self.setReadOnly(True)
        self.setStyleSheet(self._IDLE_STYLE)

    def set_engine_text(self, raw_text, colors=None, default_color=None):
        """Показать текст с оформлением движка.

        ``raw_text`` остаётся доступен редактору без изменений; цвета
        применяются только к отрисованному виду.
        """
        self._raw_text = engine_source_text(raw_text)
        self._engine_default = default_color
        self._engine_colors = dict(colors or {})

        if self._editing:
            QPlainTextEdit.setPlainText(
                self,
                self._raw_to_editor_text(self._raw_text),
            )
        else:
            self._render_engine_text()

    def raw_text(self):
        """Текст в том виде, в котором его нужно записать в XML."""
        if self._editing:
            return self._editor_text_to_raw(self.toPlainText())
        return self._raw_text

    @staticmethod
    def _raw_to_editor_text(text):
        """XML-строка → текст редактора: литералы ``\\n`` → переносы."""
        return str(text or "").replace("\\n", "\n")

    @staticmethod
    def _editor_text_to_raw(text):
        """Текст редактора → XML-строка: переносы → литералы ``\\n``."""
        normalized = (
            str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        )
        return normalized.replace("\n", "\\n")

    def setPlainText(self, text):
        self._raw_text = str(text or "")
        super().setPlainText(self._raw_text)

    def clear(self):
        self._raw_text = ""
        super().clear()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._editing:
            # Исключение внутри paintEvent PyQt превращает в qFatal():
            # призрачные метки — не повод ронять всё приложение.
            try:
                self._paint_newline_markers()
            except Exception:
                log.exception("Не удалось нарисовать маркеры переносов")

    def _paint_newline_markers(self):
        """Показать призрачные ``\\n`` в конце каждой строки редактора.

        В редакторе литералы ``\\n`` превращены в настоящие переносы.
        Маркер не является частью текста: он только напоминает, что в
        XML на этом месте записан ``\\n``.
        """
        viewport = self.viewport()
        if viewport is None:
            return

        painter = QPainter(viewport)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            font = QFont(self.font())
            if font.pointSizeF() > 0:
                font.setPointSizeF(max(6.0, font.pointSizeF() - 2.0))
            else:
                font.setPixelSize(max(7, font.pixelSize() - 2))
            painter.setFont(font)
            metrics = QFontMetrics(font)

            label = "\\n"
            width = metrics.width(label) + 10
            height = metrics.height() + 2

            text_color = self.palette().color(QPalette.Text)
            if not text_color.isValid():
                text_color = self.palette().color(QPalette.WindowText)
            text_color.setAlpha(160)
            fill = QColor(text_color)
            fill.setAlpha(24)
            border = QColor(text_color)
            border.setAlpha(70)

            block = self.document().firstBlock()
            while block.isValid() and block.next().isValid():
                cursor = QTextCursor(block)
                cursor.movePosition(QTextCursor.EndOfBlock)
                rect = self.cursorRect(cursor)
                x = rect.right() + 6
                if x + width > viewport.width() - 2:
                    x = max(2, viewport.width() - width - 2)
                y = rect.top() + (rect.height() - height) // 2
                box = QRectF(x, y, width, height)

                painter.setPen(QPen(border, 1))
                painter.setBrush(fill)
                painter.drawRoundedRect(box, 3, 3)
                painter.setPen(text_color)
                painter.drawText(box, Qt.AlignCenter, label)
                block = block.next()
        finally:
            painter.end()

    def _default_engine_color(self):
        value = self._engine_default
        if isinstance(value, QColor):
            return value
        if isinstance(value, (tuple, list)) and len(value) >= 3:
            return QColor(
                int(value[0]) & 0xFF,
                int(value[1]) & 0xFF,
                int(value[2]) & 0xFF,
            )
        color = QColor(str(value or ""))
        if color.isValid():
            return color
        return self.palette().color(QPalette.Text)

    def _render_engine_text(self):
        default = self._default_engine_color()
        document = self.document()
        document.clear()
        cursor = QTextCursor(document)

        runs = parse_engine_text(
            self._raw_text,
            self._engine_colors,
            (default.red(), default.green(), default.blue()),
        )
        for run in runs:
            if run.color is None:
                color = default
            else:
                color = QColor(
                    int(run.color[0]) & 0xFF,
                    int(run.color[1]) & 0xFF,
                    int(run.color[2]) & 0xFF,
                )
            char_format = QTextCharFormat()
            char_format.setForeground(color)

            # Движок не считает реальные CR/LF/TAB переводами строк:
            # в шрифтовом атласе у управляющих символов нулевая ширина.
            # Перенос делает только литерал ``\n`` (``CUILine``).
            text = "".join(
                ch for ch in run.text if ord(ch) >= 0x20
            ).replace("\\n", "\n")
            for index, part in enumerate(text.split("\n")):
                if index:
                    cursor.insertBlock()
                if part:
                    cursor.insertText(part, char_format)

    def set_theme_colors(self, border=None, accent=None):
        """Цвета рамки поля в режиме правки под текущую тему."""
        self._edit_style = self._EDIT_STYLE_TEMPLATE % {
            "border": border or self._DEFAULT_BORDER,
            "accent": accent or self._DEFAULT_ACCENT,
        }
        if self._editing:
            self.setStyleSheet(self._edit_style)

    def set_edit_allowed(self, allowed):
        """Разрешение на правку: ``bool`` или предикат.

        Предикат проверяется в момент клика, а не в момент отрисовки:
        проект может появиться уже после открытия карточки, и право на
        правку не должно «застывать» до следующего refresh.
        """
        self._edit_allowed = allowed if callable(allowed) else bool(allowed)
        if not callable(allowed):
            self.end_editing()
        self._update_cursor()

    def _is_edit_allowed(self):
        allowed = self._edit_allowed
        if callable(allowed):
            try:
                return bool(allowed())
            except Exception:
                return False
        return bool(allowed)

    def _update_cursor(self):
        self.setCursor(
            Qt.IBeamCursor if self._is_edit_allowed() else Qt.ArrowCursor
        )

    def enterEvent(self, event):
        self._update_cursor()
        super().enterEvent(event)

    def is_editing(self):
        return self._editing

    def begin_editing(self):
        if not self._is_edit_allowed():
            return False
        self._editing = True
        # В редакторе литералы ``\n`` превращаются в настоящие переносы,
        # а их места помечаются призрачными значками ``\n``. Метки
        # ``%c[...]`` остаются видимым текстом.
        QPlainTextEdit.setPlainText(
            self,
            self._raw_to_editor_text(self._raw_text),
        )
        self.setReadOnly(False)
        self.setStyleSheet(self._edit_style)
        self.setFocus(Qt.MouseFocusReason)
        self.viewport().update()
        self.editing_changed.emit(True)
        return True

    def end_editing(self):
        was_editing = self._editing
        if was_editing:
            self._raw_text = self._editor_text_to_raw(self.toPlainText())
        self._editing = False
        self.setReadOnly(True)
        self.setStyleSheet(self._IDLE_STYLE)
        if was_editing:
            self._render_engine_text()
            self.editing_changed.emit(False)
        self.viewport().update()

    def mouseDoubleClickEvent(self, event):
        if (
            not self._editing
            and event.button() == Qt.LeftButton
            and self._is_edit_allowed()
        ):
            self.begin_editing()
        super().mouseDoubleClickEvent(event)

    def focusOutEvent(self, event):
        was_editing = self._editing
        super().focusOutEvent(event)
        if was_editing:
            self.end_editing()
            self.editing_finished.emit()

    def keyPressEvent(self, event):
        if (
            event.key() in (Qt.Key_Return, Qt.Key_Enter)
            and event.modifiers() & Qt.ControlModifier
        ):
            self.editing_finished.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ItemFieldsTable(QTableWidget):
    """Таблица полей с проверкой права на правку в момент вызова.

    ``QTableWidget`` решает, открывать ли редактор, по флагам ячеек,
    которые выставляются при отрисовке. Проект же может появиться позже
    (окно/вкладка уже открыты), поэтому право проверяется динамически,
    а не кешируется в флагах.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._edit_allowed = True

    def set_edit_allowed(self, allowed):
        self._edit_allowed = allowed if callable(allowed) else bool(allowed)

    def _is_edit_allowed(self):
        allowed = self._edit_allowed
        if callable(allowed):
            try:
                return bool(allowed())
            except Exception:
                return False
        return bool(allowed)

    def edit(self, index, *args):
        if not self._is_edit_allowed():
            return False
        return super().edit(index, *args)


class ItemCardView(QWidget):
    """Карточка предмета.

    Один и тот же виджет используется как preview в окне-пикере и как
    самостоятельная вкладка. Значения полей не хранятся здесь: виджет
    каждый раз перечитывает проекцию из живого документа.
    """

    def __init__(
        self,
        get_entry,
        get_image,
        can_edit,
        on_replace_line=None,
        on_delete_line=None,
        on_insert_line=None,
        on_field_edit=None,
        on_field_rename=None,
        on_text_edit=None,
        on_go_to_line=None,
        on_save=None,
        on_undo=None,
        on_redo=None,
        on_open_as_tab=None,
        on_open_document=None,
        on_open_text_source=None,
        theme_color=None,
        color_defs=None,
        attach_hints=None,
        section=None,
        document_title="",
        preview=False,
        defer_field_refresh=False,
        on_request_entry=None,
        sync_fetch=True,
        on_open_scopes=None,
        has_scopes=None,
        on_open_ammo=None,
        has_ammo=None,
        meta_formatter=None,
        edit_keys=True,
        allow_missing_edit=False,
        parent=None,
    ):
        super().__init__(parent)

        self._get_entry = get_entry
        self._get_image = get_image
        self._can_edit = can_edit or (lambda: False)
        self._on_replace_line = on_replace_line
        self._on_delete_line = on_delete_line
        self._on_insert_line = on_insert_line
        self._on_field_edit = on_field_edit
        self._on_field_rename = on_field_rename
        self._on_text_edit = on_text_edit
        self._on_go_to_line = on_go_to_line
        self._on_save = on_save
        self._on_undo = on_undo
        self._on_redo = on_redo
        self._on_open_as_tab = on_open_as_tab
        self._on_open_document = on_open_document
        self._on_open_text_source = on_open_text_source
        self._on_open_scopes = on_open_scopes
        self._has_scopes = has_scopes
        self._on_open_ammo = on_open_ammo
        self._has_ammo = has_ammo
        self._meta_formatter = meta_formatter
        self._edit_keys = bool(edit_keys)
        self._allow_missing_edit = bool(allow_missing_edit)
        self._theme_color = theme_color or (
            lambda name, fallback=None: fallback
        )
        # Цвета ``%c[name]`` из ``ui/color_defs.xml``: словарь или
        # функция, чтобы карточка видела проект, созданный позже.
        self._color_defs = color_defs if color_defs is not None else {}
        self._attach_hints = attach_hints
        self._hints = None
        self._description_source = None
        self._section = str(section or "")
        self._document_title = str(document_title or "")
        self._preview = bool(preview)
        self._defer_field_refresh = bool(defer_field_refresh)
        self._on_request_entry = on_request_entry
        self._sync_fetch = bool(sync_fetch)
        self._entry = None
        self._pending_entry = _MISSING
        self._populating_fields = False
        self._populating_text = False
        self._saving = False
        self._shown_name = ""
        self._shown_description = ""
        self._force_description_render = False

        self._placeholder = _placeholder_pixmap(
            self._palette("text_muted")
        )
        self._build_ui()
        self._init_shortcuts()

    # -------------------------------------------------- UI
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)

        top = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setContentsMargins(0, 0, 0, 0)
        title_box.setSpacing(0)

        self.section_label = QLabel("—")
        self.section_label.setStyleSheet("font-weight: 600;")
        self.section_label.setWordWrap(True)
        title_box.addWidget(self.section_label)

        self.source_label = QLabel()
        self.source_label.setProperty("role", "muted")
        self.source_label.setWordWrap(True)
        display_title = _document_display_title(self._document_title)
        self.source_label.setVisible(bool(display_title))
        if display_title:
            self.source_label.setText(
                "Документ: %s" % display_title
            )
        title_box.addWidget(self.source_label)
        top.addLayout(title_box, 1)

        self.ammo_btn = QToolButton()
        self.ammo_btn.setToolTip("Патроны оружия")
        self.ammo_btn.setAutoRaise(True)
        self.ammo_btn.setIconSize(QSize(24, 24))
        self.ammo_btn.setIcon(_ammo_icon(self._palette("text")))
        self.ammo_btn.clicked.connect(self._open_ammo)
        self.ammo_btn.setVisible(False)
        top.addWidget(self.ammo_btn)

        self.scopes_btn = QToolButton()
        self.scopes_btn.setToolTip("Прицелы оружия")
        self.scopes_btn.setAutoRaise(True)
        self.scopes_btn.setIconSize(QSize(24, 24))
        self.scopes_btn.setIcon(_scope_icon(self._palette("text")))
        self.scopes_btn.clicked.connect(self._open_scopes)
        self.scopes_btn.setVisible(False)
        top.addWidget(self.scopes_btn)

        self.open_tab_btn = QToolButton()
        self.open_tab_btn.setText("⧉")
        self.open_tab_btn.setToolTip("Открыть карточку как вкладку")
        self.open_tab_btn.setAutoRaise(True)
        self.open_tab_btn.clicked.connect(self._open_as_tab)
        self.open_tab_btn.setVisible(
            self._preview and self._on_open_as_tab is not None
        )
        top.addWidget(self.open_tab_btn)

        self.open_doc_btn = QToolButton()
        self.open_doc_btn.setText("Перейти к объявлению")
        self.open_doc_btn.setToolTip(
            "Перейти к объявлению секции в документе"
        )
        self.open_doc_btn.setAutoRaise(True)
        self.open_doc_btn.clicked.connect(self._open_document)
        self.open_doc_btn.setVisible(
            not self._preview and self._on_open_document is not None
        )
        top.addWidget(self.open_doc_btn)

        self.save_btn = QToolButton()
        self.save_btn.setText("Сохранить")
        self.save_btn.setToolTip("Сохранить черновик (Ctrl+S)")
        self.save_btn.setAutoRaise(True)
        self.save_btn.clicked.connect(self._save)
        self.save_btn.setVisible(not self._preview and self._on_save is not None)
        top.addWidget(self.save_btn)

        layout.addLayout(top)

        header = QHBoxLayout()

        self.icon_label = QLabel()
        self.icon_label.setFixedSize(190, 190)
        self.icon_label.setAlignment(Qt.AlignCenter)
        header.addWidget(self.icon_label, 0, Qt.AlignTop)

        text_block = QVBoxLayout()
        self.name_label = ClickToEditLineEdit()
        self.name_label.setPlaceholderText("Название предмета")
        self.name_label.editingFinished.connect(self._apply_name_text)
        self.name_label.editingFinished.connect(
            self._schedule_pending_entry_apply
        )
        self.name_label.editing_changed.connect(
            self._on_name_editing_changed
        )
        self.name_label.set_theme_colors(
            self._palette("border"),
            self._palette("accent"),
        )
        self.name_label.setContextMenuPolicy(Qt.CustomContextMenu)
        self.name_label.customContextMenuRequested.connect(
            self._on_name_context_menu
        )
        text_block.addWidget(self.name_label)

        self.name_save_btn = QPushButton("Сохранить")
        self.name_save_btn.setAutoDefault(False)
        self.name_save_btn.setDefault(False)
        self.name_save_btn.setFocusPolicy(Qt.NoFocus)
        self.name_save_btn.setToolTip(
            "Применить изменения названия (Enter)"
        )
        self.name_save_btn.setVisible(False)
        self.name_save_btn.clicked.connect(self._apply_name_text)
        name_save_row = QHBoxLayout()
        name_save_row.setContentsMargins(0, 0, 0, 0)
        name_save_row.addStretch(1)
        name_save_row.addWidget(self.name_save_btn)
        text_block.addLayout(name_save_row)

        self.meta_label = QLabel()
        self.meta_label.setWordWrap(True)
        self.meta_label.setProperty("role", "muted")
        text_block.addWidget(self.meta_label)

        text_block.addStretch(1)
        header.addLayout(text_block, 1)
        layout.addLayout(header)

        self.description_panel = QWidget()
        description_layout = QVBoxLayout(self.description_panel)
        description_layout.setContentsMargins(0, 0, 0, 0)
        description_layout.setSpacing(2)

        self.description_caption = QLabel("Описание")
        self.description_caption.setProperty("role", "muted")
        description_layout.addWidget(self.description_caption)

        self.description_label = LocalizedDescriptionEdit()
        self.description_label.setPlaceholderText("Описание предмета")
        self.description_label.setToolTip(
            "Двойной клик — редактировать. "
            "Потеря фокуса или Ctrl+Enter — применить."
        )
        self.description_label.editing_finished.connect(
            self._apply_description_text
        )
        self.description_label.set_theme_colors(
            self._palette("border"),
            self._palette("accent"),
        )
        self.description_label.setContextMenuPolicy(Qt.CustomContextMenu)
        self.description_label.customContextMenuRequested.connect(
            self._on_description_context_menu
        )
        self.description_label.editing_changed.connect(
            self._on_description_editing_changed
        )
        description_layout.addWidget(self.description_label, 1)
        if callable(self._attach_hints):
            self._hints = self._attach_hints(
                self.description_label,
                target=self._hint_target,
            )

        self.description_save_btn = QPushButton("Сохранить")
        self.description_save_btn.setAutoDefault(False)
        self.description_save_btn.setDefault(False)
        self.description_save_btn.setFocusPolicy(Qt.NoFocus)
        self.description_save_btn.setToolTip(
            "Применить изменения описания (Ctrl+Enter)"
        )
        self.description_save_btn.setVisible(False)
        self.description_save_btn.clicked.connect(
            self._apply_description_text
        )
        save_row = QHBoxLayout()
        save_row.setContentsMargins(0, 0, 0, 0)
        save_row.addStretch(1)
        save_row.addWidget(self.description_save_btn)
        description_layout.addLayout(save_row)

        self.fields_table = ItemFieldsTable(0, 2)
        self.fields_table.setHorizontalHeaderLabels(["Поле", "Значение"])
        self.fields_table.verticalHeader().setVisible(False)
        self.fields_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.fields_table.setSelectionBehavior(
            QAbstractItemView.SelectRows
        )
        self.fields_table.setAlternatingRowColors(True)
        self.fields_table.setWordWrap(True)
        self.fields_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.fields_table.customContextMenuRequested.connect(
            self._on_fields_context_menu
        )
        self.fields_table.itemChanged.connect(
            self._on_field_item_changed
        )
        self.fields_table.itemDelegate().closeEditor.connect(
            self._on_fields_editor_closed
        )

        header_view = self.fields_table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header_view.setSectionResizeMode(1, QHeaderView.Stretch)

        self.details_splitter = QSplitter(Qt.Vertical)
        self.details_splitter.setChildrenCollapsible(False)
        self.details_splitter.setHandleWidth(6)
        self.details_splitter.addWidget(self.description_panel)
        self.details_splitter.addWidget(self.fields_table)
        self.details_splitter.setStretchFactor(0, 0)
        self.details_splitter.setStretchFactor(1, 1)
        self.details_splitter.setSizes([110, 450])

        border = self._palette("border")
        accent = self._palette("accent")
        self.details_splitter.setStyleSheet(
            "QSplitter::handle:vertical { height: 6px; "
            "background-color: %s; }"
            "QSplitter::handle:vertical:hover { "
            "background-color: %s; }" % (border, accent)
        )

        self.description_panel.setVisible(False)
        layout.addWidget(self.details_splitter, 1)

        self.empty_label = QLabel("Секция не найдена или не является предметом")
        self.empty_label.setWordWrap(True)
        self.empty_label.setProperty("role", "muted")
        self.empty_label.setVisible(False)
        layout.addWidget(self.empty_label)

    def _init_shortcuts(self):
        # Preview-карточка живёт внутри ItemViewerWindow, у которого уже
        # есть Ctrl+S. Дублирующий shortcut означал бы два запроса
        # сохранения на одно нажатие. Самостоятельная вкладка карточки
        # по-прежнему получает свой shortcut.
        if self._on_save is not None and not self._preview:
            QShortcut(
                QKeySequence("Ctrl+S"),
                self,
                context=Qt.WidgetWithChildrenShortcut,
                activated=self._save,
            )
        if self._on_undo is not None:
            QShortcut(
                QKeySequence("Ctrl+Z"),
                self,
                context=Qt.WidgetWithChildrenShortcut,
                activated=self._undo,
            )
        if self._on_redo is not None:
            QShortcut(
                QKeySequence("Ctrl+Y"),
                self,
                context=Qt.WidgetWithChildrenShortcut,
                activated=self._redo,
            )
            QShortcut(
                QKeySequence("Ctrl+Shift+Z"),
                self,
                context=Qt.WidgetWithChildrenShortcut,
                activated=self._redo,
            )

    # -------------------------------------------------- состояние
    def section(self):
        return self._section

    def entry(self):
        """Текущая показанная проекция (без обращения к документу)."""
        return self._entry

    def set_section(self, section, entry=_MISSING):
        self._section = str(section or "")
        if entry is _MISSING:
            self.refresh()
        else:
            self.refresh(entry)

    def refresh_theme(self):
        border = self._palette("border")
        accent = self._palette("accent")
        self.ammo_btn.setIcon(_ammo_icon(self._palette("text")))
        self.scopes_btn.setIcon(_scope_icon(self._palette("text")))
        self.name_label.set_theme_colors(border, accent)
        self.description_label.set_theme_colors(border, accent)
        self.details_splitter.setStyleSheet(
            "QSplitter::handle:vertical { height: 6px; "
            "background-color: %s; }"
            "QSplitter::handle:vertical:hover { "
            "background-color: %s; }" % (border, accent)
        )
        # Тема могла изменить цвет текста: заставляем описание
        # перерисоваться, даже если сам текст не изменился.
        self._force_description_render = True
        self.refresh(self._entry)

    def refresh(self, entry=_MISSING):
        try:
            from PyQt5 import sip

            if sip.isdeleted(self):
                return
        except Exception:
            pass

        if self._is_user_editing():
            # Не перерисовываем таблицу/текст под руками пользователя:
            # готовая проекция применится после завершения правки.
            self._pending_entry = (
                _PENDING_FETCH if entry is _MISSING else entry
            )
            return

        if entry is _MISSING:
            if not self._sync_fetch and self._on_request_entry is not None:
                # В production карточка не имеет права синхронно
                # собирать проекцию: показываем текущую, а владелец
                # окна пришлёт готовую из фоновой задачи.
                if self._section:
                    try:
                        self._on_request_entry(self._section)
                    except Exception:
                        log.exception(
                            "Не удалось запросить карточку предмета"
                        )
                return
            try:
                entry = self._get_entry() if self._get_entry else None
            except Exception:
                entry = None

        self._apply_entry(entry)

    def _apply_entry(self, entry):
        if entry is None:
            self._entry = None
            self._clear_details()
            self.empty_label.setVisible(True)
            return

        self.empty_label.setVisible(False)
        self._show_details(entry)

    def _is_user_editing(self):
        try:
            if self._saving:
                return True
            if self.name_label.is_editing():
                return True
            if self.description_label.is_editing():
                return True
            if self.fields_table.state() == QAbstractItemView.EditingState:
                return True
        except Exception:
            return False
        return False

    def _schedule_pending_entry_apply(self):
        """Применить отложенную проекцию после завершения правки."""
        QTimer.singleShot(0, self._apply_pending_entry)

    def _on_fields_editor_closed(self, *_args):
        self._schedule_pending_entry_apply()

    def _apply_pending_entry(self):
        if self._pending_entry is _MISSING:
            return
        if self._is_user_editing():
            return

        entry = self._pending_entry
        self._pending_entry = _MISSING
        if entry is _PENDING_FETCH:
            self.refresh()
            return
        self._apply_entry(entry)

    def _discard_pending_entry(self):
        self._pending_entry = _MISSING

    # -------------------------------------------------- отрисовка
    def _show_details(self, entry):
        previous = self._entry
        self._entry = entry
        image = self._get_image(entry.section) if self._get_image else None
        self.icon_label.setPixmap(self._detail_pixmap(image))

        self.section_label.setText("[%s]" % entry.section)
        self._update_ammo_button(entry.section)
        self._update_scopes_button(entry.section)

        name_source = getattr(entry, "name_source", None)
        description_source = getattr(entry, "description_source", None)
        self._description_source = description_source
        name_editable = self._text_edit_predicate(name_source)
        description_editable = self._text_edit_predicate(
            description_source
        )

        if name_source is not None:
            # Строка существует, даже если её текст пока пуст: не
            # показываем вместо названия сырой ключ локализации.
            name = entry.name_text
        else:
            name = entry.name_text or entry.field("inv_name") or entry.section

        if description_source is not None:
            description = entry.description_text
        else:
            description = (
                entry.description_text
                or entry.field("description")
                or ""
            )
        description_raw = engine_source_text(
            self._raw_source_text(description_source, description)
        )

        self._populating_text = True
        try:
            self.name_label.setText(name)
            self.name_label.set_edit_allowed(name_editable)
            self.name_label.setToolTip(
                self._text_source_tooltip(name, name_source)
            )

            has_description = bool(description.strip()) or (
                self._text_source_editable(description_source)
            )
            self.description_panel.setVisible(has_description)
            if (
                self._force_description_render
                or description_raw != self._shown_description
            ):
                self.description_label.set_engine_text(
                    description_raw,
                    self._engine_color_defs(),
                    self._palette("text"),
                )
            self._force_description_render = False
            self.description_label.set_edit_allowed(
                description_editable
            )
            self.description_label.setToolTip(
                self._text_source_tooltip(
                    "Описание",
                    description_source,
                )
            )
            self._shown_name = name
            self._shown_description = description_raw
        finally:
            self._populating_text = False

        if callable(self._meta_formatter):
            meta = str(self._meta_formatter(entry) or "")
        else:
            kind = entry.field("kind") or "—"
            texture = entry.field("icons_texture") or entry.icon_texture
            texture_path = (
                str(entry.icon_path)
                if entry.icon_path is not None
                else "не найдена"
            )
            meta = (
                "kind: %s\n"
                "Сетка: x=%d, y=%d; %d×%d (%.0f×%.0f px)\n"
                "Текстура: %s\n%s"
                % (
                    kind,
                    entry.icon_x,
                    entry.icon_y,
                    entry.icon_width,
                    entry.icon_height,
                    entry.icon_width * GRID_SIZE,
                    entry.icon_height * GRID_SIZE,
                    texture,
                    texture_path,
                )
            )
        self.meta_label.setText(meta)

        fields_changed = (
            previous is None
            or previous.section != entry.section
            or previous.fields != entry.fields
        )
        if fields_changed:
            self._populating_fields = True
            self.fields_table.setUpdatesEnabled(False)
            self.fields_table.clearContents()
            self.fields_table.setRowCount(len(entry.fields))

            any_editable = False

            for row, field in enumerate(entry.fields):
                key_item = QTableWidgetItem(field.key)
                value_item = QTableWidgetItem(field.value)
                value_item.setToolTip(field.value)

                # Право на правку проверяет сама таблица в момент вызова:
                # проект мог появиться уже после отрисовки карточки.
                can_edit_field = (
                    field.line_number > 0 or self._allow_missing_edit
                )
                any_editable = any_editable or can_edit_field
                for column, table_item, editable in (
                    (0, key_item, can_edit_field and self._edit_keys),
                    (1, value_item, can_edit_field),
                ):
                    flags = table_item.flags()
                    if editable:
                        flags |= Qt.ItemIsEditable
                    else:
                        flags &= ~Qt.ItemIsEditable
                    table_item.setFlags(flags)
                    self.fields_table.setItem(row, column, table_item)

            self.fields_table.set_edit_allowed(self._can_edit)
            self.fields_table.setEditTriggers(
                (
                    QAbstractItemView.DoubleClicked
                    | QAbstractItemView.EditKeyPressed
                )
                if any_editable
                else QAbstractItemView.NoEditTriggers
            )

            self.fields_table.resizeRowsToContents()
            self.fields_table.setUpdatesEnabled(True)
            self._populating_fields = False

    @staticmethod
    def _raw_source_text(source, fallback=""):
        """Строка для редактора: исходный ``<text>`` с ``\\n`` и ``%c``."""
        if source is not None:
            raw = str(getattr(source, "raw_text", "") or "")
            if raw:
                return raw
            text = str(getattr(source, "text", "") or "")
            if text:
                return text
        return str(fallback or "")

    def _engine_color_defs(self):
        value = self._color_defs
        if callable(value):
            try:
                value = value()
            except Exception:
                return {}
        return value or {}

    def _hint_target(self):
        source = self._description_source
        path = getattr(source, "path", None) if source is not None else None
        return HintTargetInfo(
            surface=SURFACE_ENGINE_TEXT,
            language=LANGUAGE_LOCALIZATION_TEXT,
            path=Path(path) if path else None,
            role="item.description",
            default_color=lambda: self._palette("text"),
        )

    def refresh_color_suggestions(self):
        """Перерисовать описание после изменения ``color_defs.xml``.

        Сами подсказки обновляет общий сервис; карточке остаётся
        применить новую палитру к уже показанному тексту.
        """
        try:
            if not self.description_label.is_editing():
                self.description_label.set_engine_text(
                    self._shown_description,
                    self._engine_color_defs(),
                    self._palette("text"),
                )
        except RuntimeError:
            pass

    @staticmethod
    def _text_source_editable(source):
        return (
            source is not None
            and getattr(source, "path", None) is not None
        )

    def _text_edit_predicate(self, source):
        """Право на правку названия/описания проверяется при клике."""

        def allowed():
            return self._text_source_editable(source) and bool(
                self._can_edit()
            )

        return allowed

    @staticmethod
    def _text_source_tooltip(text, source):
        path = getattr(source, "path", None)
        key = str(getattr(source, "key", "") or "")
        if path is None:
            return str(text or "")
        return (
            "%s\n\nДвойной клик — редактировать.\nXML: %s\nid: %s"
            % (text, path, key)
        )

    def is_saving(self):
        return bool(self._saving)

    def set_saving(self, saving):
        """Заблокировать ввод и показать «часы» на время записи XML."""
        self._saving = bool(saving)
        if self._saving:
            self.name_label.end_editing()
            self.description_label.end_editing()
        widgets = (
            self.name_label,
            self.name_save_btn,
            self.description_label,
            self.description_save_btn,
            self.fields_table,
            self.save_btn,
            self.open_doc_btn,
            self.open_tab_btn,
            self.ammo_btn,
            self.scopes_btn,
        )
        for widget in widgets:
            if widget is None:
                continue
            try:
                widget.setEnabled(not self._saving)
                if self._saving:
                    widget.setCursor(Qt.WaitCursor)
                else:
                    widget.unsetCursor()
            except RuntimeError:
                pass

        try:
            if self._saving:
                self.setCursor(Qt.WaitCursor)
            else:
                self.unsetCursor()
        except RuntimeError:
            pass

        if not self._saving and self._pending_entry is not _MISSING:
            self._schedule_pending_entry_apply()

    def _apply_name_text(self):
        if self._saving or self._populating_text or self._entry is None:
            return

        value = self.name_label.text()
        self.name_label.end_editing()
        if value == self._shown_name:
            return

        if not self._can_edit() or self._on_text_edit is None:
            self.refresh()
            return

        if self._on_text_edit(self._entry.section, "name", value):
            self._shown_name = value
            self._schedule_after_field_change()
        else:
            self.refresh()

    def _on_name_editing_changed(self, editing):
        self.name_save_btn.setVisible(bool(editing))
        self.name_save_btn.setEnabled(bool(editing) and not self._saving)

    def _on_description_editing_changed(self, editing):
        self.description_save_btn.setVisible(bool(editing))
        self.description_save_btn.setEnabled(
            bool(editing) and not self._saving
        )
        if not editing:
            self._schedule_pending_entry_apply()

    def _apply_description_text(self):
        if self._saving or self._populating_text or self._entry is None:
            return

        value = self.description_label.raw_text()
        self.description_label.end_editing()
        if value == self._shown_description:
            return

        if not self._can_edit() or self._on_text_edit is None:
            self.refresh()
            return

        if self._on_text_edit(
            self._entry.section,
            "description",
            value,
        ):
            self._shown_description = value
            self._schedule_after_field_change()
        else:
            self.refresh()

    def _clear_details(self):
        self._populating_text = True
        try:
            self.ammo_btn.setVisible(False)
            self.scopes_btn.setVisible(False)
            self.icon_label.clear()
            self.section_label.setText("—")
            self.name_label.clear()
            self.name_label.set_edit_allowed(False)
            self.name_save_btn.setVisible(False)
            self.meta_label.clear()
            self.description_label.clear()
            self.description_label.set_edit_allowed(False)
            self.description_save_btn.setVisible(False)
            self.description_panel.setVisible(False)
            self.fields_table.clearContents()
            self.fields_table.setRowCount(0)
            self._shown_name = ""
            self._shown_description = ""
            self._force_description_render = False
        finally:
            self._populating_text = False

    # -------------------------------------------------- правка
    def _on_field_item_changed(self, item):
        if self._populating_fields or self._entry is None:
            return
        if not self._can_edit():
            # Проект закрыли уже после открытия редактора ячейки:
            # возвращаем отрисованное значение, чтобы правка не повисла.
            self.refresh()
            return

        row = item.row()
        if row < 0 or row >= len(self._entry.fields):
            return

        field = self._entry.fields[row]
        if field.line_number <= 0 and not self._allow_missing_edit:
            return

        key_item = self.fields_table.item(row, 0)
        value_item = self.fields_table.item(row, 1)
        if key_item is None or value_item is None:
            return

        new_key = key_item.text().strip()
        new_value = value_item.text().strip()
        if not new_key:
            self.refresh()
            return

        if new_key == field.key and new_value == field.value:
            return

        new_line = "%s = %s" % (new_key, new_value)
        if new_key != field.key and self._on_field_rename is not None:
            if not self._on_field_rename(
                self._entry.section,
                field.key,
                new_key,
                new_value,
            ):
                self.refresh()
            else:
                self._schedule_after_field_change()
            return

        if new_key == field.key and self._on_field_edit is not None:
            if not self._on_field_edit(
                self._entry.section,
                new_key,
                new_value,
            ):
                self.refresh()
            else:
                self._schedule_after_field_change()
            return

        if self._on_replace_line is None:
            self.refresh()
            return
        if not self._on_replace_line(int(field.line_number), new_line):
            self.refresh()
        else:
            self._schedule_after_field_change()

    def _schedule_after_field_change(self):
        """Обновить карточку после успешной правки поля.

        Когда правка уходит в асинхронную очередь, карточку обновит
        владелец очереди готовой проекцией. Синхронный ``refresh``
        здесь недопустим: он заново соберёт предмет в UI-потоке и вернёт
        те самые зависания на несколько секунд.
        """
        # Проекция, посчитанная до этой правки, уже неактуальна.
        self._discard_pending_entry()
        if not self._defer_field_refresh:
            QTimer.singleShot(0, self.refresh)
    def _on_name_context_menu(self, position):
        if self.name_label.is_editing():
            menu = self.name_label.createStandardContextMenu()
        else:
            menu = self.name_label.createStandardContextMenu()
            self._add_open_xml_action(
                menu,
                getattr(self._entry, "name_source", None),
            )
        menu.exec_(self.name_label.mapToGlobal(position))

    def _on_description_context_menu(self, position):
        menu = self.description_label.createStandardContextMenu()
        if not self.description_label.is_editing():
            self._add_open_xml_action(
                menu,
                getattr(self._entry, "description_source", None),
            )
        menu.exec_(self.description_label.mapToGlobal(position))

    def _add_open_xml_action(self, menu, source):
        if source is None or getattr(source, "path", None) is None:
            return None
        menu.addSeparator()
        action = menu.addAction("Открыть XML")
        action.triggered.connect(
            lambda _checked=False: self._open_text_source(source)
        )
        return action

    def _open_text_source(self, source):
        if self._on_open_text_source is not None:
            self._on_open_text_source(source)

    def _text_source_for_field(self, field):
        """XML-объявление для текстового поля (``inv_name`` и т.п.)."""
        entry = self._entry
        if entry is None:
            return None

        key = str(getattr(field, "key", "") or "").strip().lower()
        if not key:
            return None

        sources = getattr(entry, "text_sources", None) or {}
        source = sources.get(key)
        if source is not None:
            return source

        # Совместимость с записями, собранными до появления text_sources.
        if key == "inv_name":
            return getattr(entry, "name_source", None)
        if key == "description":
            return getattr(entry, "description_source", None)
        return None

    def _on_fields_context_menu(self, position):
        index = self.fields_table.indexAt(position)
        if not index.isValid():
            return

        entry = self._entry
        row = index.row()
        if entry is None or row < 0 or row >= len(entry.fields):
            return

        field = entry.fields[row]
        line = field.line_number or entry.line_number
        editable = bool(self._can_edit())
        text_source = self._text_source_for_field(field)

        menu = QMenu(self)

        open_xml_action = None
        if text_source is not None:
            open_xml_action = menu.addAction("Открыть XML")
            menu.addSeparator()

        go_action = menu.addAction("Перейти к строке")
        go_action.setEnabled(line > 0)

        add_action = menu.addAction("Добавить строку под")
        add_action.setEnabled(editable and line > 0)

        delete_action = menu.addAction("Удалить строку")
        delete_action.setEnabled(editable and field.line_number > 0)

        chosen = menu.exec_(
            self.fields_table.mapToGlobal(position)
        )

        if chosen is open_xml_action and text_source is not None:
            self._open_text_source(text_source)
        elif chosen is go_action and line > 0:
            self._go_to_line(line)
        elif chosen is add_action and line > 0:
            self._add_line_under(entry, field, line)
        elif chosen is delete_action and field.line_number > 0:
            self._delete_selected_line(entry, field)

    def _go_to_line(self, line_number):
        if self._on_go_to_line is not None:
            self._on_go_to_line(int(line_number))

    def _add_line_under(self, entry, field, line_number):
        text, ok = QInputDialog.getText(
            self,
            "Добавить строку под",
            "Строка LTX:",
            text="",
        )
        if not ok:
            return

        text = str(text).rstrip("\r\n")
        if not text.strip():
            return

        if "=" not in text:
            QMessageBox.warning(
                self,
                "Строка LTX",
                "Введите строку вида: ключ = значение",
            )
            return

        if self._on_insert_line is None:
            return
        if self._on_insert_line(int(line_number), text):
            self.refresh()

    def _delete_selected_line(self, entry, field):
        if self._on_delete_line is None:
            return
        if self._on_delete_line(int(field.line_number)):
            self.refresh()

    def _save(self):
        if self._on_save is not None:
            self._on_save()

    def _undo(self):
        if self._on_undo is not None:
            self._on_undo()

    def _redo(self):
        if self._on_redo is not None:
            self._on_redo()

    def undo(self):
        self._undo()

    def redo(self):
        self._redo()

    def _update_ammo_button(self, section):
        visible = False
        if self._on_open_ammo is not None and self._has_ammo is not None:
            try:
                visible = bool(self._has_ammo(section))
            except Exception:
                visible = False
        self.ammo_btn.setVisible(visible)

    def _open_ammo(self):
        if self._on_open_ammo is None:
            return
        section = (
            self._entry.section if self._entry is not None else self._section
        )
        if section:
            self._on_open_ammo(section)

    def _update_scopes_button(self, section):
        visible = False
        if self._on_open_scopes is not None and self._has_scopes is not None:
            try:
                visible = bool(self._has_scopes(section))
            except Exception:
                visible = False
        self.scopes_btn.setVisible(visible)

    def _open_scopes(self):
        if self._on_open_scopes is None:
            return
        section = (
            self._entry.section if self._entry is not None else self._section
        )
        if section:
            self._on_open_scopes(section)

    def _open_as_tab(self):
        if self._on_open_as_tab is not None:
            self._on_open_as_tab(self._section)

    def _open_document(self):
        if self._on_open_document is not None:
            self._on_open_document()

    # -------------------------------------------------- утилиты
    def _detail_pixmap(self, image):
        if image is None or image.isNull():
            return self._placeholder

        pixmap = QPixmap.fromImage(image)
        if pixmap.width() > 170 or pixmap.height() > 170:
            pixmap = pixmap.scaled(
                170,
                170,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        return pixmap

    def _palette(self, name, fallback=None):
        try:
            value = self._theme_color(name)
        except Exception:
            value = None
        return value or fallback or ""


class ItemViewerWindow(QDialog):
    """Немодальное окно: список предметов слева, поля и иконка справа."""

    def __init__(
        self,
        theme_color=None,
        color_defs=None,
        attach_hints=None,
        on_refresh=None,
        on_closed=None,
        can_edit=None,
        on_replace_line=None,
        on_delete_line=None,
        on_insert_line=None,
        on_field_edit=None,
        on_field_rename=None,
        on_text_edit=None,
        on_go_to_line=None,
        on_save=None,
        on_create_item=None,
        on_item_entry=None,
        on_open_card=None,
        on_open_document=None,
        on_open_text_source=None,
        on_undo=None,
        on_redo=None,
        document_title="",
        defer_field_refresh=False,
        defer_entry_refresh=False,
        on_request_entry=None,
        has_scopes=None,
        on_open_scopes=None,
        has_ammo=None,
        on_open_ammo=None,
        parent=None,
    ):
        super().__init__(parent)

        self._theme_color = theme_color or (
            lambda name, fallback=None: fallback
        )
        self._color_defs = color_defs if color_defs is not None else {}
        self._attach_hints = attach_hints
        self._on_refresh = on_refresh
        self._on_closed = on_closed
        self._can_edit = can_edit or (lambda: False)
        self._on_replace_line = on_replace_line
        self._on_delete_line = on_delete_line
        self._on_insert_line = on_insert_line
        self._on_field_edit = on_field_edit
        self._on_field_rename = on_field_rename
        self._on_text_edit = on_text_edit
        self._on_go_to_line = on_go_to_line
        self._on_save = on_save
        self._on_create_item = on_create_item
        self._on_item_entry = on_item_entry
        self._on_open_card = on_open_card
        self._on_open_document = on_open_document
        self._on_open_text_source = on_open_text_source
        self._on_undo = on_undo
        self._on_redo = on_redo
        self._document_title = str(document_title or "")
        self._defer_field_refresh = bool(defer_field_refresh)
        self._defer_entry_refresh = bool(defer_entry_refresh)
        self._on_request_entry = on_request_entry
        self._has_scopes = has_scopes
        self._on_open_scopes = on_open_scopes
        self._has_ammo = has_ammo
        self._on_open_ammo = on_open_ammo

        self._catalog = None
        self._variant_to_base = {}
        self._images = {}
        self._updating = False
        self._populating_fields = False
        self._current_entry = None
        self._refresh_pending = False

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(DEFAULT_SEARCH_DELAY_MS)
        self._filter_timer.timeout.connect(self._apply_filter_now)

        self._placeholder = _placeholder_pixmap(
            self._palette("text_muted")
        )

        self.setWindowTitle("Просмотр игровых предметов")
        self.resize(1180, 760)

        layout = QVBoxLayout(self)

        # -------------------------------------------------- шапка
        self.info_label = QLabel("Загрузка каталога…")
        self.info_label.setWordWrap(True)
        self.info_label.setProperty("role", "muted")
        layout.addWidget(self.info_label)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Фильтр:"))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(
            "секция, kind, inv_name, описание…"
        )
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._schedule_filter)
        filter_row.addWidget(self.filter_edit, 1)
        layout.addLayout(filter_row)

        # -------------------------------------------------- основная область
        splitter = QSplitter(Qt.Horizontal)

        # Модель + прокси: фильтрация меняет только прокси и не вызывает
        # setHidden() для тысяч элементов (именно это давало мерцание).
        # Модель лёгкая: по объекту на видимую строку, а не на весь каталог.
        self.model = ItemListModel(self)
        self.model.set_icon_provider(self._gallery_icon)
        self.proxy = ItemFilterProxy(self)
        self.proxy.setSourceModel(self.model)

        # Колонка группировки по kind. Это обычный список с
        # ExtendedSelection: выбранные строки просто подсвечиваются
        # штатным цветом выделения, без чекбоксов и иконок.
        self.kind_panel = QWidget()
        self.kind_panel.setMinimumWidth(190)
        kind_layout = QVBoxLayout(self.kind_panel)
        kind_layout.setContentsMargins(0, 0, 0, 0)
        kind_layout.setSpacing(4)

        kind_caption = QLabel("kind")
        kind_caption.setProperty("role", "muted")
        kind_layout.addWidget(kind_caption)

        self.kind_list = KindListWidget()
        # MultiSelection: обычный клик переключает только эту строку,
        # не сбрасывая остальные выбранные kind.
        self.kind_list.setSelectionMode(
            QAbstractItemView.MultiSelection
        )
        self.kind_list.setUniformItemSizes(True)
        self.kind_list.itemSelectionChanged.connect(
            self._on_kind_selection_changed
        )
        kind_layout.addWidget(self.kind_list, 1)

        select_all_btn = QPushButton("Выбрать все")
        select_all_btn.clicked.connect(self.kind_list.selectAll)
        kind_layout.addWidget(select_all_btn)

        clear_all_btn = QPushButton("Снять все")
        clear_all_btn.clicked.connect(self.kind_list.clearSelection)
        kind_layout.addWidget(clear_all_btn)

        splitter.addWidget(self.kind_panel)

        self.list_view = ItemGalleryView()
        self.list_view.setModel(self.proxy)
        self.list_view.setDragEnabled(True)
        self.list_view.setDragDropMode(QAbstractItemView.DragOnly)
        self.list_view.setViewMode(QListView.IconMode)
        self.list_view.setResizeMode(QListView.Adjust)
        self.list_view.setMovement(QListView.Static)
        self.list_view.setIconSize(QSize(GALLERY_ICON_SIZE, GALLERY_ICON_SIZE))
        self.list_view.setGridSize(QSize(128, 146))
        self.list_view.setWordWrap(True)
        # Сетка фиксированная: не заставляем вид запрашивать иконку и
        # sizeHint у каждой строки каталога при раскладке.
        self.list_view.setUniformItemSizes(True)
        self.list_view.setSpacing(4)
        self.list_view.setSelectionMode(
            QAbstractItemView.SingleSelection
        )
        self.list_view.selectionModel().currentChanged.connect(
            self._on_current_changed
        )
        self.list_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_view.customContextMenuRequested.connect(
            self._on_item_context_menu
        )
        splitter.addWidget(self.list_view)

        self.card = ItemCardView(
            get_entry=self._live_entry,
            get_image=self._image_for,
            can_edit=self._can_edit,
            on_replace_line=self._on_replace_line,
            on_delete_line=self._on_delete_line,
            on_insert_line=self._on_insert_line,
            on_field_edit=self._on_field_edit,
            on_field_rename=self._on_field_rename,
            on_text_edit=self._on_text_edit,
            on_go_to_line=self._on_go_to_line,
            on_save=self._on_save,
            on_undo=self._on_undo,
            on_redo=self._on_redo,
            on_open_as_tab=self._open_current_card,
            on_open_document=None,
            on_open_text_source=self._on_open_text_source,
            theme_color=self._theme_color,
            color_defs=self._color_defs,
            attach_hints=self._attach_hints,
            document_title=self._document_title,
            preview=True,
            defer_field_refresh=self._defer_field_refresh,
            on_request_entry=self._request_entry_for_section,
            sync_fetch=not self._defer_entry_refresh,
            has_scopes=self._has_scopes,
            on_open_scopes=self._on_open_scopes,
            has_ammo=self._has_ammo,
            on_open_ammo=self._on_open_ammo,
        )
        splitter.addWidget(self.card)

        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 0)
        splitter.setStretchFactor(2, 1)
        splitter.setSizes([180, 300, 700])
        layout.addWidget(splitter, 1)

        # -------------------------------------------------- кнопки
        buttons = QHBoxLayout()

        self.create_btn = QPushButton("Создать предмет")
        self.create_btn.clicked.connect(self._open_create_item_dialog)
        self.create_btn.setEnabled(self._on_create_item is not None)
        buttons.addWidget(self.create_btn)

        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.setToolTip("Обновить каталог")
        self.refresh_btn.clicked.connect(self._refresh)
        buttons.addWidget(self.refresh_btn)

        buttons.addStretch(1)

        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.close)
        buttons.addWidget(close_btn)

        layout.addLayout(buttons)

        QShortcut(
            QKeySequence("Ctrl+S"),
            self,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._request_save,
        )

    # -------------------------------------------------- наполнение
    def set_catalog(self, catalog, images, rows=None):
        """Применить готовый каталог: O(1) на создание строк модели.

        ``rows`` собирает фоновая задача. Без них (тесты, прямой вызов)
        строки собираются здесь; Qt-объекты на каждый предмет не
        создаются в любом случае.
        """
        self._catalog = catalog
        self._images = images or {}
        self._variant_to_base = {}
        for group in (
            getattr(catalog, "scope_groups", ()) or ()
        ):
            for variant in group.variants:
                self._variant_to_base[str(variant.section).lower()] = (
                    group.base_section
                )
        if rows is None:
            rows = build_item_rows(
                catalog.items,
                getattr(catalog, "scope_groups", ()),
            )

        source = (
            catalog.source_path.name
            if catalog.source_path is not None
            else "не найден"
        )
        info = "Источник: %s • предметов: %d" % (source, len(rows))
        if catalog.warnings:
            info += "\n" + "\n".join(catalog.warnings)
        self.info_label.setText(info)

        self._filter_timer.stop()
        self._updating = True
        self.list_view.setUpdatesEnabled(False)

        self.model.set_rows(rows)
        self.model.set_icon_provider(self._gallery_icon)

        # Список kind: обычные строки, выбранные подсвечиваются темой.
        kinds = sorted(
            {row.kind for row in rows},
            key=lambda kind: (kind == "", kind.lower()),
        )

        self.kind_list.blockSignals(True)
        self.kind_list.clear()
        for kind in kinds:
            item = QListWidgetItem(kind or "(без kind)")
            item.setData(Qt.UserRole, kind)
            self.kind_list.addItem(item)
        self.kind_list.selectAll()
        self.kind_list.blockSignals(False)

        self.proxy.set_filters(
            self.filter_edit.text(),
            self._selected_kinds(),
        )
        self.list_view.setUpdatesEnabled(True)
        self._updating = False

        self._current_entry = None
        self.card.set_section(None, None)
        self._select_first_visible()

    def _first_entry(self):
        if self.proxy.rowCount() <= 0:
            return None
        return self._entry_from_index(self.proxy.index(0, 0))

    def _select_first_visible(self):
        entry = self._first_entry()
        if entry is None:
            self.card.set_section(None, None)
            return

        was_updating = self._updating
        self._updating = True
        self.list_view.setCurrentIndex(self.proxy.index(0, 0))
        self._updating = was_updating

        self._current_entry = entry
        self.card.set_section(entry.section, entry)

    def _entry_from_index(self, index):
        if index is None or not index.isValid():
            return None
        source = self.proxy.mapToSource(index)
        return self.model.entry_at(source.row())

    def _gallery_pixmap(self, image):
        if image is None or image.isNull():
            return self._placeholder

        pixmap = QPixmap.fromImage(image)
        if (
            pixmap.width() > GALLERY_ICON_SIZE
            or pixmap.height() > GALLERY_ICON_SIZE
        ):
            pixmap = pixmap.scaled(
                GALLERY_ICON_SIZE,
                GALLERY_ICON_SIZE,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        return pixmap

    def _gallery_icon(self, section):
        """QIcon только для строки, которую реально спросил вид."""
        return QIcon(self._gallery_pixmap(self._images.get(section)))

    # -------------------------------------------------- выбор
    def _on_item_context_menu(self, position):
        """ПКМ по предмету: открыть его карточку как вкладку."""
        if self._on_open_card is None:
            return

        viewport = self.list_view.viewport()
        viewport_pos = viewport.mapFrom(self.list_view, position)
        index = self.list_view.indexAt(viewport_pos)
        if not index.isValid():
            return

        entry = self._entry_from_index(index)
        if entry is None:
            return

        self.list_view.setCurrentIndex(index)

        menu = QMenu(self.list_view)
        open_action = menu.addAction("Открыть в новой вкладке")
        chosen = menu.exec_(viewport.mapToGlobal(viewport_pos))
        if chosen is open_action:
            self._open_current_card(entry.section)

    def _on_current_changed(self, current, _previous):
        if self._updating:
            return

        entry = self._entry_from_index(current)
        if entry is None:
            self._current_entry = None
            self.card.set_section(None, None)
            return

        if entry is self._current_entry:
            return

        self._current_entry = entry
        self.card.set_section(entry.section, entry)

    def _request_entry_for_section(self, section):
        """Фоновая пересборка выбранного предмета (без UI-потока)."""
        if self._on_request_entry is not None:
            try:
                self._on_request_entry(section)
            except Exception:
                log.exception("Не удалось запросить проекцию предмета")

    def _live_entry(self):
        section = self.card.section()
        if self._on_item_entry is not None:
            return self._on_item_entry(section)
        return self.entry_for_section(section)

    def entry_for_section(self, section):
        row_index = self.model.index_of(section)
        if row_index < 0:
            return None
        return self.model.entry_at(row_index)

    def select_section(self, section) -> bool:
        """Выбрать предмет в каталоге по имени секции."""
        section = self._variant_to_base.get(
            str(section or "").strip().lower(),
            section,
        )
        row_index = self.model.index_of(section)
        if row_index < 0:
            return False
        source_index = self.model.index(row_index, 0)
        index = self.proxy.mapFromSource(source_index)
        if not index.isValid():
            return False
        self.list_view.setCurrentIndex(index)
        self.list_view.scrollTo(index)
        return True

    def _image_for(self, section):
        return self._images.get(section)

    def _open_current_card(self, section):
        if self._on_open_card is not None:
            self._on_open_card(section)

    def update_section(self, section, entry):
        """Обновить одну строку каталога после изменения документа."""
        if str(section or "").lower() in self._variant_to_base:
            return
        if entry is None:
            self._remove_section(section)
            return

        if not self.model.update_entry(entry.section, entry):
            self.model.append_entry(entry)

        if (
            self._current_entry is not None
            and self._current_entry.section == entry.section
        ):
            self._current_entry = entry
            self.card.refresh(entry)

    def _remove_section(self, section):
        if not self.model.remove_section(section):
            return
        if (
            self._current_entry is not None
            and self._current_entry.section.lower()
            == str(section or "").lower()
        ):
            self._current_entry = None
            self.card.set_section(None, None)

    # -------------------------------------------------- фильтр / кнопки
    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted() and callable(self._on_closed):
            self._on_closed()

    def showEvent(self, event):
        super().showEvent(event)
        self.card.refresh(self._current_entry)

    def _request_save(self):
        if self._on_save is not None:
            self._on_save()

    def _schedule_filter(self, _text):
        """Не фильтровать на каждый символ: один проход после паузы."""
        self._filter_timer.start()

    def _selected_kinds(self):
        """Выбранные kind или None, если выбраны все."""
        if self.kind_list.count() == 0:
            return None
        selected = {
            str(item.data(Qt.UserRole) or "")
            for item in self.kind_list.selectedItems()
        }
        if len(selected) == self.kind_list.count():
            return None
        return selected

    def _on_kind_selection_changed(self):
        if self._updating:
            return
        self._filter_timer.stop()
        self._apply_filter_now()

    def _apply_filter_now(self):
        previous = self._current_entry

        self._updating = True
        self.list_view.setUpdatesEnabled(False)
        try:
            self.proxy.set_filters(
                self.filter_edit.text(),
                self._selected_kinds(),
            )
            entry = self._restore_or_first_entry(previous)
        finally:
            self.list_view.setUpdatesEnabled(True)
            self._updating = False

        if entry is None:
            self._current_entry = None
            self.card.set_section(None, None)
            return

        if entry is not previous:
            self._current_entry = entry
            self.card.set_section(entry.section, entry)

    def _restore_or_first_entry(self, previous):
        """Сохранить выбранный предмет, если он прошёл фильтр."""
        if previous is not None:
            section = previous.section
            for row in range(self.proxy.rowCount()):
                index = self.proxy.index(row, 0)
                entry = self._entry_from_index(index)
                if entry is not None and entry.section == section:
                    self.list_view.setCurrentIndex(index)
                    return entry

        entry = self._first_entry()
        if entry is not None:
            self.list_view.setCurrentIndex(self.proxy.index(0, 0))
        return entry

    def set_refresh_pending(self, pending):
        """Пометить кнопку «Обновить», если каталог устарел."""
        self._refresh_pending = bool(pending)
        self.refresh_btn.setText(
            "Обновить*" if self._refresh_pending else "Обновить"
        )
        self.refresh_btn.setToolTip(
            "Обновить каталог: system.ltx изменён"
            if self._refresh_pending
            else "Обновить каталог"
        )
        self._update_refresh_style()

    def _update_refresh_style(self):
        role = "attention" if self._refresh_pending else ""
        if self.refresh_btn.property("role") == role:
            return
        self.refresh_btn.setProperty("role", role)
        style = self.refresh_btn.style()
        style.unpolish(self.refresh_btn)
        style.polish(self.refresh_btn)
        self.refresh_btn.update()

    def _refresh(self):
        if self._on_refresh is not None:
            self._on_refresh()

    def _parent_candidates(self):
        """Родители, которые встречаются хотя бы в одной секции."""
        catalog = self._catalog
        candidates = {
            str(parent).strip()
            for parent in (getattr(catalog, "parent_names", ()) or ())
            if str(parent).strip()
        }

        # Резерв: если исходные файлы недоступны, используем токены
        # наследования из resolved-секций, а затем все имена секций.
        for section in getattr(catalog, "sections", ()) or ():
            candidates.update(
                str(parent).strip()
                for parent in (section.parents or ())
                if str(parent).strip()
            )

        if not candidates:
            candidates.update(
                section.name
                for section in (getattr(catalog, "sections", ()) or ())
                if section.name
            )

        return candidates

    def _open_create_item_dialog(self):
        if self._on_create_item is None:
            return

        dialog = CreateItemDialog(
            self._parent_candidates(),
            self,
            attach_hints=self._attach_hints,
        )
        if not self.ctx.ui.open_window(
            WindowSpec(
                key="item_browser.create_item",
                title="Создать предмет",
                kind="dialog",
                state_key="item_browser.create_item",
            ),
            dialog,
        ):
            return

        section, parent = dialog.values()
        self._on_create_item(section, parent)

    def refresh_theme(self):
        self._placeholder = _placeholder_pixmap(
            self._palette("text_muted")
        )
        self.model.clear_icons()
        self.card.refresh_theme()
        self._update_refresh_style()
        self.update()

    def _palette(self, name, fallback=None):
        try:
            value = self._theme_color(name)
        except Exception:
            value = None
        return value or fallback or ""


class WeaponScopesWindow(QDialog):
    """Окно прицелов одного оружия: галерея прицелов и их настройки."""

    def __init__(
        self,
        base_section="",
        theme_color=None,
        color_defs=None,
        attach_hints=None,
        get_image=None,
        can_edit=None,
        on_field_edit=None,
        on_refresh=None,
        on_closed=None,
        parent=None,
    ):
        super().__init__(parent)

        self.base_section = str(base_section or "")
        self.window_key = "%s:%s" % (
            WEAPON_SCOPES_WINDOW_KEY,
            self.base_section.lower(),
        )
        self._theme_color = theme_color or (
            lambda name, fallback=None: fallback
        )
        self._color_defs = color_defs if color_defs is not None else {}
        self._attach_hints = attach_hints
        self._get_image = get_image
        self._can_edit = can_edit or (lambda: False)
        self._on_field_edit = on_field_edit
        self._on_refresh = on_refresh
        self._on_closed = on_closed
        self._base_entry = None
        self._rows = []
        self._row_by_variant = {}
        self._current_entry = None
        self._updating = False
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(DEFAULT_SEARCH_DELAY_MS)
        self._filter_timer.timeout.connect(self._apply_filter_now)
        self._placeholder = _placeholder_pixmap(
            self._palette("text_muted")
        )

        self.setWindowTitle("Прицелы: %s" % self.base_section)
        self.resize(1180, 760)

        layout = QVBoxLayout(self)
        self.info_label = QLabel("Загрузка прицелов…")
        self.info_label.setWordWrap(True)
        self.info_label.setProperty("role", "muted")
        layout.addWidget(self.info_label)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Фильтр:"))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(
            "название прицела, секция прицела, секция варианта…"
        )
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._schedule_filter)
        filter_row.addWidget(self.filter_edit, 1)
        layout.addLayout(filter_row)

        splitter = QSplitter(Qt.Horizontal)
        self.model = ItemListModel(self)
        self.model.set_icon_provider(self._gallery_icon)
        self.proxy = ItemFilterProxy(self)
        self.proxy.setSourceModel(self.model)

        self.list_view = QListView()
        self.list_view.setModel(self.proxy)
        self.list_view.setViewMode(QListView.IconMode)
        self.list_view.setResizeMode(QListView.Adjust)
        self.list_view.setMovement(QListView.Static)
        self.list_view.setIconSize(
            QSize(GALLERY_ICON_SIZE, GALLERY_ICON_SIZE)
        )
        self.list_view.setGridSize(QSize(128, 146))
        self.list_view.setWordWrap(True)
        self.list_view.setUniformItemSizes(True)
        self.list_view.setSpacing(4)
        self.list_view.setSelectionMode(
            QAbstractItemView.SingleSelection
        )
        self.list_view.selectionModel().currentChanged.connect(
            self._on_current_changed
        )
        splitter.addWidget(self.list_view)

        self.card = ItemCardView(
            get_entry=self._live_entry,
            get_image=self._card_image,
            can_edit=self._can_edit,
            on_field_edit=self._on_scope_field_edit,
            theme_color=self._theme_color,
            color_defs=self._color_defs,
            attach_hints=self._attach_hints,
            preview=True,
            defer_field_refresh=True,
            meta_formatter=self._scope_meta,
            edit_keys=False,
            allow_missing_edit=True,
        )
        splitter.addWidget(self.card)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([420, 720])
        layout.addWidget(splitter, 1)

        buttons = QHBoxLayout()
        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.setToolTip("Обновить каталог")
        self.refresh_btn.clicked.connect(self._refresh)
        buttons.addWidget(self.refresh_btn)
        buttons.addStretch(1)
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.close)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

    # -------------------------------------------------- наполнение
    def set_scope_rows(self, base_section, base_entry, rows):
        self.base_section = str(base_section or self.base_section)
        self.window_key = "%s:%s" % (
            WEAPON_SCOPES_WINDOW_KEY,
            self.base_section.lower(),
        )
        self.setWindowTitle("Прицелы: %s" % self.base_section)
        self._base_entry = base_entry
        self._rows = list(rows or ())
        self._row_by_variant = {
            str(row.entry.section).lower(): row
            for row in self._rows
        }

        base_name = (
            getattr(base_entry, "name_text", "")
            if base_entry is not None
            else ""
        )
        if not base_name and base_entry is not None:
            base_name = base_entry.field("inv_name") or ""
        info = "Оружие: [%s] • прицелов: %d" % (
            self.base_section,
            len(self._rows),
        )
        if base_name and str(base_name).lower() != self.base_section.lower():
            info += "\n%s" % base_name
        self.info_label.setText(info)

        previous = (
            self._current_entry.section
            if self._current_entry is not None
            else ""
        )
        self._filter_timer.stop()
        self._updating = True
        self.list_view.setUpdatesEnabled(False)
        try:
            self.model.set_rows(self._rows)
            self.proxy.set_filters(self.filter_edit.text(), None)
            row = self._restore_or_first(previous)
            self._current_entry = row.entry if row is not None else None
        finally:
            self.list_view.setUpdatesEnabled(True)
            self._updating = False
        self._apply_current_card()

    def _live_entry(self):
        return self._current_entry

    def _card_image(self, section):
        if self._get_image is None:
            return None
        try:
            return self._get_image(section)
        except Exception:
            return None

    def _gallery_icon(self, section):
        image = self._card_image(section)
        return QIcon(self._gallery_pixmap(image))

    def _gallery_pixmap(self, image):
        if image is None or image.isNull():
            return self._placeholder
        pixmap = QPixmap.fromImage(image)
        if (
            pixmap.width() > GALLERY_ICON_SIZE
            or pixmap.height() > GALLERY_ICON_SIZE
        ):
            pixmap = pixmap.scaled(
                GALLERY_ICON_SIZE,
                GALLERY_ICON_SIZE,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        return pixmap

    def _scope_meta(self, entry):
        row = self._row_by_variant.get(
            str(entry.section).lower()
        )
        scope_section = (
            row.scope_section if row is not None else entry.section
        )
        text = "Прицел: [%s]\nВариант: [%s]" % (
            scope_section,
            entry.section,
        )
        if self.base_section:
            text += "\nБазовое оружие: [%s]" % self.base_section
        return text

    # -------------------------------------------------- выбор и фильтр
    def _row_from_index(self, index):
        if index is None or not index.isValid():
            return None
        source = self.proxy.mapToSource(index)
        return self.model.row_at(source.row())

    def _restore_or_first(self, previous=""):
        index = None
        if previous:
            row_index = self.model.index_of(previous)
            if row_index >= 0:
                candidate = self.proxy.mapFromSource(
                    self.model.index(row_index, 0)
                )
                if candidate.isValid():
                    index = candidate
        if index is None and self.proxy.rowCount() > 0:
            index = self.proxy.index(0, 0)
        if index is not None and index.isValid():
            self.list_view.setCurrentIndex(index)
        else:
            self._current_entry = None
            self.card.set_section(None, None)
        return self._row_from_index(index)

    def _apply_current_card(self):
        if self._current_entry is None:
            self.card.set_section(None, None)
        else:
            self.card.set_section(
                self._current_entry.section,
                self._current_entry,
            )

    def _on_current_changed(self, current, _previous):
        if self._updating:
            return
        row = self._row_from_index(current)
        if row is None:
            self._current_entry = None
            self.card.set_section(None, None)
            return
        if row.entry is self._current_entry:
            return
        self._current_entry = row.entry
        self.card.set_section(row.entry.section, row.entry)

    def _schedule_filter(self, _text):
        self._filter_timer.start()

    def _apply_filter_now(self):
        previous = (
            self._current_entry.section
            if self._current_entry is not None
            else ""
        )
        self._updating = True
        self.list_view.setUpdatesEnabled(False)
        try:
            self.proxy.set_filters(self.filter_edit.text(), None)
            row = self._restore_or_first(previous)
            self._current_entry = row.entry if row is not None else None
        finally:
            self.list_view.setUpdatesEnabled(True)
            self._updating = False
        self._apply_current_card()

    def _on_scope_field_edit(self, section, key, value):
        if self._on_field_edit is None:
            return False
        try:
            return bool(self._on_field_edit(section, key, value))
        except Exception:
            return False

    def _refresh(self):
        if self._on_refresh is not None:
            self._on_refresh()

    # -------------------------------------------------- события
    def showEvent(self, event):
        super().showEvent(event)
        if self._current_entry is not None:
            self.card.refresh(self._current_entry)
        else:
            self.card.refresh()

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted() and callable(self._on_closed):
            self._on_closed()

    def refresh_theme(self):
        self._placeholder = _placeholder_pixmap(
            self._palette("text_muted")
        )
        self.model.clear_icons()
        self.card.refresh_theme()
        self.update()

    def _palette(self, name, fallback=None):
        try:
            value = self._theme_color(name)
        except Exception:
            value = None
        return value or fallback or ""


class WeaponAmmoWindow(QDialog):
    """Окно патронов одного оружия: добавление и удаление из ammo_class."""

    def __init__(
        self,
        base_section="",
        theme_color=None,
        color_defs=None,
        attach_hints=None,
        get_image=None,
        can_edit=None,
        on_add_ammo=None,
        on_remove_ammo=None,
        on_refresh=None,
        on_closed=None,
        parent=None,
    ):
        super().__init__(parent)

        self.base_section = str(base_section or "")
        self.window_key = "%s:%s" % (
            WEAPON_AMMO_WINDOW_KEY,
            self.base_section.lower(),
        )
        self._theme_color = theme_color or (
            lambda name, fallback=None: fallback
        )
        self._color_defs = color_defs if color_defs is not None else {}
        self._attach_hints = attach_hints
        self._get_image = get_image
        self._can_edit = can_edit or (lambda: False)
        self._on_add_ammo = on_add_ammo
        self._on_remove_ammo = on_remove_ammo
        self._on_refresh = on_refresh
        self._on_closed = on_closed
        self._base_entry = None
        self._active_sections = ()
        self._active_rows = []
        self._all_rows = []
        self._current_entry = None
        self._busy = False
        self._updating = False
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(DEFAULT_SEARCH_DELAY_MS)
        self._filter_timer.timeout.connect(self._apply_filter_now)
        self._placeholder = _placeholder_pixmap(
            self._palette("text_muted")
        )

        self.setWindowTitle("Патроны: %s" % self.base_section)
        self.resize(1180, 760)

        layout = QVBoxLayout(self)
        self.info_label = QLabel("Загрузка патронов…")
        self.info_label.setWordWrap(True)
        self.info_label.setProperty("role", "muted")
        layout.addWidget(self.info_label)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Фильтр:"))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(
            "название патрона, секция патрона…"
        )
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._schedule_filter)
        filter_row.addWidget(self.filter_edit, 1)
        layout.addLayout(filter_row)

        options_row = QHBoxLayout()
        self.all_chk = QCheckBox("Показывать все патроны")
        self.all_chk.setToolTip(
            "Показать все патроны каталога, чтобы добавить новые"
        )
        self.all_chk.toggled.connect(self._on_mode_changed)
        options_row.addWidget(self.all_chk)
        options_row.addStretch(1)
        layout.addLayout(options_row)

        splitter = QSplitter(Qt.Horizontal)
        self.model = ItemListModel(self)
        self.model.set_icon_provider(self._gallery_icon)
        self.proxy = ItemFilterProxy(self)
        self.proxy.setSourceModel(self.model)

        self.list_view = QListView()
        self.list_view.setModel(self.proxy)
        self.list_view.setViewMode(QListView.IconMode)
        self.list_view.setResizeMode(QListView.Adjust)
        self.list_view.setMovement(QListView.Static)
        self.list_view.setIconSize(
            QSize(GALLERY_ICON_SIZE, GALLERY_ICON_SIZE)
        )
        self.list_view.setGridSize(QSize(128, 146))
        self.list_view.setWordWrap(True)
        self.list_view.setUniformItemSizes(True)
        self.list_view.setSpacing(4)
        self.list_view.setSelectionMode(
            QAbstractItemView.SingleSelection
        )
        self.list_view.selectionModel().currentChanged.connect(
            self._on_current_changed
        )
        splitter.addWidget(self.list_view)

        self.card = ItemCardView(
            get_entry=self._live_entry,
            get_image=self._card_image,
            can_edit=lambda: False,
            theme_color=self._theme_color,
            color_defs=self._color_defs,
            attach_hints=self._attach_hints,
            preview=True,
            defer_field_refresh=True,
            meta_formatter=self._ammo_meta,
            edit_keys=False,
        )
        splitter.addWidget(self.card)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([420, 720])
        layout.addWidget(splitter, 1)

        buttons = QHBoxLayout()
        self.add_btn = QPushButton("Добавить в оружие")
        self.add_btn.setToolTip(
            "Добавить выбранный патрон в ammo_class оружия"
        )
        self.add_btn.clicked.connect(self._add_current)
        self.add_btn.setEnabled(False)
        buttons.addWidget(self.add_btn)

        self.remove_btn = QPushButton("Удалить из оружия")
        self.remove_btn.setToolTip(
            "Убрать выбранный патрон из ammo_class оружия"
        )
        self.remove_btn.clicked.connect(self._remove_current)
        self.remove_btn.setEnabled(False)
        buttons.addWidget(self.remove_btn)

        buttons.addStretch(1)
        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.setToolTip("Обновить каталог")
        self.refresh_btn.clicked.connect(self._refresh)
        buttons.addWidget(self.refresh_btn)
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.close)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

    # -------------------------------------------------- наполнение
    def set_ammo_data(
        self,
        base_section,
        base_entry,
        active_sections,
        active_rows,
        all_rows,
    ):
        self.base_section = str(base_section or self.base_section)
        self.window_key = "%s:%s" % (
            WEAPON_AMMO_WINDOW_KEY,
            self.base_section.lower(),
        )
        self.setWindowTitle("Патроны: %s" % self.base_section)
        self._base_entry = base_entry
        self._active_sections = tuple(active_sections or ())
        self._active_rows = list(active_rows or ())
        self._all_rows = list(all_rows or ())
        self._busy = False

        base_name = (
            getattr(base_entry, "name_text", "")
            if base_entry is not None
            else ""
        )
        if not base_name and base_entry is not None:
            base_name = base_entry.field("inv_name") or ""
        info = (
            "Оружие: [%s] • в оружии: %d • в каталоге: %d"
            % (
                self.base_section,
                len(self._active_sections),
                len(self._all_rows),
            )
        )
        if base_name and str(base_name).lower() != self.base_section.lower():
            info += "\n%s" % base_name
        self.info_label.setText(info)

        previous = (
            self._current_entry.section
            if self._current_entry is not None
            else ""
        )
        self._apply_rows(previous)

    def _visible_rows(self):
        if self.all_chk.isChecked():
            return self._all_rows
        return self._active_rows

    def _apply_rows(self, previous=""):
        rows = self._visible_rows()
        self._filter_timer.stop()
        self._updating = True
        self.list_view.setUpdatesEnabled(False)
        try:
            self.model.set_rows(rows)
            self.proxy.set_filters(self.filter_edit.text(), None)
            row = self._restore_or_first(previous)
            self._current_entry = row.entry if row is not None else None
        finally:
            self.list_view.setUpdatesEnabled(True)
            self._updating = False
        self._apply_current_card()

    def _live_entry(self):
        return self._current_entry

    def _card_image(self, section):
        if self._get_image is None:
            return None
        try:
            return self._get_image(section)
        except Exception:
            return None

    def _gallery_icon(self, section):
        image = self._card_image(section)
        return QIcon(self._gallery_pixmap(image))

    def _gallery_pixmap(self, image):
        if image is None or image.isNull():
            return self._placeholder
        pixmap = QPixmap.fromImage(image)
        if (
            pixmap.width() > GALLERY_ICON_SIZE
            or pixmap.height() > GALLERY_ICON_SIZE
        ):
            pixmap = pixmap.scaled(
                GALLERY_ICON_SIZE,
                GALLERY_ICON_SIZE,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        return pixmap

    def _active_keys(self):
        return {
            str(section).strip().lower()
            for section in self._active_sections
            if str(section).strip()
        }

    def _ammo_meta(self, entry):
        section = str(entry.section or "")
        in_weapon = section.lower() in self._active_keys()
        text = "Патрон: [%s]\nВ оружии: %s" % (
            section,
            "да" if in_weapon else "нет",
        )
        if self.base_section:
            text += "\nОружие: [%s]" % self.base_section
        return text

    # -------------------------------------------------- выбор и фильтр
    def _row_from_index(self, index):
        if index is None or not index.isValid():
            return None
        source = self.proxy.mapToSource(index)
        return self.model.row_at(source.row())

    def _restore_or_first(self, previous=""):
        index = None
        if previous:
            row_index = self.model.index_of(previous)
            if row_index >= 0:
                candidate = self.proxy.mapFromSource(
                    self.model.index(row_index, 0)
                )
                if candidate.isValid():
                    index = candidate
        if index is None and self.proxy.rowCount() > 0:
            index = self.proxy.index(0, 0)
        if index is not None and index.isValid():
            self.list_view.setCurrentIndex(index)
        else:
            self._current_entry = None
            self.card.set_section(None, None)
        return self._row_from_index(index)

    def _apply_current_card(self):
        if self._current_entry is None:
            self.card.set_section(None, None)
        else:
            self.card.set_section(
                self._current_entry.section,
                self._current_entry,
            )
        self._update_buttons()

    def select_section(self, section) -> bool:
        row_index = self.model.index_of(section)
        if row_index < 0:
            return False
        source_index = self.model.index(row_index, 0)
        index = self.proxy.mapFromSource(source_index)
        if not index.isValid():
            return False
        self.list_view.setCurrentIndex(index)
        self.list_view.scrollTo(index)
        return True

    def _on_current_changed(self, current, _previous):
        if self._updating:
            return
        row = self._row_from_index(current)
        if row is None:
            self._current_entry = None
            self.card.set_section(None, None)
            self._update_buttons()
            return
        if row.entry is self._current_entry:
            return
        self._current_entry = row.entry
        self.card.set_section(row.entry.section, row.entry)
        self._update_buttons()

    def _schedule_filter(self, _text):
        self._filter_timer.start()

    def _apply_filter_now(self):
        previous = (
            self._current_entry.section
            if self._current_entry is not None
            else ""
        )
        self._updating = True
        self.list_view.setUpdatesEnabled(False)
        try:
            self.proxy.set_filters(self.filter_edit.text(), None)
            row = self._restore_or_first(previous)
            self._current_entry = row.entry if row is not None else None
        finally:
            self.list_view.setUpdatesEnabled(True)
            self._updating = False
        self._apply_current_card()

    def _on_mode_changed(self, _checked):
        previous = (
            self._current_entry.section
            if self._current_entry is not None
            else ""
        )
        self._filter_timer.stop()
        self._apply_rows(previous)

    # -------------------------------------------------- действия
    def _is_editable(self):
        try:
            return bool(self._can_edit())
        except Exception:
            return False

    def _update_buttons(self):
        entry = self._current_entry
        section = (
            str(entry.section).strip().lower()
            if entry is not None
            else ""
        )
        in_weapon = bool(section and section in self._active_keys())
        editable = self._is_editable() and not self._busy
        self.add_btn.setEnabled(
            bool(
                section
                and not in_weapon
                and editable
                and self._on_add_ammo is not None
            )
        )
        self.remove_btn.setEnabled(
            bool(
                section
                and in_weapon
                and editable
                and self._on_remove_ammo is not None
            )
        )

    def _set_busy(self, busy):
        self._busy = bool(busy)
        self._update_buttons()

    def _add_current(self):
        if self._current_entry is None or self._on_add_ammo is None:
            return
        section = str(self._current_entry.section or "")
        if not section:
            return
        self._set_busy(True)
        try:
            started = bool(self._on_add_ammo(section))
        except Exception:
            started = False
        if not started:
            self._set_busy(False)

    def _remove_current(self):
        if self._current_entry is None or self._on_remove_ammo is None:
            return
        section = str(self._current_entry.section or "")
        if not section:
            return
        self._set_busy(True)
        try:
            started = bool(self._on_remove_ammo(section))
        except Exception:
            started = False
        if not started:
            self._set_busy(False)

    def _refresh(self):
        if self._on_refresh is not None:
            self._on_refresh()

    # -------------------------------------------------- события
    def showEvent(self, event):
        super().showEvent(event)
        if self._current_entry is not None:
            self.card.refresh(self._current_entry)
        else:
            self.card.refresh()
        self._update_buttons()

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted() and callable(self._on_closed):
            self._on_closed()

    def refresh_theme(self):
        self._placeholder = _placeholder_pixmap(
            self._palette("text_muted")
        )
        self.model.clear_icons()
        self.card.refresh_theme()
        self.update()

    def _palette(self, name, fallback=None):
        try:
            value = self._theme_color(name)
        except Exception:
            value = None
        return value or fallback or ""

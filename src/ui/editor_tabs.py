# -*- coding: utf-8 -*-
"""Вкладки редактора: базовый редактор + вкладки, созданные модулями."""

import logging
from pathlib import Path

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QPainter, QPalette, QPen, QPixmap
from PyQt5.QtWidgets import (
    QLabel,
    QMenu,
    QMessageBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from sdk.contracts import FileOpened
from sdk.contracts.events import Events, PLATFORM_OWNER

from .editor import CodeEditor, ResolvedView


log = logging.getLogger(__name__)
DEFAULT_TAB_ID = "ui.editor"
MISSING_OWNER_MESSAGE = "Не обнаружен плагин-владелец вкладки"
READONLY_TAG = "[read-only]"


class MissingOwnerTab(QWidget):
    """Заглушка для вкладки, которую больше не может открыть её модуль."""

    def __init__(self, parent=None):
        super().__init__(parent)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)

        self.label = QLabel(MISSING_OWNER_MESSAGE)
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setWordWrap(True)
        layout.addWidget(self.label)


class EditorTabs(QTabWidget):
    """Контейнер вкладок. Содержимое вкладок создают модули."""

    document_changed = pyqtSignal(str, str)
    save_requested = pyqtSignal(str)
    lexer_status = pyqtSignal(str)

    def __init__(self, events=None, commands=None, parent=None, can_edit=None,
                 file_actions=None, hint_attach=None, text_reader=None,
                 lexer_operation=None, process_executor=None):
        super().__init__(parent)

        self._events = events
        self._commands = commands
        self._file_actions = file_actions or (lambda: ())
        self._lexer_operation = lexer_operation
        self._process_executor = process_executor
        self._tab_ids = {}
        self._tab_owners = {}
        self._tab_titles = {}
        self._tab_source_paths = {}
        self._tab_close_policies = {}
        self._tab_dirty = set()
        self._default_editor = None
        self._can_edit = can_edit or (lambda: False)
        self._hint_attach = hint_attach
        self._text_reader = text_reader
        # Иконка «часики» на время загрузки проекта: редактирование в
        # это время запрещено, а после разблокировки иконка снимается.
        self._busy = False
        self._busy_icon_cache = None
        self._busy_icons = {}
        # Вкладки, которые остаются неготовыми после загрузки проекта
        # (например, осиротевший resolved-документ). Их «часики» не
        # снимаются общей разблокировкой.
        self._tab_busy = set()
        # Вкладки, содержимое которых устарело после смены проекта и ждёт
        # переназначения/резолва. Состояние не является источником истины:
        # это только UI-признак и повод показать «часики».
        self._tab_invalidated = set()
        self._invalidated_tooltips = {}

        self.setTabsClosable(True)
        self.tabCloseRequested.connect(self._on_close_requested)
        self.currentChanged.connect(self._on_current_changed)

        tab_bar = self.tabBar()
        tab_bar.setContextMenuPolicy(Qt.CustomContextMenu)
        tab_bar.customContextMenuRequested.connect(self._on_tab_context_menu)

    # -------------------------------------------------- базовая вкладка
    def _create_editor(self):
        editor = CodeEditor(
            hint_attach=self._hint_attach,
            text_reader=self._text_reader,
            lexer_operation=self._lexer_operation,
            process_executor=self._process_executor,
        )
        editor.content_changed.connect(
            lambda text, e=editor: self._on_editor_changed(e, text)
        )
        editor.save_requested.connect(
            lambda e=editor: self._on_editor_save(e)
        )
        editor.dirty_changed.connect(
            lambda dirty, e=editor: self._on_editor_dirty(e, dirty)
        )
        editor.lexer_status.connect(self.lexer_status.emit)
        return editor

    def _ensure_default_tab(self):
        if self._default_editor is not None:
            self._apply_tab_editable(
                DEFAULT_TAB_ID,
                self._default_editor,
            )
            return self._default_editor

        editor = self._create_editor()
        self._default_editor = editor
        self._add_tab(DEFAULT_TAB_ID, "Редактор", editor, PLATFORM_OWNER)
        return editor

    def _ensure_text_tab(self, tab_id, title, owner=None):
        """Вернуть текстовую вкладку по id, создав её при необходимости."""
        existing = self._tab_ids.get(tab_id)
        if existing is not None and not self._owner_allows(tab_id, owner):
            log.warning(
                "Вкладка %s принадлежит другому владельцу: %s",
                tab_id,
                self._tab_owners.get(tab_id, ""),
            )
            return None
        if isinstance(existing, CodeEditor):
            self._apply_tab_editable(tab_id, existing)
            return existing
        was_invalidated = tab_id in self._tab_invalidated
        reason = ""
        if existing is not None:
            index = self.indexOf(existing)
            if was_invalidated and index >= 0:
                reason = self.tabToolTip(index)
            self.close_tab(tab_id)

        editor = self._create_editor()
        self._add_tab(tab_id, title, editor, owner)
        if was_invalidated:
            self.set_tab_invalidated(tab_id, True, reason)
        return editor

    # -------------------------------------------------- проект и черновик
    def _on_editor_changed(self, editor, text):
        path = editor.current_file
        if path:
            self.document_changed.emit(str(path), text)

    def _on_editor_save(self, editor):
        path = editor.current_file
        if path:
            # Текст уже отдан в проектный черновик через flush_pending();
            # повторно копировать его здесь не нужно.
            self.save_requested.emit(str(path))

    def _on_editor_dirty(self, editor, dirty):
        tab_id = self._tab_id_for_widget(editor)
        if tab_id is not None:
            self.set_tab_dirty(tab_id, dirty)

    def set_tab_dirty(self, tab_id, dirty, owner=None):
        if not self._owner_allows(tab_id, owner):
            log.warning(
                "Нельзя изменить чужую вкладку %s (owner=%s)",
                tab_id,
                owner,
            )
            return False
        widget = self._tab_ids.get(tab_id)
        if widget is None:
            return False
        index = self.indexOf(widget)
        if index < 0:
            return False

        if dirty:
            self._tab_dirty.add(str(tab_id))
        else:
            self._tab_dirty.discard(str(tab_id))
        self._refresh_tab_title(str(tab_id))
        return True

    def mark_tab_clean(self, tab_id, text=None):
        widget = self._tab_ids.get(tab_id)
        marker = getattr(widget, "mark_clean", None)
        result = True
        if callable(marker):
            if text is None:
                result = marker()
            else:
                result = marker(text)
        if result is not False:
            self.set_tab_dirty(tab_id, False)
        return result is not False

    def _apply_tab_editable(self, tab_id, widget=None, editable=None):
        """Единая политика редактируемости вкладки.

        Учитывает общий ``_can_edit()``, явный запрос и ``_tab_invalidated``:
        пока вкладка инвалидирована, она обязана оставаться read-only
        независимо от ``show_text``/``open_file``/повторного ``open_tab``.
        Исходный readonly-режим содержимого хранит сам виджет.
        """
        tab_id = str(tab_id or "")
        if widget is None:
            widget = self._tab_ids.get(tab_id)
        if widget is None:
            return False
        requested = self._can_edit() if editable is None else bool(editable)
        effective = bool(requested) and tab_id not in self._tab_invalidated
        setter = getattr(widget, "set_editable", None)
        if callable(setter):
            setter(effective)
        self._refresh_tab_title(tab_id)
        return effective

    def set_editable(self, editable):
        """Применить режим редактирования ко всем текстовым вкладкам."""
        for tab_id, widget in list(self._tab_ids.items()):
            self._apply_tab_editable(tab_id, widget, editable)

    def set_busy(self, busy):
        """Показать/снять «часики» загрузки проекта на всех вкладках.

        Иконка — только индикатор: сам запрет правки задаётся через
        :meth:`set_editable`. Вкладки, открытые во время загрузки, тоже
        получают часики. Индивидуально помеченные вкладки
        (:meth:`set_tab_busy`) сохраняют иконку после общей разблокировки.
        """
        busy = bool(busy)
        if busy == self._busy:
            return
        self._busy = busy
        for index in range(self.count()):
            self._apply_busy(index)
        if not busy:
            for tab_id in list(self._busy_icons):
                if tab_id not in self._tab_busy:
                    self._busy_icons.pop(tab_id, None)

    @property
    def is_busy(self):
        return self._busy

    def set_tab_busy(self, tab_id, busy, owner=None):
        """Индивидуальные «часики»: вкладка ещё не готова к правке."""
        tab_id = str(tab_id or "")
        if not self._owner_allows(tab_id, owner):
            log.warning(
                "Нельзя изменить чужую вкладку %s (owner=%s)",
                tab_id,
                owner,
            )
            return False
        widget = self._tab_ids.get(tab_id)
        if widget is None:
            return False

        if busy:
            self._tab_busy.add(tab_id)
        else:
            self._tab_busy.discard(tab_id)

        index = self.indexOf(widget)
        if index >= 0:
            self._apply_busy(index)
        return True

    def is_tab_busy(self, tab_id):
        return str(tab_id or "") in self._tab_busy

    def set_tab_invalidated(self, tab_id, invalidated=True, reason=""):
        """Пометить вкладку как устаревшую без закрытия.

        Пока вкладка инвалидирована, её содержимое не считается
        актуальным для нового проекта: платформа показывает «часики» и
        ждёт завершения резолва/переназначения. Вкладка не закрывается.
        """
        tab_id = str(tab_id or "")
        if not tab_id:
            return False
        widget = self._tab_ids.get(tab_id)
        if widget is None:
            return False
        index = self.indexOf(widget)
        if index < 0:
            return False

        if invalidated:
            if tab_id not in self._tab_invalidated:
                self._invalidated_tooltips[tab_id] = self.tabToolTip(index)
                self._tab_invalidated.add(tab_id)
            self.set_tab_busy(tab_id, True)
            self.setTabToolTip(
                index,
                str(reason or "Ожидает переназначения на проект"),
            )
        else:
            self._tab_invalidated.discard(tab_id)
            self.set_tab_busy(tab_id, False)
            self.setTabToolTip(
                index,
                self._invalidated_tooltips.pop(tab_id, ""),
            )
        self._apply_tab_editable(tab_id, widget)
        return True

    def is_tab_invalidated(self, tab_id):
        return str(tab_id or "") in self._tab_invalidated

    def clear_tab_busy(self):
        """Снять индивидуальные «часики» со всех вкладок."""
        for tab_id in list(self._tab_busy):
            self.set_tab_busy(tab_id, False)

    def _apply_busy(self, index):
        widget = self.widget(index)
        if widget is None:
            return
        tab_id = self._tab_id_for_widget(widget)
        if tab_id is None:
            return

        busy = self._busy or tab_id in self._tab_busy
        if busy:
            if tab_id not in self._busy_icons:
                self._busy_icons[tab_id] = self.tabIcon(index)
            self.setTabIcon(index, self._busy_icon())
            return

        previous = self._busy_icons.pop(tab_id, None)
        self.setTabIcon(
            index,
            previous if previous is not None else QIcon(),
        )

    def _busy_icon(self):
        if self._busy_icon_cache is not None:
            return self._busy_icon_cache

        size = 16
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)

        painter = QPainter(pixmap)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            color = self.palette().color(QPalette.WindowText)
            painter.setPen(QPen(color, 1.6))
            painter.drawEllipse(2, 2, size - 4, size - 4)
            center = size // 2
            painter.drawLine(center, center, center, 4)
            painter.drawLine(center, center, size - 5, center + 2)
        finally:
            painter.end()

        self._busy_icon_cache = QIcon(pixmap)
        return self._busy_icon_cache

    def mark_clean(self, path, text=None, edit_states=None):
        """Снять признак несохранённых изменений у вкладки файла.

        ``edit_states`` — снимок ``edit_states()`` на момент запуска
        сохранения. Для вкладок из снимка полный текст не копируется.
        """
        path = str(path)
        marked = 0
        for tab_id, widget in self._tab_ids.items():
            if not isinstance(widget, CodeEditor):
                continue
            if str(widget.current_file) != path:
                continue
            if edit_states is not None:
                state = edit_states.get(tab_id)
                if state is None or state[1]:
                    # Вкладка появилась после снимка или её текст ещё
                    # не отдан в черновик: не помечаем её сохранённой.
                    continue
                if widget.mark_clean(
                    text,
                    expected_generation=state[0],
                ):
                    marked += 1
                continue
            if widget.mark_clean(text):
                marked += 1
        return marked

    def mark_clean_many(self, saved_texts, edit_states=None):
        """Снять dirty сразу у нескольких файлов за один проход.

        ``saved_texts``: путь -> сохранённый текст. Один проход по
        вкладкам дешевле, чем отдельный ``mark_clean`` на каждый файл.
        """
        if not saved_texts:
            return 0
        wanted = {
            str(Path(path)): text
            for path, text in saved_texts.items()
            if path is not None
        }
        marked = 0
        for tab_id, widget in self._tab_ids.items():
            if not isinstance(widget, CodeEditor):
                continue
            path = str(widget.current_file or "")
            if path not in wanted:
                continue
            if edit_states is not None:
                state = edit_states.get(tab_id)
                if state is None or state[1]:
                    continue
                if widget.mark_clean(
                    wanted[path],
                    expected_generation=state[0],
                ):
                    marked += 1
                continue
            if widget.mark_clean(wanted[path]):
                marked += 1
        return marked

    def edit_states(self):
        """Снимок поколений правок и pending-текста по вкладкам."""
        return {
            tab_id: (widget.edit_generation, widget.has_pending)
            for tab_id, widget in self._tab_ids.items()
            if isinstance(widget, CodeEditor)
        }

    def reload_path(
        self,
        path,
        text,
        baseline_text=None,
        change_ranges=None,
        *,
        skip_pending=False,
        preserve_change_ranges=False,
    ):
        """Перечитать открытую вкладку файла из проекта.

        Режим содержимого (readonly/уведомление/заголовок/насечки)
        сохраняется: raw-вкладка не становится черновиком от перезагрузки
        после создания проекта. ``skip_pending`` не перетирает активный
        ввод, а ``preserve_change_ranges`` удерживает прежнюю карту
        изменённых строк, пока app не пересчитает новую.
        """
        target = Path(path)
        text = str(text or "")
        reloaded = 0
        for tab_id, widget in list(self._tab_ids.items()):
            if not isinstance(widget, CodeEditor):
                continue
            if not widget.current_file:
                continue
            if Path(widget.current_file) != target:
                continue
            if skip_pending and widget.has_pending:
                continue
            if widget.text() == text:
                continue
            state = widget.session_state()
            label = state.get("label") or target.name
            notice = state.get("notice") or None
            effective_baseline = (
                widget.change_baseline_text
                if baseline_text is None
                else baseline_text
            )
            effective_ranges = change_ranges
            if effective_ranges is None and preserve_change_ranges:
                effective_ranges = widget.change_ranges
            widget.show_text(
                text,
                label,
                readonly=bool(state.get("readonly", False)),
                source_path=str(target),
                syntax=True,
                notice=notice,
                baseline_text=effective_baseline,
                change_ranges=effective_ranges,
            )
            self._refresh_tab_title(tab_id)
            reloaded += 1
        return reloaded

    def set_change_ranges(self, path, ranges):
        """Применить готовую карту изменений к открытой вкладке пути.

        Карту считает app; UI только раскрашивает насечки и не запускает
        diff в UI-потоке.
        """
        path = str(path)
        applied = False
        for widget in self._tab_ids.values():
            if not isinstance(widget, CodeEditor):
                continue
            if str(widget.current_file) != path:
                continue
            widget.set_change_ranges(ranges)
            applied = True
        return applied

    def current_editor(self):
        widget = self.currentWidget()
        return widget if isinstance(widget, CodeEditor) else None

    def baseline_for_path(self, path, key=None):
        """Оригинальный текст вкладки для файла (без чтения с диска)."""
        if path is None:
            return None
        try:
            wanted = key(path) if key is not None else str(path)
        except Exception:
            wanted = str(path)
        for index in range(self.count()):
            source_path = self._tab_path(index)
            if source_path is None:
                continue
            try:
                actual = (
                    key(source_path)
                    if key is not None
                    else str(source_path)
                )
            except Exception:
                actual = str(source_path)
            if actual != wanted:
                continue
            widget = self.widget(index)
            try:
                return str(widget.change_baseline_text)
            except AttributeError:
                continue
        return None

    def open_paths(self):
        """Пути, открытые в текстовых вкладках."""
        result = []
        for widget in self._tab_ids.values():
            if isinstance(widget, CodeEditor) and widget.current_file:
                result.append(widget.current_file)
        return result

    def resolved_tabs(self):
        """Открытые resolved-вкладки: ``(tab_id, widget)``."""
        result = []
        for tab_id, widget in self._tab_ids.items():
            if hasattr(widget, "root_path") and hasattr(
                widget,
                "line_sources",
            ):
                result.append((tab_id, widget))
        return result

    def session_tabs(self):
        """Снимок открытых вкладок для сохранения в активном проекте.

        Сохраняются именно вкладки, а не только файлы: модуль может
        открыть вкладку, у которой нет файла-источника. Порядок записей
        совпадает с порядком вкладок; активная помечается флагом.
        """
        current_id = self.current_tab_id
        records = []
        for index in range(self.count()):
            widget = self.widget(index)
            tab_id = self._tab_id_for_widget(widget)
            if tab_id is None:
                continue

            title = self._tab_titles.get(tab_id)
            if title is None:
                title = self.tabText(index)
                if title.startswith("* "):
                    title = title[2:]
                prefix = READONLY_TAG + " "
                if title.startswith(prefix):
                    title = title[len(prefix):]

            source_path = self._tab_source_paths.get(tab_id)
            if source_path is None:
                source_path = getattr(widget, "current_file", None)
            if source_path is None:
                source_path = getattr(widget, "root_path", None)

            state = {}
            snapshot = getattr(widget, "session_state", None)
            if callable(snapshot):
                try:
                    value = snapshot()
                except Exception:
                    log.exception(
                        "Не удалось сохранить состояние вкладки %s",
                        tab_id,
                    )
                else:
                    if isinstance(value, dict):
                        state = value

            records.append(
                {
                    "tab_id": str(tab_id),
                    "title": title,
                    "kind": self._tab_kind(widget),
                    "owner": self._tab_owners.get(
                        tab_id,
                        PLATFORM_OWNER,
                    ),
                    "source_path": (
                        str(source_path)
                        if source_path is not None
                        else None
                    ),
                    "state": state,
                    "active": str(tab_id) == str(current_id),
                }
            )
        return records

    @staticmethod
    def _tab_kind(widget):
        if isinstance(widget, CodeEditor):
            return "editor"
        if isinstance(widget, ResolvedView):
            return "resolved"
        return "module"

    def tab_mode(self, tab_id):
        """Режим вкладки: raw, draft, resolved или preview."""
        widget = self._tab_ids.get(str(tab_id or ""))
        if widget is None:
            return ""
        if isinstance(widget, CodeEditor):
            return widget.mode
        if isinstance(widget, ResolvedView):
            return widget.mode
        return "preview"

    def ensure_default_tab(self):
        """Вернуть базовую вкладку редактора, создав её при необходимости."""
        return self._ensure_default_tab()

    def set_current_tab(self, tab_id):
        """Сделать текущей вкладку по id. Возвращает ``True`` при успехе."""
        widget = self._tab_ids.get(str(tab_id or ""))
        if widget is None:
            return False
        self.setCurrentWidget(widget)
        return True

    def set_tab_title(self, tab_id, title, tooltip=None):
        """Установить заголовок (и подсказку) вкладки по id."""
        tab_id = str(tab_id or "")
        widget = self._tab_ids.get(tab_id)
        if widget is None:
            return False
        index = self.indexOf(widget)
        if index < 0:
            return False
        self._tab_titles[tab_id] = str(title)
        self._refresh_tab_title(tab_id)
        if tooltip is not None:
            self.setTabToolTip(index, str(tooltip))
        return True

    def close_all_tabs(self):
        """Закрыть все вкладки, включая базовую."""
        self._close_tabs_by_indices(range(self.count()))
        return self.count() == 0

    def open_missing_owner_tab(self, tab_id, title, owner=None):
        """Открыть заглушку вкладки, чей плагин-владелец не найден."""
        widget = MissingOwnerTab()
        if not self.open_tab(
            tab_id,
            str(title or tab_id),
            widget,
            owner=owner,
        ):
            return None
        return widget

    # -------------------------------------------------- вкладки модулей
    def open_tab(self, tab_id, title, widget, source_path=None,
                 request_id=0, owner=None):
        """Открыть вкладку модуля и опубликовать факт её размещения.

        ``source_path`` — файл, который показывает вкладка. Он попадает в
        событие :attr:`Events.FILE_OPENED`; по нему платформа понимает,
        к какому именно открытию относится отложенная навигация.
        ``request_id`` связывает событие с конкретным запросом открытия.
        ``owner`` — модуль-владелец вкладки; ``None`` означает платформу.
        ``ui.editor`` зарезервирован: возвращается ``False`` без исключения.
        """
        if not tab_id:
            raise ValueError("tab_id не может быть пустым")
        if tab_id == DEFAULT_TAB_ID:
            log.warning(
                "Нельзя открыть зарезервированную вкладку %s",
                DEFAULT_TAB_ID,
            )
            return False
        if not isinstance(widget, QWidget):
            raise TypeError("Содержимое вкладки должно быть QWidget")

        existing = self._tab_ids.get(tab_id)
        if existing is not None and not self._owner_allows(tab_id, owner):
            log.warning(
                "Вкладка %s принадлежит другому владельцу: %s",
                tab_id,
                self._tab_owners.get(tab_id, ""),
            )
            return False

        if existing is widget:
            # Виджет переиспользуется, но вкладка всё равно становится
            # текущей — это тоже состоявшееся открытие.
            index = self.indexOf(widget)
            self._tab_titles[tab_id] = str(title)
            self._tab_source_paths[tab_id] = source_path
            self._refresh_tab_title(tab_id)
            self.setCurrentIndex(index)
            if owner:
                self._tab_owners[tab_id] = str(owner)
            if tab_id in self._tab_invalidated:
                self._apply_tab_editable(tab_id, widget)
            else:
                self._refresh_tab_title(tab_id)
            self._publish(Events.UI_TAB_OPENED, tab_id)
            self._publish_file_opened(
                source_path,
                tab_id,
                request_id,
            )
            return True

        was_invalidated = tab_id in self._tab_invalidated
        invalidated_reason = ""
        if existing is not None:
            if was_invalidated:
                index = self.indexOf(existing)
                if index >= 0:
                    invalidated_reason = self.tabToolTip(index)
            self.close_tab(tab_id)

        self._add_tab(tab_id, title, widget, owner)
        self._tab_source_paths[tab_id] = source_path
        if was_invalidated:
            self.set_tab_invalidated(
                tab_id,
                True,
                invalidated_reason,
            )
        self._refresh_tab_title(tab_id)
        self._publish(Events.UI_TAB_OPENED, tab_id)
        self._publish_file_opened(
            source_path,
            tab_id,
            request_id,
        )
        return True

    def flush_pending(self, paths=None):
        """Зафиксировать отложенный текст вкладок.

        ``paths=None`` — все вкладки. Иначе только вкладки указанных
        файлов: Ctrl+S и закрытие вкладки не должны копировать текст
        остальных больших документов.
        """
        wanted = None
        if paths is not None:
            wanted = {
                str(Path(path))
                for path in paths
                if path is not None
            }
            if not wanted:
                return
        for tab_id, widget in list(self._tab_ids.items()):
            if wanted is not None:
                path = self._tab_source_paths.get(tab_id)
                if path is None:
                    path = getattr(widget, "current_file", None)
                if path is None or str(Path(path)) not in wanted:
                    continue
            flush = getattr(widget, "flush_pending", None)
            if callable(flush):
                try:
                    flush()
                except Exception:
                    log.exception("Не удалось зафиксировать текст вкладки")

    def refresh_theme(self):
        for widget in list(self._tab_ids.values()):
            if not isinstance(widget, (CodeEditor, ResolvedView)):
                continue
            try:
                widget.refresh_theme()
            except Exception:
                log.exception("Не удалось обновить тему вкладки")

    def close_tab(self, tab_id, owner=None):
        if not self._owner_allows(tab_id, owner):
            log.warning(
                "Нельзя закрыть чужую вкладку %s (owner=%s)",
                tab_id,
                owner,
            )
            return False
        widget = self._tab_ids.get(tab_id)
        flush = getattr(widget, "flush_pending", None)
        if callable(flush):
            try:
                flush()
            except Exception:
                log.exception("Не удалось зафиксировать текст вкладки")
        self._tab_ids.pop(tab_id, None)
        self._tab_owners.pop(tab_id, None)
        self._tab_titles.pop(tab_id, None)
        self._tab_source_paths.pop(tab_id, None)
        self._tab_close_policies.pop(tab_id, None)
        self._tab_dirty.discard(tab_id)
        self._tab_busy.discard(tab_id)
        self._tab_invalidated.discard(tab_id)
        self._invalidated_tooltips.pop(tab_id, None)
        self._busy_icons.pop(tab_id, None)
        if widget is None:
            return False

        if widget is self._default_editor:
            # Вкладка закрывается как обычная, но при следующем
            # open_file/show_text _ensure_default_tab создаст свежий
            # редактор и снова добавит его вкладкой.
            self._default_editor = None

        index = self.indexOf(widget)
        if index != -1:
            self.removeTab(index)
        widget.deleteLater()
        self._publish(Events.UI_TAB_CLOSED, tab_id)
        return True

    def close_owner_tabs(self, owner):
        """Закрыть вкладки, явно принадлежащие ``owner``."""
        wanted = str(owner or "")
        if not wanted:
            return 0
        closed = 0
        for tab_id, tab_owner in list(self._tab_owners.items()):
            if tab_owner != wanted:
                continue
            if self.close_tab(tab_id):
                closed += 1
        return closed

    def has_tab(self, tab_id):
        return tab_id in self._tab_ids

    def get_tab(self, tab_id):
        """Виджет вкладки по id или ``None``."""
        return self._tab_ids.get(tab_id)

    def owner_of(self, tab_id):
        """Модуль-владелец вкладки; пустая строка — владелец неизвестен."""
        return self._tab_owners.get(str(tab_id or ""), "")

    def can_manage_tab(self, tab_id, owner=None):
        """Можно ли открыть/изменить вкладку от имени ``owner``.

        Для новой именованной вкладки владелец ещё не записан — её может
        создать любой модуль. Default-вкладка всегда платформенная.
        ``PLATFORM_OWNER`` — доверенный владелец: ему разрешено управлять
        любой вкладкой.
        """
        tab_id = str(tab_id or DEFAULT_TAB_ID)
        if tab_id == DEFAULT_TAB_ID or tab_id in self._tab_ids:
            return self._owner_allows(tab_id, owner)
        return True

    def set_tab_icon(self, tab_id, icon):
        widget = self._tab_ids.get(str(tab_id or ""))
        if widget is None or icon is None:
            return False
        index = self.indexOf(widget)
        if index < 0:
            return False
        try:
            self.setTabIcon(index, icon)
        except TypeError:
            return False
        return True

    def set_tab_close_policy(self, tab_id, policy):
        policy = str(policy or "owner")
        if policy not in ("owner", "ask_if_dirty"):
            raise ValueError("Неизвестная политика закрытия: %s" % policy)
        self._tab_close_policies[str(tab_id or "")] = policy
        return True

    @property
    def current_tab_id(self):
        return self._tab_id_for_widget(self.currentWidget())

    def open_file(self, file_path, text=None, request_id=0, baseline_text=None,
                  change_ranges=None):
        """Открыть файл в базовом редакторе.

        Возвращает ``True`` только если содержимое действительно показано:
        событие ``FILE_OPENED`` после ошибки чтения не публикуется.
        """
        path = Path(file_path)
        editor = self._ensure_default_tab()
        self.setCurrentWidget(editor)
        self._apply_tab_editable(DEFAULT_TAB_ID, editor)
        try:
            opened = editor.open_file(
                file_path,
                text=text,
                baseline_text=baseline_text,
                change_ranges=change_ranges,
            )
        except Exception:
            log.exception("Не удалось открыть файл в редакторе: %s", path)
            opened = False

        if not opened:
            return False

        if path.is_file() or text is not None:
            self._present_default_tab(
                path.name,
                str(path),
                path,
                request_id,
            )
        return True

    def show_text(self, text, label, readonly=True, source_path=None,
                  line_number=None, syntax=True, notice=None, request_id=0,
                  tab_id=None, owner=None, baseline_text=None,
                  change_ranges=None):
        """Показать текст в базовой или в отдельной именованной вкладке.

        ``tab_id=None`` — прежнее поведение: зарезервированная вкладка
        ``ui.editor``. Именованная вкладка создаётся один раз и затем
        переиспользуется; это позволяет держать открытыми несколько
        сырых файлов (например, DLTX-патчей) одновременно.
        ``owner`` — модуль-владелец именованной вкладки.
        ``baseline_text`` и ``change_ranges`` передают готовую карту
        изменений из app: без них восстановленная вкладка теряет
        «насечки» изменённых строк.
        """
        title = str(label)
        tab_text = _short_title(title)
        tab_id = str(tab_id or "")

        if not tab_id or tab_id == DEFAULT_TAB_ID:
            if not self._owner_allows(DEFAULT_TAB_ID, owner):
                log.warning(
                    "Нельзя изменить default-вкладку %s (owner=%s)",
                    DEFAULT_TAB_ID,
                    owner,
                )
                return False
            editor = self._ensure_default_tab()
            self.setCurrentWidget(editor)
            self._apply_tab_editable(DEFAULT_TAB_ID, editor)
            editor.show_text(
                text,
                label,
                readonly=readonly,
                source_path=source_path,
                line_number=line_number,
                syntax=syntax,
                notice=notice,
                baseline_text=baseline_text,
                change_ranges=change_ranges,
            )
            self._present_default_tab(
                tab_text,
                title,
                source_path,
                request_id,
            )
            return True

        editor = self._ensure_text_tab(tab_id, tab_text, owner=owner)
        if editor is None:
            return False
        self.setCurrentWidget(editor)
        self._apply_tab_editable(tab_id, editor)
        editor.show_text(
            text,
            label,
            readonly=readonly,
            source_path=source_path,
            line_number=line_number,
            syntax=syntax,
            notice=notice,
            baseline_text=baseline_text,
            change_ranges=change_ranges,
        )
        self._present_tab(
            tab_id,
            tab_text,
            title,
            source_path,
            request_id,
        )
        return True

    def _present_default_tab(self, tab_text, tooltip, source_path,
                             request_id=0):
        """Обновить заголовок дефолтной вкладки и опубликовать открытие."""
        self._present_tab(
            DEFAULT_TAB_ID,
            tab_text,
            tooltip,
            source_path,
            request_id,
        )

    def _present_tab(self, tab_id, tab_text, tooltip, source_path,
                     request_id=0):
        """Обновить заголовок вкладки и опубликовать факт открытия."""
        widget = self._tab_ids.get(tab_id)
        if widget is None:
            return
        index = self.indexOf(widget)
        self._tab_titles[tab_id] = str(tab_text)
        self._tab_source_paths[tab_id] = source_path
        self._refresh_tab_title(tab_id)
        self.setTabToolTip(index, tooltip)
        self._publish(Events.UI_TAB_OPENED, tab_id)
        # Текст без source_path — не открытие файла: не подставляем
        # заголовок вместо пути и не будим отложенную навигацию.
        if source_path is not None:
            self._publish_file_opened(
                source_path,
                tab_id,
                request_id,
            )

    def goto_line(self, line_number):
        widget = self._active_widget()
        goto = getattr(widget, "goto_line", None)
        if callable(goto):
            goto(line_number)

    def undo(self):
        widget = self._active_widget()
        undo = getattr(widget, "undo", None)
        if callable(undo):
            undo()

    def redo(self):
        widget = self._active_widget()
        redo = getattr(widget, "redo", None)
        if callable(redo):
            redo()

    def show_find(self):
        widget = self._active_widget()
        find = getattr(widget, "show_find", None)
        if callable(find):
            find()

    # -------------------------------------------------- служебное
    def _add_tab(self, tab_id, title, widget, owner=None):
        self._tab_titles[tab_id] = str(title)
        index = self.addTab(widget, self._display_title(tab_id, widget))
        self._tab_ids[tab_id] = widget
        self._tab_owners[tab_id] = (
            PLATFORM_OWNER if not owner else str(owner)
        )
        self._wire_editable_signal(tab_id, widget)
        self.setCurrentIndex(index)
        if self._busy:
            self._apply_busy(index)
        if tab_id in self._tab_invalidated:
            self._apply_tab_editable(tab_id, widget)
        return widget

    def _wire_editable_signal(self, tab_id, widget):
        if not isinstance(widget, (CodeEditor, ResolvedView)):
            return
        widget.editable_changed.connect(self._on_widget_editable_changed)

    def _on_widget_editable_changed(self, _editable):
        tab_id = self._tab_id_for_widget(self.sender())
        if tab_id is not None:
            self._refresh_tab_title(tab_id)

    def _display_title(self, tab_id, widget):
        """Заголовок вкладки: dirty-метка и ``[read-only]`` для документов."""
        title = self._tab_titles.get(tab_id, "")
        if isinstance(widget, (CodeEditor, ResolvedView)) and (
            not widget.is_editable
        ) and self._shows_readonly_tag(tab_id, title):
            title = "%s %s" % (READONLY_TAG, title)
        if tab_id in self._tab_dirty:
            title = "* " + title
        return title

    def _shows_readonly_tag(self, tab_id, title):
        if title.startswith("[Res]") or title.startswith("[Raw]"):
            return True
        return self._tab_source_paths.get(tab_id) is not None

    def _refresh_tab_title(self, tab_id):
        widget = self._tab_ids.get(tab_id)
        if widget is None:
            return
        index = self.indexOf(widget)
        if index < 0:
            return
        text = self._display_title(tab_id, widget)
        if self.tabText(index) != text:
            self.setTabText(index, text)

    def _owner_allows(self, tab_id, owner):
        """``None``/``<platform>`` — доверенный платформенный вызов."""
        if owner is None or str(owner) == PLATFORM_OWNER:
            return True
        return self._tab_owners.get(str(tab_id), "") == str(owner)

    def _active_editor(self):
        widget = self.currentWidget()
        return widget if isinstance(widget, CodeEditor) else None

    def _active_widget(self):
        return self.currentWidget()

    def _tab_id_for_widget(self, widget):
        for tab_id, candidate in self._tab_ids.items():
            if candidate is widget:
                return tab_id
        return None

    # -------------------------------------------------- контекстное меню вкладок
    def _on_tab_context_menu(self, pos):
        tab_bar = self.tabBar()
        index = tab_bar.tabAt(pos)
        if index < 0:
            return

        # Действия считаются относительно вкладки, по которой кликнули.
        self.setCurrentIndex(index)

        menu = QMenu(self)

        path = self._tab_path(index)
        file_actions = self._add_file_actions(menu, path)
        if file_actions:
            menu.addSeparator()

        close_right = menu.addAction("Закрыть все вкладки справа")
        close_right.setEnabled(index + 1 < self.count())

        close_others = menu.addAction("Закрыть все другие вкладки")
        close_others.setEnabled(self.count() > 1)

        menu.addSeparator()

        close_all = menu.addAction("Закрыть все вкладки")

        chosen = menu.exec_(tab_bar.mapToGlobal(pos))

        if chosen in file_actions:
            try:
                file_actions[chosen](path)
            except Exception:
                log.exception("Не удалось выполнить файловое действие")
        elif chosen is close_right:
            self._close_tabs_by_indices(
                range(index + 1, self.count())
            )
        elif chosen is close_others:
            self._close_tabs_by_indices(
                i for i in range(self.count()) if i != index
            )
        elif chosen is close_all:
            self._close_tabs_by_indices(range(self.count()))

    def _tab_path(self, index):
        """Файл, который показывает вкладка (если известен)."""
        widget = self.widget(index)
        tab_id = self._tab_id_for_widget(widget)

        path = self._tab_source_paths.get(tab_id)
        if path is None and isinstance(widget, CodeEditor):
            path = widget.current_file
        return str(path) if path is not None else None

    def _add_file_actions(self, menu, path):
        """Действия с файлом вкладки из общего реестра платформы.

        Платформа не знает имён команд конкретного модуля: модули сами
        регистрируют действия через ``ctx.ui.register_file_action``.
        """
        if path is None:
            return {}

        actions = {}
        for entry in self._file_actions() or ():
            try:
                label, handler = entry[0], entry[1]
                predicate = entry[2] if len(entry) > 2 else None
            except (TypeError, IndexError):
                log.warning("Некорректная запись file action: %r", entry)
                continue
            try:
                if predicate is not None and not predicate(path):
                    continue
            except Exception:
                log.exception(
                    "Ошибка predicate файлового действия: %s", label
                )
                continue

            action = menu.addAction(label)
            actions[action] = handler

        return actions

    def _close_tabs_by_indices(self, indices):
        """Закрыть вкладки по индексам, не сбивая нумерацию при удалении."""
        tab_ids = []
        for index in indices:
            widget = self.widget(index)
            tab_id = self._tab_id_for_widget(widget)
            if tab_id is not None:
                tab_ids.append(tab_id)

        for tab_id in tab_ids:
            self.close_tab(tab_id)

    def _on_close_requested(self, index):
        widget = self.widget(index)
        tab_id = self._tab_id_for_widget(widget)
        if tab_id is not None:
            if (
                self._tab_close_policies.get(tab_id) == "ask_if_dirty"
                and tab_id in self._tab_dirty
            ):
                answer = QMessageBox.question(
                    self,
                    "Закрытие вкладки",
                    "Вкладка содержит несохранённые изменения. Закрыть?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    return
            self.close_tab(tab_id)

    def _on_current_changed(self, _index):
        self._publish(Events.UI_TAB_CHANGED, self.current_tab_id)

    def _publish(self, name, payload):
        if self._events is not None:
            self._events.publish(name, payload)

    def _publish_file_opened(self, path, tab_id="", request_id=0):
        if path is not None:
            self._publish(
                Events.FILE_OPENED,
                FileOpened(
                    path=Path(path),
                    tab_id=str(tab_id or ""),
                    request_id=int(request_id or 0),
                ),
            )


def _short_title(text, limit=40):
    text = str(text)
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"

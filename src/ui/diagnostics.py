# -*- coding: utf-8 -*-
"""Окно диагностики с плавным затуханием новых строк.

Подсветка рисуется через ``QTextEdit.ExtraSelection``, а не через
изменение формата документа. Перекраска каждого блока через
``QTextCursor.mergeCharFormat`` в видимом журнале стоила миллисекунды на
строку и блокировала UI; extra selections — только слой отрисовки.
"""

import time

from PyQt5.QtCore import QTimer
from PyQt5.QtGui import QColor, QTextCharFormat, QTextCursor
from PyQt5.QtWidgets import QTextEdit

try:  # запуск с корня проекта (src в sys.path)
    from ui.platform.theme import theme_service
except ImportError:  # запуск как пакета
    from .platform.theme import theme_service


class DiagnosticsLog(QTextEdit):
    """QTextEdit, где новые строки плавно гаснут из accent_amber в text."""

    FADE_SECONDS = 5.0
    TICK_MS = 250
    MAX_BLOCKS = 5000
    # Больше не нужно: extra selections дешёвые. Лимит защищает только
    # от гигантских stack trace в одном сообщении.
    MAX_HIGHLIGHTS = 256

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.document().setMaximumBlockCount(self.MAX_BLOCKS)

        palette = theme_service().palette
        self._amber = QColor(palette.accent_amber)
        self._base = QColor(palette.text)
        self._highlights = []  # [{"block": int, "start": monotonic}]
        self._status_blocks = {}  # key -> block number
        self._refresh_pending = False

        self._timer = QTimer(self)
        self._timer.setInterval(self.TICK_MS)
        self._timer.timeout.connect(self._on_tick)

    # -------------------------------------------------- добавление
    def refresh_theme(self):
        palette = theme_service().palette
        self._amber = QColor(palette.accent_amber)
        self._base = QColor(palette.text)
        self._refresh_highlights()

    def append_message(self, message):
        lines = self._split_lines(message)
        had_highlights = bool(self._highlights)
        scroll = self.verticalScrollBar()
        at_bottom = scroll.value() >= scroll.maximum() - 2
        blocks = self._insert_lines(lines)
        # При серии сообщений не перестраиваем extra selections на
        # каждую строку: один отложенный проход на всю пачку.
        self._start_highlights(blocks, refresh=not had_highlights)
        if at_bottom:
            self.ensureCursorVisible()

    def set_lines(self, lines):
        """Заменить содержимое пачкой строк без анимации затухания."""
        self._timer.stop()
        self._refresh_pending = False
        self._highlights = []
        self._status_blocks = {}
        self.setExtraSelections([])
        self.clear()
        text = "\n".join(str(line) for line in (lines or ()))
        if not text:
            return
        cursor = self.textCursor()
        fmt = QTextCharFormat()
        fmt.setForeground(self._base)
        cursor.insertText(text, fmt)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()

    def update_message(self, key, message):
        """Обновить ранее добавленную строку по ключу.

        Для прогресса/статуса: не создаёт новую строку на каждое сообщение.
        Текст статуса предполагается однострочным (переводы строк
        схлопываются в пробелы).
        """
        text = str(message).replace("\r\n", "\n").replace("\r", "\n")
        text = text.replace("\n", " ")

        block_number = self._status_blocks.get(key)
        block = (
            self.document().findBlockByNumber(block_number)
            if block_number is not None
            else None
        )

        if block is None or not block.isValid():
            self._status_blocks.pop(key, None)
            blocks = self._insert_lines([text])
            if blocks:
                self._status_blocks[key] = blocks[-1]
                self._start_highlights(blocks[-1:])
                self.ensureCursorVisible()
            return

        cursor = QTextCursor(block)
        cursor.movePosition(QTextCursor.StartOfBlock)
        cursor.movePosition(
            QTextCursor.EndOfBlock,
            QTextCursor.KeepAnchor,
        )
        fmt = QTextCharFormat()
        fmt.setForeground(self._base)
        cursor.insertText(text, fmt)
        self._start_highlights([block_number])

    def append(self, message):
        """Совместимость с QTextEdit.append."""
        self.append_message(message)

    # -------------------------------------------------- вставка строк
    @staticmethod
    def _split_lines(message):
        text = str(message).replace("\r\n", "\n").replace("\r", "\n")
        lines = text.split("\n")
        return lines or [""]

    def _insert_lines(self, lines):
        blocks = []
        document = self.document()
        before = document.blockCount()
        old_highlights = self._highlights
        old_status = self._status_blocks
        self._highlights = []
        self._status_blocks = {}

        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)

        # Один insertText на всю пачку: insertBlock на каждую строку
        # (особенно в stack trace) перестраивает документ и даёт
        # сотни миллисекунд в UI-потоке.
        if not document.isEmpty():
            cursor.insertBlock()

        fmt = QTextCharFormat()
        fmt.setForeground(self._base)
        cursor.insertText("\n".join(str(line) for line in lines), fmt)

        after = document.blockCount()
        inserted = len(lines) - 1 if before == 0 else len(lines)
        trimmed = max(0, before + inserted - after)
        first_new = max(0, after - len(lines))
        blocks = list(range(first_new, after))
        for item in old_highlights:
            block_number = item["block"] - trimmed
            if block_number >= 0:
                self._highlights.append({
                    "block": block_number,
                    "start": item["start"],
                })
        for key, block_number in old_status.items():
            block_number -= trimmed
            if block_number >= 0:
                self._status_blocks[key] = block_number

        self.setTextCursor(cursor)
        return blocks

    # -------------------------------------------------- подсветка
    def _start_highlights(self, blocks, refresh=True):
        wanted = {int(block) for block in blocks or ()}
        self._highlights = [
            item for item in self._highlights
            if item["block"] not in wanted
        ]
        now = time.monotonic()
        for block_number in blocks or ():
            self._highlights.append({
                "block": int(block_number),
                "start": now,
            })
        if len(self._highlights) > self.MAX_HIGHLIGHTS:
            self._highlights = self._highlights[-self.MAX_HIGHLIGHTS:]
        if refresh:
            self._refresh_highlights()
        elif not self._refresh_pending:
            self._refresh_pending = True
            QTimer.singleShot(0, self._refresh_after_batch)
        if self._highlights and not self._timer.isActive():
            self._timer.start()

    def _refresh_after_batch(self):
        self._refresh_pending = False
        self._refresh_highlights()

    def _on_tick(self):
        self._refresh_highlights()

    def _refresh_highlights(self):
        now = time.monotonic()
        remaining = []
        selections = []
        document = self.document()

        for item in self._highlights:
            elapsed = now - item["start"]
            if elapsed >= self.FADE_SECONDS:
                continue

            block = document.findBlockByNumber(item["block"])
            if not block.isValid():
                continue

            ratio = max(0.0, min(1.0, elapsed / self.FADE_SECONDS))
            cursor = QTextCursor(block)
            cursor.movePosition(QTextCursor.StartOfBlock)
            cursor.movePosition(
                QTextCursor.EndOfBlock,
                QTextCursor.KeepAnchor,
            )
            selection = QTextEdit.ExtraSelection()
            selection.cursor = cursor
            # Не вызывать ``selection.format.set...``: в PyQt5 обращение к
            # свойству создаёт QTextCharFormat со ссылкой обратно на
            # ExtraSelection, то есть цикл из PyQt-обёрток. Сборка такого
            # цикла в фоновом потоке (GC во время фоновых задач) роняет
            # процесс. Отдельный формат и присваивание цикла не создают.
            fmt = QTextCharFormat()
            fmt.setForeground(
                self._blend(self._amber, self._base, ratio)
            )
            selection.format = fmt
            selections.append(selection)
            remaining.append(item)

        self._highlights = remaining
        self.setExtraSelections(selections)
        if not remaining:
            self._timer.stop()

    @staticmethod
    def _blend(start, end, ratio):
        return QColor(
            int(start.red() + (end.red() - start.red()) * ratio),
            int(start.green() + (end.green() - start.green()) * ratio),
            int(start.blue() + (end.blue() - start.blue()) * ratio),
        )

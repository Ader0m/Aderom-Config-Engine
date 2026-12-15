# -*- coding: utf-8 -*-
"""Лексеры редактора: LTX/DLTX, XML и Lua (.script).

Цвета берутся только из :mod:`ui.platform.theme` (ThemeService). QSS не
управляет стилями Scintilla, поэтому все цвета назначаются программно.

Конструкции LTX/DLTX и соответствующие им цвета:

    обычный текст                 syn_default
    ; комментарий                 syn_comment
    // комментарий                syn_comment
    #include "file.ltx"           syn_include + syn_value
    [section]                     syn_section
    ![section]                    syn_override   (DLTX: переопределение)
    !![section]                   syn_deleted    (DLTX: удаление секции)
    @[section]                    syn_safe       (DLTX: безопасное создание)
    [section]:parent1, parent2    syn_section + syn_parent
    [section]:!parent             syn_section + syn_deleted + syn_parent
    key = value                   syn_key + syn_assign + syn_value
    key = a, b, c                 syn_key + syn_assign + syn_list_value
    !key                          syn_deleted    (DLTX: удаление ключа)
    >key = value                  syn_list_add   (DLTX: добавление в CSV)
    <key = value                  syn_list_remove (DLTX: удаление из CSV)
    "строка"                      syn_value
    123 / 1.5 / 0xFF              syn_number
    true / false / nil / null     syn_constant
"""

import bisect
from PyQt5.QtGui import QColor, QFont
from PyQt5.Qsci import (
    QsciLexerCustom,
    QsciLexerLua,
    QsciLexerXML,
    QsciScintilla,
)

try:  # запуск с корня проекта (src в sys.path)
    from ui.platform.theme import theme_service
except ImportError:  # запуск как пакета
    from .platform.theme import theme_service


# ---------------------------------------------------------------- LTX styles
# Единственный построчный разбор LTX/DLTX живёт в core. Здесь остаётся
# только сопоставление токенов со стилями Scintilla и палитрой.
from app.lexing import (  # noqa: E402
    decode_style_runs,
    tokenize_ltx_bytes,
    STYLE_ASSIGN,
    STYLE_COMMENT,
    STYLE_CONSTANT,
    STYLE_DEFAULT,
    STYLE_DIRECTIVE,
    STYLE_INCLUDE_PATH,
    STYLE_KEY,
    STYLE_KEY_DELETE,
    STYLE_KEY_INSERT,
    STYLE_KEY_REMOVE,
    STYLE_LIST_VALUE,
    STYLE_NUMBER,
    STYLE_PARENT,
    STYLE_PARENT_DELETE,
    STYLE_SECTION,
    STYLE_SECTION_DELETE,
    STYLE_SECTION_OVERRIDE,
    STYLE_SECTION_SAFE,
    STYLE_VALUE,
    tokenize_line,
)

_STYLE_TOKENS = {
    STYLE_DEFAULT: "syn_default",
    STYLE_COMMENT: "syn_comment",
    STYLE_DIRECTIVE: "syn_include",
    STYLE_SECTION: "syn_section",
    STYLE_SECTION_OVERRIDE: "syn_override",
    STYLE_SECTION_DELETE: "syn_deleted",
    STYLE_SECTION_SAFE: "syn_safe",
    STYLE_KEY: "syn_key",
    STYLE_KEY_DELETE: "syn_deleted",
    STYLE_KEY_INSERT: "syn_list_add",
    STYLE_KEY_REMOVE: "syn_list_remove",
    STYLE_ASSIGN: "syn_assign",
    STYLE_VALUE: "syn_value",
    STYLE_NUMBER: "syn_number",
    STYLE_CONSTANT: "syn_constant",
    STYLE_PARENT: "syn_parent",
    STYLE_PARENT_DELETE: "syn_deleted",
    STYLE_INCLUDE_PATH: "syn_value",
    STYLE_LIST_VALUE: "syn_list_value",
}


def _style_color(style):
    token = _STYLE_TOKENS.get(style, "syn_default")
    return theme_service().token(token, "")

_BOLD_STYLES = {
    STYLE_DIRECTIVE,
    STYLE_SECTION,
    STYLE_SECTION_OVERRIDE,
    STYLE_SECTION_DELETE,
    STYLE_SECTION_SAFE,
}


class LtxLexer(QsciLexerCustom):
    """Кастомный лексер LTX/DLTX для QScintilla.

    UI-поток красит только запрошенную область просмотра (её запрашивает
    Scintilla при отрисовке/прокрутке). Полный проход по документу идёт
    в процессном пуле порциями по 64 КБ; UI получает готовые компактные
    стили и применяет их к видимой области без токенизации.
    """

    # Запрос на покраску больше этого размера (в т.ч. полный setLexer)
    # не токенизируется целиком в UI: красим только видимую область.
    VIEW_MAX_BYTES = 64 * 1024

    def __init__(self, parent=None):
        super().__init__(parent)

        self._style_ranges = ()
        self._style_starts = ()

        self.setDefaultColor(QColor(theme_service().palette.syn_default))
        self.setDefaultPaper(QColor(theme_service().palette.bg_main))
        self.setDefaultFont(self._font(STYLE_DEFAULT))

        for style, token in _STYLE_TOKENS.items():
            self.setColor(
                QColor(theme_service().token(token, "")),
                style,
            )
            self.setPaper(QColor(theme_service().palette.bg_main), style)
            self.setFont(self._font(style), style)

    # -------------------------------------------------- QsciLexerCustom API
    def language(self):
        return "LTX"

    def description(self, style):
        return {
            STYLE_DEFAULT: "Default",
            STYLE_COMMENT: "Comment",
            STYLE_DIRECTIVE: "Preprocessor",
            STYLE_SECTION: "Section",
            STYLE_SECTION_OVERRIDE: "DLTX override section",
            STYLE_SECTION_DELETE: "DLTX delete section",
            STYLE_SECTION_SAFE: "DLTX safe section",
            STYLE_KEY: "Key",
            STYLE_KEY_DELETE: "DLTX deleted key",
            STYLE_KEY_INSERT: "DLTX list insert",
            STYLE_KEY_REMOVE: "DLTX list remove",
            STYLE_ASSIGN: "Assignment",
            STYLE_VALUE: "Value",
            STYLE_NUMBER: "Number",
            STYLE_CONSTANT: "Constant",
            STYLE_PARENT: "Parent",
            STYLE_PARENT_DELETE: "DLTX removed parent",
            STYLE_INCLUDE_PATH: "Include path",
            STYLE_LIST_VALUE: "List value",
        }.get(style, "")

    def defaultColor(self, style):
        return QColor(_style_color(style))

    def defaultPaper(self, style):
        return QColor(theme_service().palette.bg_main)

    def defaultFont(self, style):
        return self._font(style)

    def stop(self):
        """Сбросить кэш фоновой покраски (перед сменой текста/лексера)."""
        self.clear_style_chunks()

    # -------------------------------------------------- кэш фонового прохода
    def set_style_chunks(self, chunks):
        """Принять готовые стили фонового прохода ``(offset, length, runs)``."""
        ranges = []
        for item in chunks or ():
            if len(item) != 3:
                continue
            offset, length, encoded = item
            offset = int(offset)
            length = int(length)
            if length <= 0:
                continue
            ranges.append((offset, offset + length, bytes(encoded or b"")))
        ranges.sort(key=lambda item: item[0])
        self._style_ranges = tuple(ranges)
        self._style_starts = tuple(item[0] for item in ranges)

    def clear_style_chunks(self):
        self._style_ranges = ()
        self._style_starts = ()

    def has_style_chunks(self):
        return bool(self._style_ranges)

    # -------------------------------------------------- покраска UI
    def styleText(self, start, end):
        editor = self.editor()
        if editor is None:
            return

        total = int(
            editor.SendScintilla(QsciScintilla.SCI_GETLENGTH)
        )
        start = max(0, int(start))
        end = total if end < 0 else min(int(end), total)
        if end <= start:
            return

        # Scintilla запрашивает покраску только изменённого/видимого
        # фрагмента. Расширяем до границ строк: tokenize_line разбирает
        # строку целиком.
        start, end = self._line_range(editor, start, end, total)

        if end - start > self.VIEW_MAX_BYTES or (
            start <= 0 and end >= total
        ):
            # Полный запрос Scintilla (например, setLexer) не красит
            # весь файл в UI-потоке: фоновая часть идёт в процессе.
            visible = self._visible_range(editor, total)
            if visible is None:
                return
            start, end = self._line_range(
                editor,
                visible[0],
                visible[1],
                total,
            )

        if self._apply_cached(editor, start, end):
            return
        self._style_direct(editor, start, end)

    def _style_direct(self, editor, start, end):
        """View-часть: разметить только запрошенную область просмотра."""
        raw = bytes(editor.bytes(start, end))
        if raw.endswith(b"\x00"):
            # QScintilla.bytes(start, end) возвращает [start, end) + NUL.
            raw = raw[:-1]
        if not raw:
            return
        _offset, span, encoded = tokenize_ltx_bytes(start, raw)
        if span > 0:
            self._apply_encoded_slice(
                editor,
                start,
                encoded,
                start,
                start + span,
            )

    def _apply_cached(self, editor, start, end):
        if not self._style_ranges:
            return False
        index = bisect.bisect_right(self._style_starts, start) - 1
        if index < 0:
            return False
        position = start
        while position < end and index < len(self._style_ranges):
            chunk_start, chunk_end, encoded = self._style_ranges[index]
            if chunk_end <= position:
                index += 1
                continue
            if chunk_start > position:
                return False
            stop = min(chunk_end, end)
            self._apply_encoded_slice(
                editor,
                chunk_start,
                encoded,
                position,
                stop,
            )
            position = stop
            index += 1
        return position >= end

    def _apply_encoded_slice(
        self,
        editor,
        chunk_start,
        encoded,
        start,
        end,
    ):
        if end <= start:
            return
        runs = decode_style_runs(encoded)
        cursor = int(chunk_start)
        applied = int(start)
        self.startStyling(int(start))
        for length, style in runs:
            run_start = cursor
            run_end = cursor + length
            cursor = run_end
            if run_end <= start:
                continue
            if run_start >= end:
                break
            piece_start = max(run_start, start)
            piece_end = min(run_end, end)
            if piece_start > applied:
                self.setStyling(piece_start - applied, STYLE_DEFAULT)
                applied = piece_start
            if piece_end > piece_start:
                self.setStyling(piece_end - piece_start, style)
                applied = piece_end
            if applied >= end:
                break

    @staticmethod
    def _visible_range(editor, total):
        """Байтовый диапазон видимых строк редактора."""
        total = max(0, int(total))
        if total <= 0:
            return None
        first = max(
            0,
            int(
                editor.SendScintilla(
                    QsciScintilla.SCI_GETFIRSTVISIBLELINE
                )
            ),
        )
        screen = int(
            editor.SendScintilla(QsciScintilla.SCI_LINESONSCREEN)
        )
        line_count = int(
            editor.SendScintilla(QsciScintilla.SCI_GETLINECOUNT)
        )
        last = min(
            first + max(1, screen),
            max(first, line_count - 1),
        )
        start = int(
            editor.SendScintilla(
                QsciScintilla.SCI_POSITIONFROMLINE,
                first,
            )
        )
        end = int(
            editor.SendScintilla(
                QsciScintilla.SCI_GETLINEENDPOSITION,
                last,
            )
        )
        start = min(max(0, start), total)
        end = min(max(start, end), total)
        if end <= start:
            return None
        return start, end

    @staticmethod
    def _line_range(editor, start, end, total):
        """Расширить диапазон стилизации до целых строк (байты)."""
        total = max(0, int(total))
        start = min(max(0, int(start)), total)
        end = min(max(0, int(end)), total)
        if end <= start:
            return start, end

        line = int(
            editor.SendScintilla(
                QsciScintilla.SCI_LINEFROMPOSITION,
                start,
            )
        )
        start = int(
            editor.SendScintilla(
                QsciScintilla.SCI_POSITIONFROMLINE,
                line,
            )
        )

        # end — исключающая граница: последний стилизуемый байт end-1
        # может находиться в середине строки.
        last_line = int(
            editor.SendScintilla(
                QsciScintilla.SCI_LINEFROMPOSITION,
                max(start, end - 1),
            )
        )
        line_end = int(
            editor.SendScintilla(
                QsciScintilla.SCI_GETLINEENDPOSITION,
                last_line,
            )
        )
        return start, min(total, max(end, line_end))

    # -------------------------------------------------- служебное
    @staticmethod
    def _font(style):
        font = QFont(theme_service().palette.editor_font_family, theme_service().palette.editor_font_size_pt)
        if style in _BOLD_STYLES:
            font.setBold(True)
        return font


# ---------------------------------------------------------------- настройка
def _base_lexer(lexer):
    """Общие настройки встроенного лексера: шрифт, фон, дефолтный цвет."""
    font = QFont(theme_service().palette.editor_font_family, theme_service().palette.editor_font_size_pt)
    paper = QColor(theme_service().palette.bg_main)
    fg = QColor(theme_service().palette.syn_default)

    lexer.setDefaultFont(font)
    lexer.setDefaultColor(fg)
    lexer.setDefaultPaper(paper)

    # Перебить штатные per-style дефолты лексера (например, тёмные
    # цвета в QsciLexerXML/Lua, рассчитанные на светлый фон).
    lexer.setFont(font)
    lexer.setColor(fg)
    lexer.setPaper(paper)
    return lexer


def _configure_xml(lexer):
    _base_lexer(lexer)
    lexer.setColor(QColor(theme_service().palette.syn_section), QsciLexerXML.Tag)
    lexer.setColor(QColor(theme_service().palette.syn_section), QsciLexerXML.XMLTagEnd)
    lexer.setColor(QColor(theme_service().palette.syn_key), QsciLexerXML.Attribute)
    lexer.setColor(
        QColor(theme_service().palette.syn_value),
        QsciLexerXML.HTMLDoubleQuotedString,
    )
    lexer.setColor(
        QColor(theme_service().palette.syn_value),
        QsciLexerXML.HTMLSingleQuotedString,
    )
    lexer.setColor(QColor(theme_service().palette.syn_comment), QsciLexerXML.HTMLComment)
    lexer.setColor(QColor(theme_service().palette.syn_comment), QsciLexerXML.CDATA)
    lexer.setColor(QColor(theme_service().palette.syn_number), QsciLexerXML.HTMLNumber)
    lexer.setColor(QColor(theme_service().palette.syn_constant), QsciLexerXML.Entity)
    lexer.setColor(QColor(theme_service().palette.syn_directive), QsciLexerXML.SGMLCommand)
    return lexer


def _configure_lua(lexer):
    _base_lexer(lexer)

    lexer.setColor(QColor(theme_service().palette.syn_comment), QsciLexerLua.Comment)
    lexer.setColor(QColor(theme_service().palette.syn_comment), QsciLexerLua.LineComment)
    lexer.setColor(QColor(theme_service().palette.syn_number), QsciLexerLua.Number)
    lexer.setColor(QColor(theme_service().palette.syn_directive), QsciLexerLua.Keyword)
    lexer.setColor(QColor(theme_service().palette.syn_directive), QsciLexerLua.KeywordSet5)
    lexer.setColor(QColor(theme_service().palette.syn_directive), QsciLexerLua.KeywordSet6)
    lexer.setColor(QColor(theme_service().palette.syn_directive), QsciLexerLua.KeywordSet7)
    lexer.setColor(QColor(theme_service().palette.syn_directive), QsciLexerLua.KeywordSet8)
    lexer.setColor(QColor(theme_service().palette.syn_value), QsciLexerLua.String)
    lexer.setColor(QColor(theme_service().palette.syn_value), QsciLexerLua.LiteralString)
    lexer.setColor(QColor(theme_service().palette.syn_value), QsciLexerLua.Character)
    lexer.setColor(QColor(theme_service().palette.syn_deleted), QsciLexerLua.UnclosedString)
    lexer.setColor(QColor(theme_service().palette.syn_assign), QsciLexerLua.Operator)
    lexer.setColor(QColor(theme_service().palette.syn_key), QsciLexerLua.Identifier)
    lexer.setColor(QColor(theme_service().palette.syn_directive), QsciLexerLua.Preprocessor)
    lexer.setColor(QColor(theme_service().palette.syn_constant), QsciLexerLua.Label)
    lexer.setColor(QColor(theme_service().palette.syn_section), QsciLexerLua.BasicFunctions)
    lexer.setColor(
        QColor(theme_service().palette.syn_section),
        QsciLexerLua.StringTableMathsFunctions,
    )
    lexer.setColor(
        QColor(theme_service().palette.syn_section),
        QsciLexerLua.CoroutinesIOSystemFacilities,
    )
    return lexer


def create_lexer(path):
    """Создать и настроить лексер по расширению файла.

    .ltx                — собственный LTX/DLTX-лексер;
    .xml                — QsciLexerXML;
    .script / .lua      — QsciLexerLua;
    остальное / None    — без подсветки.
    """
    if path is None:
        return None

    suffix = str(path).lower().rsplit(".", 1)
    suffix = "." + suffix[-1] if len(suffix) == 2 else ""

    if suffix == ".ltx":
        return LtxLexer()
    if suffix == ".xml":
        return _configure_xml(QsciLexerXML())
    if suffix in (".script", ".lua"):
        return _configure_lua(QsciLexerLua())
    return None

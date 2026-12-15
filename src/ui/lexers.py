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

from PyQt5.QtCore import QTimer, pyqtSignal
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

    Большие файлы размечаются порциями. После каждой порции управление
    возвращается циклу событий Qt, поэтому файл можно прокручивать и
    редактировать до окончания покраски.
    """

    progress = pyqtSignal(int, int)
    CHUNK_BYTES = 64 * 1024
    # Видимое окно красится до базового прохода. Ограничение защищает
    # UI от одной гигантской строки, которая целиком попала в экран.
    PREPAINT_BYTES = 256 * 1024

    def __init__(self, parent=None):
        super().__init__(parent)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._continue_styling)
        self._next = None
        self._queue = []
        self._total = 0
        self._full_pass = False
        # Базовый проход по файлу: пока он идёт, Scintilla может
        # запрашивать отдельные диапазоны. Их нельзя обрабатывать
        # отдельно — иначе очередь прохода сбрасывается и прогресс
        # никогда не доходит до конца файла.
        self._passing = False
        self._front = 0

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
        """Остановить отложенную покраску (перед сменой текста/лексера)."""
        self._timer.stop()
        self._next = None
        self._queue = []
        self._passing = False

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

        # Scintilla запрашивает покраску только изменённого фрагмента,
        # а tokenize_line разбирает строку целиком. Без расширения до
        # границ строк изменённая строка остаётся с прежними цветами
        # (или получает стиль обрывка): правка символа в середине
        # строки не перекрашивает её начало и соседние токены.
        start, end = self._line_range(editor, start, end, total)

        # Идёт базовый проход: диапазон впереди него уже будет окрашен
        # его очередью, поэтому не сбрасываем проход повторным вызовом.
        if self._passing:
            if start >= self._front:
                return
            # Правка в уже пройденной части: красим фрагмент сразу и
            # не трогаем очередь базового прохода.
            self._style_chunk(editor, start, end, schedule=False)
            return

        self._timer.stop()
        self._next = None
        self._queue = []
        self._total = total
        self._full_pass = start <= 0 and end >= total

        # Сначала красим окно пользователя. Это отдельная, не влияющая
        # на прогресс операция: базовый проход ниже всё равно пройдёт
        # файл по порядку (иначе счётчик прыгал бы с середины файла).
        if self._full_pass:
            visible = self._visible_range(editor, total)
            if visible is not None and not (
                visible[0] <= start and visible[1] >= end
            ):
                self._paint_visible(editor, visible[0], visible[1])
            self._passing = True
            self._front = start

        self._style_chunk(editor, start, end)

    def _paint_visible(self, editor, start, end):
        """Покрасить видимый диапазон сразу, без прогресса и таймера."""
        position = start
        limit = min(end, start + self.PREPAINT_BYTES)
        while position < limit:
            next_position = self._style_chunk(
                editor,
                position,
                limit,
                report=False,
                schedule=False,
            )
            if next_position <= position:
                break
            position = next_position
        editor.update()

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

    def _continue_styling(self):
        if self._next is None:
            return

        editor = self.editor()
        if editor is None:
            return

        current_length = int(
            editor.SendScintilla(QsciScintilla.SCI_GETLENGTH)
        )
        if current_length != self._total:
            self.stop()
            return

        start, end = self._next
        self._next = None
        self._style_chunk(editor, start, end)

    def _advance(self):
        """Взять следующий диапазон из очереди или остановить таймер."""
        if self._next is None and self._queue:
            self._next = self._queue.pop(0)
        if self._next is not None:
            self._timer.start(0)
        else:
            self._timer.stop()
            self._passing = False

    def _style_chunk(self, editor, start, end, *, report=True,
                     schedule=True):
        """Разметить порцию; вернуть фактический конец диапазона.

        ``report=False`` — предпокраска видимого окна: прогресс базового
        прохода не двигается. ``schedule=False`` — синхронный проход без
        очереди и таймера.
        """
        chunk_end = min(end, start + self.CHUNK_BYTES)
        raw = bytes(editor.bytes(start, chunk_end))

        # Не разрезаем строку посередине: tokenize_line получает только
        # целые строки. Если строка длиннее порции, забираем её целиком.
        if chunk_end < end:
            last_newline = raw.rfind(b"\n")
            if last_newline >= 0:
                raw = raw[:last_newline + 1]
                chunk_end = start + len(raw)
            else:
                line = int(
                    editor.SendScintilla(
                        QsciScintilla.SCI_LINEFROMPOSITION,
                        start,
                    )
                )
                line_end = int(
                    editor.SendScintilla(
                        QsciScintilla.SCI_GETLINEENDPOSITION,
                        line,
                    )
                )
                chunk_end = min(end, max(chunk_end, line_end))
                raw = bytes(editor.bytes(start, chunk_end))

        if raw.endswith(b"\x00"):
            # QScintilla.bytes(start, end) возвращает диапазон [start, end)
            # плюс завершающий NUL. Убираем только NUL: chunk_end уже
            # указывает на конец диапазона. Уменьшать его нельзя — на
            # последнем байте это оставляло _next тем же и крутило
            # таймер покраски бесконечно.
            raw = raw[:-1]

        text = raw.decode("utf-8", errors="replace")
        if not text:
            if schedule:
                self._advance()
                if self._full_pass and self._total:
                    self.progress.emit(self._total, self._total)
            return chunk_end

        self.startStyling(start)

        tokens = []
        offset = 0
        for line in text.splitlines(keepends=True):
            for token_start, token_end, style in tokenize_line(line):
                tokens.append(
                    (offset + token_start, offset + token_end, style)
                )
            offset += len(line)

        cursor = 0
        for token_start, token_end, style in tokens:
            if token_start > cursor:
                gap = text[cursor:token_start]
                self.setStyling(len(gap.encode("utf-8")), STYLE_DEFAULT)
            token = text[token_start:token_end]
            self.setStyling(len(token.encode("utf-8")), style)
            cursor = token_end

        if cursor < len(text):
            tail = text[cursor:]
            self.setStyling(len(tail.encode("utf-8")), STYLE_DEFAULT)

        if report and self._total:
            # Позиция конца порции, а не сумма байт за вызов: Scintilla
            # может вызывать styleText несколько раз на разные диапазоны,
            # и счётчик обязан дойти до конца файла ровно один раз.
            self.progress.emit(min(chunk_end, self._total), self._total)
            editor.update()

        if schedule:
            if self._passing:
                self._front = max(self._front, chunk_end)
            if chunk_end < end:
                self._queue.insert(0, (chunk_end, end))
            self._advance()
        return chunk_end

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

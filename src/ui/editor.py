# -*- coding: utf-8 -*-
"""Редактор кода на QScintilla + поиск внутри файла.

Все цвета и шрифты берутся из ThemeService — единственного источника
темы. QSS не управляет стилями лексера Scintilla, поэтому палитра
применяется программно: setFont/setColor/setPaper на ВСЕ стили лексера
(иначе просвечивают штатные дефолты QsciLexerProperties: бирюзовый
Comment, светлая полоса Section, Comic Sans MS у Comment),
плюс точечные акценты syn_* по стилям.
"""

from pathlib import Path
import threading

from PyQt5.QtCore import (
    Qt,
    pyqtSignal,
    QAbstractListModel,
    QModelIndex,
    QObject,
    QPoint,
    QEvent,
    QRect,
    QTimer,
)
from PyQt5.QtGui import QColor, QFont, QKeySequence, QPainter
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QShortcut,
    QVBoxLayout,
    QWidget,
    QAbstractItemView,
    QSplitter,
    QFrame,
    QStyledItemDelegate,
    QListView,
    QScrollBar,
    QStyle,
    QStyleOptionSlider,
)

from app.lexing import (
    can_use_process_tokenizer,
    split_ltx_chunks,
    tokenize_ltx_chunk,
)
from app.projects.change_ranges import expand_change_ranges

from PyQt5.Qsci import QsciScintilla

from sdk.ui.actions import EditorSectionActionContext
from sdk.ui.hints import (
    HintTargetInfo,
    LANGUAGE_LTX,
    LANGUAGE_PLAIN,
    LANGUAGE_XML,
    SURFACE_RAW,
    SURFACE_RESOLVED,
)

try:  # запуск с корня проекта (src в sys.path)
    from ui.platform.theme import theme_service
    from ui.lexers import LtxLexer, create_lexer
    from ui.debounce import Debounce
except ImportError:  # запуск как пакета
    from .platform.theme import theme_service
    from .lexers import LtxLexer, create_lexer
    from .debounce import Debounce


_LINE_NUMBER_MARGIN = "000000"
_CHANGE_MARGIN = 1
_CHANGE_MARKER = 8
_CHANGE_MARKER_MASK = 1 << _CHANGE_MARKER
_CHANGE_MARGIN_WIDTH = 5

_SC_MOD_INSERTTEXT = 0x01
_SC_MOD_DELETETEXT = 0x02
_SC_MOD_BEFOREINSERT = 0x400
_SC_MOD_BEFOREDELETE = 0x800


def _language_for_path(path):
    suffix = Path(path).suffix.lower() if path else ""
    if suffix == ".ltx":
        return LANGUAGE_LTX
    if suffix == ".xml":
        return LANGUAGE_XML
    return LANGUAGE_PLAIN


def _restyle_line_at_caret(editor):
    """Явно перекрасить строку под курсором.

    Scintilla красит только изменившийся фрагмент и может отложить
    вызов лексера до следующей отрисовки. Для LTX/DLTX этого мало:
    ``tokenize_line`` разбирает строку целиком, поэтому после правки
    символа нужен запрос на перекраску всей строки.
    """
    position = int(editor.SendScintilla(QsciScintilla.SCI_GETCURRENTPOS))
    line = int(
        editor.SendScintilla(
            QsciScintilla.SCI_LINEFROMPOSITION,
            position,
        )
    )
    start = int(
        editor.SendScintilla(
            QsciScintilla.SCI_POSITIONFROMLINE,
            line,
        )
    )
    end = int(
        editor.SendScintilla(
            QsciScintilla.SCI_GETLINEENDPOSITION,
            line,
        )
    )
    editor.SendScintilla(QsciScintilla.SCI_COLOURISE, start, end)


class _ScrollChangePainter(QObject):
    """Дорисовывает насечки после штатной отрисовки скроллбара."""

    MIN_THICKNESS = 5

    def __init__(self, scrollbar):
        super().__init__(scrollbar)
        self._scrollbar = scrollbar
        self._lines = set()
        self._total = 1
        self._color = QColor(theme_service().palette.accent_green)
        scrollbar.installEventFilter(self)

    def refresh_theme(self):
        self._color = QColor(theme_service().palette.accent_green)
        self._scrollbar.update()

    def set_lines(self, lines, total_lines):
        self._lines = set(lines or ())
        self._total = max(1, int(total_lines or 1))
        self._scrollbar.update()

    def _option(self):
        bar = self._scrollbar
        option = QStyleOptionSlider()
        option.initFrom(bar)
        option.orientation = Qt.Vertical
        option.minimum = bar.minimum()
        option.maximum = bar.maximum()
        option.sliderPosition = bar.sliderPosition()
        option.sliderValue = bar.value()
        option.pageStep = bar.pageStep()
        option.subControls = QStyle.SC_All
        return option

    def _style_rect(self, subcontrol, fallback):
        bar = self._scrollbar
        rect = bar.style().subControlRect(
            QStyle.CC_ScrollBar,
            self._option(),
            subcontrol,
            bar,
        )
        return rect if rect.isValid() else fallback

    def _groove_rect(self):
        return self._style_rect(
            QStyle.SC_ScrollBarGroove,
            self._scrollbar.rect(),
        )

    def _slider_rect(self):
        return self._style_rect(
            QStyle.SC_ScrollBarSlider,
            self._groove_rect(),
        )

    def _mark_center(self, line, groove, slider):
        """Y насечки для строки.

        Строки видимой страницы раскладываются по ползунку: так метка
        стоит там же, где строка находится в текущем окне. Строки выше
        и ниже страницы занимают свободную часть жёлоба.
        """
        total = max(1, int(self._total or 1))
        line = max(0, min(int(line), total - 1))
        bar = self._scrollbar
        page = max(1, int(bar.pageStep() or 1))
        first = max(0, int(bar.value() or 0))
        if not slider.isValid() or slider.height() <= 0:
            ratio = line / max(1, total - 1)
            return groove.top() + int(
                round(ratio * max(0, groove.height() - 1))
            )
        thumb_top = max(groove.top(), min(groove.bottom(), slider.top()))
        thumb_bottom = max(
            thumb_top,
            min(groove.bottom(), slider.bottom()),
        )
        if line < first:
            span = max(1, first)
            ratio = line / span
            top, bottom = groove.top(), thumb_top
        elif line < first + page:
            span = max(1, page - 1)
            ratio = (line - first) / span
            top, bottom = thumb_top, thumb_bottom
        else:
            span = max(1, total - (first + page))
            ratio = (line - (first + page)) / span
            top, bottom = thumb_bottom, groove.bottom()
        return top + int(round(ratio * max(0, bottom - top)))

    def _mark_rects(self):
        """Прямоугольники насечек для текущей геометрии скроллбара.

        Позиции считаются от актуального жёлоба, поэтому после
        вертикального изменения окна их нужно просто пересчитать.
        """
        if not self._lines:
            return ()
        groove = self._groove_rect()
        if groove.height() <= 0 or groove.width() <= 0:
            return ()
        slider = self._slider_rect()
        thickness = self.MIN_THICKNESS
        rects = []
        for line in sorted(self._lines):
            center = self._mark_center(line, groove, slider)
            top = max(groove.top(), center - thickness // 2)
            bottom = top + thickness - 1
            if bottom > groove.bottom():
                bottom = groove.bottom()
                top = max(groove.top(), bottom - thickness + 1)
            rects.append(
                QRect(
                    groove.left(),
                    top,
                    groove.width(),
                    bottom - top + 1,
                )
            )
        return tuple(rects)

    def eventFilter(self, obj, event):
        if obj is not self._scrollbar:
            return False
        event_type = event.type()
        if event_type in (
            QEvent.Resize,
            QEvent.Show,
            QEvent.StyleChange,
        ):
            # Высота жёлоба изменилась — прогоняем покраску заново,
            # иначе насечки останутся в координатах старой геометрии.
            self._scrollbar.update()
            return False
        if event_type != QEvent.Paint:
            return False
        QScrollBar.paintEvent(self._scrollbar, event)
        rects = self._mark_rects()
        if not rects:
            return True
        painter = QPainter(self._scrollbar)
        if not painter.isActive():
            return True
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self._color)
        for rect in rects:
            painter.drawRect(rect)
        painter.end()
        return True


class _ChangedLineMargin:
    """Узкое поле справа от номеров строк с зелёными маркерами."""

    def __init__(self, editor):
        self.editor = editor
        self._lines = set()
        editor.setMarginType(_CHANGE_MARGIN, QsciScintilla.SymbolMargin)
        editor.setMarginWidth(_CHANGE_MARGIN, _CHANGE_MARGIN_WIDTH)
        editor.setMarginMarkerMask(_CHANGE_MARGIN, _CHANGE_MARKER_MASK)
        editor.markerDefine(
            QsciScintilla.SC_MARK_FULLRECT,
            _CHANGE_MARKER,
        )
        self._scroll_markers = _ScrollChangePainter(
            editor.verticalScrollBar()
        )
        self.refresh_theme()

    def refresh_theme(self):
        color = QColor(theme_service().palette.accent_green)
        self.editor.setMarginBackgroundColor(
            _CHANGE_MARGIN,
            QColor(theme_service().palette.ed_margin_bg),
        )
        self.editor.setMarkerBackgroundColor(color, _CHANGE_MARKER)
        self.editor.setMarkerForegroundColor(color, _CHANGE_MARKER)
        if self._scroll_markers is not None:
            self._scroll_markers.refresh_theme()

    def _refresh_scroll_markers(self):
        if self._scroll_markers is not None:
            self._scroll_markers.set_lines(
                self._lines,
                self.editor.lines(),
            )

    def _add_line(self, line):
        try:
            line = int(line)
        except (TypeError, ValueError):
            return False
        if line < 0 or line >= self.editor.lines():
            return False
        if line in self._lines:
            return False
        self.editor.markerAdd(line, _CHANGE_MARKER)
        self._lines.add(line)
        return True

    def mark_line(self, line):
        if self._add_line(line):
            self._refresh_scroll_markers()

    def mark_lines(self, lines):
        changed = False
        for line in lines or ():
            changed = self._add_line(line) or changed
        if changed:
            self._refresh_scroll_markers()

    def set_lines(self, lines):
        self.clear()
        self.mark_lines(lines)

    def clear(self):
        self.editor.markerDeleteAll(_CHANGE_MARKER)
        self._lines.clear()
        self._refresh_scroll_markers()


def _mark_modified_lines(tracker, editor, loading, position, mod_type,
                         lines_added):
    """Быстро пометить строки, затронутые правкой Scintilla."""
    if loading or tracker is None:
        return
    if mod_type & (_SC_MOD_BEFOREINSERT | _SC_MOD_BEFOREDELETE):
        return
    inserted = bool(mod_type & _SC_MOD_INSERTTEXT)
    deleted = bool(mod_type & _SC_MOD_DELETETEXT)
    if not inserted and not deleted:
        return
    try:
        line = int(
            editor.SendScintilla(
                QsciScintilla.SCI_LINEFROMPOSITION,
                int(position),
            )
        )
    except (TypeError, ValueError):
        return
    if inserted:
        added = max(0, int(lines_added or 0))
        tracker.mark_lines(range(line, line + added + 1))
    else:
        tracker.mark_line(line)
        try:
            line_start = int(
                editor.SendScintilla(
                    QsciScintilla.SCI_POSITIONFROMLINE,
                    line,
                )
            )
        except (TypeError, ValueError):
            line_start = int(position)
        if line > 0 and int(position) <= line_start:
            tracker.mark_line(line - 1)


class _LexerScheduler(QObject):
    """Откладывает покраску файла и обновляет статус прогресса.

    ``operation`` — необязательный обработчик платформы: получает
    состояния покраски, чтобы показать её в диагностике и центре
    операций. Он не владеет лексером и не трогает виджеты.
    """

    status = pyqtSignal(str)
    _background_progress = pyqtSignal(int, int, int)
    _background_finished = pyqtSignal(int, object, object)

    def __init__(self, editor, set_lexer, parent=None, operation=None,
                 process_executor=None):
        super().__init__(parent)
        self._editor = editor
        self._set_lexer = set_lexer
        self._operation = operation
        self._process_executor = process_executor
        self._path = None
        self._text = None
        self._lexer = None
        self._bg_cancel = None
        self._bg_thread = None
        self._generation = 0
        self._last_percent = -1
        self._max_percent = -1
        self._active = False
        self._background_progress.connect(self._on_background_progress)
        self._background_finished.connect(self._on_background_finished)

    def _report(self, state, **payload):
        callback = self._operation
        if callback is None:
            return
        path = payload.pop("path", None) or self._path
        if not path:
            return
        try:
            callback(str(state), str(path), **payload)
        except Exception:
            # Диагностика не должна ломать покраску.
            pass

    def _total_lines(self):
        """Число строк файла для прогресса операции."""
        lines = getattr(self._editor, "lines", None)
        if not callable(lines):
            return 0
        try:
            return max(0, int(lines()))
        except (TypeError, ValueError):
            return 0

    def _line_at(self, position):
        """Номер строки (1-based) для байтовой позиции."""
        try:
            line = int(
                self._editor.SendScintilla(
                    QsciScintilla.SCI_LINEFROMPOSITION,
                    max(0, int(position)),
                )
            )
        except (TypeError, ValueError):
            return 0
        total = self._total_lines()
        line = max(1, line + 1)
        return min(line, total) if total else line

    def schedule(self, path, text=None):
        self._cancel_background()
        self._generation += 1
        self._path = str(path) if path is not None else None
        self._text = None if text is None else str(text)
        self._last_percent = -1
        self._max_percent = -1
        self._active = False

        if self._path is None:
            return

        generation = self._generation
        QTimer.singleShot(0, lambda: self._apply(generation))

    def stop(self):
        self._cancel_background()
        self._generation += 1
        self._path = None
        self._text = None
        self._lexer = None
        self._last_percent = -1
        self._max_percent = -1
        if self._active:
            self._active = False
            self._report("cancelled")
        self._set_lexer(None)

    def _cancel_background(self):
        cancel = self._bg_cancel
        self._bg_cancel = None
        self._bg_thread = None
        if cancel is not None:
            cancel.set()

    def _apply(self, generation):
        if generation != self._generation or self._path is None:
            return

        path = self._path
        name = Path(path).name
        self.status.emit("Покраска: %s…" % name)

        try:
            lexer = create_lexer(path)
        except Exception as exc:
            self.status.emit("Покраска: %s — ошибка: %s" % (name, exc))
            self._report("failed", error=str(exc))
            return

        if lexer is None:
            self.status.emit("Покраска: %s — готово" % name)
            return

        self._lexer = lexer
        try:
            self._set_lexer(lexer)
        except Exception as exc:
            self.status.emit("Покраска: %s — ошибка: %s" % (name, exc))
            if self._active:
                self._active = False
                self._report("failed", error=str(exc))
            return

        if isinstance(lexer, LtxLexer):
            text = self._text
            self._text = None
            if (
                self._process_executor is not None
                and text
                and can_use_process_tokenizer()
            ):
                self._active = True
                self._report(
                    "started",
                    done=0,
                    total=self._total_lines(),
                    cancel=self._cancel,
                )
                self._start_background(generation, lexer, text)
                return
            self.status.emit("Покраска: %s — готово" % name)
            return

        progress = getattr(lexer, "progress", None)
        if progress is not None:
            progress.connect(
                lambda done, total, p=path: self._on_progress(p, done, total)
            )
            self._active = True
            self._report(
                "started",
                done=0,
                total=self._total_lines(),
                cancel=self._cancel,
            )

        length = getattr(self._editor, "length", None)
        empty = not length() if callable(length) else False

        if progress is None or empty:
            self.status.emit("Покраска: %s — готово" % name)
            if self._active:
                self._active = False
                lines = self._total_lines()
                self._report("finished", done=lines, total=lines)

    def _start_background(self, generation, lexer, text):
        cancel = threading.Event()
        self._bg_cancel = cancel
        executor = self._process_executor

        def work():
            try:
                chunks = split_ltx_chunks(text)
                if cancel.is_set():
                    return
                results = executor.map(
                    tokenize_ltx_chunk,
                    chunks,
                    chunksize=1,
                    progress=lambda done, total, _label: (
                        self._background_progress.emit(
                            generation,
                            int(done),
                            int(total),
                        )
                    ),
                    should_stop=cancel.is_set,
                    label="Покраска LTX",
                )
            except Exception as exc:
                if not cancel.is_set():
                    self._background_finished.emit(
                        generation,
                        None,
                        exc,
                    )
                return
            if not cancel.is_set():
                self._background_finished.emit(
                    generation,
                    results,
                    None,
                )

        thread = threading.Thread(
            target=work,
            name="ace-lexer-tokenize",
            daemon=True,
        )
        self._bg_thread = thread
        thread.start()

    def _on_background_progress(self, generation, done, total):
        if generation != self._generation or not self._active:
            return
        if not self._path:
            return
        percent = int(done * 100 / total) if total else 99
        percent = max(0, min(99, percent))
        if percent < self._max_percent:
            return
        if percent - self._last_percent < 2:
            return
        self._last_percent = percent
        self._max_percent = max(self._max_percent, percent)
        name = Path(self._path).name
        self.status.emit("Покраска: %s — %d%%" % (name, percent))
        if self._active:
            lines = self._total_lines()
            self._report(
                "progress",
                done=int(round(lines * percent / 100.0)),
                total=lines,
            )

    def _on_background_finished(self, generation, results, error):
        if generation != self._generation:
            return
        if self._bg_cancel is not None and self._bg_cancel.is_set():
            return
        self._bg_cancel = None
        self._bg_thread = None
        name = Path(self._path).name if self._path else ""
        if error is not None:
            if self._active:
                self._active = False
                self._report("failed", error=str(error))
            self.status.emit(
                "Покраска: %s — ошибка: %s" % (name, error)
            )
            return
        lexer = self._lexer
        if isinstance(lexer, LtxLexer) and results:
            lexer.set_style_chunks(results)
        if self._active:
            self._active = False
            self._last_percent = 100
            self._max_percent = 100
            self.status.emit("Покраска: %s — готово" % name)
            lines = self._total_lines()
            self._report("finished", done=lines, total=lines)

    def abort_operation(self):
        """Снять фоновую покраску, если текст изменился."""
        self._cancel_background()
        self._text = None
        lexer = self._lexer
        if isinstance(lexer, LtxLexer):
            lexer.clear_style_chunks()
        if self._active:
            self._active = False
            self._report("cancelled")

    def _cancel(self):
        """Остановить текущую покраску (из центра операций)."""
        self._cancel_background()
        self._text = None
        lexer = self._lexer
        if lexer is not None:
            stop = getattr(lexer, "stop", None)
            if callable(stop):
                try:
                    stop()
                except Exception:
                    pass
        if self._active:
            self._active = False
            self._report("cancelled")

    def _on_progress(self, path, done, total):
        if path != self._path:
            return

        percent = int(done * 100 / total) if total else 100

        # Scintilla может запрашивать видимые диапазоны при прокрутке.
        # Прогресс не должен откатываться назад, а «готово» — повторяться.
        if percent < self._max_percent:
            return
        if percent == 100 and self._max_percent == 100:
            return
        if percent < 100 and percent - self._last_percent < 2:
            return

        self._last_percent = percent
        self._max_percent = max(self._max_percent, percent)
        name = Path(path).name

        if percent >= 100:
            self.status.emit("Покраска: %s — готово" % name)
            if self._active:
                self._active = False
                lines = self._total_lines()
                self._report("finished", done=lines, total=lines)
        else:
            self.status.emit("Покраска: %s — %d%%" % (name, percent))
            if self._active:
                self._report(
                    "progress",
                    done=self._line_at(done),
                    total=self._total_lines(),
                )


class EditorFindBar(QWidget):
    """Единая панель поиска внутри любого редактора QScintilla."""

    def __init__(self, scintilla, parent=None):
        super().__init__(parent)

        self.scintilla = scintilla
        self._debounce = Debounce(self._apply_pending_search, parent=self)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(4)

        layout.addWidget(QLabel("В файле:"))

        self.entry = QLineEdit()
        self.entry.setPlaceholderText(
            "поиск…  (Enter — след., Shift+Enter — пред., Esc — закрыть)"
        )
        layout.addWidget(self.entry, 1)

        self.status = QLabel("")
        layout.addWidget(self.status)

        btn_prev = QPushButton("↑")
        btn_prev.setFixedWidth(24)
        btn_prev.setToolTip("Предыдущее совпадение (Shift+F3)")
        btn_prev.clicked.connect(self.find_prev)
        layout.addWidget(btn_prev)

        btn_next = QPushButton("↓")
        btn_next.setFixedWidth(24)
        btn_next.setToolTip("Следующее совпадение (F3)")
        btn_next.clicked.connect(self.find_next)
        layout.addWidget(btn_next)

        btn_close = QPushButton("×")
        btn_close.setFixedWidth(24)
        btn_close.setToolTip("Закрыть поиск (Esc)")
        btn_close.clicked.connect(self.hide_and_restore)
        layout.addWidget(btn_close)

        self.entry.textChanged.connect(self._on_text_changed)
        self.entry.installEventFilter(self)

        self.hide()

    # -------------------------------------------------- клавиши
    def eventFilter(self, obj, ev):
        if obj is self.entry and ev.type() == QEvent.KeyPress:
            if ev.key() in (Qt.Key_Return, Qt.Key_Enter):
                if ev.modifiers() & Qt.ShiftModifier:
                    self.find_prev()
                else:
                    self.find_next()
                return True

            if ev.key() == Qt.Key_Escape:
                self.hide_and_restore()
                return True

        return super().eventFilter(obj, ev)

    # -------------------------------------------------- логика
    def show_and_focus(self):
        self.show()
        self.entry.setFocus()
        self.entry.selectAll()

    def hide_and_restore(self):
        self._debounce.cancel()
        self.hide()
        self.scintilla.setFocus(Qt.OtherFocusReason)

    def hideEvent(self, event):
        self._debounce.cancel()
        super().hideEvent(event)

    def _on_text_changed(self, text):
        if not text:
            self._debounce.cancel()
            self.status.setText("")
            return

        self._debounce.schedule()

    def _apply_pending_search(self):
        if self.entry.text():
            self._find(forward=True)
        else:
            self.status.setText("")

    def find_next(self):
        self._debounce.cancel()
        self._find(forward=True)

    def find_prev(self):
        self._debounce.cancel()
        self._find(forward=False)

    def find_first(self, text):
        """Перейти к первому вхождению ``text`` и выделить его."""
        if not text:
            return False
        self.scintilla.setCursorPosition(0, 0)
        found = self.scintilla.findFirst(text, False, False, False, True)
        if found:
            self.scintilla.setFocus(Qt.OtherFocusReason)
        return found

    def _find(self, forward):
        q = self.entry.text()
        if not q:
            return

        total = self.scintilla.text().lower().count(q.lower())
        if total == 0:
            self.status.setText("не найдено")
            return

        # re=False, case-sensitive=False, whole-word=False, wrap=True
        self.scintilla.findFirst(q, False, False, False, True, forward)
        self.status.setText("совпадений: %d" % total)


class _FindBarHost:
    """Общий вход панели поиска для редакторов с QScintilla."""

    def show_find(self):
        self.find_bar.show_and_focus()

    def find_first(self, text):
        return self.find_bar.find_first(text)


class CodeEditor(QWidget, _FindBarHost):
    content_changed = pyqtSignal(str)
    save_requested = pyqtSignal()
    dirty_changed = pyqtSignal(bool)
    editable_changed = pyqtSignal(bool)
    lexer_status = pyqtSignal(str)

    def __init__(self, parent=None, hint_attach=None, text_reader=None,
                 lexer_operation=None, process_executor=None):
        super().__init__(parent)

        self.current_file = None
        # Чтение файла — обязанность платформы: редактор не знает правил
        # кодировок и не импортирует core напрямую.
        self._text_reader = text_reader
        # QScintilla не забирает владение Python-объектом лексера,
        # поэтому сильную ссылку нужно держать здесь.
        self._lexer = None
        self._loading = False
        self._editable = False
        self._readonly_content = True
        self._baseline_text = ""
        self._change_baseline_text = ""
        self._change_ranges_hint = None
        self._dirty = False
        self._hint_attach = hint_attach
        self._hints = None
        # Полный текст нельзя гонять по слоям на каждый символ: для
        # system.ltx это десятки мегабайт. Копим изменения и отдаём
        # прикладному слою после паузы.
        self._pending_content = None
        # Поколение правок: позволяет снять dirty после сохранения без
        # копирования всего текста. Любое изменение увеличивает счётчик.
        self._edit_generation = 0
        self._content_timer = QTimer(self)
        self._content_timer.setSingleShot(True)
        self._content_timer.setInterval(250)
        self._content_timer.timeout.connect(self._flush_content)

        self._init_ui()
        self._init_shortcuts()
        self._lexer_scheduler = _LexerScheduler(
            self.editor,
            self._set_lexer,
            self,
            operation=lexer_operation,
            process_executor=process_executor,
        )
        self._lexer_scheduler.status.connect(self.lexer_status.emit)
        if callable(self._hint_attach):
            self._hints = self._hint_attach(
                self.editor,
                target=self._hint_target,
            )

    def _hint_target(self):
        path = Path(self.current_file) if self.current_file else None
        return HintTargetInfo(
            surface=SURFACE_RAW,
            language=_language_for_path(path),
            path=path,
        )

    def _set_hints_enabled(self, enabled):
        if self._hints is not None:
            try:
                self._hints.set_enabled(bool(enabled))
            except Exception:
                pass

    def refresh_hints(self):
        if self._hints is not None:
            try:
                self._hints.refresh()
            except Exception:
                pass

    def refresh_theme(self):
        self._restore_editor_colors()
        if self.current_file:
            self._lexer_scheduler.abort_operation()
            self._set_lexer(create_lexer(self.current_file))
        self.update()

    def _init_ui(self):
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.file_label = QLabel("Файл не открыт")
        # Цвета — из палитры, без hex-литералов в UI-коде.
        self.file_label.setStyleSheet(
            "padding: 4px; background-color: {bg}; color: {fg};".format(
                bg=theme_service().palette.bg_titlebar, fg=theme_service().palette.text
            )
        )
        layout.addWidget(self.file_label)

        self.notice_label = QLabel()
        self.notice_label.setWordWrap(True)
        self.notice_label.setStyleSheet(
            "padding: 6px 8px; background-color: {bg}; color: {fg};".format(
                bg=theme_service().palette.bg_panel, fg=theme_service().palette.syn_comment
            )
        )
        self.notice_label.hide()
        layout.addWidget(self.notice_label)

        self.editor = QsciScintilla()
        self._setup_editor()
        self._change_margin = _ChangedLineMargin(self.editor)
        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.SCN_MODIFIED.connect(self._on_modified)

        self.find_bar = EditorFindBar(self.editor)
        layout.addWidget(self.find_bar)
        layout.addWidget(self.editor, 1)

        self.setLayout(layout)

    def _init_shortcuts(self):
        # Клавиши ограничены редактором и его детьми:
        # срабатывают ТОЛЬКО когда фокус внутри редактора,
        # и не конфликтуют с поиском по дереву.
        QShortcut(
            QKeySequence("Ctrl+F"),
            self,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self.show_find,
        )
        QShortcut(
            QKeySequence("F3"),
            self,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self.find_bar.find_next,
        )
        QShortcut(
            QKeySequence("Shift+F3"),
            self,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self.find_bar.find_prev,
        )
        QShortcut(
            QKeySequence("Ctrl+S"),
            self,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._request_save,
        )

    # -------------------------------------------------- оформление
    def _editor_font(self) -> QFont:
        """Только явный point-based шрифт из палитры.

        НЕ использовать self.editor.font(): шрифт виджета может быть
        переопределён QSS, а пиксельный размер даёт pointSizeF() == -1,
        который Scintilla превращает в микроскопический текст
        (SCI_STYLESETSIZEFRACTIONAL).
        """
        return QFont(theme_service().palette.editor_font_family, theme_service().palette.editor_font_size_pt)

    def _setup_editor(self):
        font = self._editor_font()
        self.editor.setFont(font)

        self.editor.setMarginType(0, QsciScintilla.NumberMargin)
        self.editor.setMarginWidth(0, _LINE_NUMBER_MARGIN)
        self.editor.setMarginsFont(font)
        self.editor.setMarginsBackgroundColor(QColor(theme_service().palette.ed_margin_bg))
        self.editor.setMarginsForegroundColor(QColor(theme_service().palette.ed_margin_fg))

        self.editor.setColor(QColor(theme_service().palette.syn_default))
        self.editor.setPaper(QColor(theme_service().palette.bg_main))

        self.editor.setCaretForegroundColor(QColor(theme_service().palette.ed_caret))
        self.editor.setCaretLineBackgroundColor(QColor(theme_service().palette.ed_caret_line))
        self.editor.setCaretLineVisible(True)

        self.editor.setIndentationWidth(4)
        self.editor.setIndentationsUseTabs(False)
        self.editor.setWrapMode(QsciScintilla.WrapNone)
        # До создания проекта файлы доступны только для чтения.
        self.editor.setReadOnly(True)

    def _set_lexer(self, lexer):
        """Установить лексер, удержав его Python-ссылку.

        QsciScintilla хранит только C++-указатель и не становится
        владельцем Python-обёртки. Без ``self._lexer`` сборщик мусора
        удаляет лексер сразу после выхода из метода, и подсветка пропадает.
        """
        old = self._lexer
        if old is not None and old is not lexer:
            stop = getattr(old, "stop", None)
            if callable(stop):
                stop()

        self._lexer = lexer
        self.editor.setLexer(lexer)
        self.editor.setTabWidth(4)
        # setLexer(None) сбрасывает цвета полей Scintilla на светлые.
        self._restore_editor_colors()

    def _restore_editor_colors(self):
        """Вернуть цвета полей/фона после смены лексера."""
        font = self._editor_font()
        self.editor.setMarginsFont(font)
        self.editor.setMarginsBackgroundColor(QColor(theme_service().palette.ed_margin_bg))
        self.editor.setMarginsForegroundColor(QColor(theme_service().palette.ed_margin_fg))
        self.editor.setColor(QColor(theme_service().palette.syn_default))
        self.editor.setPaper(QColor(theme_service().palette.bg_main))
        self.editor.setCaretForegroundColor(QColor(theme_service().palette.ed_caret))
        self.editor.setCaretLineBackgroundColor(QColor(theme_service().palette.ed_caret_line))
        tracker = getattr(self, "_change_margin", None)
        if tracker is not None:
            tracker.refresh_theme()

    # -------------------------------------------------- публичные действия
    def undo(self):
        self.editor.undo()

    def redo(self):
        self.editor.redo()

    # -------------------------------------------------- содержимое
    def _show_content(self, text, label, source_path=None, readonly=False,
                      syntax=True, notice=None, baseline_text=None,
                      change_ranges=None):
        """Единая точка отображения содержимого в редакторе.

        ``source_path`` задаёт файл, из которого взято содержимое: по нему
        выбирается лексер, и он же становится ``current_file``. И
        ``open_file``, и ``show_text`` делегируют сюда, поэтому оба пути
        получают одинаковую подсветку синтаксиса. ``syntax=False``
        отключает лексер. ``notice`` показывает дисклеймер над файлом,
        не добавляя его в текст и не сдвигая номера строк.
        """
        # Перед заменой содержимого фиксируем несохранённую правку
        # старого файла (в проектный черновик), иначе она потеряется.
        self.flush_pending()
        self._set_hints_enabled(False)

        was_editable = self.is_editable
        text = str(text or "")
        self._loading = True
        self._readonly_content = bool(readonly)

        # Старый лексер может начать разбор нового текста — сначала
        # останавливаем его, затем показываем содержимое без покраски.
        self._lexer_scheduler.stop()

        self.editor.setReadOnly(False)
        self.editor.setText(text)
        self.editor.setReadOnly(
            self._readonly_content or not self._editable
        )

        self._pending_content = None
        self._content_timer.stop()
        self._baseline_text = text
        self._change_baseline_text = (
            text if baseline_text is None else str(baseline_text)
        )
        self._change_ranges_hint = change_ranges
        self._set_dirty(False)

        self.current_file = str(source_path) if source_path is not None else None
        # Показ нового содержимого — тоже смена версии вкладки.
        self._edit_generation += 1
        self.file_label.setText(str(label))
        notice_text = str(notice or "").strip()
        self.notice_label.setText(notice_text)
        self.notice_label.setVisible(bool(notice_text))
        self._loading = False
        tracker = getattr(self, "_change_margin", None)
        if tracker is not None:
            if change_ranges is not None:
                tracker.set_lines(
                    expand_change_ranges(
                        change_ranges,
                        self.editor.lines(),
                    )
                )
            else:
                # Diff считает app/фон; без готовых диапазонов маркеры
                # не угадываются в UI-потоке.
                tracker.clear()

        # Покраска — отдельная отложенная задача. Файл уже доступен
        # для просмотра, прокрутки и редактирования.
        if syntax:
            self._lexer_scheduler.schedule(source_path, text)
        else:
            self._set_lexer(None)

        # Фокус в редактор: без этого внутренняя карта клавиш Scintilla
        # (undo/redo/копирование/поиск) "не работает" для пользователя.
        self.editor.setFocus(Qt.OtherFocusReason)
        self._set_hints_enabled(True)
        if self.is_editable != was_editable:
            self.editable_changed.emit(self.is_editable)

    def open_file(self, file_path, text=None, baseline_text=None,
                  change_ranges=None):
        """Показать файл. Возвращает ``False``, если показать не удалось."""
        path = Path(file_path)

        if text is None:
            if not path.is_file():
                return False
            if self._text_reader is None:
                return False
            text = self._text_reader(path)

        self._show_content(
            text,
            str(path),
            source_path=path,
            readonly=False,
            baseline_text=baseline_text,
            change_ranges=change_ranges,
        )
        return True

    # -------------------------------------------------- проект
    def set_editable(self, editable):
        """Разрешить или запретить редактирование текущего содержимого."""
        was_editable = self.is_editable
        self._editable = bool(editable)
        self.editor.setReadOnly(
            self._readonly_content or not self._editable
        )
        self.refresh_hints()
        if self.is_editable != was_editable:
            self.editable_changed.emit(self.is_editable)

    @property
    def is_editable(self):
        return self._editable and not self._readonly_content

    @property
    def mode(self):
        """Режим содержимого: ``raw`` или ``draft``.

        ``raw`` — файл показан без права записи (нет проекта).
        ``draft`` — правка разрешена и сохраняется в проект, а не в
        оригинал. Режим выводится из состояния редактора и не является
        вторым источником текста.
        """
        if self._editable and not self._readonly_content:
            return "draft"
        return "raw"

    @property
    def is_dirty(self):
        return self._dirty

    @property
    def has_pending(self):
        """Есть ли ещё не отданный прикладному слою текст."""
        return self._pending_content is not None

    @property
    def edit_generation(self):
        """Монотонное поколение правок для дешёвой проверки dirty."""
        return self._edit_generation

    def text(self) -> str:
        return self.editor.text()

    def mark_clean(self, text=None, expected_generation=None):
        """Зафиксировать текст как сохранённый.

        ``expected_generation`` — поколение на момент запуска сохранения.
        Если пользователь успел что-то изменить, вкладка остаётся dirty.
        В этом режиме полный текст не копируется и не сравнивается.
        """
        if expected_generation is not None:
            if int(expected_generation) != self._edit_generation:
                return False
            saved = self.text() if text is None else str(text)
            self._baseline_text = saved
            self._set_dirty(False)
            self._refresh_change_markers(saved)
            return True

        self.flush_pending()
        current = self.text()
        saved = current if text is None else str(text)
        if current != saved:
            return False
        self._baseline_text = saved
        self._set_dirty(False)
        self._refresh_change_markers(current)
        return True

    def flush_pending(self):
        """Немедленно отдать накопленный текст прикладному слою."""
        if not self._flush_content():
            return False
        return True

    def session_state(self):
        """Состояние вкладки для восстановления в новом сеансе."""
        return {
            "label": self.file_label.text(),
            "readonly": bool(self._readonly_content),
            "notice": self.notice_label.text(),
        }

    def _flush_content(self):
        if self._pending_content is None:
            return False
        self._content_timer.stop()
        # Полный текст читаем один раз — после паузы, а не на каждый
        # символ: иначе Scintilla копирует десятки мегабайт на каждый
        # textChanged.
        text = self.text()
        self._pending_content = None
        self.content_changed.emit(text)
        self._set_dirty(text != self._baseline_text)
        self._refresh_change_markers(text)
        return True

    def _set_dirty(self, dirty):
        dirty = bool(dirty)
        if dirty == self._dirty:
            return
        self._dirty = dirty
        self.dirty_changed.emit(dirty)

    def _on_modified(self, position, mod_type, _text, _length,
                     lines_added, _line, *_args):
        _mark_modified_lines(
            getattr(self, "_change_margin", None),
            self.editor,
            self._loading,
            position,
            mod_type,
            lines_added,
        )

    @property
    def change_baseline_text(self):
        return self._change_baseline_text

    @property
    def change_ranges(self):
        return self._change_ranges_hint

    def set_change_baseline(self, text):
        self._change_baseline_text = str(text or "")
        self._refresh_change_markers()

    def set_change_ranges(self, ranges):
        """Применить готовую карту, не копируя весь текст в UI-потоке."""
        self._change_ranges_hint = ranges
        tracker = self._change_margin
        if ranges is None:
            return
        tracker.set_lines(
            expand_change_ranges(
                ranges,
                self.editor.lines(),
            )
        )

    def _refresh_change_markers(self, text=None):
        """Перекрасить маркеры по готовым диапазонам из app.

        Diff в UI-потоке не считается: при отсутствии готовой карты
        остаются инкрементальные отметки правок, а полная карта приходит
        из app после сохранения/загрузки.
        """
        tracker = getattr(self, "_change_margin", None)
        if tracker is None:
            return
        text = self.text() if text is None else str(text)
        if text == self._change_baseline_text:
            tracker.clear()
            return
        if self._change_ranges_hint is not None:
            tracker.set_lines(
                expand_change_ranges(
                    self._change_ranges_hint,
                    self.editor.lines(),
                )
            )

    def _on_text_changed(self):
        if self._loading:
            return
        self._edit_generation += 1
        self._change_ranges_hint = None
        self._pending_content = True
        self._content_timer.start()
        # Сравнение всего 40-МБ текста на каждый символ недопустимо.
        # Точный статус пересчитается один раз при сбросе debounce.
        self._set_dirty(True)
        if self._lexer is not None:
            # Правка во время базового прохода: проход прервётся по
            # смене длины, поэтому операция не должна висеть «выполняется».
            self._lexer_scheduler.abort_operation()
            _restyle_line_at_caret(self.editor)

    def _request_save(self):
        if self.is_editable:
            if self._pending_content is not None:
                self.flush_pending()
            self.save_requested.emit()

    def goto_line(self, line_number):
        """Перейти к указанной строке (1-based)."""
        if line_number < 1:
            return

        line_index = line_number - 1
        self.editor.setCursorPosition(line_index, 0)
        self.editor.ensureLineVisible(line_index)
        self.editor.setFocus(Qt.OtherFocusReason)

    def show_text(self, text, label, readonly=True, source_path=None,
                  line_number=None, syntax=True, notice=None,
                  baseline_text=None, change_ranges=None):
        path = Path(source_path) if source_path is not None else None
        self._show_content(
            text,
            label,
            source_path=path,
            readonly=readonly,
            syntax=syntax,
            notice=notice,
            baseline_text=baseline_text,
            change_ranges=change_ranges,
        )
        if line_number is not None:
            self.goto_line(int(line_number))


ORIGINAL_MARKER = "__ORIGINAL__"   # маркер из core/resolver_adapter.py


class SourceListModel(QAbstractListModel):
    """Ленивая модель панели источников.

    Держит ТОЛЬКО список владельцев строк. Никаких объектов на строку:
    Qt запрашивает data()/flags() только для видимых строк.
    """

    ORIGINAL_LABEL = "оригинал"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._sources = []

    def set_sources(self, sources):
        self.beginResetModel()
        self._sources = list(sources)
        self.endResetModel()

    def replace_source(self, row, source):
        if not 0 <= row < len(self._sources):
            return False
        self._sources[row] = source
        index = self.index(row, 0)
        self.dataChanged.emit(index, index)
        return True

    def insert_source(self, row, source):
        row = max(0, min(int(row), len(self._sources)))
        self.beginInsertRows(QModelIndex(), row, row)
        self._sources.insert(row, source)
        self.endInsertRows()
        return True

    def remove_source(self, row):
        if not 0 <= row < len(self._sources):
            return False
        self.beginRemoveRows(QModelIndex(), row, row)
        del self._sources[row]
        self.endRemoveRows()
        return True

    def source_at(self, row):
        if 0 <= row < len(self._sources):
            return self._sources[row]
        return None

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self._sources)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        src = self._sources[index.row()]

        kind = getattr(src, "kind", None)
        if kind is not None:
            if kind == "original":
                pretty = self.ORIGINAL_LABEL
            else:
                pretty = getattr(src, "display", "") or ""
        elif isinstance(src, tuple):
            pretty = src[0]
        else:
            pretty = src

        if role == Qt.DisplayRole:
            if pretty is None:
                return ""
            if pretty == ORIGINAL_MARKER:
                return self.ORIGINAL_LABEL
            return pretty
        if role == Qt.ToolTipRole:
            if kind is not None:
                if kind in ("file", "patch"):
                    return "Двойной клик — открыть файл-источник"
                return None
            if not isinstance(src, tuple):
                return None
            return "Двойной клик — открыть файл-источник"
        return None

    def flags(self, index):
        base = super().flags(index)
        if not index.isValid():
            return Qt.NoItemFlags

        src = self._sources[index.row()]
        kind = getattr(src, "kind", None)
        if kind is not None:
            if kind in ("file", "patch") and getattr(src, "path", None):
                return base
            return base & ~Qt.ItemIsEnabled

        if not isinstance(src, tuple):
            return base & ~Qt.ItemIsEnabled
        return base


class SourceListView(QListView):
    """Панель источников поверх SourceListModel."""

    lineActivated = pyqtSignal(int)        # одиночный клик (row)
    lineDoubleActivated = pyqtSignal(int)  # двойной клик (row)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._model = SourceListModel(self)
        self.setModel(self._model)

        self.setUniformItemSizes(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setViewportMargins(0, 0, 0, 0)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSelectionMode(QAbstractItemView.SingleSelection)

        self.clicked.connect(lambda idx: self.lineActivated.emit(idx.row()))
        self.doubleClicked.connect(lambda idx: self.lineDoubleActivated.emit(idx.row()))

    # -------------------------------------------------- данные
    def set_sources(self, sources):
        self._model.set_sources(sources)

    def replace_source(self, row, source):
        return self._model.replace_source(row, source)

    def insert_source(self, row, source):
        return self._model.insert_source(row, source)

    def remove_source(self, row):
        return self._model.remove_source(row)

    def source_at(self, row):
        return self._model.source_at(row)

    # -------------------------------------------------- синхронизация
    def scroll_to_line(self, row):
        idx = self._model.index(row, 0)
        if idx.isValid():
            self.scrollTo(idx, QAbstractItemView.PositionAtTop)

    def first_visible_row(self):
        idx = self.indexAt(QPoint(0, 0))
        return idx.row() if idx.isValid() else -1

    def select_line(self, row):
        idx = self._model.index(row, 0)
        if idx.isValid():
            self.setCurrentIndex(idx)

class SourceItemDelegate(QStyledItemDelegate):
    """Держит высоту строки списка источников равной высоте строки редактора."""

    def __init__(self, line_height, parent=None):
        super().__init__(parent)
        self._line_height = int(line_height)

    def set_line_height(self, line_height):
        self._line_height = int(line_height)

    def sizeHint(self, option, index):
        hint = super().sizeHint(option, index)
        hint.setHeight(self._line_height)
        return hint

class ResolvedView(QWidget, _FindBarHost):
    """Резолв-вид: QScintilla слева + панель источников справа + поиск."""

    ORIGINAL = "__ORIGINAL__"
    ORIGINAL_LABEL = "оригинал"

    source_activated = pyqtSignal(object, str)  # (path, search_text)
    source_raw_activated = pyqtSignal(object, str)  # сырой файл (XML/script)
    diagnostic = pyqtSignal(str)
    content_changed = pyqtSignal(str)
    section_card_requested = pyqtSignal(str)
    save_requested = pyqtSignal()
    dirty_changed = pyqtSignal(bool)
    editable_changed = pyqtSignal(bool)
    lexer_status = pyqtSignal(str)

    def __init__(self, parent=None, hint_attach=None, lexer_operation=None,
                 process_executor=None, section_actions_provider=None,
                 text_edit_handler=None):
        super().__init__(parent)
        self._section_actions_provider = section_actions_provider
        self._text_edit_handler = text_edit_handler
        self._root_path = None
        self._line_sources = []
        self._lexer = None
        self._syncing = False
        self._source_visible = True
        self._loading = False
        self._editable = False
        self._editing_supported = True
        self._baseline_text = ""
        self._change_baseline_text = ""
        self._change_ranges_hint = None
        self._dirty = False
        self._document = None
        self._hint_attach = hint_attach
        self._hints = None
        # Синхронизация полного resolved-текста с документом — после
        # паузы ввода. Иначе каждый символ копирует и нормализует 40 МБ.
        self._pending_text = None
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(250)
        self._sync_timer.timeout.connect(self._flush_document)
        self._init_ui()
        self._init_shortcuts()
        self._lexer_scheduler = _LexerScheduler(
            self.editor,
            self._set_lexer,
            self,
            operation=lexer_operation,
            process_executor=process_executor,
        )
        self._lexer_scheduler.status.connect(self.lexer_status.emit)
        if callable(self._hint_attach):
            self._hints = self._hint_attach(
                self.editor,
                target=self._hint_target,
            )

    def _hint_target(self):
        document = self._document
        is_xml = bool(document is not None and document.is_xml)
        path = Path(self._root_path) if self._root_path else None
        return HintTargetInfo(
            surface=SURFACE_RESOLVED,
            language=LANGUAGE_XML if is_xml else LANGUAGE_LTX,
            path=path,
            tab_id=str(getattr(document, "tab_id", "") or ""),
        )

    def _set_hints_enabled(self, enabled):
        if self._hints is not None:
            try:
                self._hints.set_enabled(bool(enabled))
            except Exception:
                pass

    def refresh_hints(self):
        if self._hints is not None:
            try:
                self._hints.refresh()
            except Exception:
                pass

    def refresh_theme(self):
        self._restore_editor_colors()
        self._lexer_scheduler.abort_operation()
        self._set_lexer(create_lexer(self.root_path))
        self.file_label.setStyleSheet(
            "padding: 4px; background-color: {bg}; color: {fg};".format(
                bg=theme_service().palette.bg_titlebar, fg=theme_service().palette.text
            )
        )
        self.notice_label.setStyleSheet(
            "padding: 6px 8px; background-color: {bg}; color: {fg};".format(
                bg=theme_service().palette.bg_panel,
                fg=theme_service().palette.syn_comment,
            )
        )
        self.source_header.setStyleSheet(
            "padding: 4px; background-color: {bg}; color: {fg};".format(
                bg=theme_service().palette.bg_titlebar, fg=theme_service().palette.text
            )
        )
        self.update()

    # -------------------------------------------------- UI
    def _init_ui(self):
        main_layout = QVBoxLayout()
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # --- верхняя полоса: заголовок файла + заголовок панели источников ---
        top_bar = QWidget()
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(0)

        self.file_label = QLabel("Резолв не загружен")
        self.file_label.setStyleSheet(
            "padding: 4px; background-color: {bg}; color: {fg};".format(
                bg=theme_service().palette.bg_titlebar, fg=theme_service().palette.text
            )
        )
        top_layout.addWidget(self.file_label, 1)

        self.notice_label = QLabel()
        self.notice_label.setWordWrap(True)
        self.notice_label.setStyleSheet(
            "padding: 6px 8px; background-color: {bg}; color: {fg};".format(
                bg=theme_service().palette.bg_panel,
                fg=theme_service().palette.syn_comment,
            )
        )
        self.notice_label.hide()

        # Заголовок панели источников сидит в ТОЙ ЖЕ полосе, что и
        # file_label, поэтому список начинается строго с первой строки
        # редактора и пиксельной рассинхронизации по вертикали нет.
        self.source_header = QLabel("Источник")
        self.source_header.setAlignment(Qt.AlignCenter)
        self.source_header.setStyleSheet(
            "padding: 4px; background-color: {bg}; color: {fg};".format(
                bg=theme_service().palette.bg_titlebar, fg=theme_service().palette.text
            )
        )
        top_layout.addWidget(self.source_header, 0)

        main_layout.addWidget(top_bar)
        main_layout.addWidget(self.notice_label)

        # --- содержимое: редактор слева, панель источников справа ---
        self.splitter = QSplitter(Qt.Horizontal)

        self.editor = QsciScintilla()
        self._setup_editor()
        self._change_margin = _ChangedLineMargin(self.editor)
        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.SCN_MODIFIED.connect(self._on_modified)
        self.editor.setContextMenuPolicy(Qt.CustomContextMenu)
        self.editor.customContextMenuRequested.connect(
            self._on_editor_context_menu
        )

        self.source_list = SourceListView()
        self.source_list.lineActivated.connect(self._on_source_activated)
        self.source_list.lineDoubleActivated.connect(self._on_source_double_clicked)
        self.source_list.setMinimumWidth(180)
        self.source_list.setMaximumWidth(600)

        # Шрифт и высота строки списка — 1:1 с редактором.
        font = QFont(theme_service().palette.editor_font_family, theme_service().palette.editor_font_size_pt)
        self.source_list.setFont(font)
        line_height = self.editor.SendScintilla(QsciScintilla.SCI_TEXTHEIGHT, 0)
        self._source_delegate = SourceItemDelegate(line_height)
        self.source_list.setItemDelegate(self._source_delegate)

        self.splitter.addWidget(self.editor)
        self.splitter.addWidget(self.source_list)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([900, 300])
        self.splitter.splitterMoved.connect(self._sync_header_width)

        main_layout.addWidget(self.splitter, 1)

        # --- поиск внутри файла ---
        self.find_bar = EditorFindBar(self.editor)
        main_layout.addWidget(self.find_bar)

        self.setLayout(main_layout)

        # --- синхронизация: скролл и курсор ---
        self.editor.verticalScrollBar().valueChanged.connect(self._on_editor_scroll)
        self.source_list.verticalScrollBar().valueChanged.connect(self._on_source_scroll)
        self.editor.cursorPositionChanged.connect(self._on_editor_cursor_changed)

    def _init_shortcuts(self):
        QShortcut(
            QKeySequence("Ctrl+F"),
            self,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self.show_find,
        )
        QShortcut(
            QKeySequence("F3"),
            self,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self.find_bar.find_next,
        )
        QShortcut(
            QKeySequence("Shift+F3"),
            self,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self.find_bar.find_prev,
        )
        QShortcut(
            QKeySequence("Ctrl+S"),
            self,
            context=Qt.WidgetWithChildrenShortcut,
            activated=self._request_save,
        )

    def _setup_editor(self):
        font = QFont(theme_service().palette.editor_font_family, theme_service().palette.editor_font_size_pt)
        self.editor.setFont(font)

        self.editor.setMarginType(0, QsciScintilla.NumberMargin)
        self.editor.setMarginWidth(0, _LINE_NUMBER_MARGIN)
        self.editor.setMarginsFont(font)
        self.editor.setMarginsBackgroundColor(QColor(theme_service().palette.ed_margin_bg))
        self.editor.setMarginsForegroundColor(QColor(theme_service().palette.ed_margin_fg))

        self.editor.setColor(QColor(theme_service().palette.syn_default))
        self.editor.setPaper(QColor(theme_service().palette.bg_main))

        self.editor.setCaretForegroundColor(QColor(theme_service().palette.ed_caret))
        self.editor.setCaretLineBackgroundColor(QColor(theme_service().palette.ed_caret_line))
        self.editor.setCaretLineVisible(True)

        self.editor.setIndentationWidth(4)
        self.editor.setIndentationsUseTabs(False)
        self.editor.setWrapMode(QsciScintilla.WrapNone)
        self.editor.setReadOnly(True)

        self._apply_lexer(None)

    def _set_lexer(self, lexer):
        """Установить лексер, удержав Python-ссылку и остановив старый."""
        old = self._lexer
        if old is not None and old is not lexer:
            stop = getattr(old, "stop", None)
            if callable(stop):
                stop()

        self._lexer = lexer
        self.editor.setLexer(lexer)
        self._restore_editor_colors()

    def _restore_editor_colors(self):
        font = QFont(theme_service().palette.editor_font_family, theme_service().palette.editor_font_size_pt)
        self.editor.setMarginsFont(font)
        self.editor.setMarginsBackgroundColor(QColor(theme_service().palette.ed_margin_bg))
        self.editor.setMarginsForegroundColor(QColor(theme_service().palette.ed_margin_fg))
        self.editor.setColor(QColor(theme_service().palette.syn_default))
        self.editor.setPaper(QColor(theme_service().palette.bg_main))
        self.editor.setCaretForegroundColor(QColor(theme_service().palette.ed_caret))
        self.editor.setCaretLineBackgroundColor(QColor(theme_service().palette.ed_caret_line))
        tracker = getattr(self, "_change_margin", None)
        if tracker is not None:
            tracker.refresh_theme()

    def _apply_lexer(self, path):
        """Совместимость: применить лексер сразу (без отложенного запуска)."""
        self._set_lexer(create_lexer(path))

    # -------------------------------------------------- документ
    @property
    def document(self):
        return self._document

    def bind_document(self, document):
        """Привязать живой документ: правки идут в него, а не в копию."""
        self.flush_pending()
        self._document = document
        if document is not None:
            document.bind_view(self)
            self._line_sources = list(document.line_sources)
            self.source_list.set_sources(self._line_sources)
            self.set_dirty_state(document.is_dirty)
            self._refresh_change_markers()

    def unbind_document(self, document=None):
        if document is None or self._document is document:
            self.flush_pending()
            if self._document is not None:
                self._document.unbind_view(self)
            self._document = None

    def cursor_line(self):
        """Номер строки курсора (1-based)."""
        try:
            return self.editor.getCursorPosition()[0] + 1
        except Exception:
            return 1

    def section_at_cursor(self):
        if self._document is None:
            return None
        return self._document.section_at_line(self.cursor_line())

    def editor_section_context(self):
        """Общий контекст секции под курсором для модульных действий."""
        if self._document is None:
            return None
        tab_id = str(getattr(self._document, "tab_id", "") or "")
        if not tab_id:
            return None
        document_format = str(
            getattr(self._document, "document_format", "") or ""
        )
        if not document_format:
            document_format = "xml" if self._document.is_xml else "ltx"
        return EditorSectionActionContext(
            tab_id=tab_id,
            section=self.section_at_cursor() or "",
            line_number=self.cursor_line(),
            document_format=document_format,
        )

    # -------------------------------------------------- публичные API
    @property
    def root_path(self):
        return self._root_path

    @property
    def line_sources(self):
        if self._document is not None:
            return tuple(self._document.line_sources)
        return tuple(self._line_sources)

    @property
    def baseline_text(self):
        if self._document is not None:
            return self._document.saved_text
        return self._baseline_text

    @property
    def is_dirty(self):
        if self._pending_text is not None:
            return True
        if self._document is not None:
            return self._document.is_dirty
        return self._dirty

    @property
    def mode(self):
        """Режим итогового текста: ``resolved``."""
        return "resolved"

    def text(self):
        return self.editor.text()

    def _update_readonly_notice(self):
        """Показать режим только для чтения и его причину."""
        if self._editable:
            text = ""
        elif not self._editing_supported:
            text = (
                "Только чтение: вкладка не привязана к активному проекту. "
                "Файл вне проекта правке недоступен."
            )
        else:
            text = (
                "Только чтение: создайте или откройте проект, "
                "чтобы редактировать файл."
            )
        self.notice_label.setText(text)
        self.notice_label.setVisible(bool(text))

    @property
    def is_editable(self):
        return self._editable

    def set_editing_supported(self, supported):
        """Разрешить или запретить правку этого вида в принципе."""
        was_editable = self.is_editable
        self._editing_supported = bool(supported)
        if not self._editing_supported:
            self._editable = False
            self.editor.setReadOnly(True)
        self._update_readonly_notice()
        if self.is_editable != was_editable:
            self.editable_changed.emit(self.is_editable)

    def set_editable(self, editable):
        was_editable = self.is_editable
        self._editable = bool(editable) and self._editing_supported
        self.editor.setReadOnly(not self._editable)
        self._update_readonly_notice()
        self.refresh_hints()
        if self.is_editable != was_editable:
            self.editable_changed.emit(self.is_editable)

    def set_change_ranges(self, ranges):
        """Применить готовую карту, не копируя весь текст в UI-потоке."""
        self._change_ranges_hint = ranges
        tracker = self._change_margin
        if ranges is None:
            return
        tracker.set_lines(
            expand_change_ranges(
                ranges,
                self.editor.lines(),
            )
        )

    def mark_clean(self, text=None):
        self.flush_pending()
        current = self.text()
        saved = current if text is None else str(text)
        # Устаревший сохранённый текст не должен сдвигать baseline:
        # вкладка остаётся dirty, пока сохранён актуальный текст.
        if saved != current:
            return False
        if self._document is not None:
            if saved != self._document.current_text:
                return False
            self._document.mark_saved(saved)
            self._set_dirty(self._document.is_dirty)
            self._refresh_change_markers(saved)
            return not self._document.is_dirty
        self._baseline_text = saved
        self._set_dirty(current != self._baseline_text)
        self._refresh_change_markers(saved)
        return not self.is_dirty

    def set_dirty_state(self, dirty):
        """Установить признак изменений без пересчёта всего текста."""
        if self._pending_text is not None:
            # Текущее состояние вкладки ещё не перенесено в документ.
            return
        if self._document is not None:
            dirty = self._document.is_dirty
        self._set_dirty(bool(dirty))

    def undo(self):
        self.flush_pending()
        self.editor.undo()

    def redo(self):
        self.flush_pending()
        self.editor.redo()

    def flush_pending(self):
        """Перенести накопленный текст в документ немедленно."""
        return self._flush_document()

    def _flush_document(self):
        if self._pending_text is None:
            return False
        self._sync_timer.stop()
        # Полный текст читаем один раз после паузы, а не на каждый
        # textChanged.
        text = self.text()
        self._pending_text = None

        if self._document is not None:
            current = self._document.current_text
            if (
                current
                and len(text) == len(current) * 2
                and text == current + current
            ):
                # Не даём «двойному» тексту попасть в документ и проект.
                self.diagnostic.emit(
                    "Обнаружено дублирование resolved-текста; "
                    "вкладка восстановлена из документа"
                )
                self._loading = True
                self._lexer_scheduler.abort_operation()
                try:
                    self.editor.setText(current)
                    self._line_sources = list(
                        self._document.line_sources
                    )
                    self.source_list.set_sources(self._line_sources)
                finally:
                    self._loading = False
                self._set_dirty(self._document.is_dirty)
                return False

            self.content_changed.emit(text)
            handler = self._text_edit_handler
            if callable(handler):
                if not handler(text):
                    self._pending_text = True
                    return False
                self._refresh_change_markers(text)
                return True
            self.diagnostic.emit(
                "Resolved-вкладка не привязана к платформе: "
                "правка текста не применена"
            )
            self._pending_text = True
            return False
        else:
            self.content_changed.emit(text)
            self._set_dirty(text != self._baseline_text)
        self._refresh_change_markers(text)
        return True

    def _on_editor_context_menu(self, position):
        menu = QMenu(self.editor)
        undo_action = menu.addAction("Отменить")
        redo_action = menu.addAction("Повторить")
        undo_action.setEnabled(self.editor.isUndoAvailable())
        redo_action.setEnabled(self.editor.isRedoAvailable())
        menu.addSeparator()

        cut_action = menu.addAction("Вырезать")
        copy_action = menu.addAction("Копировать")
        paste_action = menu.addAction("Вставить")
        select_action = menu.addAction("Выделить всё")
        has_selection = self.editor.hasSelectedText()
        cut_action.setEnabled(has_selection)
        copy_action.setEnabled(has_selection)
        paste_action.setEnabled(self._editable)
        menu.addSeparator()

        section = self.section_at_cursor()
        is_xml = bool(self._document is not None and self._document.is_xml)
        module_action_items = []
        context = self.editor_section_context()
        provider = self._section_actions_provider
        if context is not None and provider is not None:
            try:
                registered_actions = tuple(provider(context) or ())
            except Exception:
                registered_actions = ()
            for label, callback in registered_actions:
                module_action = menu.addAction(str(label))
                module_action.setEnabled(section is not None)
                module_action_items.append((module_action, callback))
        section_action = menu.addAction("Открыть карточку секции")
        section_action.setEnabled(section is not None and not is_xml)

        chosen = menu.exec_(self.editor.mapToGlobal(position))
        if chosen is undo_action:
            self.undo()
        elif chosen is redo_action:
            self.redo()
        elif chosen is cut_action:
            self.editor.cut()
        elif chosen is copy_action:
            self.editor.copy()
        elif chosen is paste_action:
            self.editor.paste()
        elif chosen is select_action:
            self.editor.selectAll()
        elif chosen is section_action:
            self.section_card_requested.emit(section)
        else:
            for action, callback in module_action_items:
                if chosen is action:
                    callback()
                    break

    def _mark_edited_line(self, action, line_number):
        tracker = getattr(self, "_change_margin", None)
        if tracker is None:
            return
        if action == "insert":
            line = max(0, int(line_number))
        else:
            line = int(line_number) - 1
        tracker.mark_line(line)

    @staticmethod
    def _editor_line_content_length(editor, line):
        raw = editor.text(line)
        length = editor.lineLength(line)
        if raw.endswith("\r\n"):
            return max(0, length - 2)
        if raw.endswith("\n") or raw.endswith("\r"):
            return max(0, length - 1)
        return max(0, length)

    def _apply_editor_line_operation(self, action, line_number, text=""):
        editor = self.editor
        line_number = int(line_number)
        line_count = editor.lines()
        content_length = lambda line: self._editor_line_content_length(
            editor,
            line,
        )
        if action == "replace":
            line = line_number - 1
            if line < 0 or line >= line_count:
                return False
            editor.setSelection(
                line, 0, line, content_length(line)
            )
            editor.replaceSelectedText(str(text))
            return True
        if action == "insert":
            if line_number < 0 or line_number > line_count:
                return False
            if line_number == 0:
                editor.setCursorPosition(0, 0)
                editor.insert(str(text) + "\n")
            else:
                line = line_number - 1
                editor.setCursorPosition(
                    line,
                    content_length(line),
                )
                editor.insert("\n" + str(text))
            return True
        if action == "delete":
            line = line_number - 1
            if line < 0 or line >= line_count:
                return False
            if line + 1 < line_count:
                editor.setSelection(line, 0, line + 1, 0)
            elif line > 0:
                editor.setSelection(
                    line - 1,
                    content_length(line - 1),
                    line,
                    content_length(line),
                )
            else:
                editor.setSelection(
                    0, 0, 0, content_length(0)
                )
            editor.removeSelectedText()
            return True
        return False

    @staticmethod
    def _validate_batch_line_ops(line_count, operations):
        count = int(line_count)
        for operation in operations:
            action, line_number, _body = operation
            line_number = int(line_number)
            if action == "replace":
                if line_number < 1 or line_number > count:
                    return False
            elif action == "insert":
                if line_number < 0 or line_number > count:
                    return False
                count += 1
            elif action == "delete":
                if line_number < 1 or line_number > count:
                    return False
                count -= 1
            else:
                return False
        return True

    def apply_line_edit(self, action, line_number, text=""):
        """Точечная правка строки без замены всего текста.

        Используется карточкой предмета: system.ltx может быть очень
        большим, и полный ``setText`` на каждую правку недопустим.
        """
        editor = self.editor
        try:
            line_number = int(line_number)
        except (TypeError, ValueError):
            return False

        # Документ уже содержит каноническое состояние этой правки;
        # отложенный полный текст относится к предыдущей версии.
        self._pending_text = None
        self._sync_timer.stop()
        self._change_ranges_hint = None

        line_count = editor.lines()
        old_loading = self._loading
        old_readonly = editor.isReadOnly()
        self._loading = True
        editor.setReadOnly(False)

        try:
            if not self._apply_editor_line_operation(
                action,
                line_number,
                text,
            ):
                return False

            # Правка выполнена программно (карточка/история), поэтому
            # textChanged подавлен флагом _loading: перекрашиваем
            # затронутую строку явно.
            if self._lexer is not None:
                self._lexer_scheduler.abort_operation()
                _restyle_line_at_caret(editor)
            self._mark_edited_line(action, line_number)

            if self._document is not None:
                # Канонический line_sources уже обновлён документом
                # до вызова view.apply_line_edit. Обновляем панель
                # источников точечно: полный reset модели на сотнях
                # тысяч строк заметно блокирует UI.
                sources = self._document.line_sources
                expected = len(sources)
                if action == "insert":
                    expected -= 1
                elif action == "delete":
                    expected += 1
                model = self.source_list.model()
                rows = model.rowCount() if model is not None else -1

                updated = False
                if rows == expected:
                    if action == "replace":
                        index = line_number - 1
                        if 0 <= index < len(sources):
                            updated = self.source_list.replace_source(
                                index,
                                sources[index],
                            )
                    elif action == "insert":
                        index = min(max(line_number, 0), len(sources) - 1)
                        if 0 <= index < len(sources):
                            updated = self.source_list.insert_source(
                                index,
                                sources[index],
                            )
                    elif action == "delete":
                        updated = self.source_list.remove_source(
                            line_number - 1
                        )

                if not updated:
                    self.source_list.set_sources(list(sources))
                self._refresh_change_markers()
                return True

            sources = list(self._line_sources)
            while len(sources) < line_count:
                sources.append(None)

            if action == "insert":
                index = min(max(line_number, 0), len(sources))
                sources.insert(index, None)
            elif action == "delete":
                index = line_number - 1
                if 0 <= index < len(sources):
                    del sources[index]

            self._line_sources = sources
            self.source_list.set_sources(sources)
            self._refresh_change_markers()
            return True
        finally:
            editor.setReadOnly(old_readonly)
            self._loading = old_loading

    def apply_batch_line_edits(self, operations):
        """Применить последовательность правок строк одной undo-группой.

        Документ уже содержит каноническое итоговое состояние пакета;
        представление применяет ``operations`` внутри одной операции
        Scintilla, чтобы undo/redo отменяли весь пакет одним шагом.
        """
        operations = [tuple(item) for item in (operations or ())]
        if not operations:
            return True
        editor = self.editor
        if not self._validate_batch_line_ops(editor.lines(), operations):
            return False

        self._pending_text = None
        self._sync_timer.stop()
        self._change_ranges_hint = None

        old_loading = self._loading
        old_readonly = editor.isReadOnly()
        self._loading = True
        editor.setReadOnly(False)
        sources = (
            list(self._document.line_sources)
            if self._document is not None
            else list(self._line_sources)
        )
        model_ok = True
        try:
            editor.beginUndoAction()
            try:
                for action, line_number, body in operations:
                    line_number = int(line_number)
                    if not self._apply_editor_line_operation(
                        action,
                        line_number,
                        body,
                    ):
                        return False
                    self._mark_edited_line(action, line_number)
                    if action == "insert":
                        index = min(
                            max(line_number, 0),
                            max(len(sources) - 1, 0),
                        )
                        if model_ok:
                            model_ok = bool(
                                self.source_list.insert_source(index, None)
                            )
                    elif action == "delete":
                        if model_ok:
                            model_ok = bool(
                                self.source_list.remove_source(
                                    line_number - 1
                                )
                            )
                if self._lexer is not None:
                    self._lexer_scheduler.abort_operation()
                    _restyle_line_at_caret(editor)
            finally:
                editor.endUndoAction()
        finally:
            editor.setReadOnly(old_readonly)
            self._loading = old_loading

        model = self.source_list.model()
        if (
            not model_ok
            or model is None
            or model.rowCount() != len(sources)
        ):
            self.source_list.set_sources(sources)
        self._line_sources = sources
        self._refresh_change_markers()
        return True

    def _set_dirty(self, dirty):
        dirty = bool(dirty)
        if dirty == self._dirty:
            return
        self._dirty = dirty
        self.dirty_changed.emit(dirty)

    def _on_modified(self, position, mod_type, _text, _length,
                     lines_added, _line, *_args):
        _mark_modified_lines(
            getattr(self, "_change_margin", None),
            self.editor,
            self._loading,
            position,
            mod_type,
            lines_added,
        )

    @property
    def change_baseline_text(self):
        if self._document is not None:
            return self._document.original_text
        return self._change_baseline_text

    def _refresh_change_markers(self, text=None):
        """Перекрасить маркеры по готовым диапазонам из app.

        Diff в UI-потоке не считается: при отсутствии готовой карты
        остаются инкрементальные отметки правок, а полная карта приходит
        из app после сохранения/загрузки.
        """
        tracker = getattr(self, "_change_margin", None)
        if tracker is None:
            return
        if self._change_ranges_hint is None and self._document is not None:
            # Не копируем 40 МБ текста из Scintilla ради проверки: живой
            # документ уже знает, остались ли изменения. Инкрементальную
            # отметку строки поставил apply_line_edit.
            if not self._document.has_changes:
                tracker.clear()
            return
        text = self.text() if text is None else str(text)
        if text == self.change_baseline_text:
            tracker.clear()
            return
        if self._change_ranges_hint is not None:
            tracker.set_lines(
                expand_change_ranges(
                    self._change_ranges_hint,
                    self.editor.lines(),
                )
            )

    def _on_text_changed(self):
        if self._loading:
            return
        self._change_ranges_hint = None
        self._pending_text = True
        self._sync_timer.start()
        self._set_dirty(True)
        if self._lexer is not None:
            self._lexer_scheduler.abort_operation()
            _restyle_line_at_caret(self.editor)

    def _request_save(self):
        if self._editable:
            self.flush_pending()
            self.save_requested.emit()

    def set_sources_visible(self, visible):
        self._source_visible = bool(visible)
        self.source_header.setVisible(self._source_visible)
        self.source_list.setVisible(self._source_visible)
        if not self._source_visible:
            self.splitter.setSizes([1, 0])

    def refresh_resolved_view(self, text, line_sources, root_path,
                              change_ranges=None, sources_visible=None,
                              dirty=None):
        """Обновить содержимое, сохранив насечки, источники, dirty и viewport.

        Единственный вход обновления resolved-вкладки для открытия,
        синхронизации и перезагрузки проекта. ``change_ranges=None``
        сохраняет уже показанную карту изменённых строк (а если её нет —
        текущие насечки), ``sources_visible=None`` — видимость панели
        источников, ``dirty=None`` — текущее состояние несохранённых
        правок.
        """
        widget = self.editor
        first_line = 0
        cursor = (0, 0)
        try:
            first_line = widget.firstVisibleLine()
            cursor = widget.getCursorPosition()
        except Exception:
            pass

        preserved_dirty = self.is_dirty if dirty is None else bool(dirty)
        if sources_visible is None:
            sources_visible = self._source_visible
        if change_ranges is None:
            change_ranges = self._change_ranges_hint
        preserved_lines = ()
        if change_ranges is None:
            preserved_lines = tuple(sorted(self._change_margin._lines))

        self.set_content(
            text,
            line_sources,
            root_path,
            sources_visible=bool(sources_visible),
            change_ranges=change_ranges,
        )
        if change_ranges is None and preserved_lines:
            self._change_margin.mark_lines(preserved_lines)
        self.set_dirty_state(preserved_dirty)
        try:
            widget.setFirstVisibleLine(first_line)
            widget.setCursorPosition(cursor[0], cursor[1])
        except Exception:
            pass

    def set_content(self, text, line_sources, root_path, sources_visible=True,
                    original_text=None, change_ranges=None):
        self.flush_pending()
        self._set_hints_enabled(False)
        self._pending_text = None
        self._sync_timer.stop()
        self._root_path = str(root_path)
        self._line_sources = list(line_sources)

        self.set_sources_visible(sources_visible)

        text = str(text or "")
        if original_text is not None:
            self._change_baseline_text = str(original_text)
        elif self._document is not None:
            self._change_baseline_text = self._document.original_text
        else:
            self._change_baseline_text = text
        self._change_ranges_hint = change_ranges
        self._loading = True
        self._lexer_scheduler.stop()
        self.editor.setReadOnly(False)
        self.editor.setText(text)
        self.editor.setReadOnly(not self._editable)
        self._baseline_text = text
        self._set_dirty(False)
        self._loading = False
        if change_ranges is not None:
            self._change_margin.set_lines(
                expand_change_ranges(change_ranges, self.editor.lines())
            )
        else:
            # Diff считает app/фон; без готовых диапазонов не угадываем.
            self._change_margin.clear()

        # beginResetModel/endResetModel внутри set_sources полностью
        # заменяют данные панели; clear() не нужен (и у QListView его нет).
        self.source_list.set_sources(self._line_sources)

        rel = str(root_path)
        self.file_label.setText("[Res]%s" % rel)
        self.editor.setCursorPosition(0, 0)

        # Покраска запускается после отображения текста.
        self._lexer_scheduler.schedule(root_path, text)
        self._set_hints_enabled(True)

    def goto_line(self, line_number):
        """Перейти к строке (1-based) в XML-резолв-вью."""
        if line_number < 1:
            return
        line_index = line_number - 1
        self.editor.setCursorPosition(line_index, 0)
        self.editor.ensureLineVisible(line_index)
        self.editor.setFocus(Qt.OtherFocusReason)

    # -------------------------------------------------- синхронизация
    def _on_editor_scroll(self, _value):
        if self._syncing:
            return
        self._syncing = True
        try:
            self.source_list.scroll_to_line(self.editor.firstVisibleLine())
        finally:
            self._syncing = False

    def _on_source_scroll(self, _value):
        if self._syncing:
            return
        self._syncing = True
        try:
            row = self.source_list.first_visible_row()
            if row >= 0:
                self.editor.setFirstVisibleLine(row)
        finally:
            self._syncing = False

    def _on_editor_cursor_changed(self, line, _index):
        if self._syncing:
            return
        self._syncing = True
        try:
            self.source_list.select_line(line)
        finally:
            self._syncing = False

    def _on_source_activated(self, row):
        if 0 <= row < self.editor.lines():
            self.editor.setCursorPosition(row, 0)
            self.editor.ensureLineVisible(row)
            self.editor.setFocus(Qt.OtherFocusReason)

    def _on_source_double_clicked(self, row):
        src = self.source_list.source_at(row)
        kind = getattr(src, "kind", None)

        if kind is not None:
            pretty = "оригинал" if kind == "original" else (
                getattr(src, "display", "") or ""
            )
            full_path = getattr(src, "path", None)
            if kind not in ("file", "patch") or full_path is None:
                self.diagnostic.emit(
                    "Строка %d (%s): открывать нечего."
                    % (row + 1, pretty)
                )
                return

            if not (0 <= row < self.editor.lines()):
                self.diagnostic.emit(
                    "Строка %d: вне границ редактора (всего строк: %d)."
                    % (row + 1, self.editor.lines())
                )
                return

            line_text = self.editor.text(row).rstrip("\r\n")
            if getattr(src, "open_raw", False):
                self.source_raw_activated.emit(full_path, line_text)
            else:
                self.source_activated.emit(full_path, line_text)
            return

        if not isinstance(src, tuple):
            self.diagnostic.emit(
                "Строка %d: владельца нет (служебная строка или «оригинал») — открывать нечего."
                % (row + 1)
            )
            return

        pretty, full_path = src[0], src[1]
        if full_path is None:
            self.diagnostic.emit(
                "Строка %d (%s): в снапшоте дерева нет полного пути — "
                "файл отсутствует в forest.rel_paths, открытие невозможно."
                % (row + 1, pretty)
            )
            return

        if not (0 <= row < self.editor.lines()):
            self.diagnostic.emit(
                "Строка %d: вне границ редактора (всего строк: %d)."
                % (row + 1, self.editor.lines())
            )
            return

        line_text = self.editor.text(row).rstrip("\r\n")
        if not line_text.strip():
            self.diagnostic.emit(
                "Строка %d (%s): строка пустая — владелец откроется, "
                "но искать в нём нечего." % (row + 1, pretty)
            )

        if len(src) >= 3 and src[2] == "raw":
            self.source_raw_activated.emit(full_path, line_text)
            return

        self.source_activated.emit(full_path, line_text)

    def _sync_header_width(self, *_args):
        sizes = self.splitter.sizes()
        if len(sizes) == 2:
            self.source_header.setFixedWidth(max(0, sizes[1]))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_header_width()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_header_width()
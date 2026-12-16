# -*- coding: utf-8 -*-
"""Живые документы прикладного слоя.

Один :class:`ResolvedDocumentSession` — единственный владелец состояния
resolved-файла: текста, карты источников, ревизии и признака изменений.
Все представления (resolved-вид, карточка предмета, preview) являются
проекциями документа и не хранят собственных копий.

Документ намеренно не знает про Qt и про проект: сохранение и запись
черновика передаются колбэками. Это позволяет тестировать его как
обычный Python-объект.
"""

from __future__ import annotations

import logging
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.api.documents import (
    apply_line_edit,
    apply_line_operations_to_sources,
    edit_ltx_field,
    fit_sources,
    parse_ltx_document,
    plan_ltx_field_batch,
    prepare_ltx_line_edit,
)
from sdk.features.documents import ResolvedDraftInfo
from sdk.contracts.events import Events

log = logging.getLogger(__name__)

# Ниже этого размера полный разбор дешевле накладных расходов процесса.
FIELD_EDIT_PROCESS_MIN_CHARS = 300_000


def normalize_text(text) -> str:
    """Привести переводы строк к ``\\n`` (внутренний формат документа)."""
    value = str(text or "")
    if "\r" not in value:
        return value
    return value.replace("\r\n", "\n").replace("\r", "\n")


def collapse_duplicated_text(text, original=""):
    """Схлопнуть ``text + text`` в один экземпляр.

    Это инвариант предметной модели: resolved-текст не может быть точной
    двойной копией самого себя. Вторая половина должна быть близка по
    размеру к original, иначе замена считается легитимной.
    """
    value = str(text or "")
    original = str(original or "")
    if not value or not original or len(value) % 2:
        return value
    half = len(value) // 2
    if value[:half] != value[half:]:
        return value
    tolerance = max(1024, int(len(original) * 0.02))
    if abs(half - len(original)) > tolerance:
        return value
    return value[:half]


@dataclass(frozen=True)
class PreparedFieldEdit:
    """Результат фоновой подготовки правки поля.

    Не содержит ссылок на Qt и живой документ: его можно безопасно
    вычислить в рабочем потоке, а затем только зафиксировать в UI.
    """

    action: str
    line_number: int
    body: str
    new_text: str
    new_sources: tuple
    parsed: object
    section: str


def prepare_field_edit(
    text,
    line_sources,
    section,
    key,
    value,
    old_key=None,
    parsed=None,
):
    """Подготовить правку поля/переименование без изменения документа."""
    result = edit_ltx_field(
        normalize_text(text),
        line_sources,
        section,
        key,
        value,
        action="set",
        old_key=old_key,
        parsed=parsed,
    )
    return PreparedFieldEdit(
        action=result.action,
        line_number=int(result.line_number),
        body=result.body,
        new_text=result.new_text,
        new_sources=result.new_sources,
        parsed=result.parsed,
        section=result.section,
    )


def prepare_field_edit_job(payload):
    """Top-level worker: подготовить правку поля в дочернем процессе."""
    return prepare_field_edit(*payload)


@dataclass(frozen=True)
class PreparedEditTarget:
    """Минимальный результат подготовки правки для ProcessExecutor.

    В дочерний процесс нельзя передавать карту ``line_sources`` (для
    system.ltx это миллион ссылок) и нельзя возвращать разобранный LTX
    (сотни мегабайт pickle): и передача, и приём держат GIL Python на
    несколько секунд. Поэтому процесс возвращает только адрес правки и
    новый текст, а карта источников остаётся в родителе.
    """

    action: str
    line_number: int
    body: str
    section: str
    new_text: str


@dataclass(frozen=True)
class PreparedLineEdit:
    """Результат фоновой подготовки правки одной строки."""

    action: str
    line_number: int
    body: str
    new_text: str
    new_sources: tuple
    parsed: object
    section: str


@dataclass(frozen=True)
class PreparedBatchTarget:
    """Результат процессной подготовки пакета без карты источников."""

    new_text: str
    line_ops: tuple
    sections: tuple


@dataclass(frozen=True)
class PreparedFieldBatch:
    """Готовый атомарный пакет правок полей resolved-документа."""

    new_text: str
    new_sources: tuple
    line_ops: tuple
    sections: tuple


def prepare_field_edits_batch(
    text,
    line_sources,
    edits,
    *,
    parsed=None,
    progress=None,
    should_stop=None,
) -> PreparedFieldBatch:
    """Подготовить пакет правок полей через канонический движок ядра."""
    normalized = normalize_text(text)
    plan = plan_ltx_field_batch(
        normalized,
        edits,
        parsed=parsed,
        progress=progress,
        should_stop=should_stop,
    )
    line_count = normalized.count("\n") + 1
    sources = apply_line_operations_to_sources(
        line_sources,
        plan.line_ops,
        line_count,
    )
    return PreparedFieldBatch(
        new_text=plan.new_text,
        new_sources=sources,
        line_ops=plan.line_ops,
        sections=plan.sections,
    )


def prepare_field_batch_target_job(payload) -> PreparedBatchTarget:
    """Top-level worker: спланировать пакет полей в дочернем процессе."""
    text, edits = payload
    plan = plan_ltx_field_batch(
        normalize_text(text),
        edits,
        parsed=None,
    )
    return PreparedBatchTarget(
        new_text=plan.new_text,
        line_ops=plan.line_ops,
        sections=plan.sections,
    )


def prepare_field_edit_target_job(payload) -> PreparedEditTarget:
    """Top-level worker: найти адрес правки поля и новый текст.

    ``line_sources`` намеренно не передаются: карта источников не
    влияет на поиск строки и остаётся в родительском процессе.
    """
    text, section, key, value, old_key = payload
    result = edit_ltx_field(
        normalize_text(text),
        (),
        section,
        key,
        value,
        action="set",
        old_key=old_key,
        parsed=None,
    )
    return PreparedEditTarget(
        action=result.action,
        line_number=int(result.line_number),
        body=result.body,
        section=result.section,
        new_text=result.new_text,
    )


def prepare_line_edit_target_job(payload) -> PreparedEditTarget:
    """Top-level worker: найти адрес правки строки и новый текст."""
    text, action, line_number, new_line, section = payload
    result = prepare_ltx_line_edit(
        normalize_text(text),
        (),
        action,
        line_number,
        new_line,
        parsed=None,
        section=section,
    )
    return PreparedEditTarget(
        action=result.action,
        line_number=int(result.line_number),
        body=result.body,
        section=result.section,
        new_text=result.new_text,
    )


def prepare_line_edit(
    text,
    line_sources,
    action,
    line_number,
    new_line="",
    parsed=None,
    section="",
):
    """Подготовить правку строки без изменения документа."""
    result = prepare_ltx_line_edit(
        normalize_text(text),
        line_sources,
        action,
        line_number,
        new_line,
        parsed=parsed,
        section=section,
    )
    return PreparedLineEdit(
        action=result.action,
        line_number=int(result.line_number),
        body=result.body,
        new_text=result.new_text,
        new_sources=result.new_sources,
        parsed=None,
        section=result.section,
    )


@dataclass
class DocumentSubscription:
    """Подписка на изменения документа."""

    _callback: Callable
    _owner: "ResolvedDocumentSession"
    closed: bool = field(default=False)

    def unsubscribe(self):
        if self.closed:
            return
        self.closed = True
        self._owner._unsubscribe(self._callback)


@dataclass(frozen=True)
class LineEditIntent:
    """Правка одной строки документа."""

    action: str
    line_number: int
    text: str = ""
    section: Optional[str] = None
    persist: bool = True
    prepared: Optional[tuple] = None
    parsed: object = None


@dataclass(frozen=True)
class UndoIntent:
    """Отменить последнюю правку."""


@dataclass(frozen=True)
class RedoIntent:
    """Повторить отменённую правку."""


@dataclass(frozen=True)
class ResetIntent:
    """Полная перезагрузка состояния документа (lifecycle)."""

    text: str
    line_sources: Optional[tuple] = None
    saved_text: Optional[str] = None
    original_text: Optional[str] = None
    persist: bool = False


@dataclass(frozen=True)
class FieldEditIntent:
    section: str
    key: str
    value: str


@dataclass(frozen=True)
class RenameFieldIntent:
    section: str
    old_key: str
    new_key: str
    value: str


@dataclass(frozen=True)
class DeleteFieldIntent:
    section: str
    key: str


@dataclass(frozen=True)
class InsertFieldIntent:
    section: str
    key: str
    value: str


@dataclass(frozen=True)
class ReplaceTextIntent:
    text: str
    line_sources: Optional[tuple] = None
    origin: Optional[object] = None
    sections: tuple = ()
    persist: bool = True
    atomic: bool = False
    focus_line: Optional[int] = None
    full: bool = False


@dataclass(frozen=True)
class BatchFieldEditIntent:
    """Атомарный пакет правок полей resolved-документа."""

    prepared: PreparedFieldBatch


class ResolvedDocumentSession:
    """Единственный владелец состояния одного resolved-файла.

    Публичный вход правок — :meth:`apply`. Прямые мутаторы
    (``replace_text``, ``apply_line_edit``, ``apply_field_edit``,
    ``rename_field``, ``delete_field``, ``insert_field``, ``reset``,
    ``undo``, ``redo``) — implementation detail и lifecycle: UI обязан
    вызывать только ``apply(intent)`` (это проверяет
    ``tests/test_architecture.py``).
    """

    def apply(self, intent) -> bool:
        """Применить правку документа (единственный вход из UI).

        Поддерживаются ``LineEditIntent``, ``FieldEditIntent``,
        ``RenameFieldIntent``, ``DeleteFieldIntent``,
        ``InsertFieldIntent``, ``ReplaceTextIntent``, ``ResetIntent``,
        ``UndoIntent`` и ``RedoIntent``. Неизвестный тип — ошибка, а не
        молчаливый no-op.
        """
        if isinstance(intent, LineEditIntent):
            return self.apply_line_edit(
                intent.action,
                intent.line_number,
                intent.text,
                section=intent.section,
                persist=intent.persist,
                prepared=intent.prepared,
                parsed=intent.parsed,
            )
        if isinstance(intent, FieldEditIntent):
            return self.apply_field_edit(
                intent.section,
                intent.key,
                intent.value,
            )
        if isinstance(intent, RenameFieldIntent):
            return self.rename_field(
                intent.section,
                intent.old_key,
                intent.new_key,
                intent.value,
            )
        if isinstance(intent, DeleteFieldIntent):
            return self.delete_field(intent.section, intent.key)
        if isinstance(intent, InsertFieldIntent):
            return self.insert_field(
                intent.section,
                intent.key,
                intent.value,
            )
        if isinstance(intent, BatchFieldEditIntent):
            return self.apply_field_batch(intent.prepared)
        if isinstance(intent, ReplaceTextIntent):
            return self.replace_text(
                intent.text,
                line_sources=intent.line_sources,
                origin=intent.origin,
                sections=intent.sections,
                persist=intent.persist,
                atomic=intent.atomic,
                focus_line=intent.focus_line,
                full=intent.full,
            )
        if isinstance(intent, UndoIntent):
            return self.undo()
        if isinstance(intent, RedoIntent):
            return self.redo()
        if isinstance(intent, ResetIntent):
            return self.reset(
                intent.text,
                line_sources=intent.line_sources,
                saved_text=intent.saved_text,
                original_text=intent.original_text,
                persist=intent.persist,
            )
        raise TypeError(
            "Неизвестная правка документа: %r" % (intent,)
        )

    def __init__(
        self,
        tab_id,
        root_path,
        title,
        text,
        line_sources=(),
        saved_text=None,
        original_text=None,
        events=None,
        persist=None,
        save=None,
        log_fn=None,
        document_format="ltx",
    ):
        self.tab_id = str(tab_id or "")
        self.root_path = Path(root_path) if root_path is not None else None
        self.title = str(title or "")
        self.document_format = str(document_format or "ltx").lower()

        normalized = normalize_text(text)
        original = normalize_text(
            normalized if original_text is None else original_text
        )
        normalized = collapse_duplicated_text(normalized, original)
        if saved_text is None:
            saved = normalized
        else:
            saved = collapse_duplicated_text(
                normalize_text(saved_text),
                original,
            )
        self._text = normalized
        self._line_sources = fit_sources(
            line_sources,
            self._text.count("\n") + 1,
        )
        self._saved_text = saved
        self._original_text = original
        self.revision = 0
        self.persist_error = False

        self._events = events
        self._persist = persist
        self._save = save
        self._log_fn = log_fn or (lambda message: None)

        self._view = None
        self._subscribers = []
        self._clients = 0

        self._spans = None
        self._span_by_name = None
        self._parsed = None
        self._sources_edit = None

        # История нужна только когда текстового представления нет:
        # при открытом ResolvedView undo живёт в самом Scintilla.
        self._undo_stack = []
        self._redo_stack = []

    # -------------------------------------------------- состояние
    @property
    def current_text(self) -> str:
        return self._text

    @property
    def saved_text(self) -> str:
        return self._saved_text

    @property
    def original_text(self) -> str:
        return self._original_text

    @property
    def line_sources(self):
        return self._line_sources

    def take_sources_edit(self):
        """Забрать описание одиночной вставки/удаления строки.

        Нужно только для инкрементального обновления кэша line_sources
        в проекте. После чтения описание сбрасывается.
        """
        value = self._sources_edit
        self._sources_edit = None
        return value

    @property
    def is_dirty(self) -> bool:
        return self._text != self._saved_text

    @property
    def has_changes(self) -> bool:
        return self._text != self._original_text

    @property
    def line_count(self) -> int:
        return self._text.count("\n") + 1

    @property
    def is_xml(self) -> bool:
        return self.document_format == "xml"

    def snapshot(self) -> ResolvedDraftInfo:
        return ResolvedDraftInfo(
            text=self._text,
            saved_text=self._saved_text,
            original_text=self._original_text,
            line_sources=tuple(self._line_sources),
        )

    def parsed_document(self):
        """Разобранная структура текущего текста или ``None``.

        Может быть передана в фоновую подготовку правки: объект
        рассматривается как read-only снимок.
        """
        return self._parsed

    # -------------------------------------------------- подписки
    def subscribe(self, callback) -> DocumentSubscription:
        self._subscribers.append(callback)
        return DocumentSubscription(callback, self)

    def _unsubscribe(self, callback):
        try:
            self._subscribers.remove(callback)
        except ValueError:
            pass

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def retain(self):
        """Удержать документ, пока им пользуется внешнее представление."""
        self._clients += 1

    def release(self):
        self._clients = max(0, self._clients - 1)

    @property
    def client_count(self) -> int:
        return self._clients

    def can_drop(self) -> bool:
        return (
            self._view is None
            and not self._subscribers
            and self._clients <= 0
        )

    # -------------------------------------------------- представления
    def bind_view(self, view):
        """Привязать текстовое представление (ResolvedView)."""
        self._view = view
        # У представления своя история; документная больше не нужна.
        self._undo_stack.clear()
        self._redo_stack.clear()

    def unbind_view(self, view=None):
        if view is None or self._view is view:
            self._view = None
        self._undo_stack.clear()
        self._redo_stack.clear()

    @property
    def has_view(self) -> bool:
        return self._view is not None

    # -------------------------------------------------- изменение текста
    def replace_text(
        self,
        text,
        line_sources=None,
        origin=None,
        sections=(),
        persist=True,
        atomic=False,
        focus_line=None,
        full=False,
    ) -> bool:
        """Заменить весь текст (ввод в редакторе, перезагрузка проекта)."""
        normalized = normalize_text(text)

        # Инвариант: документ не может внезапно стать своей точной
        # двойной копией. Это защищает от ошибочного append во view и
        # не даёт такому тексту уйти в overlay/Resolver4.
        if (
            self._text
            and len(normalized) == len(self._text) * 2
            and normalized == self._text + self._text
        ):
            log.error(
                "ResolvedDocumentSession %s: отклонена замена текста его "
                "двойной копией.\n%s",
                self.tab_id,
                "".join(traceback.format_stack(limit=16)),
            )
            return False

        if line_sources is None:
            sources = fit_sources(
                self._line_sources,
                normalized.count("\n") + 1,
            )
        else:
            sources = fit_sources(
                line_sources,
                normalized.count("\n") + 1,
            )

        if normalized == self._text and sources == self._line_sources:
            return False

        old = (self._text, self._line_sources)
        old_sources_edit = self._sources_edit
        self._text = normalized
        self._line_sources = sources
        self._sources_edit = None
        self._spans = None
        self._span_by_name = None
        self._parsed = None
        self.revision += 1

        if persist and not self._persist_state(atomic=atomic):
            if atomic:
                self._text, self._line_sources = old
                self._sources_edit = old_sources_edit
                self.revision -= 1
                self._spans = None
                self._span_by_name = None
                self._parsed = None
                return False

        self._publish(
            sections,
            origin=origin,
            full=full,
            focus_line=focus_line or 0,
        )
        return True

    def apply_line_edit(
        self,
        action,
        line_number,
        text="",
        section=None,
        persist=True,
        prepared=None,
        parsed=None,
    ) -> bool:
        """Точечная правка строки с транзакционной семантикой.

        Сначала вычисляется новое состояние, затем оно фиксируется.
        Если запись черновика не удалась, состояние и представление
        остаются прежними.

        ``prepared`` — готовые ``(new_text, new_sources)``, вычисленные
        в фоновом потоке. ``parsed`` — разобранная структура нового
        текста: она позволяет не разбирать весь ``system.ltx`` повторно
        в UI-потоке.
        """
        if prepared is None:
            try:
                new_text, new_sources = apply_line_edit(
                    self._text,
                    self._line_sources,
                    action,
                    line_number,
                    text,
                )
            except ValueError as exc:
                self._log_fn(str(exc))
                return False
        else:
            new_text, new_sources = prepared

        if section is None:
            if action == "insert":
                section = self.section_at_line(max(1, int(line_number)))
            else:
                section = self.section_at_line(int(line_number))

        old_text = self._text
        old_sources = self._line_sources
        old_revision = self.revision
        old_spans = self._spans
        old_by_name = self._span_by_name
        old_parsed = self._parsed
        old_sources_edit = self._sources_edit

        if action == "insert":
            sources_edit = ("insert", int(line_number))
        elif action == "delete":
            sources_edit = ("delete", int(line_number) - 1)
        else:
            sources_edit = None

        self._text = new_text
        self._line_sources = new_sources
        self._sources_edit = sources_edit
        self._spans = None
        self._span_by_name = None
        self._parsed = parsed
        self.revision += 1

        if persist and not self._persist_state(atomic=True):
            self._text = old_text
            self._line_sources = old_sources
            self._sources_edit = old_sources_edit
            self.revision = old_revision
            self._spans = old_spans
            self._span_by_name = old_by_name
            self._parsed = old_parsed
            return False

        view = self._view
        if view is not None:
            applied = view.apply_line_edit(action, line_number, text)
            if not applied:
                # Откат уже зафиксированного состояния: представление
                # осталось прежним, значит и документ должен совпадать.
                self._text = old_text
                self._line_sources = old_sources
                self.revision = old_revision
                self._spans = old_spans
                self._span_by_name = old_by_name
                self._parsed = old_parsed
                self._persist_state(atomic=False)
                return False
            view.set_dirty_state(self.is_dirty)
        else:
            old_lines = old_text.split("\n")
            index = int(line_number) - 1
            old_line = (
                old_lines[index]
                if 0 <= index < len(old_lines)
                else ""
            )
            old_source = (
                old_sources[index]
                if 0 <= index < len(old_sources)
                else None
            )
            self._remember(
                action,
                line_number,
                old_line,
                text,
                old_source,
            )

        self._publish((section,) if section else ())
        return True

    def _persist_state(self, atomic=True) -> bool:
        if self._persist is None:
            return True
        try:
            ok = bool(self._persist(self))
        except Exception as exc:
            log.exception("Не удалось обновить resolved-черновик")
            self._log_fn("Не удалось обновить черновик: %s" % exc)
            ok = False
        self.persist_error = not ok
        if not ok:
            self._log_fn(
                "Resolved-черновик не обновлён: изменения остались в документе"
            )
        return ok

    # -------------------------------------------------- семантика полей
    def _apply_field_result(self, result, persist=True) -> bool:
        return self.apply_line_edit(
            result.action,
            result.line_number,
            result.body,
            section=result.section,
            persist=persist,
            prepared=(result.new_text, result.new_sources),
            parsed=result.parsed,
        )

    def apply_field_edit(self, section, key, new_value, persist=True) -> bool:
        """Заменить значение поля или добавить его в секцию."""
        key = str(key or "").strip()
        if not key:
            return False
        try:
            result = edit_ltx_field(
                self._text,
                self._line_sources,
                section,
                key,
                new_value,
                action="set",
                parsed=self._parsed,
            )
        except ValueError:
            return False
        return self._apply_field_result(result, persist)

    def delete_field(self, section, key, persist=True) -> bool:
        try:
            result = edit_ltx_field(
                self._text,
                self._line_sources,
                section,
                key,
                action="delete",
                parsed=self._parsed,
            )
        except ValueError:
            return False
        return self._apply_field_result(result, persist)

    def rename_field(
        self,
        section,
        old_key,
        new_key,
        new_value,
        persist=True,
    ) -> bool:
        """Переименовать поле, найдя его по секции и старому ключу."""
        new_key = str(new_key or "").strip()
        if not new_key:
            return False
        try:
            result = edit_ltx_field(
                self._text,
                self._line_sources,
                section,
                new_key,
                new_value,
                action="set",
                old_key=old_key,
                parsed=self._parsed,
            )
        except ValueError:
            return False
        return self._apply_field_result(result, persist)

    def insert_field(
        self,
        section,
        key,
        value,
        after_key=None,
        persist=True,
    ) -> bool:
        key = str(key or "").strip()
        if not key:
            return False
        try:
            result = edit_ltx_field(
                self._text,
                self._line_sources,
                section,
                key,
                value,
                action="insert",
                after_key=after_key,
                parsed=self._parsed,
            )
        except ValueError:
            return False
        return self._apply_field_result(result, persist)

    def apply_field_batch(self, prepared, persist=True) -> bool:
        """Атомарно применить подготовленный пакет правок полей."""
        if not isinstance(prepared, PreparedFieldBatch):
            raise TypeError("Ожидался PreparedFieldBatch")
        new_text = normalize_text(prepared.new_text)
        new_sources = fit_sources(
            prepared.new_sources,
            new_text.count("\n") + 1,
        )
        if new_text == self._text and new_sources == self._line_sources:
            return False

        old_text = self._text
        old_sources = self._line_sources
        old_revision = self.revision
        old_spans = self._spans
        old_by_name = self._span_by_name
        old_parsed = self._parsed
        old_sources_edit = self._sources_edit

        self._text = new_text
        self._line_sources = new_sources
        self._sources_edit = None
        self._spans = None
        self._span_by_name = None
        self._parsed = None
        self.revision += 1

        if persist and not self._persist_state(atomic=True):
            self._text = old_text
            self._line_sources = old_sources
            self.revision = old_revision
            self._spans = old_spans
            self._span_by_name = old_by_name
            self._parsed = old_parsed
            self._sources_edit = old_sources_edit
            return False

        view = self._view
        if view is not None:
            applied = view.apply_batch_line_edits(prepared.line_ops)
            if not applied:
                self._text = old_text
                self._line_sources = old_sources
                self.revision = old_revision
                self._spans = old_spans
                self._span_by_name = old_by_name
                self._parsed = old_parsed
                self._sources_edit = old_sources_edit
                self._persist_state(atomic=False)
                return False
            view.set_dirty_state(self.is_dirty)
        else:
            self._undo_stack.append(
                (
                    "batch",
                    old_text,
                    old_sources,
                    new_text,
                    new_sources,
                    tuple(prepared.sections or ()),
                )
            )
            self._redo_stack.clear()

        self._publish(prepared.sections)
        return True

    # -------------------------------------------------- индекс секций
    def _build_spans(self):
        # Единственный LTX-парсер живёт в core. Здесь только кэшируем
        # результат, чтобы навигация и правки не разбирали текст повторно.
        self._parsed = (
            None
            if self.is_xml
            else parse_ltx_document(self._text)
        )
        self._spans = []
        self._span_by_name = {}

    def _ensure_spans(self):
        if self._parsed is None and not self.is_xml:
            self._build_spans()

    def section_at_line(self, line_number) -> Optional[str]:
        """Секция, в которой находится строка (1-based), или ``None``."""
        self._ensure_spans()
        if self._parsed is None:
            return None
        try:
            return self._parsed.section_at_line(int(line_number))
        except (TypeError, ValueError):
            return None

    def section_bounds(self, section) -> Optional[tuple]:
        """Границы секции ``(start, end)``, 1-based, ``end`` исключающая."""
        self._ensure_spans()
        if self._parsed is None:
            return None
        return self._parsed.section_bounds(section)

    def section_block(self, section) -> Optional[tuple]:
        """Текст блока секции и смещение строк (без полного копирования)."""
        self._ensure_spans()
        if self._parsed is None:
            return None
        return self._parsed.section_block(section)

    def section_names(self):
        self._ensure_spans()
        if self._parsed is None:
            return ()
        result = []
        seen = set()
        for name, _line in self._parsed.headers:
            if name in seen:
                continue
            seen.add(name)
            result.append(name)
        return tuple(result)

    def field_line(self, section, key) -> int:
        """Номер строки поля в секции (последнее вхождение) или 0."""
        self._ensure_spans()
        if self._parsed is None:
            return 0
        return self._parsed.field_line(section, key)

    # -------------------------------------------------- сохранение
    def mark_saved(self, text=None) -> bool:
        new_saved = normalize_text(
            self._text if text is None else text
        )
        # Устаревший текст сохранения не должен откатывать baseline
        # документа, который уже ушёл вперёд.
        if new_saved != self._text:
            return False
        if new_saved == self._saved_text:
            return False
        self._saved_text = new_saved
        return True

    def save(self) -> bool:
        if self._save is None:
            return False
        try:
            ok = bool(self._save(self))
        except Exception as exc:
            log.exception("Не удалось сохранить resolved-документ")
            self._log_fn("Не удалось сохранить документ: %s" % exc)
            return False
        if ok:
            self.mark_saved()
        return ok

    def reset(
        self,
        text,
        line_sources=None,
        saved_text=None,
        original_text=None,
        persist=False,
    ) -> bool:
        """Полная перезагрузка состояния (lifecycle; через ``ResetIntent``)."""
        original = (
            self._original_text
            if original_text is None
            else normalize_text(original_text)
        )
        text = collapse_duplicated_text(normalize_text(text), original)
        if saved_text is not None:
            self._saved_text = collapse_duplicated_text(
                normalize_text(saved_text),
                original,
            )
        if original_text is not None:
            self._original_text = original
        return self.replace_text(
            text,
            line_sources=line_sources,
            persist=persist,
            atomic=False,
            sections=(),
            full=True,
        )

    # -------------------------------------------------- undo/redo
    def _remember(self, action, line_number, old_line, new_line, old_source=None):
        self._undo_stack.append(
            (action, int(line_number), old_line, new_line, old_source)
        )
        self._redo_stack.clear()

    def undo(self) -> bool:
        view = self._view
        if view is not None:
            view.undo()
            return True
        if not self._undo_stack:
            return False

        entry = self._undo_stack.pop()
        if entry and entry[0] == "batch":
            _, old_text, old_sources, new_text, new_sources, sections = entry
            ok = self._restore_batch_state(
                old_text,
                old_sources,
                sections,
            )
            if ok:
                self._redo_stack.append(entry)
            return ok
        action, line_number, old_line, new_line, old_source = entry

        if action == "replace":
            ok = self._replay("replace", line_number, old_line)
        elif action == "insert":
            ok = self._replay("delete", line_number + 1, "")
        elif action == "delete":
            ok = self._replay(
                "insert",
                line_number - 1,
                old_line,
                line_source=old_source,
            )
        else:
            ok = False

        if ok:
            self._redo_stack.append(entry)
        return ok

    def redo(self) -> bool:
        view = self._view
        if view is not None:
            view.redo()
            return True
        if not self._redo_stack:
            return False

        entry = self._redo_stack.pop()
        if entry and entry[0] == "batch":
            _, old_text, old_sources, new_text, new_sources, sections = entry
            ok = self._restore_batch_state(
                new_text,
                new_sources,
                sections,
            )
            if ok:
                self._undo_stack.append(entry)
            return ok
        action, line_number, old_line, new_line, old_source = entry

        if action == "replace":
            ok = self._replay("replace", line_number, new_line)
        elif action == "insert":
            ok = self._replay("insert", line_number, new_line)
        elif action == "delete":
            ok = self._replay("delete", line_number, "")
        else:
            ok = False

        if ok:
            self._undo_stack.append(entry)
        return ok

    def _restore_batch_state(self, text, sources, sections) -> bool:
        """Восстановить состояние batch-правки для undo/redo без представления."""
        normalized = normalize_text(text)
        fitted = fit_sources(
            sources,
            normalized.count("\n") + 1,
        )
        old_text = self._text
        old_sources = self._line_sources
        old_revision = self.revision
        old_spans = self._spans
        old_by_name = self._span_by_name
        old_parsed = self._parsed
        old_sources_edit = self._sources_edit

        self._text = normalized
        self._line_sources = fitted
        self._sources_edit = None
        self._spans = None
        self._span_by_name = None
        self._parsed = None
        self.revision += 1

        if not self._persist_state(atomic=True):
            self._text = old_text
            self._line_sources = old_sources
            self.revision = old_revision
            self._spans = old_spans
            self._span_by_name = old_by_name
            self._parsed = old_parsed
            self._sources_edit = old_sources_edit
            return False

        self._publish(tuple(sections or ()))
        return True

    def _replay(self, action, line_number, text, line_source=None) -> bool:
        """Применить правку истории, не записывая её снова."""
        try:
            new_text, new_sources = apply_line_edit(
                self._text,
                self._line_sources,
                action,
                line_number,
                text,
            )
        except ValueError:
            return False

        if (
            action == "insert"
            and line_source is not None
            and 0 <= int(line_number) < len(new_sources)
        ):
            sources = list(new_sources)
            sources[int(line_number)] = line_source
            new_sources = tuple(sources)

        old_text = self._text
        old_sources = self._line_sources
        old_revision = self.revision

        self._text = new_text
        self._line_sources = new_sources
        self._spans = None
        self._span_by_name = None
        self._parsed = None
        self.revision += 1

        if not self._persist_state(atomic=True):
            self._text = old_text
            self._line_sources = old_sources
            self.revision = old_revision
            self._spans = None
            self._span_by_name = None
            self._parsed = None
            return False

        view = self._view
        if view is not None:
            view.apply_line_edit(action, line_number, text)
            view.set_dirty_state(self.is_dirty)

        section = self.section_at_line(line_number)
        self._publish((section,) if section else ())
        return True

    # -------------------------------------------------- события
    def _publish(self, sections, origin=None, full=False, focus_line=0):
        sections = tuple(
            str(section).strip().lower()
            for section in (sections or ())
            if str(section or "").strip()
        )

        from sdk.features.documents import ResolvedDocumentChange

        change = ResolvedDocumentChange(
            tab_id=self.tab_id,
            revision=self.revision,
            sections=sections,
            full=bool(full),
            focus_line=int(focus_line or 0),
        )

        for callback in list(self._subscribers):
            try:
                callback(change)
            except Exception:
                log.exception("Подписчик документа упал")

        if self._events is None:
            return

        try:
            self._events.publish(Events.RESOLVED_DOCUMENT_CHANGED, change)
        except Exception:
            log.exception("Не удалось опубликовать изменение документа")

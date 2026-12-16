# -*- coding: utf-8 -*-
"""Контракт документов: текст проекта, resolved-документы, подписки."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional, Protocol, Sequence

from sdk.features.documents.models import (
    EffectiveBytes,
    EffectiveText,
    LineSource,
    ResolvedDocumentChange,
    ResolvedDraftInfo,
    ResolvedEditsHandle,
    ResolvedFieldEdit,
    ResolvedLineEdit,
)


class DocumentApi(Protocol):
    """Документы проекта и живые resolved-документы."""

    def read_effective_text(self, path: Path) -> EffectiveText:
        """Итоговый текст файла: черновик проекта или оригинал.

        Единственный вход чтения пользовательских текстовых данных.
        ``EffectiveText.has_draft`` различает отсутствие черновика и
        пустой черновик (``text == ""``, ``has_draft=True``).
        """

    def read_effective_bytes(self, path: Path) -> EffectiveBytes:
        """Итоговые байты файла: двоичный черновик проекта или оригинал.

        Единственный вход чтения пользовательских двоичных данных.
        ``EffectiveBytes.has_draft`` различает отсутствие черновика и
        пустой черновик (``data == b""``, ``has_draft=True``).
        """

    def save_text_draft(
        self,
        path: Path | Sequence[tuple[Path, str]],
        text: Optional[str] = None,
        *,
        on_done: Optional[Callable[[bool, Optional[str]], None]] = None,
        original_text: Optional[str] = None,
    ) -> bool:
        """Единственный вход записи текстовых черновиков проекта (async).

        Запись всегда выполняется фоновой задачей через общую очередь
        сохранения проекта; синхронного варианта нет. Оригинальные файлы
        и ``Overwrite`` не изменяются.

        Один файл: ``save_text_draft(path, text, on_done=...,
        original_text=...)``. На один файл одновременно выполняется
        только одна запись; повторные вызовы для того же пути ставятся
        в очередь, и сохраняется последний текст. ``original_text``
        позволяет не перечитывать исходный файл при создании первого
        черновика.

        Пачка: ``save_text_draft(((path1, text1), (path2, text2)), ...)``
        (``text is None`` и ``original_text is None``). Все черновики
        подготавливаются в UI-потоке, запись идёт одним worker'ом.
        Пачка атомарна: при ошибке любого файла ни один черновик не
        считается сохранённым, а уже записанные откатываются к прежним
        снимкам. Повторный запуск для тех же занятых файлов не создаёт
        дубль.

        ``on_done(ok, error)`` вызывается в UI-потоке после завершения
        записи. Возвращает ``False``, если запись нельзя поставить в
        очередь (нет активного проекта, файл уже сохраняется пачкой,
        некорректные аргументы).
        """

    def resolved_draft(self, tab_id: str) -> Optional[ResolvedDraftInfo]:
        """Текущий resolved-черновик проекта по id вкладки."""

    def has_resolved_document(self, tab_id: str) -> bool:
        """Есть ли живой resolved-документ по id вкладки."""

    def resolved_document_title(self, tab_id: str) -> str:
        """Заголовок resolved-документа (для карточки и тултипов)."""

    def apply_resolved_line_edit(
        self,
        tab_id: str,
        action: str,
        line_number: int,
        text: str = "",
    ) -> bool:
        """Точечно изменить живой resolved-документ.

        Возвращает ``False``, если строка/документ не найдены или
        изменение не удалось зафиксировать.
        """

    def apply_resolved_line_edit_async(
        self,
        tab_id: str,
        action: str,
        line_number: int,
        text: str = "",
        section: str = "",
        on_done=None,
    ) -> bool:
        """Поставить точечную правку строки в фоновую очередь.

        Подготовка нового текста и карты источников выполняется в
        worker; в UI применяется готовый ``LineEditIntent``.
        ``section`` позволяет не строить LTX-индекс только ради имени
        секции. ``on_done(ok, error)`` вызывается в UI-потоке.
        Возвращает ``False``, если очередь недоступна.
        """

    def apply_resolved_field_edit(
        self,
        tab_id: str,
        section: str,
        key: str,
        value: str,
    ) -> bool:
        """Заменить или добавить поле в секции resolved-документа."""

    def rename_resolved_field(
        self,
        tab_id: str,
        section: str,
        old_key: str,
        new_key: str,
        value: str,
    ) -> bool:
        """Переименовать поле, найдя его по секции и старому ключу."""

    def apply_resolved_field_edit_async(
        self,
        tab_id: str,
        section: str,
        key: str,
        value: str,
        on_done=None,
    ) -> bool:
        """Поставить правку поля в фоновую очередь.

        ``on_done(ok, error)`` вызывается в UI-потоке после фиксации
        правки в документе. Возвращает ``False``, если очередь
        недоступна и нужен синхронный путь.
        """

    def rename_resolved_field_async(
        self,
        tab_id: str,
        section: str,
        old_key: str,
        new_key: str,
        value: str,
        on_done=None,
    ) -> bool:
        """Фоновая версия :meth:`rename_resolved_field`."""

    def apply_resolved_edits_async(
        self,
        tab_id: str,
        edits: Sequence[ResolvedFieldEdit],
        *,
        on_done: Optional[Callable[[bool, Optional[str]], None]] = None,
        on_progress: Optional[Callable[[int, int, str], None]] = None,
    ) -> Optional[ResolvedEditsHandle]:
        """Атомарно применить пакет правок полей resolved-документа.

        Одна фоновая задача ``TaskService``: план считается вне UI-потока
        по актуальному тексту документа, затем все правки фиксируются в
        документе и его черновике одной транзакцией. Ошибка любой правки
        или отмена откатывает весь пакет. Весь пакет образует один шаг
        undo/redo resolved-документа.

        ``edits`` — последовательность ``ResolvedFieldEdit`` с действиями
        ``set``/``delete``; повтор ``(section, key)`` запрещён.
        ``on_progress(done, total, message)`` и ``on_done(ok, error)``
        вызываются в UI-потоке. Возвращается handle с ``cancel()`` или
        ``None``, если операцию нельзя поставить в очередь.
        """

    def undo_resolved_document(self, tab_id: str) -> bool:
        """Отменить последнюю правку resolved-документа."""

    def redo_resolved_document(self, tab_id: str) -> bool:
        """Повторить последнюю отменённую правку документа."""

    def resolved_section_at_line(self, tab_id: str, line_number: int):
        """Имя секции по номеру строки resolved-документа."""

    def retain_resolved_document(self, tab_id: str) -> bool:
        """Удержать документ, пока карточка открыта."""

    def release_resolved_document(self, tab_id: str) -> bool:
        """Освободить документ после закрытия карточки."""

    def update_resolved_draft(
        self,
        tab_id: str,
        root_path: Path,
        title: str,
        original_text: str,
        current_text: str,
        line_sources: Sequence[Optional[LineSource]] = (),
        line_edit: Optional[ResolvedLineEdit] = None,
    ) -> bool:
        """Обновить resolved-черновик проекта (без записи в оригинал).

        ``line_edit`` позволяет обновить уже открытую resolved-вкладку
        точечно, не заменяя весь текст (он может быть в десятки мегабайт).
        """

    def sync_resolved_tab(
        self,
        tab_id: str,
        text: str,
        line_sources: Sequence[Optional[LineSource]],
        root_path: Path,
    ) -> None:
        """Обновить уже открытую resolved-вкладку, не переключая фокус."""

    def open_resolved_tab(
        self,
        tab_id: str,
        title: str,
        text: str,
        line_sources: Sequence[Optional[LineSource]],
        root_path: Path,
        line_number: Optional[int] = None,
        request_id: Optional[int] = None,
        document_format: Optional[str] = None,
    ) -> bool:
        """Открыть (или сфокусировать) вкладку resolved-вида.

        Единственный вход открытия resolved-вкладки для LTX и XML:
        ``document_format`` — ``"ltx"``/``"xml"``; ``None`` определяется
        по пути. ``request_id`` связывает событие ``FILE_OPENED`` с
        запросом; асинхронный обработчик передаёт id из
        ``ctx.ui.current_file_request_id()``. Возвращает ``True``, если
        вкладка открыта или активирована.
        """

    def open_resolved_document(
        self,
        tab_id: str,
        line_number: Optional[int] = None,
    ) -> bool:
        """Открыть или сфокусировать resolved-документ по id вкладки."""

    def apply(self, tab_id: str, edit: ResolvedLineEdit) -> bool:
        """Применить точечную правку к resolved-документу."""

    def subscribe(self, handler: Callable) -> object:
        """Подписаться на изменения resolved-документов."""

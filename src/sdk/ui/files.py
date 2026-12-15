# -*- coding: utf-8 -*-
"""Обработчики открытия и чтения файлов."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sdk.features.documents.models import FileView


@dataclass(frozen=True)
class RawTextMetadata:
    """Метаданные raw-представления файла.

    Форматный обработчик отдаёт только эти данные; чтение файла и показ
    выполняет единый платформенный raw-presenter ``show_raw_text``.
    """

    title: str
    tab_id: Optional[str] = None
    readonly: bool = True
    notice: str = ""


class FileOpenHandler(ABC):
    """
    Явный контракт обработчика открытия файла.
    Регистрируется через ctx.ui.register_open_handler(...).
    Чем выше priority, тем раньше обработчик претендует на файл.

    ``contexts`` — контексты открытия, в которых обработчик участвует:
    ``view``, ``edit``, ``preview`` или ``patch``. По умолчанию только
    просмотр. Обработчик, который умеет открывать файл в нескольких
    контекстах, перечисляет их явно.

    ``handler_id`` — стабильный идентификатор обработчика в пределах
    владельца. Он обязателен, если один владелец регистрирует несколько
    обработчиков одного класса: идентификатор не зависит от порядка
    регистрации. В ``handler_id`` нельзя использовать ``|`` и ``#``.

    Обработчик возвращает ``True``, если запрос принят (открытие может
    завершиться асинхронно событием ``FILE_OPENED``), и ``False``, если
    открытие не состоялось. Результат — строго ``bool``; duck-typing
    обработчиков не поддерживается.
    """

    CONTEXTS = ("view", "edit", "preview", "patch")
    contexts: tuple = ("view",)
    handler_id: str = ""

    priority: int = 100

    def supports_context(self, context: Optional[str]) -> bool:
        """Может ли обработчик открыть файл в указанном контексте."""
        contexts = self.contexts
        if isinstance(contexts, str):
            contexts = (contexts,)
        try:
            values = tuple(str(item).lower() for item in contexts)
        except TypeError:
            return False
        return str(context or "view").lower() in values

    @abstractmethod
    def can_open(self, path: Path) -> bool:
        """Подходит ли обработчик для файла ``path``."""
        raise NotImplementedError

    @abstractmethod
    def open(self, path: Path, api) -> bool:
        """Открыть файл; вернуть ``True``, если запрос принят."""
        raise NotImplementedError

    def raw_metadata(self, path: Path) -> Optional[RawTextMetadata]:
        """Метаданные raw-представления формата или ``None``.

        Обработчик не читает файл и не показывает вкладку: он только
        сообщает платформе заголовок, ``tab_id``, режим только чтения и
        уведомление. Показ выполняет ``ctx.ui.show_raw_text``.
        """
        return None


class FileReader:
    """Читатель файла для проекта.

    Регистрируется через ``ctx.projects.register_file_reader(...)``. Проект
    выбирает первый подходящий читатель по ``priority`` (больше — раньше)
    и ``can_read``. Читатель возвращает
    :class:`sdk.features.documents.FileView` — итоговый вид файла для
    предпросмотра, поиска или других сценариев.

    ``read`` вызывается в фоновом потоке, поэтому не должен трогать
    Qt-виджеты и изменяемое состояние проекта и читать файл с диска:
    готовые байты передаёт платформа через ``ctx.documents``.
    """

    priority = 100

    def can_read(self, path, data=None):
        return False

    def read(self, path, data=None):
        raise NotImplementedError

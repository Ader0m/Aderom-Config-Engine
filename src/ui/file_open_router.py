# -*- coding: utf-8 -*-
"""Маршрутизатор открытия файлов."""

import logging
from pathlib import Path

from sdk.ui import FileOpenHandler, RawTextMetadata
from sdk.contracts.events import PLATFORM_OWNER
from sdk.kernel.registrations import RegistrationHandle, remove_identity

from .platform.file_open_preferences import FileOpenPreferences

log = logging.getLogger(__name__)


def normalize_context(context):
    value = str(context or "view").strip().lower()
    if value not in FileOpenHandler.CONTEXTS:
        raise ValueError(
            "Неизвестный контекст открытия: %r (ожидалось %s)"
            % (context, ", ".join(FileOpenHandler.CONTEXTS))
        )
    return value


def _suffix_key(path):
    return Path(path).suffix.lower()


class TextEditorHandler(FileOpenHandler):
    """Обработчик по умолчанию: текстовый редактор (сырой файл)."""

    contexts = FileOpenHandler.CONTEXTS
    priority = 0

    def __init__(self, editor):
        self.editor = editor

    def can_open(self, path):
        return True

    def raw_metadata(self, path):
        """Метаданные generic raw-представления файла без формата."""
        path = Path(path)
        return RawTextMetadata(
            title=str(path),
            tab_id=None,
            readonly=False,
            notice="",
        )

    def open(self, path, api):
        api.log("Открытие файла: %s" % Path(path).name)
        path = Path(path)
        # request_id захватывается до запуска задачи: при асинхронном
        # завершении активный запрос уже снят, и событие открытия
        # должно нести id именно этого запроса.
        request_id = int(api.current_file_request_id() or 0)
        owner = str(api.current_file_owner() or PLATFORM_OWNER)

        def work(_log):
            return api.read_effective_text(path).text

        def failed(error):
            api.notify_file_open_failed(
                path,
                reason=str(error),
                request_id=request_id,
            )
            api.show_error(
                "Не удалось прочитать %s: %s" % (path.name, error)
            )

        def done(text, error):
            if error is not None:
                failed(error)
                return
            if not api.can_edit_documents():
                api.set_status(
                    "Проект не создан: файл открыт только для чтения",
                    5000,
                )
            try:
                opened = self.editor.open_file(
                    str(path),
                    text=text,
                    request_id=request_id,
                    baseline_text=api.document_original_text(path),
                    change_ranges=api.document_change_ranges(path),
                )
            except Exception as exc:
                api.notify_file_open_failed(
                    path,
                    reason=str(exc),
                    request_id=request_id,
                )
                api.show_error(
                    "Не удалось открыть %s: %s" % (path.name, exc)
                )
                return
            if not opened:
                api.notify_file_open_failed(
                    path,
                    reason="Файл не показан в редакторе",
                    request_id=request_id,
                )

        tasks = api.tasks
        if tasks is None:
            try:
                text = work(None)
            except Exception as exc:
                api.show_error(
                    "Не удалось прочитать %s: %s" % (path.name, exc)
                )
                return False
            done(text, None)
            return True

        try:
            tasks.run(
                work,
                on_done=done,
                operation_key="ui.open_text:%s" % api.paths.key(path),
                title="Открытие файла: %s" % path.name,
                owner=owner,
            )
        except Exception as exc:
            api.show_error(
                "Не удалось запустить открытие %s: %s"
                % (path.name, exc)
            )
            return False
        return True


class _HandlerEntry:
    """Обработчик открытия вместе с владельцем-модулем."""

    __slots__ = ("handler", "context", "owner", "valid", "key")

    def __init__(self, handler, context, owner):
        self.handler = handler
        self.context = context
        self.owner = str(owner or "")
        self.valid = _handler_valid(handler)
        self.key = ""

    def supports_context(self, context):
        if not self.valid:
            return False
        try:
            return bool(self.handler.supports_context(context))
        except Exception:
            log.exception(
                "supports_context обработчика открытия упал: %r",
                self.handler,
            )
            return False

    def supports_context_raw(self):
        """Участвует ли валидный обработчик в raw-метаданных."""
        return bool(self.valid)

    def can_open(self, path):
        if not self.valid:
            return False
        try:
            return bool(self.handler.can_open(path))
        except Exception:
            log.exception(
                "can_open обработчика открытия упал: %r",
                self.handler,
            )
            return False


def _handler_valid(handler):
    if not isinstance(handler, FileOpenHandler):
        return False
    try:
        values = tuple(handler.contexts)
    except Exception:
        log.exception(
            "Не удалось прочитать contexts обработчика открытия %r",
            handler,
        )
        return False
    if not values:
        log.warning(
            "Обработчик открытия %r не объявил contexts и не будет "
            "участвовать в маршрутизации",
            handler,
        )
        return False
    invalid = [
        value
        for value in values
        if str(value).strip().lower() not in FileOpenHandler.CONTEXTS
    ]
    if invalid:
        log.warning(
            "Обработчик открытия %r содержит недопустимые contexts %r "
            "и не будет участвовать в маршрутизации",
            handler,
            invalid,
        )
        return False
    handler_id = str(handler.handler_id or "").strip()
    if "|" in handler_id or "#" in handler_id:
        log.warning(
            "Обработчик открытия %r содержит недопустимый handler_id %r "
            "(символы '|' и '#' запрещены)",
            handler,
            handler.handler_id,
        )
        return False
    return True


def _priority(handler):
    try:
        return int(handler.priority or 0)
    except (TypeError, ValueError):
        return 0


def _base_handler_key(entry):
    handler = entry.handler
    kind = "%s.%s" % (
        type(handler).__module__,
        type(handler).__qualname__,
    )
    handler_id = ""
    if isinstance(handler, FileOpenHandler):
        handler_id = str(handler.handler_id or "").strip()
    suffix = "#%s" % handler_id if handler_id else ""
    return "%s|%s%s" % (entry.owner or "<platform>", kind, suffix)


def _handler_key(entry):
    return entry.key


def _handler_label(entry):
    handler = entry.handler
    owner = entry.owner or "<platform>"
    return "%s(key=%s, owner=%s, priority=%s)" % (
        type(handler).__name__,
        entry.key,
        owner,
        _priority(handler),
    )


class FileOpenRouter:
    """Выбирает обработчик открытия файла.

    Маршрутизатор только принимает запрос. Факт открытия публикует UI-слой
    (``EditorTabs``) после того, как виджет размещён и стал текущим.
    """

    def __init__(self, preferences_path=None):
        self._handlers = []  # [_HandlerEntry]
        self.default = None
        self.preferences = FileOpenPreferences(preferences_path)
        self._chooser = None

    def register(self, handler, context=None, owner=None):
        """Зарегистрировать обработчик и вернуть handle для снятия."""
        if not isinstance(handler, FileOpenHandler):
            log.warning(
                "Обработчик открытия %r не наследует FileOpenHandler "
                "и не будет участвовать в маршрутизации",
                handler,
            )
        entry = _HandlerEntry(handler, context, owner)
        entry.key = _base_handler_key(entry)
        if entry.valid and any(
            item.valid and item.key == entry.key
            for item in self._handlers
        ):
            log.warning(
                "Обработчик открытия %r дублирует ключ %r; задайте "
                "уникальный handler_id",
                handler,
                entry.key,
            )
            entry.valid = False
        self._handlers.append(entry)
        return RegistrationHandle(
            lambda: self._remove(entry),
            entry.owner,
        )

    def unregister(self, handler, owner=None):
        """Снять обработчик. ``owner=None`` — внутренняя очистка платформы."""
        wanted = None if owner is None else str(owner)
        for entry in tuple(self._handlers):
            if entry.handler is not handler:
                continue
            if wanted is not None and entry.owner != wanted:
                continue
            return self._remove(entry)
        return False

    def _remove(self, entry):
        return remove_identity(self._handlers, entry)

    def set_default(self, handler):
        if handler is not None and not isinstance(handler, FileOpenHandler):
            raise TypeError(
                "Обработчик открытия по умолчанию должен наследовать "
                "FileOpenHandler"
            )
        self.default = handler

    def set_chooser(self, chooser):
        """Задать обработчик вопроса при неоднозначности.

        ``chooser(path, context, options)`` получает путь, контекст и
        кортеж ``(key, label)``. Он возвращает ключ выбранного обработчика
        или ``None``. Выбор запоминается как предпочтение для расширения и
        контекста.
        """
        self._chooser = chooser

    def set_preference(self, suffix, context, handler_key):
        self.preferences.set(
            str(suffix or "").lower(),
            normalize_context(context),
            handler_key,
        )

    def preference(self, suffix, context):
        return self.preferences.get(
            str(suffix or "").lower(),
            normalize_context(context),
        )

    def clear_preference(self, suffix, context):
        return self.preferences.clear(
            str(suffix or "").lower(),
            normalize_context(context),
        )

    def raw_metadata(self, path, api, context="view"):
        """Метаданные raw-представления от форматного обработчика.

        Форматные обработчики отдают только метаданные (заголовок,
        ``tab_id``, ``readonly``, ``notice``); чтение и показ выполняет
        платформенный raw-presenter. Обработчики проверяются по
        приоритету; обработчик, вернувший ``None``, не участвует в raw.
        Если форматного raw-обработчика нет, используется
        ``raw_metadata`` обработчика по умолчанию.
        """
        normalize_context(context)
        p = Path(path)
        entries = sorted(
            (
                entry
                for entry in tuple(self._handlers)
                if entry.supports_context_raw() and entry.can_open(p)
            ),
            key=lambda item: -_priority(item.handler),
        )
        for entry in entries:
            try:
                metadata = entry.handler.raw_metadata(p)
            except Exception:
                log.exception(
                    "raw_metadata обработчика открытия упал: %r",
                    entry.handler,
                )
                continue
            if metadata is None:
                continue
            if not isinstance(metadata, RawTextMetadata):
                log.warning(
                    "raw_metadata обработчика %r вернул не "
                    "RawTextMetadata: %r",
                    entry.handler,
                    type(metadata).__name__,
                )
                continue
            return metadata

        if self.default is not None:
            try:
                metadata = self.default.raw_metadata(p)
            except Exception:
                log.exception(
                    "raw_metadata обработчика по умолчанию упал"
                )
                return None
            if isinstance(metadata, RawTextMetadata):
                return metadata
            if metadata is not None:
                log.warning(
                    "raw_metadata обработчика по умолчанию вернул не "
                    "RawTextMetadata: %r",
                    type(metadata).__name__,
                )
        return None

    def open(self, path, api, context="view"):
        context = normalize_context(context)
        p = Path(path)
        entries = sorted(
            (
                entry
                for entry in tuple(self._handlers)
                if entry.supports_context(context)
            ),
            key=lambda item: -_priority(item.handler),
        )

        index = 0
        while index < len(entries):
            priority = _priority(entries[index].handler)
            group = []
            while (
                index < len(entries)
                and _priority(entries[index].handler) == priority
            ):
                group.append(entries[index])
                index += 1

            candidates = []
            for entry in group:
                try:
                    if entry.handler.can_open(p):
                        candidates.append(entry)
                except Exception:
                    log.exception(
                        "can_open обработчика открытия упал: %r",
                        entry.handler,
                    )

            if not candidates:
                continue

            entry = self._choose_candidate(candidates, p, context)
            handler = entry.handler
            module_context = entry.context
            try:
                # Модульный обработчик получает свой ModuleContext, а не
                # сырой PlatformApi. Платформенный default — PlatformApi.
                result = handler.open(
                    p,
                    module_context if module_context is not None else api,
                )
                # False означает «обработчик выбран, но открытие не
                # удалось». Не подменяем ошибку открытием сырого файла.
                return bool(result)
            except Exception:
                log.exception("Обработчик открытия файла упал: %r", handler)
                # Обработчик уже выбран по типу файла; не подменяем его
                # ошибку открытием сырого файла по умолчанию.
                return False

        return self.open_default(p, api, context=context)

    def _choose_candidate(self, candidates, path, context):
        if len(candidates) == 1:
            return candidates[0]

        preferred_key = self.preference(_suffix_key(path), context)
        if preferred_key:
            for entry in candidates:
                if _handler_key(entry) == preferred_key:
                    return entry

        if self._chooser is not None:
            options = tuple(
                (_handler_key(entry), _handler_label(entry))
                for entry in candidates
            )
            try:
                choice = self._chooser(path, context, options)
            except Exception:
                log.exception("Вопрос о выборе обработчика открытия упал")
                choice = None
            if choice:
                for entry in candidates:
                    if _handler_key(entry) == str(choice):
                        self.set_preference(
                            _suffix_key(path),
                            context,
                            choice,
                        )
                        return entry
                log.warning(
                    "Выбран неизвестный обработчик открытия %r для %s",
                    choice,
                    path,
                )

        log.warning(
            "Конфликт обработчиков открытия %s на priority=%d: %s; "
            "выбран %s",
            path,
            _priority(candidates[0].handler),
            ", ".join(_handler_label(item) for item in candidates),
            _handler_label(candidates[0]),
        )
        return candidates[0]

    def open_default(self, path, api, context="view"):
        """Открыть в обработчике по умолчанию, минуя зарегистрированные."""
        normalize_context(context)
        p = Path(path)
        if self.default is None:
            return False
        try:
            return bool(self.default.open(p, api))
        except Exception:
            log.exception("Обработчик открытия по умолчанию упал")
            return False

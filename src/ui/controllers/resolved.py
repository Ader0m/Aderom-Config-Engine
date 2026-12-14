# -*- coding: utf-8 -*-
"""UI-контроллер живых resolved-документов и их вкладок.

Часть PlatformApi: связывает app-сессии документов с вкладками редактора.
"""

from __future__ import annotations

import time
from pathlib import Path

from app.documents import (
    ResolvedDocumentSession,
    FieldEditIntent,
    LineEditIntent,
    RedoIntent,
    RenameFieldIntent,
    ReplaceTextIntent,
    ResetIntent,
    UndoIntent,
    FIELD_EDIT_PROCESS_MIN_CHARS,
    prepare_field_edit,
    prepare_field_edit_job,
    prepare_line_edit,
)
from app.projects import ProjectError
from PyQt5.QtCore import QTimer
from sdk.features.items import ItemCardRequest
from sdk.features.documents import ResolvedDraftInfo
from sdk.contracts.events import Events, PLATFORM_OWNER


class ResolvedDocumentMixin:
    """Операции над живыми resolved-документами."""

    def _on_project_changed(self, payload):
        # Любая смена проекта (создание, загрузка, удаление) делает
        # старые живые документы недействительными. Иначе вкладка могла
        # продолжать писать в проект, который уже закрыт.
        self.close_section_cards()
        self._cancel_resolved_edits()
        for document in list(self._resolved_documents.values()):
            if self.window is not None:
                view = self.window.editor.get_tab(document.tab_id)
                unbind = getattr(view, "unbind_document", None)
                if callable(unbind):
                    unbind(document)
            document.unbind_view()
        self._resolved_documents.clear()
        self._resolved_owner_map().clear()
        self._clear_pending_file_actions()
        self._patch_preview_ready = False
        self._patch_preview_after_save = False
        apply_label = getattr(self, "_apply_patch_action_label", None)
        if callable(apply_label):
            apply_label()

    def _cancel_resolved_edits(self):
        queues = getattr(self, "_resolved_edit_queues", {})
        self._resolved_edit_queues = {}
        self._resolved_edit_active = set()
        for jobs in list(queues.values()):
            for job in jobs:
                callback = job.get("on_done")
                if callable(callback):
                    try:
                        callback(False, "Проект изменён")
                    except Exception:
                        pass

    # -------------------------------------------------- владение
    # Владение ограничивает жизненный цикл (ensure/retain/release) и
    # полную замену текста, но не точечные intent-правки: один
    # resolved-документ одновременно показывают base и item_browser.
    def _resolved_owner_map(self):
        owners = self.__dict__.get("_resolved_tab_owners")
        if owners is None:
            owners = {}
            self._resolved_tab_owners = owners
        return owners

    def _resolved_owner(self, tab_id):
        tab_id = str(tab_id or "")
        owners = self._resolved_owner_map()
        if tab_id in owners:
            return owners[tab_id]
        window = getattr(self, "window", None)
        if window is None:
            return ""
        editor = getattr(window, "editor", None)
        if editor is None:
            return ""
        return str(editor.owner_of(tab_id) or "")

    def _resolved_owner_allows(self, tab_id, owner):
        if not owner:
            return True
        stored = self._resolved_owner(tab_id)
        return not stored or stored == str(owner)

    def _remember_resolved_owner(self, tab_id, owner):
        owner = PLATFORM_OWNER if not owner else str(owner)
        tab_id = str(tab_id or "")
        owners = self._resolved_owner_map()
        if not owners.get(tab_id):
            owners[tab_id] = owner

    def _clear_resolved_owner(self, tab_id):
        self._resolved_owner_map().pop(str(tab_id or ""), None)

    def _check_resolved_owner(self, tab_id, owner):
        if self._resolved_owner_allows(tab_id, owner):
            self._remember_resolved_owner(tab_id, owner)
            return True
        try:
            self.log(
                "Resolved: вкладка %s принадлежит другому владельцу"
                % (tab_id,)
            )
        except Exception:
            pass
        return False

    def _check_resolved_open(self, tab_id, owner):
        """Разрешить показать resolved-документ, не меняя владельца.

        Владение ограничивает правку документа, а не его просмотр:
        например, ``item_browser`` переходит к объявлению в
        ``system.ltx``, который собрал ``base``. Открытие чужой вкладки
        не делает документ своим; владелец закрепляется только за
        первой вкладкой/документом.
        """
        tab_id = str(tab_id or "")
        if not owner:
            return True
        if not self._resolved_owner(tab_id):
            self._remember_resolved_owner(tab_id, owner)
        return True

    def _editor_tab_owner(self, tab_id, owner):
        """Владелец для EditorTabs: существующую вкладку не переприсваиваем."""
        if self.window is None:
            return owner
        editor = getattr(self.window, "editor", None)
        if editor is None:
            return owner
        stored = str(editor.owner_of(tab_id) or "")
        return stored or owner

    def _on_tab_closed(self, tab_id):
        self.close_section_cards(tab_id)
        document = self._resolved_documents.get(str(tab_id))
        if document is None:
            self._clear_resolved_owner(tab_id)
            return
        document.unbind_view()
        if document.can_drop():
            self._resolved_documents.pop(str(tab_id), None)
            self._clear_resolved_owner(tab_id)

    def _refresh_orphan_resolved_tab(self, tab_id, view):
        """Перерезолвить открытую resolved-вкладку из активного проекта.

        Если файл вкладки входит в лес нового проекта, он собирается
        заново с проектным overlay. Возвращает ``True``, если обновление
        поставлено в очередь или выполнено.
        """
        if not self.project.is_active or self.window is None:
            return False

        root_path = getattr(view, "root_path", None)
        if not root_path:
            return False
        path = Path(root_path)

        forest = self.workspace.forest
        if forest is None:
            return False

        roots = self.workspace.roots_for([path])
        if not roots:
            return False

        if self.paths.key(path) not in {
            self.paths.key(root) for root in roots
        }:
            return False

        resolve = self.services.resolve
        is_xml = path.suffix.lower() == ".xml"
        assemble = resolve.assemble_resolved
        resolve_xml = resolve.resolve_xml if is_xml else None

        config_dir = self.workspace.config_dir or Path(
            getattr(forest, "scan_dir", "") or ""
        )
        overlay = self.project_overlay()
        project_id = str(getattr(self.project.active, "id", ""))
        title = "[Res]%s" % path.name
        document_format = "xml" if is_xml else "ltx"

        def work(log):
            if is_xml:
                result = resolve_xml(
                    path,
                    config_dir,
                    log=log,
                    overlay=overlay,
                )
                return (
                    result.text,
                    tuple(result.line_sources or ()),
                )
            return assemble(
                path,
                forest,
                config_dir,
                log=log,
                overlay=overlay,
            )

        def done(result, err):
            if err is not None:
                self.log(
                    "Проект: не удалось обновить вкладку %s: %s"
                    % (title, err)
                )
                return
            if result is None:
                return
            if not self.project.is_active:
                return
            if str(getattr(self.project.active, "id", "")) != project_id:
                return

            editor = getattr(self.window, "editor", None)
            if editor is None:
                return
            current = editor.get_tab(tab_id)
            if current is None:
                return

            text, sources = result
            document = self._resolved_documents.get(tab_id)
            if document is not None:
                document.apply(
                    ResetIntent(
                        text,
                        line_sources=sources,
                        saved_text=text,
                        original_text=text,
                        persist=False,
                    )
                )
            else:
                document = self._ensure_resolved_document(
                    tab_id,
                    root_path=path,
                    title=title,
                    text=text,
                    line_sources=sources,
                    document_format=document_format,
                )
            if document is None:
                return

            if getattr(current, "document", None) is not document:
                current.bind_document(document)
            supported = getattr(current, "set_editing_supported", None)
            if callable(supported):
                supported(True)
            setter = getattr(current, "set_editable", None)
            if callable(setter):
                setter(self.can_edit_documents())
            self._reload_resolved_view(
                current,
                document.current_text,
                document.line_sources,
                document.root_path,
                change_ranges=self._resolved_change_ranges(document.tab_id),
            )
            current.set_dirty_state(document.is_dirty)
            editor.set_tab_dirty(tab_id, document.is_dirty)
            set_tab_busy = getattr(editor, "set_tab_busy", None)
            if callable(set_tab_busy):
                set_tab_busy(tab_id, False)
            self.log("Проект: вкладка обновлена из проекта: %s" % title)

        self.tasks.run(
            work,
            on_done=done,
            on_log=self.log,
            operation_key="platform.documents.reload:%s" % tab_id,
            title="Обновление документа: %s" % title,
            owner=PLATFORM_OWNER,
        )
        return True

    def _ensure_resolved_document(
        self,
        tab_id,
        root_path=None,
        title="",
        text="",
        line_sources=(),
        retain=False,
        document_format="ltx",
    ):
        """Вернуть живой документ, создав его из черновика или текста."""
        tab_id = str(tab_id or "")
        if not tab_id:
            return None

        document = self._resolved_documents.get(tab_id)
        if document is None:
            draft = (
                self.project.get_resolved_draft(tab_id)
                if self.project.is_active
                else None
            )
            if draft is not None:
                root_path = draft.root_path
                title = draft.title or title
                text = draft.current_text
                saved_text = draft.saved_text
                original_text = draft.original_text
                line_sources = draft.line_sources or line_sources
            else:
                saved_text = None
                original_text = None

            if root_path is None:
                return None

            document = ResolvedDocumentSession(
                tab_id,
                root_path,
                title or ("[Res]%s" % Path(root_path).name),
                text,
                line_sources=line_sources,
                saved_text=saved_text,
                original_text=original_text,
                events=self.events,
                persist=self._persist_resolved_document,
                save=self._save_resolved_document_state,
                log_fn=self.log,
                document_format=document_format,
            )
            self._resolved_documents[tab_id] = document
            # Вкладка снова привязана к документу — она готова к правке.
            if self.window is not None:
                editor = getattr(self.window, "editor", None)
                set_tab_busy = getattr(editor, "set_tab_busy", None)
                if callable(set_tab_busy):
                    set_tab_busy(tab_id, False)

        if retain:
            document.retain()
        return document

    def ensure_resolved_document(
        self,
        tab_id,
        root_path,
        title="",
        text="",
        line_sources=(),
        document_format="ltx",
        owner=None,
    ):
        """Публичная точка создания/получения документа для модулей."""
        if not self._check_resolved_owner(tab_id, owner):
            return None
        document = self._ensure_resolved_document(
            tab_id,
            root_path=root_path,
            title=title,
            text=text,
            line_sources=line_sources,
            document_format=document_format,
        )
        if (
            document is not None
            and text
            and not document.is_dirty
            and not document.has_changes
            and str(text) != document.current_text
        ):
            # Свежий резолв (например, после создания нового файла)
            # обновляет только чистый документ без сохранённых правок.
            if self.project.is_active:
                try:
                    self.project.remove_resolved_draft(document.tab_id)
                except Exception:
                    pass
            document.apply(
                ResetIntent(
                    text,
                    line_sources=line_sources,
                    saved_text=text,
                    original_text=text,
                    persist=False,
                )
            )
            view = (
                self.window.editor.get_tab(document.tab_id)
                if self.window is not None
                else None
            )
            if view is not None and hasattr(view, "set_content"):
                self._reload_resolved_view(
                    view,
                    document.current_text,
                    document.line_sources,
                    document.root_path,
                    change_ranges=self._resolved_change_ranges(
                        document.tab_id
                    ),
                )
                view.set_dirty_state(False)
        return document

    def _resolved_change_ranges(self, tab_id):
        if not self.project.is_active:
            return None
        draft = self.project.get_resolved_draft(tab_id)
        if draft is None:
            return None
        ranges = draft.change_ranges
        if (
            not ranges
            and str(draft.original_text or "")
            != str(draft.current_text or "")
        ):
            # Карта могла не посчитаться линейным diff на большом тексте.
            # Фоновая задача пересчитает её семантически и обновит вид.
            self._schedule_resolved_change_map(tab_id)
        return ranges

    @staticmethod
    def _reload_resolved_view(
        view,
        text,
        line_sources,
        root_path,
        change_ranges=None,
    ):
        """Перезалить текст вкладки, сохранив прокрутку и курсор."""
        widget = getattr(view, "editor", None)
        first_line = 0
        cursor = (0, 0)
        if widget is not None:
            try:
                first_line = widget.firstVisibleLine()
                cursor = widget.getCursorPosition()
            except Exception:
                pass

        view.set_content(
            text,
            line_sources,
            root_path,
            change_ranges=change_ranges,
        )

        if widget is not None:
            try:
                widget.setFirstVisibleLine(first_line)
                widget.setCursorPosition(cursor[0], cursor[1])
            except Exception:
                pass

    def _persist_resolved_document(self, document):
        if not self.project.is_active:
            return False
        try:
            self.project.update_resolved_draft(
                document.tab_id,
                document.root_path,
                document.title,
                document.original_text,
                document.current_text,
                line_sources=document.line_sources,
                sources_edit=document.take_sources_edit(),
            )
        except ProjectError as exc:
            self.log(
                "Проект: не удалось обновить resolved-черновик: %s" % exc
            )
            return False

        # Кеш резолва не сбрасываем: правка ещё не сохранена, а ключ
        # учитывает overlay. Инвалидация выполняется при сохранении.
        self._mark_patch_preview_stale()
        try:
            self._update_project_status()
        except Exception as exc:
            self.log("Проект: не удалось обновить статус: %s" % exc)
        return True

    def _save_resolved_document_state(self, document):
        if not self.project.is_active:
            self.set_status(
                "Создайте проект, чтобы сохранять изменения",
                7000,
            )
            return False
        try:
            self.project.save_resolved_draft(
                document.tab_id,
                document.current_text,
                defer_change_map=True,
            )
        except ProjectError as exc:
            self.show_error(str(exc))
            return False
        self._schedule_resolved_change_map(document.tab_id)

        try:
            self._invalidate_paths(
                [document.root_path],
                mark_preview_stale=False,
            )
        except Exception as exc:
            self.log("Проект: не удалось сбросить кэш резолва: %s" % exc)

        if self.window is not None:
            try:
                self.window.editor.mark_tab_clean(
                    document.tab_id,
                    document.current_text,
                )
            except Exception as exc:
                self.log("Проект: не удалось обновить вкладку: %s" % exc)

        self.set_status("Resolved сохранён в проекте", 5000)
        self.log(
            "Проект: сохранён resolved-черновик %s" % document.tab_id
        )
        try:
            self._update_project_status()
        except Exception as exc:
            self.log("Проект: не удалось обновить статус: %s" % exc)
        return True

    def resolved_document(self, tab_id):
        """Живой документ по id вкладки (или ``None``)."""
        return self._resolved_documents.get(str(tab_id or ""))

    def _get_or_restore_document(self, tab_id, document_format="ltx"):
        """Документ из реестра или восстановленный из черновика проекта."""
        tab_id = str(tab_id or "")
        document = self._resolved_documents.get(tab_id)
        if document is not None:
            return document
        draft = (
            self.project.get_resolved_draft(tab_id)
            if self.project.is_active
            else None
        )
        if draft is None:
            return None
        return self._ensure_resolved_document(
            tab_id,
            draft.root_path,
            draft.title,
            draft.current_text,
            draft.line_sources,
            document_format=document_format,
        )

    def has_resolved_document(self, tab_id):
        return str(tab_id or "") in self._resolved_documents

    def resolved_document_title(self, tab_id):
        tab_id = str(tab_id or "")
        document = self._resolved_documents.get(tab_id)
        if document is not None:
            return document.title
        draft = (
            self.project.get_resolved_draft(tab_id)
            if self.project.is_active
            else None
        )
        return draft.title if draft is not None else ""

    def retain_resolved_document(self, tab_id, owner=None):
        if not self._check_resolved_owner(tab_id, owner):
            return False
        document = self._get_or_restore_document(tab_id)
        if document is not None:
            document.retain()
            return True
        return False

    def release_resolved_document(self, tab_id, owner=None):
        tab_id = str(tab_id or "")
        if not self._check_resolved_owner(tab_id, owner):
            return False
        document = self._resolved_documents.get(tab_id)
        if document is None:
            self._clear_resolved_owner(tab_id)
            return False
        document.release()
        if document.can_drop():
            self._resolved_documents.pop(tab_id, None)
            self._clear_resolved_owner(tab_id)
        return True

    def _flush_resolved_view(self, tab_id):
        """Зафиксировать отложенный текст вкладки перед внешней правкой."""
        if self.window is None:
            return
        editor = getattr(self.window, "editor", None)
        getter = getattr(editor, "get_tab", None)
        view = getter(str(tab_id or "")) if callable(getter) else None
        flush = getattr(view, "flush_pending", None)
        if callable(flush):
            try:
                flush()
            except Exception:
                logger.exception(
                    "Не удалось зафиксировать resolved-вкладку %s",
                    tab_id,
                )

    def apply_resolved_line_edit(
        self,
        tab_id,
        action,
        line_number,
        text="",
        owner=None,
    ):
        """Единственная точка правки resolved-документа из модуля.

        Точечная правка доступна любому модулю: документ общий для
        представлений (например, base и item_browser), а очередь и
        ревизии сериализуют изменения.
        """
        self._flush_resolved_view(tab_id)
        document = self._get_or_restore_document(tab_id)
        if document is None:
            return False
        ok = document.apply(
            LineEditIntent(action, line_number, text)
        )
        if ok and self.window is not None:
            self.window.editor.set_tab_dirty(
                document.tab_id,
                document.is_dirty,
            )
        return ok

    def apply_resolved_field_edit(self, tab_id, section, key, value, owner=None):
        self._flush_resolved_view(tab_id)
        document = self._get_or_restore_document(tab_id)
        if document is None:
            return False
        ok = document.apply(
            FieldEditIntent(section, key, value)
        )
        if ok and self.window is not None:
            self.window.editor.set_tab_dirty(
                document.tab_id,
                document.is_dirty,
            )
        return ok

    def rename_resolved_field(
        self,
        tab_id,
        section,
        old_key,
        new_key,
        value,
        owner=None,
    ):
        self._flush_resolved_view(tab_id)
        document = self._get_or_restore_document(tab_id)
        if document is None:
            return False
        ok = document.apply(
            RenameFieldIntent(
                section,
                old_key,
                new_key,
                value,
            )
        )
        if ok and self.window is not None:
            self.window.editor.set_tab_dirty(
                document.tab_id,
                document.is_dirty,
            )
        return ok

    # -------------------------------------------------- фоновые правки полей
    def apply_resolved_line_edit_async(
        self,
        tab_id,
        action,
        line_number,
        text="",
        section="",
        on_done=None,
        owner=None,
    ):
        """Поставить правку строки в фоновую очередь.

        Worker готовит новый текст и источники; UI применяет готовый
        ``LineEditIntent`` с проверкой ревизии. Если ``section`` задана,
        полный LTX-индекс для её поиска не строится.
        """
        return self._enqueue_resolved_edit(
            tab_id,
            {
                "kind": "line",
                "action": str(action or ""),
                "line_number": int(line_number),
                "text": str(text or ""),
                "section": str(section or ""),
            },
            on_done,
            owner=owner,
        )

    def apply_resolved_field_edit_async(
        self,
        tab_id,
        section,
        key,
        value,
        on_done=None,
        owner=None,
    ):
        """Поставить правку поля в фоновую очередь.

        Тяжёлый разбор LTX и вычисление нового текста выполняются в
        рабочем потоке; в UI-потоке остаётся только короткая фиксация
        результата в документе и представлении.
        """
        return self._enqueue_resolved_edit(
            tab_id,
            {
                "kind": "field",
                "section": str(section or ""),
                "key": str(key or ""),
                "value": str(value),
            },
            on_done,
            owner=owner,
        )

    def rename_resolved_field_async(
        self,
        tab_id,
        section,
        old_key,
        new_key,
        value,
        on_done=None,
        owner=None,
    ):
        return self._enqueue_resolved_edit(
            tab_id,
            {
                "kind": "rename",
                "section": str(section or ""),
                "old_key": str(old_key or ""),
                "new_key": str(new_key or ""),
                "value": str(value),
            },
            on_done,
            owner=owner,
        )

    def _enqueue_resolved_edit(self, tab_id, job, on_done=None, owner=None):
        tab_id = str(tab_id or "")
        if not tab_id:
            return False
        job = dict(job)
        job["attempts"] = 0
        job["on_done"] = on_done
        job["owner"] = owner
        self._resolved_edit_queues.setdefault(tab_id, []).append(job)
        self._pump_resolved_edit_queue(tab_id)
        try:
            self._update_project_status()
        except Exception as exc:
            self.log("Проект: не удалось обновить статус: %s" % exc)
        return True

    def _pump_resolved_edit_queue(self, tab_id):
        if tab_id in self._resolved_edit_active:
            return
        queue = self._resolved_edit_queues.get(tab_id)
        if not queue:
            self._resolved_edit_queues.pop(tab_id, None)
            return

        self._resolved_edit_active.add(tab_id)
        self._start_resolved_edit_job(tab_id, queue.pop(0))

    def _start_resolved_edit_job(self, tab_id, job):
        self._flush_resolved_view(tab_id)
        document = self._get_or_restore_document(tab_id)
        if document is None:
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                "Resolved-документ не найден",
            )
            return

        if document.is_xml:
            # Карточка предмета работает с LTX; для XML-документа
            # сохраняем прежнее синхронное поведение.
            self._apply_resolved_edit_sync(document, job)
            return

        text = document.current_text
        sources = tuple(document.line_sources)
        revision = document.revision
        parsed = document.parsed_document()

        if job.get("kind") == "line":
            action = job.get("action", "")
            line_number = int(job.get("line_number", 0))
            body = job.get("text", "")
            section = job.get("section", "")

            def work(_log):
                return prepare_line_edit(
                    text,
                    sources,
                    action,
                    line_number,
                    body,
                    parsed=parsed,
                    section=section,
                )

            operation_key = (
                "platform.documents.line-edit:%s:%d"
                % (tab_id, line_number)
            )
            title = "Правка строки: %s" % (document.title or tab_id)
        else:
            if job.get("kind") == "rename":
                section = job.get("section", "")
                key = job.get("new_key", "")
                old_key = job.get("old_key", "")
            else:
                section = job.get("section", "")
                key = job.get("key", "")
                old_key = None
            value = job.get("value", "")

            def work(_log):
                executor = getattr(self, "process_executor", None)
                wanted_key = old_key if old_key is not None else key
                needs_parse = parsed is None or old_key is not None
                if parsed is not None and not needs_parse:
                    needs_parse = parsed.field_line(
                        section,
                        wanted_key,
                    ) <= 0
                if (
                    executor is not None
                    and needs_parse
                    and len(text) >= FIELD_EDIT_PROCESS_MIN_CHARS
                ):
                    payload = (
                        text,
                        sources,
                        section,
                        key,
                        value,
                        old_key,
                        parsed,
                    )
                    return executor.map(
                        prepare_field_edit_job,
                        [payload],
                        chunksize=1,
                        label="Правка документа",
                    )[0]
                return prepare_field_edit(
                    text,
                    sources,
                    section,
                    key,
                    value,
                    old_key=old_key,
                    parsed=parsed,
                )

            operation_key = "platform.documents.edit:%s:%s" % (
                tab_id,
                section.lower(),
            )
            title = "Правка документа: %s" % (document.title or tab_id)

        def done(prepared, error):
            self._on_resolved_edit_prepared(
                tab_id,
                job,
                document,
                revision,
                prepared,
                error,
            )

        try:
            self.tasks.run(
                work,
                on_done=done,
                operation_key=operation_key,
                title=title,
                owner=PLATFORM_OWNER,
            )
        except Exception as exc:
            self._finish_resolved_edit(tab_id, job, False, str(exc))

    def _apply_resolved_edit_sync(self, document, job):
        tab_id = document.tab_id
        if job.get("kind") == "line":
            ok = document.apply(
                LineEditIntent(
                    job.get("action", ""),
                    int(job.get("line_number", 0)),
                    job.get("text", ""),
                )
            )
        elif job.get("kind") == "rename":
            ok = document.apply(
                RenameFieldIntent(
                    job.get("section", ""),
                    job.get("old_key", ""),
                    job.get("new_key", ""),
                    job.get("value", ""),
                )
            )
        else:
            ok = document.apply(
                FieldEditIntent(
                    job.get("section", ""),
                    job.get("key", ""),
                    job.get("value", ""),
                )
            )
        if ok and self.window is not None:
            self.window.editor.set_tab_dirty(
                document.tab_id,
                document.is_dirty,
            )
        self._finish_resolved_edit(tab_id, job, bool(ok), None)

    def _on_resolved_edit_prepared(
        self,
        tab_id,
        job,
        document,
        revision,
        prepared,
        error,
    ):
        if error is not None:
            self._finish_resolved_edit(tab_id, job, False, str(error))
            return

        # Если пользователь печатал в resolved-вкладке, пока считалась
        # правка, сначала фиксируем его текст. Ревизия изменится, и
        # правка будет пересчитана по актуальному состоянию.
        self._flush_resolved_view(tab_id)

        current = self._resolved_documents.get(tab_id)
        if current is not document or document.revision != revision:
            job["attempts"] = int(job.get("attempts", 0)) + 1
            if job["attempts"] <= 5:
                self._start_resolved_edit_job(tab_id, job)
                return
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                "Документ изменился во время фоновой правки",
            )
            return

        try:
            ok = document.apply(
                LineEditIntent(
                    prepared.action,
                    prepared.line_number,
                    prepared.body,
                    section=prepared.section,
                    prepared=(prepared.new_text, prepared.new_sources),
                    parsed=prepared.parsed,
                )
            )
        except Exception as exc:
            self._finish_resolved_edit(tab_id, job, False, str(exc))
            return

        if ok and self.window is not None:
            self.window.editor.set_tab_dirty(
                document.tab_id,
                document.is_dirty,
            )
        self._finish_resolved_edit(tab_id, job, bool(ok), None)

    def _finish_resolved_edit(self, tab_id, job, ok, error):
        self._resolved_edit_active.discard(tab_id)
        callback = job.get("on_done")
        if callable(callback):
            try:
                callback(bool(ok), None if ok else error)
            except Exception:
                try:
                    self.log("Resolved: ошибка обработчика фоновой правки")
                except Exception:
                    pass
        QTimer.singleShot(
            0,
            lambda: self._pump_resolved_edit_queue(tab_id),
        )
        try:
            self._update_project_status()
        except Exception as exc:
            self.log("Проект: не удалось обновить статус: %s" % exc)
        # «Сформировать патч» мог ждать, пока правка документа доедет
        # до проектного черновика.
        self._resume_patch_preview_after_save(self.project.active, None)

    def undo_resolved_document(self, tab_id, owner=None):
        document = self._get_or_restore_document(tab_id)
        return bool(
            document is not None and document.apply(UndoIntent())
        )

    def redo_resolved_document(self, tab_id, owner=None):
        document = self._get_or_restore_document(tab_id)
        return bool(
            document is not None and document.apply(RedoIntent())
        )

    def resolved_section_at_line(self, tab_id, line_number):
        document = self._get_or_restore_document(tab_id)
        if document is None:
            return None
        return document.section_at_line(line_number)

    def item_entry(self, tab_id, section):
        """Текущая проекция предмета из документа (для карточки).

        Локализация читается вместе с черновиками проекта: отображаемый
        текст должен совпадать с XML, который будет сохранён в патч.
        """
        document = self._get_or_restore_document(tab_id)
        if document is None or self._forest is None:
            return None
        if self.items is None:
            raise RuntimeError("PlatformApi не получил item feature service")

        overlay = (
            self.project_overlay()
            if self.project.is_active
            else None
        )

        block = document.section_block(section)
        if block is not None:
            block_text, offset = block
            return self.items.build_item_entry_from_block(
                self._forest,
                block_text,
                section,
                offset,
                overlay=overlay,
            )

        return self.items.build_item_entry(
            self._forest,
            document.current_text,
            section,
            overlay=overlay,
        )

    def open_item_card_at_cursor(self):
        if self.window is None:
            return False
        view = self.window.editor.currentWidget()
        section = getattr(view, "section_at_cursor", None)
        if not callable(section):
            self.set_status(
                "Карточка предмета доступна только в resolved-вкладке",
                5000,
            )
            return False
        section_name = section()
        if not section_name:
            self.set_status("Курсор не находится в секции LTX", 5000)
            return False
        document = getattr(view, "document", None)
        tab_id = getattr(document, "tab_id", "")
        if not tab_id:
            return False
        return self.dispatch_action(
            Events.ITEM_CARD_REQUESTED,
            ItemCardRequest(
                tab_id=tab_id,
                section=section_name,
                line_number=getattr(view, "cursor_line", lambda: 0)(),
            ),
        )



    def resolved_draft(self, tab_id):
        # Живой документ — более свежий источник, чем проектный черновик:
        # он содержит несохранённые правки и ту же карту источников, что
        # видят все представления.
        document = self._resolved_documents.get(str(tab_id or ""))
        if document is not None:
            return document.snapshot()
        if not self.project.is_active:
            return None
        draft = self.project.get_resolved_draft(tab_id)
        if draft is None:
            return None
        return ResolvedDraftInfo(
            text=draft.current_text,
            saved_text=draft.saved_text,
            original_text=draft.original_text,
            line_sources=tuple(draft.line_sources or ()),
        )

    def update_resolved_draft(
        self,
        tab_id,
        root_path,
        title,
        original_text,
        current_text,
        line_sources=(),
        line_edit=None,
        owner=None,
    ):
        if not self.project.is_active:
            self.set_status(
                "Создайте проект, чтобы изменять файлы",
                7000,
            )
            return False
        if not self._check_resolved_owner(tab_id, owner):
            return False

        document = self._ensure_resolved_document(
            tab_id,
            root_path=root_path,
            title=title,
            text=current_text,
            line_sources=line_sources,
        )
        if document is None:
            return False

        if line_edit is not None:
            return self.apply_resolved_line_edit(
                tab_id,
                line_edit.action,
                line_edit.line_number,
                line_edit.text,
                owner=owner,
            )

        # Полная замена допустима, но не должна затирать более свежий
        # текст, если документ уже изменился из другой поверхности.
        if document.current_text == str(current_text or ""):
            return True
        return document.apply(
            ReplaceTextIntent(
                current_text,
                line_sources=line_sources,
                atomic=True,
            )
        )

    def sync_resolved_tab(self, tab_id, text, line_sources, root_path,
                          owner=None):
        """Обновить открытую resolved-вкладку без переключения на неё."""
        if not self._check_resolved_owner(tab_id, owner):
            return False
        document = self._resolved_documents.get(str(tab_id or ""))
        if document is not None:
            document.apply(
                ReplaceTextIntent(
                    text,
                    line_sources=line_sources,
                    persist=False,
                    atomic=False,
                )
            )

        if self.window is None:
            return
        editor = getattr(self.window, "editor", None)
        if editor is None:
            return

        getter = getattr(editor, "get_tab", None)
        view = getter(tab_id) if callable(getter) else None
        if view is None or not hasattr(view, "set_content"):
            return

        first_line = 0
        cursor = (0, 0)
        widget = getattr(view, "editor", None)
        if widget is not None:
            try:
                first_line = widget.firstVisibleLine()
                cursor = widget.getCursorPosition()
            except Exception:
                pass

        view.set_content(
            text,
            line_sources,
            root_path,
            change_ranges=(
                self._resolved_change_ranges(document.tab_id)
                if document is not None
                else None
            ),
        )
        if document is not None:
            view.set_dirty_state(document.is_dirty)

        if widget is not None:
            try:
                widget.setFirstVisibleLine(first_line)
                widget.setCursorPosition(cursor[0], cursor[1])
            except Exception:
                pass


    def open_resolved_tab(self, tab_id, title, text, line_sources, root_path,
                          line_number=None, request_id=None, owner=None):
        """Открыть (или сфокусировать) вкладку живого resolved-документа."""
        if self.window is None:
            return

        request_id = self._resolve_file_request_id(
            root_path,
            request_id,
            claim=True,
        )
        tab_id = str(tab_id or "")
        if not self._check_resolved_open(tab_id, owner):
            return False
        existing_widget = self.window.editor.get_tab(tab_id)
        from ..editor import ResolvedView

        if isinstance(existing_widget, ResolvedView):
            document = self._get_or_restore_document(tab_id)
            if document is None:
                document = self._ensure_resolved_document(
                    tab_id,
                    root_path=root_path,
                    title=title,
                    text=text,
                    line_sources=line_sources,
                )
            if document is not None:
                if existing_widget.document is not document:
                    existing_widget.bind_document(document)
                if (
                    not document.is_dirty
                    and not document.has_changes
                    and str(text) != document.current_text
                ):
                    if self.project.is_active:
                        self.project.remove_resolved_draft(tab_id)
                    document.apply(
                        ResetIntent(
                            text,
                            line_sources=line_sources,
                            saved_text=text,
                            original_text=text,
                            persist=False,
                        )
                    )
                    self._reload_resolved_view(
                        existing_widget,
                        document.current_text,
                        document.line_sources,
                        document.root_path,
                        change_ranges=self._resolved_change_ranges(tab_id),
                    )
                    existing_widget.set_dirty_state(False)
            existing_widget.set_change_ranges(
                self._resolved_change_ranges(tab_id)
            )
            self._wire_section_card(existing_widget, tab_id)
            self.window.editor.open_tab(
                tab_id,
                title,
                existing_widget,
                source_path=str(root_path),
                request_id=request_id,
                owner=self._editor_tab_owner(tab_id, owner),
            )
            if line_number is not None:
                existing_widget.goto_line(int(line_number))
            return

        document = self._ensure_resolved_document(
            tab_id,
            root_path=root_path,
            title=title,
            text=text,
            line_sources=line_sources,
        )
        if document is None:
            self.show_error(
                "Не удалось открыть resolved-документ: %s" % tab_id
            )
            return

        started = time.perf_counter()
        view = ResolvedView(
            hint_attach=self.attach_text_hints,
            lexer_operation=self.on_lexer_operation,
        )

        view.set_editable(self.can_edit_documents())
        view.set_content(
            document.current_text,
            document.line_sources,
            document.root_path,
            change_ranges=self._resolved_change_ranges(tab_id),
        )
        view.bind_document(document)
        view.set_dirty_state(document.is_dirty)
        content_elapsed = time.perf_counter() - started

        view.source_activated.connect(
            lambda path, search: self.request_open_file_with_search(path, search)
        )
        view.source_raw_activated.connect(
            lambda path, search: self.request_open_file_raw_with_search(
                path,
                search,
            )
        )
        view.diagnostic.connect(lambda msg: self.log("[resolved] %s" % msg))
        view.diagnostic.connect(lambda msg: self.set_status(msg, 8000))
        view.lexer_status.connect(self.on_lexer_status)
        view.save_requested.connect(
            lambda tid=tab_id: self.save_resolved_document(tid)
        )
        view.dirty_changed.connect(
            lambda dirty, tid=tab_id: self.window.editor.set_tab_dirty(
                tid,
                dirty,
            )
        )
        view.item_requested.connect(
            lambda section, tid=tab_id, v=view: self._request_item_card(
                tid,
                section,
                v.cursor_line(),
            )
        )
        self._wire_section_card(view, tab_id)

        started = time.perf_counter()
        self.window.editor.open_tab(
            tab_id,
            title,
            view,
            source_path=root_path,
            request_id=request_id,
            owner=self._editor_tab_owner(tab_id, owner),
        )
        tab_elapsed = time.perf_counter() - started
        self._log_slow_view("resolved", title, content_elapsed, tab_elapsed)

        if document.is_dirty:
            self.window.editor.set_tab_dirty(tab_id, True)

        if line_number is not None:
            view.goto_line(int(line_number))

    def _request_item_card(self, tab_id, section, line_number):
        self.dispatch_action(
            Events.ITEM_CARD_REQUESTED,
            ItemCardRequest(
                tab_id=str(tab_id),
                section=str(section),
                line_number=int(line_number or 0),
            ),
        )

    def _wire_section_card(self, view, tab_id):
        if getattr(view, "_section_card_wired", False):
            return
        signal = getattr(view, "section_card_requested", None)
        if signal is None:
            return
        signal.connect(
            lambda section, tid=tab_id: self.open_section_card(tid, section)
        )
        view._section_card_wired = True

    def open_resolved_document(self, tab_id, line_number=None, owner=None):
        """Открыть или сфокусировать resolved-документ по id вкладки."""
        tab_id = str(tab_id or "")
        if not self._check_resolved_open(tab_id, owner):
            return False
        document = self._resolved_documents.get(tab_id)
        if document is None:
            draft = (
                self.project.get_resolved_draft(tab_id)
                if self.project.is_active
                else None
            )
            if draft is None:
                return False
            document = self._ensure_resolved_document(
                tab_id,
                draft.root_path,
                draft.title,
                draft.current_text,
                draft.line_sources,
            )
        if document is None:
            return False

        self.open_resolved_tab(
            tab_id,
            document.title,
            document.current_text,
            document.line_sources,
            document.root_path,
            line_number=line_number,
            owner=owner,
        )
        return True

    def open_xml_resolved_tab(self, tab_id, title, text, root_path,
                              line_sources=None, line_number=None,
                              request_id=None, owner=None):
        """Открыть XML-резолв в отдельной вкладке с панелью источников."""
        if self.window is None:
            return
        if not self._check_resolved_open(tab_id, owner):
            return False
        from ..editor import ResolvedView

        request_id = self._resolve_file_request_id(
            root_path,
            request_id,
            claim=True,
        )
        sources = list(line_sources or [])
        has_sources = any(src is not None for src in sources)
        started = time.perf_counter()

        document = self._get_or_restore_document(
            tab_id,
            document_format="xml",
        )
        if document is None:
            document = self._ensure_resolved_document(
                tab_id,
                root_path=root_path,
                title=title,
                text=text,
                line_sources=sources,
                document_format="xml",
            )
        if document is None:
            self.show_error(
                "Не удалось открыть XML-resolved-документ: %s" % tab_id
            )
            return

        existing_widget = self.window.editor.get_tab(tab_id)
        if isinstance(existing_widget, ResolvedView):
            if existing_widget.document is not document:
                existing_widget.bind_document(document)
            if (
                not document.is_dirty
                and not document.has_changes
                and str(text) != document.current_text
            ):
                if self.project.is_active:
                    # Свежий XML-резолв заменяет только чистый черновик.
                    try:
                        self.project.remove_resolved_draft(tab_id)
                    except Exception:
                        pass
                document.apply(
                    ResetIntent(
                        text,
                        line_sources=sources,
                        saved_text=text,
                        original_text=text,
                        persist=False,
                    )
                )
                self._reload_resolved_view(
                    existing_widget,
                    document.current_text,
                    document.line_sources,
                    document.root_path,
                    change_ranges=self._resolved_change_ranges(tab_id),
                )
            existing_widget.set_dirty_state(document.is_dirty)
            existing_widget.set_change_ranges(
                self._resolved_change_ranges(tab_id)
            )
            self.window.editor.open_tab(
                tab_id,
                title,
                existing_widget,
                source_path=str(root_path),
                request_id=request_id,
                owner=self._editor_tab_owner(tab_id, owner),
            )
            if line_number is not None:
                existing_widget.goto_line(int(line_number))
            return

        view = ResolvedView(
            hint_attach=self.attach_text_hints,
            lexer_operation=self.on_lexer_operation,
        )

        view.set_editable(self.can_edit_documents())
        view.set_content(
            document.current_text,
            document.line_sources,
            str(document.root_path),
            sources_visible=has_sources,
            change_ranges=self._resolved_change_ranges(tab_id),
        )
        view.bind_document(document)
        view.set_dirty_state(document.is_dirty)
        content_elapsed = time.perf_counter() - started

        view.source_activated.connect(
            lambda path, search: self.request_open_file_with_search(path, search)
        )
        view.source_raw_activated.connect(
            lambda path, search: self.request_open_file_raw_with_search(path, search)
        )
        view.diagnostic.connect(lambda msg: self.log("[xml-resolved] %s" % msg))
        view.diagnostic.connect(lambda msg: self.set_status(msg, 8000))
        view.lexer_status.connect(self.on_lexer_status)
        view.save_requested.connect(
            lambda tid=tab_id: self.save_resolved_document(tid)
        )
        view.dirty_changed.connect(
            lambda dirty, tid=tab_id: self.window.editor.set_tab_dirty(
                tid,
                dirty,
            )
        )

        started = time.perf_counter()
        self.window.editor.open_tab(
            tab_id,
            title,
            view,
            source_path=str(root_path),
            request_id=request_id,
            owner=self._editor_tab_owner(tab_id, owner),
        )
        tab_elapsed = time.perf_counter() - started
        self._log_slow_view("xml-resolved", title, content_elapsed, tab_elapsed)

        if document.is_dirty:
            self.window.editor.set_tab_dirty(tab_id, True)

        if line_number is not None:
            view.goto_line(int(line_number))


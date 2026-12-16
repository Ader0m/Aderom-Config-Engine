# -*- coding: utf-8 -*-
"""UI-контроллер живых resolved-документов и их вкладок.

Часть PlatformApi: связывает app-сессии документов с вкладками редактора.
"""

from __future__ import annotations

import time
from pathlib import Path

from app.documents import (
    BatchFieldEditIntent,
    ResolvedDocumentSession,
    FieldEditIntent,
    LineEditIntent,
    PreparedBatchTarget,
    PreparedFieldBatch,
    PreparedFieldEdit,
    PreparedLineEdit,
    RedoIntent,
    RenameFieldIntent,
    ReplaceTextIntent,
    ResetIntent,
    UndoIntent,
    FIELD_EDIT_PROCESS_MIN_CHARS,
    apply_line_edit as apply_document_line_edit,
    apply_line_operations_to_sources,
    prepare_field_batch_target_job,
    prepare_field_edit,
    prepare_field_edits_batch,
    prepare_field_edit_target_job,
    prepare_line_edit,
    prepare_line_edit_target_job,
)
from app.projects import ProjectError
from PyQt5.QtCore import QTimer
from sdk.features.items import ItemCardRequest
from sdk.features.documents import (
    ResolvedDraftInfo,
    normalize_document_format,
)
from sdk.contracts.events import Events, PLATFORM_OWNER

from ..platform.task_runner import TaskRunnerMixin
from ..platform.tasks import current_task, finished_task_elapsed


BATCH_PROGRESS_EVENT = "platform.documents.batch_progress"


class _ResolvedBatchHandle:
    """Handle отмены пакетной правки resolved-документа (SDK Protocol)."""

    def __init__(self, job):
        self._job = job

    def cancel(self):
        self._job["cancelled"] = True
        task = self._job.get("task_handle")
        if task is not None and task is not True and task is not False:
            try:
                task.cancel()
            except Exception:
                pass


class ResolvedDocumentMixin(TaskRunnerMixin):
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
        document_format = self._resolved_document_format(path)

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
            self.refresh_resolved_view(
                current,
                document.current_text,
                document.line_sources,
                document.root_path,
                change_ranges=self._resolved_change_ranges(document.tab_id),
                dirty=document.is_dirty,
            )
            editor.set_tab_dirty(tab_id, document.is_dirty)
            set_tab_busy = getattr(editor, "set_tab_busy", None)
            if callable(set_tab_busy):
                set_tab_busy(tab_id, False)
            self.log("Проект: вкладка обновлена из проекта: %s" % title)

        launched = self._run_task(
            work,
            done,
            on_log=self.log,
            operation_key="platform.documents.reload:%s" % tab_id,
            title="Обновление документа: %s" % title,
            owner=PLATFORM_OWNER,
            on_error=lambda exc: self.log(
                "Не удалось запустить обновление документа %s: %s"
                % (title, exc)
            ),
        )
        return launched is not False

    @staticmethod
    def _resolved_document_format(root_path, document_format=None):
        """Формат resolved-документа (единый алгоритм SDK)."""
        return normalize_document_format(root_path, document_format)

    def _ensure_resolved_document(
        self,
        tab_id,
        root_path=None,
        title="",
        text="",
        line_sources=(),
        retain=False,
        document_format=None,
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

            document_format = self._resolved_document_format(
                root_path,
                document_format,
            )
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
            self._schedule_change_map("resolved", tab_id)
        return ranges

    def refresh_resolved_view(
        self,
        view,
        text,
        line_sources,
        root_path,
        change_ranges=None,
        sources_visible=None,
        dirty=None,
    ):
        """Канонический вход обновления resolved-вкладки.

        Используется открытием, синхронизацией и перезагрузкой проекта:
        сохраняет ``change_ranges``, ``sources_visible``, dirty и viewport.
        """
        if view is None:
            return False
        view.refresh_resolved_view(
            text,
            line_sources,
            root_path,
            change_ranges=change_ranges,
            sources_visible=sources_visible,
            dirty=dirty,
        )
        return True

    def _persist_resolved_document(self, document, *, mark_preview_stale=True):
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
        if mark_preview_stale:
            self._mark_patch_preview_stale()
        try:
            self._update_project_status()
        except Exception as exc:
            self.log("Проект: не удалось обновить статус: %s" % exc)
        return True

    def _save_resolved_document_state(self, document):
        """Сохранить документ только через общую очередь проекта.

        Запись resolved JSON выполняет фоновый проход
        ``request_project_save``; здесь нельзя вызывать прямой
        ``save_resolved_draft`` в обход очереди.
        """
        if not self.project.is_active:
            self.set_status(
                "Создайте проект, чтобы сохранять изменения",
                7000,
            )
            return False
        return bool(self.save_resolved_document(document.tab_id))

    def resolved_document(self, tab_id):
        """Живой документ по id вкладки (или ``None``)."""
        return self._resolved_documents.get(str(tab_id or ""))

    def _get_or_restore_document(self, tab_id, document_format=None):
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
            document_format=self._resolved_document_format(
                draft.root_path,
                document_format,
            ),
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

    def apply_resolved_edits_async(
        self,
        tab_id,
        edits,
        *,
        on_done=None,
        on_progress=None,
        owner=None,
    ):
        """Атомарно применить пакет правок полей resolved-документа."""
        tab_id = str(tab_id or "")
        if not tab_id:
            return None
        try:
            normalized = tuple(
                (
                    str(edit.section or "").strip(),
                    str(edit.key or "").strip(),
                    str(edit.action or "set").lower(),
                    str(edit.value or ""),
                )
                for edit in tuple(edits or ())
            )
        except Exception as exc:
            self.log("Документ: некорректный пакет правок: %s" % exc)
            return None
        if not normalized:
            return None
        job = {
            "kind": "batch",
            "edits": normalized,
            "cancelled": False,
            "task_handle": None,
            "on_progress": on_progress,
            "progress_subscription": None,
        }
        handle = _ResolvedBatchHandle(job)
        if not self._enqueue_resolved_edit(
            tab_id,
            job,
            on_done,
            owner=owner,
        ):
            return None
        return handle

    def _enqueue_resolved_edit(self, tab_id, job, on_done=None, owner=None):
        tab_id = str(tab_id or "")
        if not tab_id:
            return False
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

        if job.get("kind") == "batch":
            self._start_resolved_batch_job(
                tab_id,
                job,
                document,
                text,
                sources,
                revision,
                parsed,
            )
            return

        if job.get("kind") == "line":
            action = job.get("action", "")
            line_number = int(job.get("line_number", 0))
            body = job.get("text", "")
            section = job.get("section", "")

            def work(_log):
                executor = getattr(self, "process_executor", None)
                if (
                    executor is not None
                    and len(text) >= FIELD_EDIT_PROCESS_MIN_CHARS
                ):
                    target = executor.map(
                        prepare_line_edit_target_job,
                        [(text, action, line_number, body, section)],
                        chunksize=1,
                        label="Правка строки документа",
                    )[0]
                    if target.action == "replace":
                        return PreparedLineEdit(
                            action=target.action,
                            line_number=target.line_number,
                            body=target.body,
                            new_text=target.new_text,
                            new_sources=sources,
                            parsed=None,
                            section=target.section,
                        )
                    new_text, new_sources = apply_document_line_edit(
                        text,
                        sources,
                        target.action,
                        target.line_number,
                        target.body,
                    )
                    return PreparedLineEdit(
                        action=target.action,
                        line_number=target.line_number,
                        body=target.body,
                        new_text=new_text,
                        new_sources=new_sources,
                        parsed=None,
                        section=target.section,
                    )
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
                    target = executor.map(
                        prepare_field_edit_target_job,
                        [(text, section, key, value, old_key)],
                        chunksize=1,
                        label="Правка документа",
                    )[0]
                    if target.action == "replace":
                        new_text = target.new_text
                        new_sources = sources
                    else:
                        new_text, new_sources = apply_document_line_edit(
                            text,
                            sources,
                            target.action,
                            target.line_number,
                            target.body,
                        )
                    return PreparedFieldEdit(
                        action=target.action,
                        line_number=target.line_number,
                        body=target.body,
                        new_text=new_text,
                        new_sources=new_sources,
                        parsed=None,
                        section=target.section,
                    )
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

        self._run_task(
            work,
            done,
            operation_key=operation_key,
            title=title,
            owner=PLATFORM_OWNER,
            on_error=lambda exc: self._finish_resolved_edit(
                tab_id,
                job,
                False,
                str(exc),
            ),
        )

    def _start_resolved_batch_job(
        self,
        tab_id,
        job,
        document,
        text,
        sources,
        revision,
        parsed,
    ):
        if job.get("cancelled"):
            self._finish_resolved_edit(tab_id, job, False, "Отменено")
            return
        edits = tuple(job.get("edits") or ())
        if not edits:
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                "Пакет правок пуст",
            )
            return
        on_progress = job.get("on_progress")
        token = object()
        if callable(on_progress):
            def _on_progress_event(payload):
                try:
                    event_token, done, total, message = payload
                except (TypeError, ValueError):
                    return
                if event_token is not token:
                    return
                try:
                    on_progress(
                        int(done),
                        int(total),
                        str(message or ""),
                    )
                except Exception:
                    pass

            try:
                job["progress_subscription"] = self.events.subscribe(
                    BATCH_PROGRESS_EVENT,
                    _on_progress_event,
                )
            except Exception:
                job["progress_subscription"] = None

        def report_progress(done, total, message):
            if not callable(on_progress):
                return
            try:
                self.events.publish(
                    BATCH_PROGRESS_EVENT,
                    (
                        token,
                        int(done),
                        int(total),
                        str(message or ""),
                    ),
                )
            except Exception:
                pass

        def should_stop():
            if job.get("cancelled"):
                return True
            handle = current_task()
            return bool(handle is not None and handle.is_cancelled)

        def work(_log):
            executor = getattr(self, "process_executor", None)
            if (
                executor is not None
                and len(text) >= FIELD_EDIT_PROCESS_MIN_CHARS
            ):
                report_progress(0, len(edits), "Планирование пакета правок")
                if should_stop():
                    raise RuntimeError("Операция отменена")
                target = executor.map(
                    prepare_field_batch_target_job,
                    [(text, edits)],
                    chunksize=1,
                    label="Пакетная правка документа",
                    should_stop=should_stop,
                )[0]
                line_count = text.count("\n") + 1
                new_sources = apply_line_operations_to_sources(
                    sources,
                    target.line_ops,
                    line_count,
                )
                report_progress(
                    len(edits),
                    len(edits),
                    "Пакет правок подготовлен",
                )
                return PreparedFieldBatch(
                    new_text=target.new_text,
                    new_sources=new_sources,
                    line_ops=target.line_ops,
                    sections=target.sections,
                )
            return prepare_field_edits_batch(
                text,
                sources,
                edits,
                parsed=parsed,
                progress=report_progress,
                should_stop=should_stop,
            )

        def done(prepared, error):
            self._on_resolved_batch_prepared(
                tab_id,
                job,
                document,
                revision,
                prepared,
                error,
            )

        operation_key = "platform.documents.batch:%s" % tab_id
        title = "Пакетная правка: %s" % (
            document.title or tab_id
        )
        handle = self._run_task(
            work,
            done,
            operation_key=operation_key,
            title=title,
            owner=PLATFORM_OWNER,
            on_error=lambda exc: self._finish_resolved_edit(
                tab_id,
                job,
                False,
                str(exc),
            ),
        )
        job["task_handle"] = handle
        if handle is False:
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                "Не удалось запустить пакетную правку",
            )

    def _on_resolved_batch_prepared(
        self,
        tab_id,
        job,
        document,
        revision,
        prepared,
        error,
    ):
        if job.get("cancelled"):
            self._finish_resolved_edit(tab_id, job, False, "Отменено")
            return
        if error is not None:
            self._finish_resolved_edit(tab_id, job, False, str(error))
            return
        if not isinstance(prepared, (PreparedFieldBatch, PreparedBatchTarget)):
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                "Пакетная правка не подготовлена",
            )
            return
        self._flush_resolved_view(tab_id)
        current = self._resolved_documents.get(tab_id)
        if current is None or not self.project.is_active:
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                "Проект или документ изменён",
            )
            return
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
            ok = document.apply(BatchFieldEditIntent(prepared))
        except Exception as exc:
            self._finish_resolved_edit(tab_id, job, False, str(exc))
            return
        if ok and self.window is not None:
            self.window.editor.set_tab_dirty(
                document.tab_id,
                document.is_dirty,
            )
        self._finish_resolved_edit(
            tab_id,
            job,
            bool(ok),
            None if ok else "Не удалось применить пакет правок",
        )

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
        subscription = job.pop("progress_subscription", None)
        if subscription is not None:
            try:
                subscription.unsubscribe()
            except Exception:
                pass
        callback = job.get("on_done")
        job["on_done"] = None
        job["task_handle"] = None
        job["on_progress"] = None
        job["progress_subscription"] = None
        job["edits"] = ()
        if callable(callback):
            try:
                callback(bool(ok), None if ok else error)
            except Exception:
                try:
                    self.log("Resolved: ошибка обработчика фоновой правки")
                except Exception:
                    pass
        job["cancelled"] = True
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

        view = editor.get_tab(str(tab_id or ""))
        if view is None:
            return

        effective_text = (
            document.current_text if document is not None else text
        )
        effective_sources = (
            document.line_sources if document is not None else line_sources
        )
        effective_root = (
            document.root_path if document is not None else root_path
        )
        self.refresh_resolved_view(
            view,
            effective_text,
            effective_sources,
            effective_root,
            change_ranges=(
                self._resolved_change_ranges(document.tab_id)
                if document is not None
                else None
            ),
            dirty=document.is_dirty if document is not None else None,
        )


    def _resolved_open_request_id(self, root_path, request_id=None):
        """request_id только этого открытия, не чужого запроса."""
        resolved = int(
            self._resolve_file_request_id(
                root_path,
                request_id,
                claim=False,
            )
            or 0
        )
        if resolved:
            pending = self._pending_file_actions.get(resolved)
            if pending is not None and pending[0] != self._path_key(root_path):
                return 0
        return resolved

    def open_resolved_tab(self, tab_id, title, text, line_sources, root_path,
                          line_number=None, request_id=None, owner=None,
                          document_format=None):
        """Единый вход открытия/фокуса resolved-вкладки (LTX и XML).

        ``document_format`` — ``"ltx"``/``"xml"``; ``None`` определяется
        по пути. Существующая вкладка сохраняет карту изменений,
        видимость источников, dirty и viewport.
        """
        if self.window is None:
            return False

        tab_id = str(tab_id or "")
        if not self._check_resolved_open(tab_id, owner):
            return False
        document_format = self._resolved_document_format(
            root_path,
            document_format,
        )
        existing_widget = self.window.editor.get_tab(tab_id)
        from ..editor import ResolvedView

        if isinstance(existing_widget, ResolvedView):
            document = self._get_or_restore_document(
                tab_id,
                document_format=document_format,
            )
            if document is None:
                document = self._ensure_resolved_document(
                    tab_id,
                    root_path=root_path,
                    title=title,
                    text=text,
                    line_sources=line_sources,
                    document_format=document_format,
                )
            refreshed = False
            if document is not None:
                if existing_widget.document is not document:
                    existing_widget.bind_document(document)
                    document_format = document.document_format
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
                    self.refresh_resolved_view(
                        existing_widget,
                        document.current_text,
                        document.line_sources,
                        document.root_path,
                        change_ranges=self._resolved_change_ranges(tab_id),
                        dirty=document.is_dirty,
                    )
                    refreshed = True
            if not refreshed:
                if document is not None:
                    existing_widget.set_dirty_state(document.is_dirty)
                existing_widget.set_change_ranges(
                    self._resolved_change_ranges(tab_id)
                )
            if document is None or not document.is_xml:
                self._wire_section_card(existing_widget, tab_id)
            effective_root = (
                document.root_path
                if document is not None and document.root_path is not None
                else root_path
            )
            request_id = self._resolved_open_request_id(
                effective_root,
                request_id,
            )
            opened = self.window.editor.open_tab(
                tab_id,
                title,
                existing_widget,
                source_path=str(effective_root),
                request_id=request_id,
                owner=self._editor_tab_owner(tab_id, owner),
            )
            if opened and line_number is not None:
                existing_widget.goto_line(int(line_number))
            return bool(opened)

        document = self._ensure_resolved_document(
            tab_id,
            root_path=root_path,
            title=title,
            text=text,
            line_sources=line_sources,
            document_format=document_format,
        )
        if document is None:
            self.show_error(
                "Не удалось открыть resolved-документ: %s" % tab_id
            )
            return False

        resolve_elapsed = finished_task_elapsed()
        started = time.perf_counter()
        view = ResolvedView(
            hint_attach=self.attach_text_hints,
            lexer_operation=self.on_lexer_operation,
            process_executor=self.process_executor,
        )

        view.set_editable(self.can_edit_documents())
        self.refresh_resolved_view(
            view,
            document.current_text,
            document.line_sources,
            document.root_path,
            change_ranges=self._resolved_change_ranges(tab_id),
            sources_visible=(
                any(src is not None for src in document.line_sources)
                if document.is_xml
                else True
            ),
            dirty=document.is_dirty,
        )
        view.bind_document(document)
        content_elapsed = time.perf_counter() - started

        view.source_activated.connect(
            lambda path, search: self.open_document(
                path,
                context="view",
                search=search,
            )
        )
        view.source_raw_activated.connect(
            lambda path, search: self.open_document(
                path,
                context="edit",
                raw=True,
                search=search,
            )
        )
        diagnostic_prefix = (
            "[xml-resolved]" if document.is_xml else "[resolved]"
        )
        view.diagnostic.connect(
            lambda msg, prefix=diagnostic_prefix: self.log(
                "%s %s" % (prefix, msg)
            )
        )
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
        if not document.is_xml:
            view.item_requested.connect(
                lambda section, tid=tab_id, v=view: self._request_item_card(
                    tid,
                    section,
                    v.cursor_line(),
                )
            )
            self._wire_section_card(view, tab_id)

        effective_root = (
            document.root_path if document.root_path is not None else root_path
        )
        request_id = self._resolved_open_request_id(
            effective_root,
            request_id,
        )
        started = time.perf_counter()
        opened = self.window.editor.open_tab(
            tab_id,
            title,
            view,
            source_path=str(effective_root),
            request_id=request_id,
            owner=self._editor_tab_owner(tab_id, owner),
        )
        tab_elapsed = time.perf_counter() - started
        self._log_slow_view(
            "xml-resolved" if document.is_xml else "resolved",
            title,
            resolve_elapsed,
            content_elapsed,
            tab_elapsed,
        )
        if not opened:
            return False

        if document.is_dirty:
            self.window.editor.set_tab_dirty(tab_id, True)

        if line_number is not None:
            view.goto_line(int(line_number))
        return True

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
                document_format=self._resolved_document_format(
                    draft.root_path
                ),
            )
        if document is None:
            return False

        return bool(
            self.open_resolved_tab(
                tab_id,
                document.title,
                document.current_text,
                document.line_sources,
                document.root_path,
                line_number=line_number,
                owner=owner,
                document_format=document.document_format,
            )
        )


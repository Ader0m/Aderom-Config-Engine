# -*- coding: utf-8 -*-
"""UI-контроллер живых resolved-документов и их вкладок.

Часть PlatformApi: связывает app-сессии документов с вкладками редактора.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

from app.documents import (
    BatchFieldEditIntent,
    ResolvedDocumentSession,
    FieldEditIntent,
    LineEditIntent,
    PreparedFieldBatch,
    PreparedImpactEditResult,
    PreparedLineEdit,
    PreparedRawTextEditResult,
    RedoIntent,
    RenameFieldIntent,
    ReplaceTextIntent,
    ResetIntent,
    UndoIntent,
    FIELD_EDIT_PROCESS_MIN_CHARS,
    analyze_resolved_impact,
    apply_line_edit as apply_document_line_edit,
    classify_raw_line_edit,
    normalize_impact_edits,
    prepare_impact_batch_target,
    prepare_impact_batch_target_job,
    prepare_line_edit,
    prepare_line_edit_target_job,
    prepare_resolved_text_edit_job,
    prepared_field_batch_from_target,
    rename_impact_edits,
)
from app.projects import ProjectError
from app.resolved_owners import prepare_owner_draft_updates
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QDialog
from sdk.features.documents import (
    INHERITANCE_MODE_ASK,
    INHERITANCE_MODE_PRESERVE,
    INHERITANCE_MODE_PROPAGATE,
    ResolvedDraftInfo,
    normalize_document_format,
)
from sdk.contracts.events import Events, PLATFORM_OWNER

from ..platform.task_runner import TaskRunnerMixin
from ..platform.tasks import current_task, finished_task_elapsed


BATCH_PROGRESS_EVENT = "platform.documents.batch_progress"
INHERITANCE_POLICY_SETTING_KEY = "platform.inheritance_edit_policy"
INHERITANCE_MODES = (
    INHERITANCE_MODE_PRESERVE,
    INHERITANCE_MODE_PROPAGATE,
    INHERITANCE_MODE_ASK,
)
DEFAULT_INHERITANCE_MODE = INHERITANCE_MODE_PRESERVE
PROVENANCE_REQUIRED_ERROR = (
    "LTX-правка полей требует provenance (sections) resolved-документа"
)
RAW_FIELD_PROVENANCE_ERROR = (
    "Сырая правка поля LTX требует provenance (sections) "
    "resolved-документа"
)
OWNER_ROUTE_REQUIRED_ERROR = (
    "Не удалось определить файл-владелец LTX-правки; "
    "изменение не применено"
)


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

    def _project_changes_affect_resolved(self, root_path):
        """Есть ли в проекте правки, влияющие на resolved-документ."""
        if not self.project.is_active or root_path is None:
            return False
        try:
            paths = [
                Path(draft.path)
                for draft in self.project.changed_drafts()
                if getattr(draft, "path", None) is not None
            ]
        except Exception:
            return False
        if not paths:
            return False
        return bool(self.workspace.depends_on(Path(root_path), paths))

    def _ensure_resolved_project_baseline(self, tab_id, view, root_path):
        """Пересчитать карту изменений resolved-вкладки без своего черновика."""
        if not self.project.is_active or view is None or root_path is None:
            return False
        path = Path(root_path)
        if path.suffix.lower() == ".xml":
            return False
        if self.project.get_resolved_draft(tab_id) is not None:
            return False
        if not self._project_changes_affect_resolved(path):
            return False
        existing = self._resolved_documents.get(str(tab_id))
        revision = int(self.project.content_revision)
        if existing is not None and (
            existing.refresh_requested_revision == revision
            or existing.refresh_applied_revision == revision
        ):
            return False
        forest = self.workspace.forest
        if forest is None:
            return False
        return self._refresh_resolved_tab_from_project(
            tab_id,
            view,
            path=path,
            forest=forest,
            mark_invalidated=False,
            compute_change_ranges=True,
            preserve_saved=True,
            force_original_baseline=True,
            reason="Пересчёт карты изменений resolved-вкладки",
        )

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

        # roots_for уже возвращает только корни леса, в поддеревья которых
        # входит файл (включая include и DLTX-привязки). Файл не обязан
        # сам быть корнем: иначе включённые файлы вроде game_maps_single.ltx
        # навсегда оставались бы в read-only после создания проекта.
        needs_ranges = self._project_changes_affect_resolved(path)
        return self._refresh_resolved_tab_from_project(
            tab_id,
            view,
            path=path,
            forest=forest,
            mark_invalidated=False,
            compute_change_ranges=needs_ranges,
        )

    def _refresh_owner_affected_resolved_documents(
        self,
        owner_paths,
        exclude_tab_id="",
    ):
        """Пересобрать другие открытые resolved-вкладки после правки владельца.

        Затрагиваются только проекции без собственного resolved-черновика и
        без локальных несохранённых правок; baseline сохранения и насечки
        сохраняются, пока черновик-владелец не сохранён.
        """
        if not self.project.is_active or self.window is None:
            return 0
        paths = [Path(path) for path in (owner_paths or ()) if path is not None]
        if not paths:
            return 0
        # Открытые raw-вкладки файлов-владельцев сразу получают актуальный
        # черновик: иначе последующий ввод из старой raw-вкладки затёр бы
        # более свежую owner-правку.
        self._sync_open_file_views(paths)
        forest = self.workspace.forest
        if forest is None:
            return 0
        editor = getattr(self.window, "editor", None)
        if editor is None:
            return 0
        refreshed = 0
        for tab_id, document in list(self._resolved_documents.items()):
            if tab_id == str(exclude_tab_id or ""):
                continue
            root_path = document.root_path
            if root_path is None:
                continue
            if not any(
                self.paths.same(root_path, path)
                or self.workspace.depends_on(root_path, [path])
                for path in paths
            ):
                continue
            if self.project.get_resolved_draft(tab_id) is not None:
                continue
            if document.is_dirty and not document.owner_projected:
                continue
            view = editor.get_tab(tab_id)
            if view is None:
                continue
            launched = self._refresh_resolved_tab_from_project(
                tab_id,
                view,
                path=Path(root_path),
                forest=forest,
                mark_invalidated=True,
                compute_change_ranges=True,
                preserve_saved=True,
                owner_projected=True,
                reason=(
                    "Ожидает пересборки после правки файла-владельца"
                ),
            )
            if launched:
                refreshed += 1
        return refreshed

    def _mark_owner_projected_saved(self):
        """Снять dirty с resolved-проекций, чьи черновики-владельцы сохранены."""
        if not self.project.is_active:
            return
        dirty_paths = [Path(draft.path) for draft in self.project.dirty_drafts()]
        for tab_id, document in list(self._resolved_documents.items()):
            if not document.owner_projected:
                continue
            if self.project.get_resolved_draft(tab_id) is not None:
                continue
            root_path = document.root_path
            if root_path is None:
                continue
            if any(
                self.paths.same(root_path, dirty_path)
                or self.workspace.depends_on(root_path, [dirty_path])
                for dirty_path in dirty_paths
            ):
                continue
            if not document.mark_saved(document.current_text):
                continue
            view = self._resolved_view(tab_id)
            if view is not None:
                setter = getattr(view, "set_dirty_state", None)
                if callable(setter):
                    setter(document.is_dirty)
            if self.window is not None:
                self.window.editor.set_tab_dirty(
                    tab_id,
                    document.is_dirty,
                )

    def _refresh_dependent_resolved_documents(
        self,
        saved_paths,
        refresh_same_root=(),
    ):
        """Пересобрать открытые resolved-вкладки, зависящие от файлов.

        Вызывается после успешного сохранения и инвалидации кэша. Для
        затронутой чистой вкладки ставится ``[read-only]`` и «часики»;
        фоновая сборка подменяет документ, сохраняя viewport и ставя
        насечки на строки, изменённые относительно исходного текста.
        ``refresh_same_root`` перечисляет файловые пути, для которых
        разрешена пересборка resolved-вкладки с тем же ``root_path``
        (сохранение raw-черновика файла).
        """
        if not self.project.is_active or self.window is None:
            return 0
        saved = [Path(path) for path in (saved_paths or ()) if path is not None]
        if not saved:
            return 0
        same_root = [
            Path(path)
            for path in (refresh_same_root or ())
            if path is not None
        ]
        editor = getattr(self.window, "editor", None)
        if editor is None:
            return 0
        if self.workspace.forest is None:
            return 0

        queued = 0
        for tab_id, document in list(self._resolved_documents.items()):
            root_path = document.root_path
            if root_path is None:
                continue
            refresh_self = any(
                self.paths.same(root_path, path) for path in same_root
            )
            if not refresh_self:
                if any(self.paths.same(root_path, path) for path in saved):
                    continue
                if not self.workspace.depends_on(root_path, saved):
                    continue
            view = editor.get_tab(tab_id)
            if view is None:
                continue
            if document.is_dirty:
                self.log(
                    "Проект: вкладка %s не пересобрана автоматически: "
                    "есть несохранённые правки" % document.title
                )
                continue
            draft = self.project.get_resolved_draft(tab_id)
            if draft is not None and draft.has_changes:
                self.log(
                    "Проект: вкладка %s не пересобрана автоматически: "
                    "есть собственный resolved-черновик" % document.title
                )
                continue
            launched = self._refresh_resolved_tab_from_project(
                tab_id,
                view,
                path=Path(root_path),
                forest=self.workspace.forest,
                mark_invalidated=True,
                compute_change_ranges=True,
                reason=(
                    "Ожидает пересборки после изменения зависимого файла"
                ),
            )
            if launched:
                queued += 1
        return queued

    @staticmethod
    def _resolved_refresh_operation_key(tab_id, revision):
        return "platform.documents.reload:%s:%d" % (
            str(tab_id or ""),
            int(revision or 0),
        )

    def _finish_resolved_tab_refresh_state(
        self,
        editor,
        tab_id,
        view,
        *,
        invalidated=False,
        restore_editing=False,
    ):
        """Снять «часики»/инвалидацию после сборки или ошибки."""
        marker = getattr(editor, "set_tab_invalidated", None)
        if invalidated and callable(marker):
            marker(tab_id, False)
        set_tab_busy = getattr(editor, "set_tab_busy", None)
        if callable(set_tab_busy):
            set_tab_busy(tab_id, False)
        if restore_editing and view is not None:
            supported = getattr(view, "set_editing_supported", None)
            if callable(supported):
                supported(True)
            setter = getattr(view, "set_editable", None)
            if callable(setter):
                setter(self.can_edit_documents())

    def _refresh_resolved_tab_from_project(
        self,
        tab_id,
        view,
        *,
        path=None,
        forest=None,
        mark_invalidated=False,
        compute_change_ranges=False,
        preserve_saved=False,
        owner_projected=False,
        force_original_baseline=False,
        reason="",
    ):
        """Решение одной resolved-вкладки из активного проекта.

        Единый фоновый путь для осиротевшей вкладки и вкладки, у которой
        изменился зависимый файл. Возвращает ``True``, если задача
        поставлена или выполнена синхронно. ``preserve_saved`` сохраняет
        прежний baseline сохранения (вкладка остаётся dirty, пока не
        сохранён черновик-владелец); ``owner_projected`` помечает, что
        текст является проекцией правки владельца.
        """
        if not self.project.is_active or self.window is None:
            return False
        if path is None:
            root_path = getattr(view, "root_path", None)
            if not root_path:
                return False
            path = Path(root_path)
        if forest is None:
            forest = self.workspace.forest
        if forest is None:
            return False
        roots = self.workspace.roots_for([path])
        if not roots:
            return False

        project_revision = int(self.project.content_revision)
        operation_key = self._resolved_refresh_operation_key(
            tab_id,
            project_revision,
        )
        existing = self._resolved_documents.get(tab_id)
        if (
            existing is not None
            and existing.refresh_requested_revision == project_revision
        ):
            return True
        if self.operations.is_active(operation_key):
            return True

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
        editor = getattr(self.window, "editor", None)
        if existing is not None:
            existing.mark_refresh_requested(project_revision)
        previous_original = (
            str(existing.original_text or "")
            if compute_change_ranges and existing is not None
            else None
        )
        previous_saved = (
            str(existing.saved_text or "")
            if preserve_saved and existing is not None
            else None
        )
        previous_revision = (
            int(existing.revision) if existing is not None else None
        )

        def mark_request_finished(document=None, *, applied=False):
            document = (
                document
                if document is not None
                else self._resolved_documents.get(tab_id)
            )
            if document is None:
                document = existing
            if document is not None:
                document.mark_refresh_finished(
                    project_revision,
                    applied=applied,
                )

        if mark_invalidated and editor is not None:
            setter = getattr(view, "set_editable", None)
            if callable(setter):
                setter(False)
            marker = getattr(editor, "set_tab_invalidated", None)
            if callable(marker):
                marker(
                    tab_id,
                    True,
                    reason or "Ожидает пересборки из проекта",
                )

        def work(log):
            if is_xml:
                result = resolve_xml(
                    path,
                    config_dir,
                    log=log,
                    overlay=overlay,
                )
                text, sources, sections = (
                    result.text,
                    tuple(result.line_sources or ()),
                    (),
                )
            else:
                result = assemble(
                    path,
                    forest,
                    config_dir,
                    log=log,
                    overlay=overlay,
                    include_sections=True,
                )
                if isinstance(result, (tuple, list)):
                    text, sources = result
                    sources, sections = tuple(sources or ()), ()
                else:
                    text = str(result.text or "")
                    sources = tuple(result.line_sources or ())
                    sections = tuple(result.sections or ())
            change_ranges = None
            original_text = previous_original
            if compute_change_ranges:
                if not is_xml and (
                    force_original_baseline or original_text is None
                ):
                    base_result = assemble(
                        path,
                        forest,
                        config_dir,
                        log=log,
                        overlay=None,
                        include_sections=False,
                    )
                    if isinstance(base_result, (tuple, list)):
                        original_text = str(base_result[0] or "")
                    else:
                        original_text = str(base_result.text or "")
                if original_text is not None:
                    change_ranges = self.project.line_change_ranges(
                        original_text,
                        text,
                    )
            return (text, sources, sections, change_ranges, original_text)

        def done(result, err):
            current = editor.get_tab(tab_id) if editor is not None else None

            def finish_state():
                mark_request_finished()
                self._finish_resolved_tab_refresh_state(
                    editor,
                    tab_id,
                    current,
                    invalidated=mark_invalidated,
                    restore_editing=mark_invalidated,
                )

            def stale_handoff():
                current_revision = int(self.project.content_revision)
                if current_revision == project_revision:
                    return False
                self.log(
                    "Проект: устаревший результат пересборки вкладки %s "
                    "отброшен (ревизия %d -> %d)"
                    % (title, project_revision, current_revision)
                )
                current_key = self._resolved_refresh_operation_key(
                    tab_id,
                    current_revision,
                )
                if self.operations.is_active(current_key):
                    return True
                if self.operations.has_seen(current_key):
                    return True
                document_now = self._resolved_documents.get(tab_id)
                if document_now is not None and (
                    document_now.refresh_requested_revision
                    == current_revision
                    or document_now.refresh_applied_revision
                    == current_revision
                ):
                    return True
                user_changed = False
                if existing is not None:
                    user_changed = (
                        document_now is not existing
                        or int(existing.revision) != int(previous_revision)
                    )
                elif document_now is not None:
                    user_changed = True
                if not user_changed and current is not None:
                    relaunched = self._refresh_resolved_tab_from_project(
                        tab_id,
                        current,
                        path=path,
                        forest=forest,
                        mark_invalidated=mark_invalidated,
                        compute_change_ranges=compute_change_ranges,
                        preserve_saved=preserve_saved,
                        owner_projected=owner_projected,
                        force_original_baseline=force_original_baseline,
                        reason=reason,
                    )
                    if relaunched:
                        return True
                finish_state()
                return True

            if err is not None:
                if (
                    self.project.is_active
                    and str(getattr(self.project.active, "id", ""))
                    == project_id
                    and stale_handoff()
                ):
                    return
                self.log(
                    "Проект: не удалось обновить вкладку %s: %s"
                    % (title, err)
                )
                finish_state()
                return
            if result is None:
                finish_state()
                return
            if not self.project.is_active:
                finish_state()
                return
            if str(getattr(self.project.active, "id", "")) != project_id:
                finish_state()
                return
            if editor is None:
                return
            if current is None:
                return
            if stale_handoff():
                return

            (
                text,
                sources,
                sections,
                change_ranges,
                baseline_text,
            ) = result
            document = self._resolved_documents.get(tab_id)
            user_changed = False
            if existing is not None:
                user_changed = (
                    document is not existing
                    or int(existing.revision) != int(previous_revision)
                )
            elif document is not None:
                user_changed = True
            if user_changed:
                self.log(
                    "Проект: вкладка %s изменена во время фоновой "
                    "пересборки; результат отброшен" % title
                )
                finish_state()
                return
            original_text = (
                baseline_text
                if compute_change_ranges and baseline_text is not None
                else text
            )
            if document is not None:
                document.apply(
                    ResetIntent(
                        text,
                        line_sources=sources,
                        saved_text=(
                            previous_saved
                            if previous_saved is not None
                            else text
                        ),
                        original_text=original_text,
                        persist=False,
                        semantic_sections=tuple(sections or ()),
                        owner_projected=owner_projected,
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
                    sections=sections,
                    saved_text=previous_saved,
                    original_text=original_text,
                )
            if document is None:
                finish_state()
                return

            mark_request_finished(document, applied=True)
            if getattr(current, "document", None) is not document:
                current.bind_document(document)
            self._finish_resolved_tab_refresh_state(
                editor,
                tab_id,
                current,
                invalidated=mark_invalidated,
                restore_editing=True,
            )
            ranges = (
                change_ranges
                if compute_change_ranges
                else self._resolved_change_ranges(document.tab_id)
            )
            self.refresh_resolved_view(
                current,
                document.current_text,
                document.line_sources,
                document.root_path,
                change_ranges=ranges,
                dirty=document.is_dirty,
            )
            editor.set_tab_dirty(tab_id, document.is_dirty)
            self.log("Проект: вкладка обновлена из проекта: %s" % title)

        def on_start_error(exc):
            mark_request_finished()
            self._finish_resolved_tab_refresh_state(
                editor,
                tab_id,
                view,
                invalidated=mark_invalidated,
                restore_editing=mark_invalidated,
            )
            self.log(
                "Не удалось запустить обновление документа %s: %s"
                % (title, exc)
            )

        launched = self._run_task(
            work,
            done,
            on_log=self.log,
            operation_key=operation_key,
            title="Обновление документа: %s" % title,
            owner=PLATFORM_OWNER,
            on_error=on_start_error,
        )
        if launched is False:
            mark_request_finished()
            self._finish_resolved_tab_refresh_state(
                editor,
                tab_id,
                view,
                invalidated=mark_invalidated,
                restore_editing=mark_invalidated,
            )
            return False
        return True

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
        sections=(),
        saved_text=None,
        original_text=None,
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
                sections = draft.sections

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
                sections=tuple(sections or ()),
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
                sections=document.snapshot().sections,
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
            sections=draft.sections,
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

    def _default_inheritance_mode(self):
        """Режим наследования по умолчанию из настройки проекта (UI-поток)."""
        try:
            value = self.project_setting(INHERITANCE_POLICY_SETTING_KEY)
        except Exception as exc:
            self.log("Документ: настройка наследования недоступна: %s" % exc)
            value = None
        text = str(value or "").strip()
        if text in INHERITANCE_MODES:
            return text
        return DEFAULT_INHERITANCE_MODE

    def _owner_route_context(self, document):
        """Данные маршрутизации правок к владельцам (вызов в UI-потоке)."""
        root_path = document.root_path
        workspace = getattr(self, "workspace", None)
        forest = workspace.forest if workspace is not None else None
        scan_dir = (
            getattr(forest, "scan_dir", "") if forest is not None else ""
        )
        config_dir = workspace.config_dir if workspace is not None else None
        if config_dir is None and str(scan_dir or ""):
            config_dir = Path(str(scan_dir))
        overlay = self.project_overlay() if self.project.is_active else None

        def read_owner_text(path):
            return self.project.draft_text_snapshot(path)

        def section_owner(section):
            if forest is None or root_path is None or overlay is None:
                return None
            query = self.services.resolve.semantic_query
            snapshot = query.section(
                Path(root_path),
                section,
                forest,
                config_dir,
                overlay=overlay,
                log=None,
            )
            if snapshot is None:
                return None
            return snapshot.declaration.file

        return {
            "root_path": root_path,
            "forest": forest,
            "config_dir": config_dir,
            "read_owner_text": read_owner_text,
            "section_owner": section_owner,
        }

    def _impact_prompt_context(self, target, tab_id=""):
        entries = tuple(target.entries or ())
        targets = tuple(
            {
                "section": str(entry.section),
                "key": str(entry.key),
                "action": str(entry.action),
                "value": (
                    "" if entry.new_value is None
                    else str(entry.new_value)
                ),
            }
            for entry in entries
            if entry.target
        )
        pending = tuple(
            entry for entry in entries if entry.needs_decision
        )
        primary = targets[0] if targets else {}
        return {
            "tab_id": str(tab_id or ""),
            "mode": str(target.mode or ""),
            "targets": targets,
            "entries": pending,
            "section": primary.get("section", ""),
            "key": primary.get("key", ""),
            "value": primary.get("value", ""),
        }

    def _prompt_resolved_inheritance(self, context):
        """Спросить решения по наследникам; тесты подменяют этот hook."""
        if self.window is None:
            raise RuntimeError(
                "Нет окна для диалога подтверждения наследования"
            )
        from ..resolved_inheritance_dialog import (
            ResolvedInheritanceDialog,
        )

        dialog = ResolvedInheritanceDialog(
            self.window,
            context=context,
            theme_color=self.theme_color,
        )
        if dialog.exec_() != QDialog.Accepted:
            return None
        return dialog.decisions()

    def _normalize_inheritance_decisions(self, decisions, entries):
        if decisions is None:
            return None
        try:
            items = tuple(decisions.items())
        except Exception:
            return None
        entries = tuple(entries or ())
        result = {}
        for marker, value in items:
            if isinstance(marker, (tuple, list)) and len(marker) == 2:
                section, key = marker
            else:
                section = str(marker or "")
                keys = {
                    str(entry.key)
                    for entry in entries
                    if str(entry.section).lower() == section.lower()
                }
                if len(keys) != 1:
                    continue
                key = keys.pop()
            result[
                (str(section).strip().lower(), str(key).strip().lower())
            ] = None if value is None else str(value)
        return result

    def _apply_model_sections(self, document, sections):
        if document is None:
            return False
        return bool(
            document.apply(
                ReplaceTextIntent(
                    document.current_text,
                    line_sources=document.line_sources,
                    persist=False,
                    atomic=False,
                    semantic_sections=tuple(sections or ()),
                )
            )
        )

    def _apply_impact_sync(
        self,
        document,
        impact_edits,
        *,
        default_mode=None,
    ):
        provenance = document.provenance_sections()
        if not provenance:
            self.log("Документ: " + PROVENANCE_REQUIRED_ERROR)
            return False
        mode = (
            self._default_inheritance_mode()
            if default_mode is None
            else str(default_mode)
        )
        text = document.current_text
        sources = tuple(document.line_sources)
        try:
            target = prepare_impact_batch_target(
                text,
                provenance,
                impact_edits,
                default_mode=mode,
                decisions=None,
            )
        except Exception as exc:
            self.log("Документ: impact-план не построен: %s" % exc)
            return False
        if target.needs_decision:
            context = self._impact_prompt_context(
                target,
                document.tab_id,
            )
            try:
                decisions = self._prompt_resolved_inheritance(context)
            except Exception as exc:
                self.log(
                    "Документ: диалог подтверждения недоступен: %s" % exc
                )
                return False
            if decisions is None:
                return False
            normalized = self._normalize_inheritance_decisions(
                decisions,
                context.get("entries", ()),
            )
            if normalized is None:
                self.log(
                    "Документ: некорректные решения по наследникам"
                )
                return False
            try:
                target = prepare_impact_batch_target(
                    text,
                    provenance,
                    impact_edits,
                    default_mode=mode,
                    decisions=normalized,
                )
            except Exception as exc:
                self.log("Документ: impact-план не построен: %s" % exc)
                return False
            if target.needs_decision:
                self.log(
                    "Документ: не удалось согласовать решения по наследникам"
                )
                return False
        try:
            prepared = prepared_field_batch_from_target(
                target,
                text,
                sources,
            )
            owner_context = self._owner_route_context(document)
            owner_route = prepare_owner_draft_updates(
                text,
                sources,
                provenance,
                target.edits,
                root_path=document.root_path,
                forest=owner_context["forest"],
                config_dir=owner_context["config_dir"],
                read_owner_text=owner_context["read_owner_text"],
                section_owner=owner_context["section_owner"],
                resolved_drafts=self.project.changed_resolved_draft_snapshots(),
            )
            if owner_route is None:
                self.log("Документ: " + OWNER_ROUTE_REQUIRED_ERROR)
                return False
            old_text = document.current_text
            old_sources = tuple(document.line_sources or ())
            old_sections = tuple(document.provenance_sections() or ())
            old_projected = document.owner_projected
            ok = document.apply(
                BatchFieldEditIntent(
                    prepared,
                    persist=False,
                    owner_projected=True,
                )
            )
            if ok and not self.project.apply_owner_draft_updates(
                owner_route.updates,
                remove_resolved=owner_route.remove_resolved,
            ):
                self._restore_owner_projection(
                    document.tab_id,
                    document,
                    old_text,
                    old_sources,
                    old_sections,
                    old_projected,
                )
                ok = False
                self.log(
                    "Документ: не удалось обновить черновики-владельцы"
                )
            elif ok:
                self._mark_patch_preview_stale()
                try:
                    self._refresh_owner_affected_resolved_documents(
                        (update.path for update in owner_route.updates),
                        exclude_tab_id=document.tab_id,
                    )
                except Exception as exc:
                    self.log(
                        "Документ: не удалось обновить связанные "
                        "resolved-вкладки: %s" % exc
                    )
        except Exception as exc:
            self.log("Документ: не удалось применить правку: %s" % exc)
            return False
        if ok and self.window is not None:
            self.window.editor.set_tab_dirty(
                document.tab_id,
                document.is_dirty,
            )
        return bool(ok)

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
        ревизии сериализуют изменения. Полевое изменение строки проходит
        impact-конвейер с режимом из настройки проекта по умолчанию.
        """
        self._flush_resolved_view(tab_id)
        document = self._get_or_restore_document(tab_id)
        if document is None:
            return False
        if document.is_xml:
            ok = document.apply(
                LineEditIntent(action, line_number, text)
            )
        else:
            analysis = classify_raw_line_edit(
                document.current_text,
                action,
                line_number,
                text,
            )
            if analysis.is_field:
                if not document.provenance_sections():
                    self.log(
                        "Документ: " + RAW_FIELD_PROVENANCE_ERROR
                    )
                    return False
                ok = self._apply_impact_sync(
                    document,
                    analysis.field_edits,
                    default_mode=self._default_inheritance_mode(),
                )
            else:
                semantic = (
                    ()
                    if analysis.header_changed
                    else tuple(document.provenance_sections() or ())
                )
                ok = document.apply(
                    LineEditIntent(
                        action,
                        line_number,
                        text,
                        semantic_sections=semantic,
                    )
                )
        if ok and self.window is not None:
            self.window.editor.set_tab_dirty(
                document.tab_id,
                document.is_dirty,
            )
        return bool(ok)

    def apply_resolved_text_edit(self, tab_id, text):
        """Платформенный вход правки resolved-текста из редактора.

        Сырой текст классифицируется общей impact-задачей: полевая часть
        проходит impact-конвейер с проектным режимом, не-полевая остаётся
        raw и сохраняет provenance. XML-документы сохраняют прежнее
        не-impact поведение.
        """
        tab_id = str(tab_id or "")
        if not tab_id:
            return False
        document = self._get_or_restore_document(tab_id)
        if document is None:
            return False
        if document.is_xml:
            ok = document.apply(ReplaceTextIntent(str(text or "")))
            if ok and self.window is not None:
                view = self.window.editor.get_tab(tab_id)
                if view is not None:
                    view.set_dirty_state(document.is_dirty)
                self.window.editor.set_tab_dirty(
                    document.tab_id,
                    document.is_dirty,
                )
            return bool(ok)
        return bool(
            self._enqueue_resolved_edit(
                tab_id,
                {
                    "kind": "text",
                    "target_text": str(text or ""),
                },
            )
        )

    def _resolved_view(self, tab_id):
        if self.window is None:
            return None
        editor = getattr(self.window, "editor", None)
        if editor is None:
            return None
        return editor.get_tab(str(tab_id or ""))

    def _revert_resolved_text_view(self, tab_id, document):
        view = self._resolved_view(tab_id)
        if view is None or getattr(view, "document", None) is not document:
            return False
        self.refresh_resolved_view(
            view,
            document.current_text,
            document.line_sources,
            document.root_path,
            change_ranges=self._resolved_change_ranges(tab_id),
            dirty=document.is_dirty,
        )
        return True

    def _apply_text_field_prepared(
        self,
        tab_id,
        document,
        prepared,
        *,
        owner_projected=False,
    ):
        """Применить готовую проекцию полевого текста без записи resolved-черновика."""
        view = self._resolved_view(tab_id)
        if view is not None and getattr(view, "document", None) is document:
            document.unbind_view(view)
            ok = document.apply(
                BatchFieldEditIntent(
                    prepared,
                    persist=False,
                    owner_projected=owner_projected,
                )
            )
            view.bind_document(document)
            if ok:
                self.refresh_resolved_view(
                    view,
                    document.current_text,
                    document.line_sources,
                    document.root_path,
                    change_ranges=self._resolved_change_ranges(tab_id),
                    dirty=document.is_dirty,
                )
            return bool(ok)
        return bool(
            document.apply(
                BatchFieldEditIntent(
                    prepared,
                    persist=False,
                    owner_projected=owner_projected,
                )
            )
        )

    def _restore_owner_projection(
        self,
        tab_id,
        document,
        old_text,
        old_sources,
        old_sections,
        old_projected,
    ):
        try:
            document.apply(
                ReplaceTextIntent(
                    old_text,
                    line_sources=old_sources,
                    persist=False,
                    atomic=True,
                    semantic_sections=tuple(old_sections or ()),
                    owner_projected=old_projected,
                )
            )
        except Exception:
            self.log(
                "Документ: не удалось откатить проекцию после ошибки владельца"
            )
        self._revert_resolved_text_view(tab_id, document)

    def _apply_owner_routed_impact(
        self,
        tab_id,
        job,
        document,
        prepared,
        result,
    ):
        old_text = document.current_text
        old_sources = tuple(document.line_sources or ())
        old_sections = tuple(document.provenance_sections() or ())
        old_projected = document.owner_projected
        try:
            if job.get("kind") == "text":
                ok = self._apply_text_field_prepared(
                    tab_id,
                    document,
                    prepared,
                    owner_projected=True,
                )
            else:
                ok = document.apply(
                    BatchFieldEditIntent(
                        prepared,
                        persist=False,
                        owner_projected=True,
                    )
                )
        except Exception as exc:
            return False, str(exc)
        if not ok:
            return False, "Не удалось применить пакет правок"
        try:
            updated = self.project.apply_owner_draft_updates(
                result.owner_updates,
                remove_resolved=result.owner_remove_resolved,
            )
        except Exception as exc:
            updated = False
            error = str(exc)
        else:
            error = None
        if not updated:
            self._restore_owner_projection(
                tab_id,
                document,
                old_text,
                old_sources,
                old_sections,
                old_projected,
            )
            return False, error or "Не удалось обновить черновики-владельцы"
        self._mark_patch_preview_stale()
        try:
            self._refresh_owner_affected_resolved_documents(
                (update.path for update in result.owner_updates),
                exclude_tab_id=tab_id,
            )
        except Exception as exc:
            self.log(
                "Документ: не удалось обновить связанные resolved-вкладки: %s"
                % exc
            )
        return True, None

    def apply_resolved_field_edit(
        self,
        tab_id,
        section,
        key,
        value,
        owner=None,
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        self._flush_resolved_view(tab_id)
        document = self._get_or_restore_document(tab_id)
        if document is None:
            return False
        if document.is_xml:
            ok = document.apply(
                FieldEditIntent(section, key, value)
            )
        else:
            if not document.provenance_sections():
                self.log("Документ: " + PROVENANCE_REQUIRED_ERROR)
                return False
            mode_value = (
                None
                if inheritance_mode is None
                else (str(inheritance_mode).strip() or None)
            )
            impact_edits = (
                (
                    str(section or "").strip(),
                    str(key or "").strip(),
                    "set",
                    str(value if value is not None else ""),
                    mode_value,
                    str(blocking_value or ""),
                ),
            )
            ok = self._apply_impact_sync(
                document,
                impact_edits,
                default_mode=self._default_inheritance_mode(),
            )
        if ok and self.window is not None:
            self.window.editor.set_tab_dirty(
                document.tab_id,
                document.is_dirty,
            )
        return bool(ok)

    def rename_resolved_field(
        self,
        tab_id,
        section,
        old_key,
        new_key,
        value,
        owner=None,
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        self._flush_resolved_view(tab_id)
        document = self._get_or_restore_document(tab_id)
        if document is None:
            return False
        if document.is_xml:
            ok = document.apply(
                RenameFieldIntent(
                    section,
                    old_key,
                    new_key,
                    value,
                )
            )
        else:
            if not document.provenance_sections():
                self.log("Документ: " + PROVENANCE_REQUIRED_ERROR)
                return False
            try:
                impact_edits = rename_impact_edits(
                    document.current_text,
                    section,
                    old_key,
                    new_key,
                    value,
                    inheritance_mode=inheritance_mode,
                    blocking_value=blocking_value,
                )
            except Exception as exc:
                self.log(
                    "Документ: переименование не подготовлено: %s" % exc
                )
                return False
            ok = self._apply_impact_sync(
                document,
                impact_edits,
                default_mode=self._default_inheritance_mode(),
            )
        if ok and self.window is not None:
            self.window.editor.set_tab_dirty(
                document.tab_id,
                document.is_dirty,
            )
        return bool(ok)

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
        полный LTX-индекс для её поиска не строится. Полевое изменение
        в строке проходит impact-конвейер с режимом проекта по умолчанию.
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
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        """Поставить правку поля в фоновую очередь.

        Тяжёлый разбор LTX и вычисление нового текста выполняются в
        рабочем потоке; в UI-потоке остаётся только короткая фиксация
        результата в документе и представлении. ``inheritance_mode`` и
        ``blocking_value`` действуют как в синхронном входе.
        """
        return self._enqueue_resolved_edit(
            tab_id,
            {
                "kind": "field",
                "section": str(section or ""),
                "key": str(key or ""),
                "value": str(value),
                "inheritance_mode": inheritance_mode,
                "blocking_value": str(blocking_value or ""),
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
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        return self._enqueue_resolved_edit(
            tab_id,
            {
                "kind": "rename",
                "section": str(section or ""),
                "old_key": str(old_key or ""),
                "new_key": str(new_key or ""),
                "value": str(value),
                "inheritance_mode": inheritance_mode,
                "blocking_value": str(blocking_value or ""),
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
            impact_edits = normalize_impact_edits(tuple(edits or ()))
        except Exception as exc:
            self.log("Документ: некорректный пакет правок: %s" % exc)
            return None
        if not impact_edits:
            return None
        job = {
            "kind": "batch",
            "impact_edits": impact_edits,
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

    def analyze_resolved_edits_async(
        self,
        tab_id,
        edits,
        *,
        on_done=None,
        owner=None,
    ):
        """Read-only impact-анализ правок resolved-документа (в фоне)."""
        tab_id = str(tab_id or "")
        if not tab_id:
            return False
        try:
            impact_edits = normalize_impact_edits(tuple(edits or ()))
        except Exception as exc:
            message = str(exc)
            self.log("Документ: некорректный пакет правок: %s" % message)
            if callable(on_done):
                try:
                    on_done(None, message)
                except Exception:
                    pass
            return False
        if not impact_edits:
            message = "Пакет правок полей пуст"
            if callable(on_done):
                try:
                    on_done(None, message)
                except Exception:
                    pass
            return False

        self._flush_resolved_view(tab_id)
        document = self._get_or_restore_document(tab_id)
        if document is None:
            message = "Resolved-документ не найден"
            if callable(on_done):
                try:
                    on_done(None, message)
                except Exception:
                    pass
            return False

        text = document.current_text
        revision = document.revision
        provenance = document.provenance_sections()
        default_mode = self._default_inheritance_mode()
        digest = hashlib.sha1(
            repr(impact_edits).encode("utf-8", "replace")
        ).hexdigest()[:16]
        operation_key = "platform.documents.analyze:%s:%d:%s" % (
            tab_id,
            revision,
            digest,
        )
        title = "Анализ правок: %s" % (document.title or tab_id)

        def work(_log):
            return analyze_resolved_impact(
                tab_id,
                text,
                provenance,
                impact_edits,
                default_mode=default_mode,
            )

        def done(report, error):
            if not callable(on_done):
                return
            try:
                on_done(
                    report,
                    None if error is None else str(error),
                )
            except Exception:
                self.log("Документ: ошибка обработчика анализа правок")

        handle = self._run_task(
            work,
            done,
            operation_key=operation_key,
            title=title,
            owner=PLATFORM_OWNER,
            on_error=lambda exc: done(None, exc),
        )
        return handle is not False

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
        provenance = document.provenance_sections()
        kind = str(job.get("kind") or "")
        if kind == "line":
            # Сырая строка классифицируется в impact-задаче: полевая
            # правка требует provenance, не-полевая применяется raw.
            self._start_resolved_impact_job(
                tab_id,
                job,
                document,
                text=text,
                sources=sources,
                revision=revision,
                parsed=parsed,
                provenance=provenance,
            )
            return
        if kind == "text":
            # Правка текста из resolved-редактора классифицируется в
            # impact-задаче: полевая часть идёт через impact-конвейер,
            # не-полевая остаётся raw и сохраняет provenance.
            self._start_resolved_impact_job(
                tab_id,
                job,
                document,
                text=text,
                sources=sources,
                revision=revision,
                parsed=parsed,
                provenance=provenance,
            )
            return
        if not provenance:
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                PROVENANCE_REQUIRED_ERROR,
            )
            return
        self._start_resolved_impact_job(
            tab_id,
            job,
            document,
            text=text,
            sources=sources,
            revision=revision,
            parsed=parsed,
            provenance=provenance,
        )

    def _batch_progress_reporter(self, job):
        """Единый репортёр прогресса пакетной правки через события."""
        cached = job.get("impact_progress_reporter")
        if callable(cached):
            return cached
        on_progress = job.get("on_progress")
        if not callable(on_progress):
            return lambda *_args, **_kwargs: None
        token = object()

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

        job["impact_progress_reporter"] = report_progress
        return report_progress

    def _start_resolved_impact_job(
        self,
        tab_id,
        job,
        document,
        *,
        text,
        sources,
        revision,
        parsed,
        provenance,
    ):
        if job.get("cancelled"):
            self._finish_resolved_edit(tab_id, job, False, "Отменено")
            return
        kind = str(job.get("kind") or "")
        if kind == "batch" and not tuple(job.get("impact_edits") or ()):
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                "Пакет правок пуст",
            )
            return
        default_mode = self._default_inheritance_mode()
        decisions = job.get("decisions")
        report_progress = (
            self._batch_progress_reporter(job)
            if kind == "batch"
            else None
        )
        root_path = document.root_path
        owner_context = self._owner_route_context(document)
        forest = owner_context["forest"]
        config_dir = owner_context["config_dir"]

        def _prepared_result(target):
            prepared = prepared_field_batch_from_target(
                target,
                text,
                sources,
            )
            owner_routed = False
            owner_updates = ()
            owner_remove_resolved = ()
            if tuple(target.edits or ()):
                route = prepare_owner_draft_updates(
                    text,
                    sources,
                    provenance,
                    target.edits,
                    root_path=root_path,
                    forest=forest,
                    config_dir=config_dir,
                    read_owner_text=owner_context["read_owner_text"],
                    section_owner=owner_context["section_owner"],
                    resolved_drafts=self.project.changed_resolved_draft_snapshots(),
                )
                if route is not None:
                    owner_routed = True
                    owner_updates = tuple(route.updates)
                    owner_remove_resolved = tuple(route.remove_resolved)
            return PreparedImpactEditResult(
                mode=target.mode,
                needs_decision=False,
                entries=target.entries,
                prepared=prepared,
                owner_routed=owner_routed,
                owner_updates=owner_updates,
                owner_remove_resolved=owner_remove_resolved,
            )

        def _check_cancelled():
            if job.get("cancelled"):
                raise RuntimeError("Операция отменена")
            handle = current_task()
            if handle is not None and handle.is_cancelled:
                raise RuntimeError("Операция отменена")

        def work(_log):
            _check_cancelled()
            if kind == "text":
                target_text = str(job.get("target_text") or "")
                payload = (
                    text,
                    target_text,
                    provenance,
                    default_mode,
                    decisions,
                )
                executor = getattr(self, "process_executor", None)
                if (
                    executor is not None
                    and max(len(text), len(target_text))
                    >= FIELD_EDIT_PROCESS_MIN_CHARS
                ):
                    outcome = executor.map(
                        prepare_resolved_text_edit_job,
                        [payload],
                        chunksize=1,
                        label="Impact-план правки текста",
                    )[0]
                else:
                    outcome = prepare_resolved_text_edit_job(payload)
                _check_cancelled()
                if outcome.raw is not None:
                    return outcome.raw
                target = outcome.target
                if target is None:
                    raise ValueError("План правки текста не построен")
                if target.needs_decision:
                    return PreparedImpactEditResult(
                        mode=target.mode,
                        needs_decision=True,
                        entries=target.entries,
                        prepared=None,
                    )
                return _prepared_result(target)
            if kind == "line":
                action = job.get("action", "")
                line_number = int(job.get("line_number", 0))
                body = job.get("text", "")
                section = job.get("section", "")
                analysis = classify_raw_line_edit(
                    text,
                    action,
                    line_number,
                    body,
                    section,
                )
                if not analysis.is_field:
                    executor = getattr(self, "process_executor", None)
                    if (
                        executor is not None
                        and len(text) >= FIELD_EDIT_PROCESS_MIN_CHARS
                    ):
                        line_target = executor.map(
                            prepare_line_edit_target_job,
                            [(text, action, line_number, body, section)],
                            chunksize=1,
                            label="Правка строки документа",
                        )[0]
                        if line_target.action == "replace":
                            new_text = line_target.new_text
                            new_sources = sources
                        else:
                            new_text, new_sources = (
                                apply_document_line_edit(
                                    text,
                                    sources,
                                    line_target.action,
                                    line_target.line_number,
                                    line_target.body,
                                )
                            )
                        prepared_line = PreparedLineEdit(
                            action=line_target.action,
                            line_number=line_target.line_number,
                            body=line_target.body,
                            new_text=new_text,
                            new_sources=new_sources,
                            parsed=None,
                            section=line_target.section,
                        )
                    else:
                        prepared_line = prepare_line_edit(
                            text,
                            sources,
                            action,
                            line_number,
                            body,
                            parsed=parsed,
                            section=section,
                        )
                    semantic = (
                        ()
                        if analysis.header_changed
                        else tuple(provenance or ())
                    )
                    return PreparedLineEdit(
                        action=prepared_line.action,
                        line_number=prepared_line.line_number,
                        body=prepared_line.body,
                        new_text=prepared_line.new_text,
                        new_sources=prepared_line.new_sources,
                        parsed=prepared_line.parsed,
                        section=prepared_line.section,
                        semantic_sections=semantic,
                    )
                if not provenance:
                    raise ValueError(RAW_FIELD_PROVENANCE_ERROR)
                impact_edits = analysis.field_edits
            elif kind == "rename":
                impact_edits = rename_impact_edits(
                    text,
                    job.get("section", ""),
                    job.get("old_key", ""),
                    job.get("new_key", ""),
                    job.get("value", ""),
                    inheritance_mode=job.get("inheritance_mode"),
                    blocking_value=job.get("blocking_value", ""),
                )
            elif kind == "field":
                mode = job.get("inheritance_mode")
                mode_value = (
                    None
                    if mode is None
                    else (str(mode).strip() or None)
                )
                impact_edits = (
                    (
                        str(job.get("section", "") or "").strip(),
                        str(job.get("key", "") or "").strip(),
                        "set",
                        str(job.get("value", "") or ""),
                        mode_value,
                        str(job.get("blocking_value", "") or ""),
                    ),
                )
            else:
                impact_edits = tuple(job.get("impact_edits") or ())

            if report_progress is not None:
                total = max(1, len(impact_edits))
                report_progress(0, total, "Планирование правок")
            _check_cancelled()
            executor = getattr(self, "process_executor", None)
            if (
                executor is not None
                and len(text) >= FIELD_EDIT_PROCESS_MIN_CHARS
            ):
                target = executor.map(
                    prepare_impact_batch_target_job,
                    [(
                        text,
                        provenance,
                        impact_edits,
                        default_mode,
                        decisions,
                    )],
                    chunksize=1,
                    label="Impact-план правки документа",
                )[0]
            else:
                target = prepare_impact_batch_target(
                    text,
                    provenance,
                    impact_edits,
                    default_mode=default_mode,
                    decisions=decisions,
                )
            _check_cancelled()
            if report_progress is not None:
                total = max(1, len(impact_edits))
                report_progress(total, total, "План правок подготовлен")
            if target.needs_decision:
                return PreparedImpactEditResult(
                    mode=target.mode,
                    needs_decision=True,
                    entries=target.entries,
                    prepared=None,
                )
            return _prepared_result(target)

        if kind == "line":
            operation_key = (
                "platform.documents.line-edit:%s:%d"
                % (tab_id, int(job.get("line_number", 0)))
            )
            title = "Правка строки: %s" % (document.title or tab_id)
        elif kind == "text":
            operation_key = "platform.documents.text:%s" % tab_id
            title = "Правка текста: %s" % (document.title or tab_id)
        elif kind == "batch":
            operation_key = "platform.documents.batch:%s" % tab_id
            title = "Пакетная правка: %s" % (document.title or tab_id)
        else:
            section = str(job.get("section", "") or "")
            operation_key = "platform.documents.edit:%s:%s" % (
                tab_id,
                section.lower(),
            )
            title = "Правка документа: %s" % (document.title or tab_id)

        def done(result, error):
            if isinstance(result, PreparedLineEdit):
                self._on_resolved_edit_prepared(
                    tab_id,
                    job,
                    document,
                    revision,
                    result,
                    error,
                )
            else:
                self._on_resolved_impact_prepared(
                    tab_id,
                    job,
                    document,
                    revision,
                    result,
                    error,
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
        if kind == "batch":
            job["task_handle"] = handle
            if handle is False:
                self._finish_resolved_edit(
                    tab_id,
                    job,
                    False,
                    "Не удалось запустить пакетную правку",
                )

    def _on_resolved_impact_prepared(
        self,
        tab_id,
        job,
        document,
        revision,
        result,
        error,
    ):
        if job.get("cancelled"):
            self._finish_resolved_edit(tab_id, job, False, "Отменено")
            return
        if error is not None:
            self._finish_resolved_edit(tab_id, job, False, str(error))
            return
        if not isinstance(
            result,
            (PreparedImpactEditResult, PreparedRawTextEditResult),
        ):
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                "Правка не подготовлена",
            )
            return
        self._flush_resolved_view(tab_id)
        current = self._resolved_documents.get(tab_id)
        if current is not document:
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                "Документ изменён",
            )
            return
        if document.revision != revision:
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

        if isinstance(result, PreparedRawTextEditResult):
            try:
                if result.text == document.current_text:
                    ok = True
                else:
                    ok = document.apply(
                        ReplaceTextIntent(
                            result.text,
                            semantic_sections=result.semantic_sections,
                        )
                    )
            except Exception as exc:
                self._finish_resolved_edit(
                    tab_id,
                    job,
                    False,
                    str(exc),
                )
                return
            if ok:
                job["applied"] = True
                view = self._resolved_view(tab_id)
                if view is not None and getattr(view, "document", None) is document:
                    view.bind_document(document)
                if self.window is not None:
                    self.window.editor.set_tab_dirty(
                        document.tab_id,
                        document.is_dirty,
                    )
            self._finish_resolved_edit(
                tab_id,
                job,
                bool(ok),
                None if ok else "Не удалось применить правку текста",
            )
            return

        if result.needs_decision:
            if job.get("decisions") is not None:
                self._finish_resolved_edit(
                    tab_id,
                    job,
                    False,
                    "Не удалось согласовать решения по наследникам",
                )
                return
            if int(job.get("decision_round", 0)) >= 1:
                self._finish_resolved_edit(
                    tab_id,
                    job,
                    False,
                    "Не удалось согласовать решения по наследникам",
                )
                return
            context = self._impact_prompt_context(result, tab_id)
            try:
                decisions = self._prompt_resolved_inheritance(context)
            except Exception as exc:
                self._finish_resolved_edit(
                    tab_id,
                    job,
                    False,
                    str(exc),
                )
                return
            if decisions is None:
                self._finish_resolved_edit(
                    tab_id,
                    job,
                    False,
                    "Отменено",
                )
                return
            normalized = self._normalize_inheritance_decisions(
                decisions,
                context.get("entries", ()),
            )
            if normalized is None:
                self._finish_resolved_edit(
                    tab_id,
                    job,
                    False,
                    "Некорректные решения по наследникам",
                )
                return
            job["decisions"] = normalized
            job["decision_round"] = int(job.get("decision_round", 0)) + 1
            self._start_resolved_edit_job(tab_id, job)
            return

        prepared = result.prepared
        if not isinstance(prepared, PreparedFieldBatch):
            self._finish_resolved_edit(
                tab_id,
                job,
                False,
                "Пакет правок не подготовлен",
            )
            return
        try:
            if not result.owner_routed:
                self.log("Документ: " + OWNER_ROUTE_REQUIRED_ERROR)
                self._finish_resolved_edit(
                    tab_id,
                    job,
                    False,
                    OWNER_ROUTE_REQUIRED_ERROR,
                )
                return
            ok, error = self._apply_owner_routed_impact(
                tab_id,
                job,
                document,
                prepared,
                result,
            )
            if not ok:
                self.log(
                    "Документ: %s"
                    % (error or "Не удалось применить правку полей")
                )
                self._finish_resolved_edit(
                    tab_id,
                    job,
                    False,
                    error,
                )
                return
        except Exception as exc:
            self.log("Документ: не удалось применить правку: %s" % exc)
            self._finish_resolved_edit(tab_id, job, False, str(exc))
            return
        if ok:
            job["applied"] = True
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
                    semantic_sections=prepared.semantic_sections,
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
        reject_text = (
            str(job.get("kind") or "") == "text"
            and not ok
            and not job.get("applied")
        )
        callback = job.get("on_done")
        job["on_done"] = None
        job["task_handle"] = None
        job["on_progress"] = None
        job["progress_subscription"] = None
        job.pop("edits", None)
        job.pop("impact_progress_reporter", None)
        job.pop("decisions", None)
        if reject_text:
            reject_document = self._resolved_documents.get(
                str(tab_id or "")
            )
            if reject_document is not None:
                self._revert_resolved_text_view(tab_id, reject_document)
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
            sections=tuple(draft.sections or ()),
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
        sections=(),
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
            sections=sections,
        )
        if document is None:
            return False

        if line_edit is not None:
            if sections:
                self._apply_model_sections(document, sections)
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
            if sections:
                self._apply_model_sections(document, sections)
            return True
        return document.apply(
            ReplaceTextIntent(
                current_text,
                line_sources=line_sources,
                atomic=True,
                semantic_sections=(
                    tuple(sections) if sections else None
                ),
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
                          document_format=None, sections=()):
        """Единый вход открытия/фокуса resolved-вкладки (LTX и XML).

        ``document_format`` — ``"ltx"``/``"xml"``; ``None`` определяется
        по пути. Существующая вкладка сохраняет карту изменений,
        видимость источников, dirty и viewport. ``sections`` — начальная
        семантическая модель/provenance из
        ``assemble_resolved(..., include_sections=True)``.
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
                    sections=sections,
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
                            semantic_sections=(
                                tuple(sections) if sections else None
                            ),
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
                elif sections:
                    self._apply_model_sections(document, sections)
            if document is not None:
                # Повторное открытие привязанной вкладки снимает прежний
                # read-only-замок осиротевшей вкладки.
                existing_widget.set_editing_supported(True)
                existing_widget.set_editable(self.can_edit_documents())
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
            if opened:
                self._ensure_resolved_project_baseline(
                    tab_id,
                    existing_widget,
                    effective_root,
                )
            return bool(opened)

        document = self._ensure_resolved_document(
            tab_id,
            root_path=root_path,
            title=title,
            text=text,
            line_sources=line_sources,
            document_format=document_format,
            sections=sections,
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
            section_actions_provider=self.editor_section_actions_for,
            text_edit_handler=(
                lambda text, tid=tab_id: self.apply_resolved_text_edit(
                    tid,
                    text,
                )
            ),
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
        self._ensure_resolved_project_baseline(
            tab_id,
            view,
            effective_root,
        )
        return True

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
                sections=draft.sections,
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


# -*- coding: utf-8 -*-
"""UI-контроллер проектных операций PlatformApi.

Диалоги, вкладки и файловые операции живут в UI-слое и не входят в
платформенный runtime.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from dataclasses import replace
from os import PathLike
from pathlib import Path

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QFileDialog, QMessageBox

from sdk.contracts.events import Events, PLATFORM_OWNER
from sdk.features.documents import EffectiveBytes, EffectiveText
from sdk.features.projects import AssetDraftInfo, ProjectChanged, SavedDraft
from sdk.ui import WindowSpec

from app.documents import ResetIntent
from app.projects import (
    ProjectAssetTypeError,
    ProjectError,
    ProjectSettingError,
)
from app.projects.models import resolved_key
from app.patching.commit import write_preview as write_preview_use_case
from app.patching.models import PreviewStaleError
from app.patching.preview import (
    apply_roundtrip_reports,
    preview_risk_keys,
    verify_preview_roundtrip,
)
from app.projects import use_cases as project_use_cases
from ..platform.feature_flags import patch_write_enabled
from ..platform.task_runner import TaskRunnerMixin, active_vfs_dependencies
from ..platform.tasks import current_task
from ..patch_preview import ProjectPreviewDialog
from ..project_dialogs import (
    ProjectCreateDialog,
    ProjectLoadDialog,
    ProjectSettingsDialog,
)


logger = logging.getLogger(__name__)


class ProjectControllerMixin(TaskRunnerMixin):
    """Жизненный цикл проекта, сохранение и предпросмотр патча."""

    PATCH_PREVIEW_WINDOW_KEY = "platform.patch_preview.window"

    @property
    def _autosave_pending(self):
        return self._save_queue.autosave_pending

    @_autosave_pending.setter
    def _autosave_pending(self, value):
        self._save_queue.autosave_pending = bool(value)

    @property
    def _autosave_project(self):
        return self._save_queue.autosave_project

    @_autosave_project.setter
    def _autosave_project(self, value):
        self._save_queue.autosave_project = value

    @property
    def _autosave_pending_project(self):
        return self._save_queue.autosave_pending_project

    @_autosave_pending_project.setter
    def _autosave_pending_project(self, value):
        self._save_queue.autosave_pending_project = value

    @property
    def _save_reason(self):
        return self._save_queue.save_reason

    @_save_reason.setter
    def _save_reason(self, value):
        self._save_queue.save_reason = str(value or "")

    @property
    def _save_pending_reason(self):
        return self._save_queue.save_pending_reason

    @_save_pending_reason.setter
    def _save_pending_reason(self, value):
        self._save_queue.save_pending_reason = str(value or "")

    @staticmethod
    def _task_cancelled():
        """Отменена ли задача, выполняемая в текущем рабочем потоке."""
        handle = current_task()
        return bool(handle is not None and handle.is_cancelled)

    def is_project_active(self):
        return self.project.is_active

    def project_has_changes(self):
        return self.project.has_changes()

    def project_changed_paths(self):
        """Файлы активного проекта, изменённые относительно оригиналов."""
        if not self.project.is_active:
            return ()
        return tuple(Path(path) for path in self.project.changed_paths())

    def project_has_dirty(self):
        return self.project.has_dirty()

    def project_is_saving(self):
        """Идёт ли запись черновиков проекта (включая ожидающую)."""
        return bool(
            self._save_queue.autosave_running
            or self._autosave_pending
            or self._save_queue.has_jobs()
            or self._save_queue.has_pending()
            or self._close_flush_active()
        )

    def _patch_write_key(self, project=None):
        if project is None:
            project = self.project.active
        if project is None:
            return ""
        return "project.patch_write:%s" % project.id

    def _patch_write_active(self, project=None):
        key = self._patch_write_key(project)
        return bool(key and self.operations.is_active(key))

    def _close_flush_active(self):
        project = self.project.active
        if project is None:
            return False
        return self.operations.is_active("project.close:%s" % project.id)

    def _close_cleanup_active(self):
        return self.operations.is_active("project.close_cleanup")

    def _pending_resolved_edit_tabs(self):
        """Вкладки с неприменёнными фоновыми правками resolved."""
        tabs = set(self._resolved_edit_active)
        for tab_id, queue in self._resolved_edit_queues.items():
            if queue:
                tabs.add(str(tab_id))
        return tabs

    def project_has_pending_edits(self):
        """Есть ли неприменённые фоновые правки resolved-документов."""
        return bool(self._pending_resolved_edit_tabs())

    def _dirty_draft_count(self):
        """Сколько черновиков проекта ещё не записано на диск."""
        return (
            len(self.project.dirty_drafts())
            + len(self.project.dirty_resolved_drafts())
            + len(self.project.dirty_asset_drafts())
        )

    def project_name(self):
        if not self.project.is_active:
            return ""
        return str(self.project.active.name or "")

    def project_overlay(self):
        """Единый слой правок активного проекта для VFS.

        В UI-потоке не читаем канонический токен overlay: полный SHA1
        содержимого считается только в фоновой задаче. Для инвалидации
        снимка/кэшей платформа использует монотонную ревизию содержимого
        проекта.
        """
        overlay = self.project.project_overlay()
        revision = (
            str(self.project.content_revision)
            if self.project.is_active
            else ""
        )
        self.workspace.update_overlay(revision)
        return overlay

    def _mark_patch_preview_stale(
        self,
        reason=(
            "Проект изменился: предпросмотр устарел. "
            "Сформируйте патч заново."
        ),
    ):
        """Пометить предпросмотр патча устаревшим.

        Пересборка не запускается здесь: окно обновится при следующем
        открытии/явном запросе, как у «Просмотра игровых предметов».
        """
        self._patch_preview_stale = True
        self._patch_preview_token = ""
        self._patch_preview_content_revision = 0
        self._patch_preview_epoch = (
            getattr(self, "_patch_preview_epoch", 0) + 1
        )
        dialog = getattr(self, "_patch_preview_dialog", None)
        if dialog is None:
            return
        try:
            dialog.set_stale(True, reason)
        except RuntimeError:
            self._patch_preview_dialog = None

    def refresh_workspace(self, *, invalidate=True):
        """Обновить виртуальные файлы проекта и вернуть (added, removed)."""
        return self._restore_project_virtual_files(invalidate=invalidate)

    def _workspace_delta_paths(self):
        """Пути и корни, затронутые последним применением overlay."""
        workspace = self.workspace
        return [
            *getattr(workspace, "last_added_paths", ()),
            *getattr(workspace, "last_removed_paths", ()),
            *getattr(workspace, "last_removed_roots", ()),
        ]

    def _invalidate_project_cache(self):
        """Инвалидировать только корни, затронутые проектом.

        Черновики, resolved-правки и asset-черновики влияют на поддеревья
        своих корней. Виртуальные файлы, добавленные или удалённые
        последним применением overlay, входят в тот же единый набор.
        Пустой набор изменений означает, что пересобирать нечего: новый
        пустой проект не должен запускать полную предсборку дерева.
        """
        paths = list(self.project.changed_paths())
        paths.extend(self._workspace_delta_paths())
        if not paths:
            # Даже пустой новый проект меняет владельца preview: старый
            # предпросмотр патча не должен считаться актуальным.
            self._mark_patch_preview_stale()
            self.log("Проект: инвалидация не требуется (нет изменений)")
            return
        self._invalidate_paths(paths)

    def _invalidate_saved_paths(self, paths, *, refresh_same_root=()):
        """Сбросить кеш резолва для файлов, записанных в проект.

        Вызывается только из путей сохранения (Ctrl+S, автосохранение,
        запись из карточки). Правка в редакторе кеш не трогает: ключ
        резолва и так учитывает overlay, а сброс на каждый символ
        запускал бы пересборку корня во время набора.
        """
        paths = [
            Path(path) for path in (paths or ()) if path is not None
        ]
        if not paths:
            return
        invalidated = False
        try:
            self._invalidate_paths(
                paths,
                mark_preview_stale=False,
            )
            invalidated = True
        except Exception as exc:
            self.log(
                "Проект: не удалось сбросить кэш после сохранения: %s"
                % exc
            )
        if invalidated:
            try:
                self._mark_owner_projected_saved()
            except Exception as exc:
                logger.exception(
                    "Не удалось отметить сохранённые owner-проекции resolved"
                )
                self.log(
                    "Проект: не удалось обновить состояние resolved-вкладок: %s"
                    % exc
                )
            try:
                self._refresh_dependent_resolved_documents(
                    paths,
                    refresh_same_root=refresh_same_root,
                )
            except Exception as exc:
                logger.exception(
                    "Не удалось обновить зависимые resolved-вкладки"
                )
                self.log(
                    "Проект: не удалось обновить зависимые "
                    "resolved-вкладки: %s" % exc
                )

    def _invalidate_saved(self, saved):
        """Сбросить кеш по событиям :class:`SavedDraft`."""
        events = list(saved or ())
        saved_paths = [
            getattr(event, "path", None)
            for event in events
            if getattr(event, "kind", "") in ("file", "resolved", "asset")
        ]
        # Сохранение файлового черновика (raw LTX/XML) должно обновить и
        # resolved-проекцию того же корня, а не пропустить её как «свою».
        refresh_same_root = [
            getattr(event, "path", None)
            for event in events
            if getattr(event, "kind", "") == "file"
            and getattr(event, "path", None) is not None
        ]
        self._invalidate_saved_paths(
            saved_paths,
            refresh_same_root=refresh_same_root,
        )

    def _start_project_prebuild(self):
        """Пересобрать только затронутые проектом корни."""
        try:
            self.services.prebuild.ensure(
                overlay=self.project_overlay(),
                roots=getattr(self, "_project_prebuild_roots", None),
            )
        except Exception as exc:
            self.log(
                "Проект: не удалось запустить пересборку: %s" % exc
            )

    def workspace_forest(self):
        return self.workspace.forest_ref

    def workspace_generation(self):
        return self.workspace.generation

    def _restore_project_virtual_files(self, *, invalidate=True):
        """Восстановить новые файлы проекта в текущем дереве VFS."""
        forest = self.workspace.forest
        if forest is None:
            return 0, 0

        overlay = self.project_overlay()
        added, removed = self.workspace.apply_overlay(
            overlay,
            services=self.services.tree,
            overlay_revision=(
                str(self.project.content_revision)
                if self.project.is_active
                else ""
            ),
        )
        if added or removed:
            self.publish_tree_ready(forest)
            if invalidate:
                try:
                    self._invalidate_paths(
                        self._workspace_delta_paths()
                    )
                except Exception:
                    pass
            self.log(
                "Проект: VFS обновлён — добавлено файлов: %d, удалено: %d"
                % (added, removed)
            )
        elif self.workspace.is_stale:
            self.set_status(
                "Дерево устарело: требуется пересборка VFS",
            )
            self.log(
                "Проект: лес собран для другой ревизии overlay; "
                "виртуальные файлы не применены до пересборки VFS"
            )
        return added, removed

    def _schedule_change_map(self, kind, target):
        """Единый планировщик пересчёта карты изменённых строк.

        ``kind`` — ``"text"`` (цель — путь файла) или ``"resolved"``
        (цель — ``tab_id``/ключ resolved-черновика). Задача идёт через
        ``TaskService``: ``operation_key`` включает проект, канонический
        ключ документа и ревизию, поэтому повторный запрос той же
        ревизии дедуплицируется, а результат устаревшей ревизии
        отбрасывается при применении.
        """
        project = self.project.active
        if project is None or self.tasks is None:
            return None
        if kind == "resolved":
            draft = self.project.get_resolved_draft(target)
            if draft is None or draft.change_ranges:
                return None
            revision = int(draft.revision)
            canonical = resolved_key(draft.tab_id, draft.root_path)
            if not canonical:
                return None
            operation_key = (
                "project.change_map:resolved:%s:%s:%s"
                % (project.id, canonical, revision)
            )
            title = "Карта изменений resolved: %s" % canonical
            work = lambda _log: self.project.refresh_resolved_change_map(
                canonical,
                revision,
            )
            error_label = "resolved %s" % canonical
        elif kind == "text":
            path = Path(target)
            draft = self.project.get_draft(path)
            if draft is None or draft.change_ranges:
                return None
            revision = int(draft.revision)
            canonical = self.project.path_key(path)
            operation_key = "project.change_map:%s:%s:%s" % (
                project.id,
                canonical,
                revision,
            )
            title = "Карта изменений: %s" % path.name
            work = lambda _log: self.project.refresh_change_map(
                path,
                revision,
            )
            error_label = path.name
        else:
            raise ValueError("Неизвестный вид карты изменений: %s" % kind)
        return self._run_task(
            work,
            lambda done, _error: self._apply_change_map(
                kind,
                target,
                revision,
                bool(done),
            ),
            operation_key=operation_key,
            title=title,
            owner=project.id,
            on_error=lambda exc: self.log(
                "Проект: не удалось запустить карту изменений %s: %s"
                % (error_label, exc)
            ),
        )

    def _apply_change_map(self, kind, target, revision, ok):
        """Показать насечки, когда фоновая карта строк готова."""
        if not ok or not self.project.is_active:
            return
        editor = self._editor_widget()
        if editor is None:
            return
        if kind == "resolved":
            draft = self.project.get_resolved_draft(target)
            if draft is None or int(draft.revision) != int(revision):
                return
            view = editor.get_tab(str(target or ""))
            from ..editor import ResolvedView

            if isinstance(view, ResolvedView):
                view.set_change_ranges(draft.change_ranges)
            return
        path = Path(target)
        draft = self.project.get_draft(path)
        if draft is None or int(draft.revision) != int(revision):
            return
        editor.set_change_ranges(path, draft.change_ranges)

    def _restore_change_maps(self):
        """Восстановить карты изменённых строк после загрузки проекта.

        Карта хранится в черновике, но могла не сохраниться (или быть
        посчитанной старой версией). Без отдельного прохода вкладки
        открываются без «насечек», хотя изменения есть.
        """
        if not self.project.is_active:
            return
        try:
            drafts = list(self.project.changed_drafts())
            resolved_drafts = list(
                self.project.changed_resolved_drafts()
            )
        except Exception:
            logger.exception("Не удалось прочитать черновики проекта")
            return
        for draft in drafts:
            if draft.change_ranges:
                continue
            self._schedule_change_map("text", Path(draft.path))
        for draft in resolved_drafts:
            if draft.change_ranges:
                continue
            key = resolved_key(draft.tab_id, draft.root_path)
            if key:
                target = (
                    draft.tab_id
                    if str(draft.tab_id or "").strip()
                    else key
                )
                self._schedule_change_map("resolved", target)

    @staticmethod
    def _notify_save_done(on_done, ok, error=None):
        if not callable(on_done):
            return
        try:
            on_done(bool(ok), error)
        except Exception:
            logger.exception("Ошибка обработчика фонового сохранения")

    @staticmethod
    def _is_single_text_path(value):
        return isinstance(value, (str, Path, PathLike))

    def save_text_draft(
        self,
        path,
        text=None,
        *,
        on_done=None,
        original_text=None,
    ):
        """Единственный вход записи текстовых черновиков проекта (async).

        Один файл: ``save_text_draft(path, text, on_done=...,
        original_text=...)``. Пачка: ``save_text_draft(((path, text),
        ...), on_done=...)``; пачка атомарна.
        """
        if self._is_single_text_path(path):
            if text is None:
                self._notify_save_done(
                    on_done,
                    False,
                    "Не передан текст черновика",
                )
                return False
            return self._save_text_single(
                Path(path),
                str(text),
                on_done=on_done,
                original_text=(
                    None if original_text is None else str(original_text)
                ),
            )
        if text is not None or original_text is not None:
            self._notify_save_done(
                on_done,
                False,
                "Пачка черновиков не принимает text/original_text",
            )
            return False
        try:
            files = list(path)
        except TypeError:
            self._notify_save_done(
                on_done,
                False,
                "Некорректный список черновиков",
            )
            return False
        return self._save_text_batch(files, on_done=on_done)

    def _save_text_single(
        self,
        path,
        text,
        *,
        on_done=None,
        original_text=None,
    ):
        if not self.project.is_active:
            self._notify_save_done(
                on_done,
                False,
                "Создайте проект, чтобы сохранять изменения",
            )
            return False

        path = Path(path)
        key = self.project.path_key(path)
        request = {
            "path": path,
            "text": str(text or ""),
            "original_text": (
                None if original_text is None else str(original_text)
            ),
            "on_done": on_done,
            "project": self.project.active,
        }
        queue = self._save_queue
        if queue.has_key(key):
            # Последняя версия текста заменит предыдущую после записи.
            # Это же правило действует, пока файл пишет batch-запись.
            queue.set_pending(key, request)
            return True
        return self._start_text_save(key, request)

    def _text_save_blocked(self):
        """Идёт ли сейчас общий проход сохранения проекта."""
        return bool(
            self._save_queue.autosave_running
            or self._close_flush_active()
        )

    def _start_text_save(self, key, request):
        path = Path(request["path"])
        project = request.get("project") or self.project.active
        if (
            project is None
            or not self.project.is_active
            or self.project.active is not project
        ):
            self._notify_save_done(
                request.get("on_done"),
                False,
                "Проект закрыт во время сохранения",
            )
            return False
        try:
            target, payload, revision, saved_at = (
                self.project.stage_text_draft(
                    path,
                    request["text"],
                    original_text=request.get("original_text"),
                )
            )
        except Exception as exc:
            self.log(
                "Проект: не удалось подготовить сохранение %s: %s"
                % (path.name, exc)
            )
            self._notify_save_done(
                request.get("on_done"),
                False,
                str(exc),
            )
            return False

        job = dict(request)
        job.update(
            kind="single",
            key=key,
            target=target,
            payload=payload,
            revision=revision,
            saved_at=saved_at,
            project=project,
            task_started=False,
        )
        self._save_queue.set_job(key, job)
        self._update_project_status()
        if self._text_save_blocked():
            # Общий проход уже пишет проект: дождёмся его завершения,
            # чтобы не запускать две записи одновременно.
            return True
        return self._start_text_job(job)

    def _start_text_job(self, job):
        if job.get("task_started"):
            return True
        key = job["key"]
        path = Path(job["path"])
        project = job.get("project")
        if (
            project is None
            or not self.project.is_active
            or self.project.active is not project
        ):
            self._finish_text_save(
                key,
                job,
                ProjectError("Проект закрыт во время сохранения"),
            )
            return False
        if self._text_save_blocked():
            return True
        job["task_started"] = True
        target = job["target"]
        payload = job["payload"]
        revision = job["revision"]

        def work(_log):
            if not self.project.write_staged_draft(
                path,
                target,
                payload,
                revision,
            ):
                raise ProjectError(
                    "Черновик изменён во время сохранения: %s" % path.name
                )
            return target

        def finish(_result, error):
            self._finish_text_save(key, job, error)

        def start_error(exc):
            job["task_started"] = False
            self._finish_text_save(key, job, exc)

        launched = self._run_task(
            work,
            finish,
            operation_key="project.text-save:%s" % key,
            title="Сохранение текста: %s" % path.name,
            owner=project.id,
            on_error=start_error,
        )
        return launched is not False

    def _finish_text_save(self, key, job, error):
        queue = self._save_queue
        current = queue.get_job(key)
        if current is not job:
            return
        queue.pop_job(key, job)

        path = Path(job["path"])
        message = None if error is None else str(error)
        ok = False
        saved_event = None

        if error is None:
            if not self.project.is_active:
                message = "Проект закрыт во время сохранения"
            elif self.project.active is not job.get("project"):
                message = "Во время сохранения открыт другой проект"
            elif self.project.mark_draft_saved(
                path,
                job["revision"],
                job["saved_at"],
            ):
                ok = True
                saved_project = job.get("project")
                sections, full = self.project.save_event_scope(
                    getattr(saved_project, "id", ""),
                    "file",
                    key,
                    job["revision"],
                )
                saved_event = SavedDraft(
                    kind="file",
                    key=key,
                    path=path,
                    revision=int(job["revision"]),
                    size=len(job["text"]),
                    sections=sections,
                    full=full,
                )
            else:
                message = "Черновик изменён во время сохранения"

        # На время callback'а ключ остаётся занятым: повторный вызов
        # сохранения из обработчика попадёт в pending, а не запустит
        # второй воркер для того же файла.
        marker = {
            "kind": "transition",
            "project": job.get("project"),
        }
        queue.set_job(key, marker)
        try:
            if ok:
                if self.window is not None:
                    editor = getattr(self.window, "editor", None)
                    if editor is not None:
                        try:
                            editor.mark_clean(path, job["text"])
                        except Exception:
                            pass
                if saved_event is not None:
                    try:
                        self._invalidate_saved([saved_event])
                    except Exception as exc:
                        self.log(
                            "Проект: не удалось сбросить кэш после %s: %s"
                            % (path.name, exc)
                        )
                    self.events.publish(
                        Events.PROJECT_SAVED,
                        saved_event,
                    )
                self.log("Проект: сохранён текст %s" % path.name)
            elif message:
                self.log(
                    "Проект: ошибка сохранения %s: %s"
                    % (path.name, message)
                )

            self._notify_save_done(job.get("on_done"), ok, message)
        finally:
            queue.pop_job(key, marker)

        pending = queue.pop_pending(key)
        if pending is not None:
            self._start_pending_text_save(key, pending)

        self._update_project_status()
        self._resume_patch_preview_after_save(
            job.get("project"),
            error,
        )
        self._resume_pending_project_save(job.get("project"))

    def _start_pending_text_save(self, key, request):
        path = Path(request["path"])
        project = request.get("project") or self.project.active
        if (
            project is None
            or not self.project.is_active
            or self.project.active is not project
        ):
            self._notify_save_done(
                request.get("on_done"),
                False,
                "Проект закрыт во время сохранения",
            )
            return False
        return self._start_text_save(key, request)

    def _save_text_batch(self, files, *, on_done=None):
        """Атомарно записать пачку текстовых черновиков через очередь."""
        if not self.project.is_active:
            message = "Создайте проект, чтобы создавать файлы"
            self.set_status(message, 7000)
            self._notify_save_done(on_done, False, message)
            return False

        by_key = {}
        for path, text in files:
            path = Path(path)
            by_key[self.project.path_key(path)] = (
                path,
                str(text or ""),
            )
        normalized = list(by_key.values())
        if not normalized:
            message = "Нет файлов для записи"
            self.set_status(message, 5000)
            self._notify_save_done(on_done, False, message)
            return False

        queue = self._save_queue
        keys = tuple(by_key)
        for key, (path, _text) in by_key.items():
            if queue.has_key(key):
                message = "Файл уже сохраняется: %s" % path.name
                self.set_status(message, 5000)
                self._notify_save_done(on_done, False, message)
                return False

        project = self.project.active
        staged = []
        try:
            for path, text in normalized:
                draft = self.project.get_draft(path)
                snapshot = replace(draft) if draft is not None else None
                try:
                    target, payload, revision, saved_at = (
                        self.project.stage_text_draft(path, text)
                    )
                except Exception:
                    # stage мог успеть изменить черновик в памяти до
                    # ошибки сериализации — такой след тоже откатываем.
                    current = self.project.get_draft(path)
                    if current is not None and (
                        snapshot is None
                        or int(current.revision) != int(snapshot.revision)
                    ):
                        staged.append(
                            {
                                "path": path,
                                "text": text,
                                "snapshot": snapshot,
                                "target": None,
                                "payload": None,
                                "revision": int(current.revision),
                                "saved_at": 0.0,
                            }
                        )
                    raise
                staged.append(
                    {
                        "path": path,
                        "text": text,
                        "snapshot": snapshot,
                        "target": target,
                        "payload": payload,
                        "revision": revision,
                        "saved_at": saved_at,
                    }
                )
        except Exception as exc:
            rollback_errors = self._rollback_text_batch(staged, project)
            message = str(exc)
            if rollback_errors:
                message += "\nОткат: " + "; ".join(rollback_errors)
            self.log("Проект: не удалось подготовить файлы: %s" % message)
            self._notify_save_done(on_done, False, message)
            return False

        job = {
            "kind": "batch",
            "files": tuple(normalized),
            "keys": keys,
            "staged": staged,
            "project": project,
            "on_done": on_done,
            "task_started": False,
            "completed": False,
        }
        for key in keys:
            queue.set_job(key, job)
        self._update_project_status()
        if self._text_save_blocked():
            # Общий проход уже пишет проект: стартуем после него.
            return True
        return self._start_text_batch_job(job)

    def _start_text_batch_job(self, job):
        if job.get("completed"):
            return False
        if job.get("task_started"):
            return True
        project = job.get("project")
        if (
            project is None
            or not self.project.is_active
            or self.project.active is not project
        ):
            self._finish_text_batch(
                job,
                ProjectError("Проект закрыт во время сохранения"),
            )
            return False
        if self._text_save_blocked():
            return True
        keys = job["keys"]
        staged = job["staged"]
        digest = hashlib.sha1(
            "|".join(sorted(keys)).encode("utf-8", "replace")
        ).hexdigest()[:16]
        title = (
            "Сохранение текста: %s" % job["files"][0][0].name
            if len(job["files"]) == 1
            else "Сохранение файлов проекта: %d" % len(job["files"])
        )
        job["task_started"] = True

        def work(_log):
            try:
                for item in staged:
                    if not self.project.write_staged_draft(
                        item["path"],
                        item["target"],
                        item["payload"],
                        item["revision"],
                    ):
                        raise ProjectError(
                            "Черновик изменён во время сохранения: %s"
                            % item["path"].name
                        )
            except Exception:
                job["rollback_errors"] = self._rollback_text_batch(
                    staged,
                    project,
                )
                raise
            return True

        def finish(_result, error):
            self._finish_text_batch(job, error)

        def start_error(exc):
            job["task_started"] = False
            job["rollback_errors"] = self._rollback_text_batch(
                staged,
                project,
            )
            self._finish_text_batch(job, exc)

        launched = self._run_task(
            work,
            finish,
            operation_key="project.text-batch:%s" % digest,
            title=title,
            owner=project.id,
            on_error=start_error,
        )
        return launched is not False

    def _rollback_text_batch(self, staged, project=None):
        """Вернуть черновики к снимкам; вызывается вне UI-цикла.

        Откат не перезаписывает черновик, который изменился после
        подготовки снимка: более новая правка пользователя важнее.
        """
        errors = []
        for item in reversed(staged):
            path = item["path"]
            try:
                self.project.rollback_text_draft(
                    path,
                    item.get("snapshot"),
                    item.get("revision"),
                    expected_project=project,
                )
            except Exception as exc:
                errors.append("%s: %s" % (path, exc))
        return errors

    def _finish_text_batch(self, job, error):
        if job.get("completed"):
            return
        job["completed"] = True
        queue = self._save_queue
        keys = tuple(job["keys"])
        project = job.get("project")
        for key in keys:
            queue.pop_job(key, job)
        staged = job["staged"]
        message = None
        ok = False
        events = []

        markers = {}
        for key in keys:
            marker = {"kind": "transition", "project": project}
            queue.set_job(key, marker)
            markers[key] = marker
        try:
            if error is None:
                if not self.project.is_active:
                    message = "Проект закрыт во время сохранения"
                elif self.project.active is not project:
                    message = "Во время сохранения открыт другой проект"
                else:
                    entries = [
                        (
                            item["path"],
                            item["revision"],
                            item["saved_at"],
                        )
                        for item in staged
                    ]
                    ok = self.project.mark_drafts_saved(entries)
                    if ok:
                        events = []
                        for key, item in zip(keys, staged):
                            sections, full = self.project.save_event_scope(
                                getattr(project, "id", ""),
                                "file",
                                key,
                                item["revision"],
                            )
                            events.append(
                                SavedDraft(
                                    kind="file",
                                    key=key,
                                    path=item["path"],
                                    revision=int(item["revision"]),
                                    size=len(item["text"]),
                                    sections=sections,
                                    full=full,
                                )
                            )
                    else:
                        changed = None
                        for item in staged:
                            draft = self.project.get_draft(item["path"])
                            if (
                                draft is None
                                or int(draft.revision)
                                != int(item["revision"])
                            ):
                                changed = item["path"]
                                break
                        message = (
                            "Черновик изменён во время сохранения: %s"
                            % (changed or staged[0]["path"]).name
                        )
            else:
                message = str(error)
                rollback_errors = job.get("rollback_errors") or []
                if rollback_errors:
                    message += "\nОткат: " + "; ".join(rollback_errors)

            if ok:
                for path, _text in job["files"]:
                    self._schedule_change_map("text", path)
                try:
                    self._invalidate_saved(events)
                except Exception as exc:
                    self.log(
                        "Проект: не удалось сбросить кэш резолва: %s" % exc
                    )
                if self.window is not None:
                    editor = getattr(self.window, "editor", None)
                    if editor is not None:
                        for path, text in job["files"]:
                            try:
                                editor.mark_clean(path, text)
                            except Exception:
                                pass
                for event in events:
                    self.events.publish(Events.PROJECT_SAVED, event)
                self.log(
                    "Проект: сохранены файлы: %s"
                    % ", ".join(path.name for path, _ in job["files"])
                )
            elif message:
                self.log("Проект: ошибка сохранения файлов: %s" % message)

            self._notify_save_done(job.get("on_done"), ok, message)
        finally:
            for key in keys:
                queue.pop_job(key, markers[key])

        for key in keys:
            pending = queue.pop_pending(key)
            if pending is not None:
                self._start_pending_text_save(key, pending)
        self._update_project_status()
        self._resume_patch_preview_after_save(project, error)
        self._resume_pending_project_save(project)

    def _flush_pending_text_saves(self, project=None):
        """Перенести pending-текст в черновик перед закрытием/сменой."""
        if project is None:
            project = self.project.active
        if project is None:
            return
        queue = self._save_queue
        for key, request in queue.pending_items():
            if request.get("project") is not project:
                continue
            queue.pop_pending(key, request)
            if self.project.active is not project:
                break
            try:
                self.project.update_draft(
                    request["path"],
                    request["text"],
                    original_text=request.get("original_text"),
                )
            except Exception as exc:
                self.log(
                    "Проект: не удалось применить отложенное сохранение "
                    "%s: %s" % (Path(request["path"]).name, exc)
                )
                self._notify_save_done(
                    request.get("on_done"),
                    False,
                    str(exc),
                )

    def _abandon_text_saves(
        self,
        project,
        reason="Проект изменён во время сохранения",
    ):
        """Снять ещё не запущенные воркеры старого проекта."""
        if project is None:
            return
        queue = self._save_queue
        jobs = []
        seen = set()
        for key, job in queue.jobs_items():
            if not isinstance(job, dict):
                continue
            if job.get("kind") == "transition":
                continue
            if job.get("project") is not project:
                continue
            if job.get("task_started"):
                continue
            if id(job) in seen:
                continue
            seen.add(id(job))
            jobs.append(job)
        for job in jobs:
            if job.get("kind") == "batch":
                job["completed"] = True
                for key in job.get("keys", ()):
                    queue.pop_job(key, job)
            else:
                key = job.get("key")
                queue.pop_job(key, job)
            self._notify_save_done(job.get("on_done"), False, reason)
        for key, request in queue.pending_items():
            if request.get("project") is not project:
                continue
            queue.pop_pending(key, request)
            self._notify_save_done(
                request.get("on_done"),
                False,
                reason,
            )
        self._fail_save_waiters(project, reason)

    def _start_deferred_text_saves(self):
        """Запустить staged-записи, ждавшие окончания общего прохода."""
        if self._text_save_blocked():
            return
        queue = self._save_queue
        seen = set()
        for key, job in queue.jobs_items():
            if not isinstance(job, dict):
                continue
            kind = job.get("kind")
            if kind == "transition" or job.get("task_started"):
                continue
            if id(job) in seen:
                continue
            seen.add(id(job))
            if kind == "batch":
                self._start_text_batch_job(job)
            else:
                self._start_text_job(job)
            if self._text_save_blocked():
                return

    def _resume_pending_project_save(self, project=None):
        """Запустить отложенный общий проход, когда текст уже записан."""
        if not self._autosave_pending:
            return
        if self._save_queue.activation_active:
            return
        queue = self._save_queue
        if (
            self._save_queue.autosave_running
            or self._close_flush_active()
            or queue.has_jobs()
            or queue.has_pending()
        ):
            return
        pending = self._autosave_pending_project or project
        reason = self._save_pending_reason or "autosave"
        self._autosave_pending = False
        self._autosave_pending_project = None
        self._save_pending_reason = ""
        if (
            pending is None
            or not self.project.is_active
            or self.project.active is not pending
        ):
            return
        self.request_project_save(reason)

    def register_project_asset_type(self, asset_type, owner=None):
        """Зарегистрировать тип двоичного ресурса от имени модуля."""
        try:
            registered = self.asset_types.register(
                asset_type,
                owner=owner,
            )
        except ProjectAssetTypeError as exc:
            self.log("Проект: тип ресурса не зарегистрирован: %s" % exc)
            return False

        self.project.invalidate_preview_cache()
        self.log(
            "Проект: зарегистрирован тип ресурса %s (%s/%s)"
            % (
                registered.key,
                registered.vfs_root,
                ", ".join(registered.extensions),
            )
        )
        return True

    def unregister_project_asset_type(self, key, owner=None):
        if not self.asset_types.unregister(key, owner=owner):
            return False
        self.project.invalidate_preview_cache()
        self.log("Проект: тип ресурса снят: %s" % key)
        return True

    def project_asset_types(self):
        return self.asset_types.types()

    # -------------------------------------------------- настройки модулей
    def register_project_setting(self, setting, owner=None):
        """Зарегистрировать настройку проекта от имени модуля."""
        try:
            registered = self.project_setting_registry.register(
                setting,
                owner=owner,
            )
        except ProjectSettingError as exc:
            self.log("Проект: настройка не зарегистрирована: %s" % exc)
            return False

        self.project.invalidate_preview_cache()
        self.log(
            "Проект: зарегистрирована настройка %s (%s)"
            % (registered.key, registered.label)
        )
        return True

    def unregister_project_setting(self, key, owner=None):
        if not self.project_setting_registry.unregister(key, owner=owner):
            return False
        self.project.invalidate_preview_cache()
        self.log("Проект: настройка снята: %s" % key)
        return True

    def project_setting_definitions(self):
        """Описания настроек, которые показываются в окне проекта."""
        return self.project_setting_registry.settings()

    def _project_setting_owner_data(self, definitions):
        """Владельцы и заголовки модулей для группировки настроек."""
        owners = {
            setting.key: self.project_setting_registry.owner(setting.key)
            for setting in definitions
        }
        titles = {
            owner: self.module_title(owner)
            for owner in sorted(set(owners.values()))
            if owner
        }
        return owners, titles

    def project_setting(self, key, default=None):
        """Текущее значение настройки активного проекта."""
        setting = self.project_setting_registry.get(key)
        fallback = (
            default
            if default is not None
            else (setting.default if setting is not None else None)
        )
        if not self.project.is_active:
            return fallback
        value = self.project.module_setting(key, fallback)
        if setting is None:
            return value
        try:
            return self.project_setting_registry.normalize(key, value)
        except ProjectSettingError:
            return fallback

    def set_project_setting(self, key, value):
        """Сохранить значение настройки в активном проекте."""
        setting = self.project_setting_registry.get(key)
        if setting is None:
            self.log("Проект: неизвестная настройка %s" % key)
            return False

        try:
            normalized = self.project_setting_registry.normalize(key, value)
            self.project.set_module_setting(key, normalized)
        except (ProjectSettingError, ProjectError) as exc:
            self.log("Проект: настройка %s не изменена: %s" % (key, exc))
            return False

        self._mark_patch_preview_stale()
        self.events.publish(
            Events.PROJECT_SETTINGS_CHANGED,
            {setting.key: normalized},
        )
        self.log(
            "Проект: настройка %s = %r" % (setting.key, normalized)
        )
        return True

    def register_file_reader(self, reader):
        try:
            subscription = self.file_readers.register(reader)
        except TypeError as exc:
            self.log("Проект: читатель не зарегистрирован: %s" % exc)
            return None
        self.log(
            "Проект: зарегистрирован читатель %s"
            % type(reader).__name__
        )
        return subscription

    def read_file_view(self, path, data=None):
        return self.file_readers.read(path, data)

    def _register_save_waiter(
        self,
        project,
        kind,
        path,
        revision,
        on_done,
    ):
        if on_done is None:
            return
        self._save_queue.add_waiter(
            {
                "project": project,
                "kind": str(kind),
                "path": Path(path),
                "revision": int(revision),
                "on_done": on_done,
            }
        )

    def _fail_save_waiters(self, project, message):
        for waiter in self._save_queue.clear_waiters(project):
            self._notify_save_done(
                waiter.get("on_done"),
                False,
                message,
            )

    def _resolve_save_waiters(
        self,
        project,
        saved,
        error,
        *,
        more_pending=False,
    ):
        events = list(saved or ())
        for waiter in self._save_queue.waiters_for(project):
            callback = waiter.get("on_done")
            if error is not None:
                self._save_queue.remove_waiter(waiter)
                self._notify_save_done(callback, False, str(error))
                continue
            kind = waiter.get("kind", "")
            path = Path(waiter.get("path"))
            key = self.paths.key(path)
            revision = int(waiter.get("revision", 0))
            matched = False
            for event in events:
                if getattr(event, "kind", "") != kind:
                    continue
                if kind == "asset":
                    event_path = getattr(event, "path", None)
                    if (
                        event_path is None
                        or self.paths.key(event_path) != key
                    ):
                        continue
                if int(getattr(event, "revision", 0)) >= revision:
                    matched = True
                    break
            if matched:
                self._save_queue.remove_waiter(waiter)
                self._notify_save_done(callback, True, None)
                continue
            if more_pending:
                continue
            if kind == "asset":
                draft = (
                    self.project.get_asset_draft(path)
                    if (
                        self.project.is_active
                        and self.project.active is project
                    )
                    else None
                )
                if (
                    draft is not None
                    and not draft.is_dirty
                    and int(draft.revision) >= revision
                ):
                    self._save_queue.remove_waiter(waiter)
                    self._notify_save_done(callback, True, None)
                    continue
            self._save_queue.remove_waiter(waiter)
            self._notify_save_done(
                callback,
                False,
                "Черновик изменён во время сохранения",
            )

    def update_project_asset(self, path, data):
        """Обновить двоичный черновик в памяти."""
        if not self.project.is_active:
            self.set_status(
                "Создайте проект, чтобы изменять ресурсы",
                7000,
            )
            return False

        try:
            self.project.update_asset_draft(path, data)
        except ProjectError as exc:
            self.show_error(str(exc))
            return False

        self._mark_patch_preview_stale()
        self._update_project_status()
        return True

    def save_project_asset(self, path, data=None, *, on_done=None):
        """Единственный вход сохранения asset-черновика (async).

        Один вызов обновляет черновик переданными ``data`` (или берёт уже
        обновлённый) и ставит запись JSON в общую очередь сохранения
        :meth:`request_project_save` (``SavedDraft kind="asset"`` с
        ``revision``/``size``). ``on_done(ok, error)`` вызывается в
        UI-потоке после фактической записи или ошибки.
        """
        if not self.project.is_active:
            message = "Создайте проект, чтобы сохранять ресурсы"
            self.set_status(message, 7000)
            self._notify_save_done(on_done, False, message)
            return False

        path = Path(path)
        try:
            if data is None:
                draft = self.project.get_asset_draft(path)
                if draft is None:
                    raise ProjectError(
                        "Двоичный черновик не найден: %s" % path
                    )
            else:
                previous = self.project.get_asset_draft(path)
                previous_revision = (
                    int(previous.revision)
                    if previous is not None
                    else None
                )
                draft = self.project.update_asset_draft(path, data)
                if (
                    previous is None
                    or int(draft.revision) != previous_revision
                ):
                    self._mark_patch_preview_stale()
        except ProjectError as exc:
            self.show_error(str(exc))
            self._notify_save_done(on_done, False, str(exc))
            return False

        self._update_project_status()
        if (
            not self.project.has_dirty()
            and not self.project.has_pending_cleanup()
        ):
            self._notify_save_done(on_done, True, None)
            return True
        project = self.project.active
        self._register_save_waiter(
            project,
            "asset",
            path,
            draft.revision,
            on_done,
        )
        started = bool(self.request_project_save("manual"))
        if not started and on_done is not None:
            for waiter in self._save_queue.waiters_for(project):
                if (
                    waiter.get("path") == path
                    and waiter.get("kind") == "asset"
                    and waiter.get("on_done") is on_done
                ):
                    self._save_queue.remove_waiter(waiter)
                    self._notify_save_done(
                        on_done,
                        False,
                        "Не удалось поставить сохранение в очередь",
                    )
                    break
        return started

    def project_asset_drafts(self):
        """Двоичные черновики активного проекта."""
        if not self.project.is_active:
            return ()
        return tuple(
            AssetDraftInfo(
                path=draft.path,
                is_new=bool(draft.is_new),
                changed=bool(draft.has_changes),
                dirty=bool(draft.is_dirty),
                size=int(draft.size),
            )
            for draft in self.project.active.assets.values()
        )

    def set_editor_tab_dirty(self, tab_id, dirty, owner=None):
        if self.window is None:
            return False
        editor = getattr(self.window, "editor", None)
        setter = getattr(editor, "set_tab_dirty", None)
        if callable(setter):
            if owner is None:
                return bool(setter(tab_id, bool(dirty)))
            return bool(setter(tab_id, bool(dirty), owner=owner))
        return False

    def set_editor_tab_busy(self, tab_id, busy, owner=None):
        if self.window is None:
            return False
        editor = getattr(self.window, "editor", None)
        setter = getattr(editor, "set_tab_busy", None)
        if callable(setter):
            if owner is None:
                return bool(setter(str(tab_id or ""), bool(busy)))
            return bool(setter(str(tab_id or ""), bool(busy), owner=owner))
        return False

    def _flush_editor_pending(self, paths=None):
        """Перенести отложенный текст вкладок в проектные черновики.

        ``paths`` ограничивает операцию конкретными файлами; без него
        флашатся все вкладки (нужно только перед патчем).
        """
        if self.window is None:
            return
        editor = getattr(self.window, "editor", None)
        flush = getattr(editor, "flush_pending", None)
        if callable(flush):
            try:
                if paths is None:
                    flush()
                else:
                    flush(paths=list(paths))
            except Exception:
                logger.exception(
                    "Не удалось зафиксировать отложенный текст вкладок"
                )

    def _save_after_tab_close(self, _tab_id=None):
        """Сохранить изменения, зафиксированные при закрытии вкладки."""
        if self._closing:
            return 0
        if self._save_queue.activation_active:
            return 0
        if not self.project.is_active:
            return 0
        return self.request_project_save("tab_close")

    def save_project_now(self):
        """Записать черновики проекта, не блокируя UI-поток.

        Запись идёт задачей через общий проход сохранения.
        """
        if not self.project.is_active:
            self.set_status(
                "Создайте проект, чтобы сохранять изменения",
                7000,
            )
            return 0

        return self.request_project_save("manual")

    def read_effective_text(self, path):
        """Итоговый текст файла: черновик проекта или оригинал.

        Единственный канонический вход чтения текста. Пустой черновик
        возвращается как ``text == ""`` с ``has_draft=True`` и не
        подменяется оригиналом с диска.
        """
        path = Path(path)
        if self.project.is_active:
            text = self.project.get_text(path)
            if text is not None:
                return EffectiveText(
                    text=str(text),
                    has_draft=True,
                    exists=True,
                )
        try:
            if path.suffix.lower() == ".xml":
                text = self.services.tree.read_xml_text(path)
            else:
                text = self.services.tree.read_text(path)
        except FileNotFoundError:
            return EffectiveText(text="", has_draft=False, exists=False)
        return EffectiveText(text=str(text), has_draft=False, exists=True)

    def read_effective_bytes(self, path):
        """Итоговые байты файла: двоичный черновик проекта или оригинал.

        Единственный канонический вход чтения двоичных данных. Пустой
        черновик возвращается как ``data == b""`` с ``has_draft=True``.
        """
        path = Path(path)
        if self.project.is_active:
            draft = self.project.get_asset_draft(path)
            if draft is not None:
                return EffectiveBytes(
                    data=bytes(draft.current_bytes),
                    has_draft=True,
                    exists=True,
                )
        try:
            data = self.services.tree.read_bytes(path)
        except FileNotFoundError:
            return EffectiveBytes(data=b"", has_draft=False, exists=False)
        return EffectiveBytes(
            data=bytes(data),
            has_draft=False,
            exists=True,
        )

    def document_original_text(self, path):
        """Исходный текст файла до правок проекта (для меток изменений)."""
        if not self.project.is_active:
            return None
        draft = self.project.get_draft(Path(path))
        if draft is None:
            return None
        return str(draft.original_text)

    def document_change_ranges(self, path):
        """Готовая карта изменённых строк черновика (если рассчитана)."""
        if not self.project.is_active:
            return None
        draft = self.project.get_draft(Path(path))
        if draft is None:
            return None
        return draft.change_ranges

    def on_document_changed(self, path, text):
        if not self.project.is_active:
            return
        original_text = None
        editor = self._editor_widget()
        if editor is not None:
            try:
                original_text = editor.baseline_for_path(
                    path,
                    key=self.paths.key,
                )
            except Exception:
                original_text = None
        try:
            if original_text is None:
                self.project.update_draft(path, text)
            else:
                self.project.update_draft(
                    path,
                    text,
                    original_text=original_text,
                )
        except ProjectError as exc:
            self.log("Проект: не удалось обновить черновик: %s" % exc)
            return
        except Exception:
            logger.exception("Не удалось обновить черновик %s", path)
            self.log("Проект: непредвиденная ошибка черновика (crash.log)")
            return

        # Кеш здесь намеренно не сбрасывается: черновик живёт в памяти,
        # а ключ резолва уже включает overlay проекта. Инвалидация — и,
        # значит, пересборка корня — выполняется только при сохранении.
        self._mark_patch_preview_stale()
        self._update_project_status()
        if Path(path).suffix.lower() in (".ltx", ".dltx"):
            self._refresh_after_file_draft_change(Path(path))

    def _refresh_after_file_draft_change(self, path):
        """Обновить зависимые resolved-вкладки после правки raw-черновика."""
        try:
            return self._refresh_owner_affected_resolved_documents([path])
        except AttributeError:
            # Минимальные контроллеры без resolved-микшина (unit-тесты).
            return 0
        except Exception as exc:
            logger.exception(
                "Не удалось обновить resolved-вкладки после правки %s",
                path,
            )
            self.log(
                "Проект: не удалось обновить resolved-вкладки после "
                "правки %s: %s" % (Path(path).name, exc)
            )
            return 0

    def save_resolved_document(self, tab_id, view=None):
        """Поставить resolved-черновик в общую очередь сохранения.

        Живой документ сначала переносится в проектный черновик. Сама
        сериализация и запись на диск выполняются в фоновом проходе.
        """
        tab_id = str(tab_id or "")
        document = self._resolved_documents.get(tab_id)

        if not self.project.is_active:
            self.set_status(
                "Создайте проект, чтобы сохранять изменения",
                7000,
            )
            return 0

        if document is not None:
            if (
                document.owner_projected
                and self.project.get_resolved_draft(tab_id) is None
            ):
                # Правка уже лежит в черновике файла-владельца: не
                # создаём конкурирующий resolved-черновик, сохраняем
                # черновики общей очередью проекта.
                return self.request_project_save("manual")
            if not self._persist_resolved_document(
                document,
                mark_preview_stale=False,
            ):
                self.set_status(
                    "Не удалось сохранить resolved-документ",
                    6000,
                )
                return 0
            return self.request_project_save("manual")

        # Ctrl+S из resolved-вкладки приходит без view. Живого документа
        # может уже не быть (смена проекта), но черновик мог сохраниться.
        draft = self.project.get_resolved_draft(tab_id)
        if draft is None:
            self.set_status(
                "Нет resolved-черновика для сохранения",
                5000,
            )
            self.log(
                "Проект: нет resolved-черновика %s — сохранять нечего"
                % tab_id
            )
            return 0

        # Источник истины — черновик: он обновляется при каждой правке
        # живым документом. Текст «осиротевшей» вкладки может быть старее,
        # поэтому без живого документа его не используем.
        return self.request_project_save("manual")

    def save_current_document(self, path=None, text=None):
        """Поставить текст текущей вкладки в общую очередь сохранения."""
        if not self.project.is_active:
            self.set_status(
                "Создайте проект, чтобы сохранять изменения файлов",
                7000,
            )
            return 0

        if path is None and self.window is not None:
            editor = self.window.editor.current_editor()
            if editor is not None:
                path = editor.current_file
        if not path:
            self.set_status("Нет активного текстового файла", 5000)
            return 0

        path = Path(path)
        # Забираем отложенный текст только этой вкладки. Явно
        # переданный текст применяем после flush, чтобы он не был
        # перетёрт более старым содержимым редактора.
        self._flush_editor_pending([path])
        if text is not None:
            original_text = None
            editor = self._editor_widget()
            if editor is not None:
                try:
                    original_text = editor.baseline_for_path(
                        path,
                        key=self.paths.key,
                    )
                except Exception:
                    original_text = None
            try:
                if original_text is None:
                    self.project.update_draft(path, str(text))
                else:
                    self.project.update_draft(
                        path,
                        str(text),
                        original_text=original_text,
                    )
            except ProjectError as exc:
                self.show_error(str(exc))
                return 0
            except Exception:
                logger.exception("Не удалось обновить черновик %s", path)
                self.show_error("Не удалось сохранить файл проекта")
                return 0

        return self.request_project_save("manual")

    def _set_project_loading(self, loading):
        """Заблокировать правку и повесить «часики» на вкладки.

        Пока проект активируется, открытые документы не должны
        редактироваться. Иконка снимается ровно тогда, когда правка
        снова разрешена.
        """
        if self.window is None:
            return
        editor = getattr(self.window, "editor", None)
        if editor is None:
            return

        set_editable = getattr(editor, "set_editable", None)
        if callable(set_editable):
            set_editable(
                False if loading else self.can_edit_documents()
            )

        set_busy = getattr(editor, "set_busy", None)
        if callable(set_busy):
            set_busy(bool(loading))

        # Без активного проекта «часики» означали бы вечную загрузку:
        # файлы просто доступны только для чтения.
        if not loading and not self.can_edit_documents():
            clear_busy = getattr(editor, "clear_tab_busy", None)
            if callable(clear_busy):
                clear_busy()

        # Иконки нужно показать до синхронной загрузки: иначе Qt
        # перерисует вкладки только после её завершения.
        tab_bar = getattr(editor, "tabBar", None)
        if callable(tab_bar):
            try:
                tab_bar().repaint()
            except Exception:
                pass

    def _begin_project_activation(self):
        # Закрытие вкладок при смене проекта не должно запускать
        # сохранение старого проекта.
        self._save_queue.activation_active = True
        # Правка, ещё не доехавшая из редактора, относится к старому
        # проекту: фиксируем её до close()/load().
        self._flush_editor_pending()
        # Старый autosave не должен конкурировать за файлы и события:
        # просим его остановиться; epoch в ProjectService.close()
        # гарантирует, что он не запишет старый снимок после flush().
        project = self.project.active
        if project is not None:
            # Pending-замена текста ещё не применена к черновику:
            # переносим её до close()/flush(), чтобы не потерять.
            self._flush_pending_text_saves(project)
            try:
                self.tasks.cancel_owner(project.id)
            except Exception:
                pass
            self._abandon_text_saves(project)
        self._autosave_pending = False
        self._autosave_pending_project = None
        self._set_project_loading(True)

    def _end_project_activation(self):
        self._set_project_loading(False)
        self._save_queue.activation_active = False

    # -------------------------------------------------- сессия вкладок
    def _editor_widget(self):
        if self.window is None:
            return None
        return getattr(self.window, "editor", None)

    def _sync_open_file_views(self, paths):
        """Синхронизировать открытые raw-вкладки с черновиками проекта.

        Единый путь обновления текста raw-вкладок после программной
        правки файлового черновика (owner-routing resolved-правки):
        сохраняет readonly/notice/заголовок/насечки и не перетирает
        активный (ещё не сброшенный) ввод в редакторе.
        """
        if not self.project.is_active or self.window is None:
            return 0
        editor = self._editor_widget()
        if editor is None:
            return 0
        wanted = [Path(path) for path in (paths or ()) if path is not None]
        if not wanted:
            return 0
        synced = 0
        for path in wanted:
            draft = self.project.get_draft(path)
            if draft is None:
                continue
            synced += int(
                editor.reload_path(
                    path,
                    str(draft.current_text or ""),
                    baseline_text=str(draft.original_text or ""),
                    change_ranges=draft.change_ranges,
                    skip_pending=True,
                    preserve_change_ranges=True,
                )
                or 0
            )
        return synced

    def _save_project_tabs_worker(self, project, tabs, log=None):
        """Записать вкладки проекта из фоновой задачи (не из UI-потока)."""
        if project is None or tabs is None:
            return False
        if self.project.active is not project:
            return False
        try:
            return bool(self.project.save_tabs(tabs))
        except Exception as exc:
            logger.exception("Не удалось сохранить открытые вкладки")
            if log is not None:
                log(
                    "Проект: не удалось сохранить открытые вкладки: %s"
                    % exc
                )
            return False

    def _reset_editor_tabs(self):
        """Закрыть вкладки прошлого проекта перед восстановлением новых."""
        self.close_section_cards()
        editor = self._editor_widget()
        closer = getattr(editor, "close_all_tabs", None)
        if not callable(closer):
            return False
        try:
            closer()
        except Exception:
            logger.exception("Не удалось закрыть вкладки прошлого проекта")
            return False
        return True

    def _reassign_open_tabs(self, records):
        """Инвалидировать открытые вкладки и запланировать их переоткрытие.

        Вкладки не закрываются: на них ставятся «часики», а файловые
        вкладки отправляются в обычный маршрут открытия. Для LTX/XML это
        создаёт задачу резолва и переназначает вкладку на новый проект.
        """
        editor = self._editor_widget()
        if editor is None:
            return
        pending = getattr(self, "_reassigned_tabs", None)
        if pending is None:
            pending = {}
            self._reassigned_tabs = pending
        for record in records or ():
            if not isinstance(record, dict):
                continue
            tab_id = str(record.get("tab_id") or "")
            if not tab_id or not editor.has_tab(tab_id):
                continue
            kind = str(record.get("kind") or "").lower()
            source_path = record.get("source_path")
            if kind != "editor" or not source_path:
                continue

            marker = getattr(editor, "set_tab_invalidated", None)
            if callable(marker):
                marker(
                    tab_id,
                    True,
                    "Инвалидирована: ожидает переназначения на проект",
                )

            key = self.paths.key(source_path)
            pending.setdefault(key, []).append(tab_id)
            try:
                opened = bool(
                    self.open_document(source_path, context="view")
                )
            except Exception:
                logger.exception(
                    "Не удалось переназначить вкладку %s на проект",
                    tab_id,
                )
                opened = False
            if not opened:
                if callable(marker):
                    marker(tab_id, False)
                tab_ids = pending.get(key, [])
                if tab_id in tab_ids:
                    tab_ids.remove(tab_id)
                if not tab_ids:
                    pending.pop(key, None)
            else:
                QTimer.singleShot(
                    15000,
                    lambda k=key, t=tab_id: self._expire_reassigned_tab(k, t),
                )

    def _expire_reassigned_tab(self, key, tab_id):
        """Снять «часики», если открытие так и не подтвердилось событием."""
        pending = getattr(self, "_reassigned_tabs", None)
        if not pending:
            return
        tab_ids = pending.get(key)
        if not tab_ids or tab_id not in tab_ids:
            return
        tab_ids.remove(tab_id)
        if not tab_ids:
            pending.pop(key, None)
        editor = self._editor_widget()
        marker = getattr(editor, "set_tab_invalidated", None)
        if callable(marker):
            marker(tab_id, False)
        self.log(
            "Проект: вкладка %s не подтвердила переназначение; "
            "инвалидация снята" % tab_id
        )

    def _complete_reassigned_tabs(self, path, new_tab_id=""):
        """Снять «часики» с вкладок, для которых открытие уже завершено."""
        pending = getattr(self, "_reassigned_tabs", None)
        if not pending:
            return
        key = self.paths.key(path)
        tab_ids = pending.pop(key, ())
        editor = self._editor_widget()
        if editor is None:
            return
        marker = getattr(editor, "set_tab_invalidated", None)
        for tab_id in tab_ids:
            if not callable(marker):
                continue
            if tab_id == str(new_tab_id or "") or editor.has_tab(tab_id):
                marker(tab_id, False)

    def _restore_editor_tabs(self, records):
        """Восстановить вкладки проекта из уже прочитанных в фоне записей.

        Чтение ``tabs.json`` выполняет фоновая задача загрузки проекта;
        UI-поток получает готовый список и только строит вкладки.
        Файловые вкладки восстанавливаются каноническим открытием
        (``open_document`` → ``FileOpenRouter``): обработчик сам решает,
        raw это или resolved, запускает фоновые задачи и передаёт карту
        изменений. Прямой показ текста здесь был бы вторым путём открытия.
        """
        editor = self._editor_widget()
        if editor is None:
            return

        prepared = []
        for record in records:
            if not isinstance(record, dict):
                continue
            tab_id = str(record.get("tab_id") or "")
            if not tab_id:
                continue
            prepared.append(record)

        if not prepared:
            ensure = getattr(editor, "ensure_default_tab", None)
            if callable(ensure):
                ensure()
            return

        # Активную вкладку восстанавливаем последней: при асинхронном
        # открытии текущей её делает событие FILE_OPENED.
        ordered = sorted(
            prepared,
            key=lambda record: 1 if record.get("active") else 0,
        )

        self._restore_active_path = None
        self._restore_active_tab = ""
        self._restore_pending = {}
        for record in prepared:
            if str(record.get("kind") or "module").lower() != "editor":
                continue
            source_path = record.get("source_path")
            if not source_path:
                continue
            key = self._path_key(source_path)
            self._restore_pending[key] = (
                self._restore_pending.get(key, 0) + 1
            )
        self._restore_counting = False
        for record in ordered:
            tab_id = str(record.get("tab_id") or "")
            is_active = bool(record.get("active"))
            kind = str(record.get("kind") or "module").lower()
            source_path = record.get("source_path")
            if is_active:
                self._restore_active_tab = tab_id
                if kind == "editor" and source_path:
                    self._restore_active_path = self._path_key(source_path)
            if kind == "editor":
                self._restore_counting = True

            try:
                self._restore_editor_tab(record)
            except Exception:
                logger.exception(
                    "Не удалось восстановить вкладку %s",
                    tab_id,
                )
                self._open_missing_owner_tab(
                    tab_id,
                    record.get("title") or tab_id,
                    record.get("owner"),
                )

        self._restore_counting = False
        if not self._restore_pending:
            self._select_restored_active()
        else:
            # Часть обработчиков может не прислать FILE_OPENED (нет
            # обработчика): не оставляем восстановление без активной
            # вкладки навсегда.
            QTimer.singleShot(5000, self._finish_restored_tabs)

    def _select_restored_active(self):
        """Сделать текущей сохранённую активную вкладку, если она есть."""
        tab_id = str(getattr(self, "_restore_active_tab", "") or "")
        self._restore_active_path = None
        self._restore_active_tab = ""
        if not tab_id:
            return
        editor = self._editor_widget()
        if editor is None:
            return
        has_tab = getattr(editor, "has_tab", None)
        select = getattr(editor, "set_current_tab", None)
        if callable(has_tab) and callable(select) and has_tab(tab_id):
            select(tab_id)

    def _finish_restored_tabs(self):
        """Завершить восстановление, если события открытия не пришли."""
        self._restore_pending = {}
        self._restore_counting = False
        self._select_restored_active()

    def _complete_restored_tab(self, path, new_tab_id=""):
        """Учесть завершение открытия вкладки при восстановлении.

        Вызывается платформой из ``FILE_OPENED``/``FILE_OPEN_FAILED``:
        восстановление идёт через маршрут открытия и может завершиться
        асинхронно, уже после возврата из ``_restore_editor_tabs``.
        """
        active_key = getattr(self, "_restore_active_path", None)
        if (
            active_key
            and new_tab_id
            and self._path_key(path) == active_key
        ):
            self._restore_active_tab = str(new_tab_id)
        if not getattr(self, "_restore_counting", False):
            return
        pending = getattr(self, "_restore_pending", None)
        if not pending:
            return
        key = self._path_key(path)
        count = int(pending.get(key, 0))
        if count <= 0:
            return
        if count == 1:
            pending.pop(key, None)
        else:
            pending[key] = count - 1
        if not pending:
            self._restore_counting = False
            self._select_restored_active()

    def _restore_editor_tab(self, record):
        kind = str(record.get("kind") or "module").lower()
        if kind == "editor":
            self._restore_file_tab(record)
        elif kind == "resolved":
            self._restore_resolved_tab(record)
        else:
            self._restore_module_tab(record)

    def _restore_file_tab(self, record):
        editor = self._editor_widget()
        if editor is None:
            return

        source_path = record.get("source_path")
        tab_id = str(record.get("tab_id") or "")
        if not source_path:
            ensure = getattr(editor, "ensure_default_tab", None)
            if callable(ensure):
                ensure()
            return

        # Именованная текстовая вкладка (например, сырой DLTX-патч)
        # восстанавливается с прежним id: штатный маршрут открытия для
        # .ltx выбирает resolved-обработчик и подменил бы её.
        if tab_id and tab_id != "ui.editor":
            self._restore_named_file_tab(
                editor,
                record,
                source_path,
                tab_id,
            )
            return

        try:
            opened = bool(
                self.open_document(
                    source_path,
                    context="view",
                    quiet=True,
                )
            )
        except Exception:
            logger.exception(
                "Не удалось восстановить вкладку через маршрут открытия: %s",
                source_path,
            )
            opened = False
        if not opened:
            self.log(
                "Проект: вкладка не восстановлена маршрутом открытия: %s"
                % (record.get("title") or source_path)
            )

    def _restore_named_file_tab(self, editor, record, source_path, tab_id):
        """Вернуть текст в именованную вкладку с её картой изменений."""
        state = record.get("state")
        if not isinstance(state, dict):
            state = {}
        label = str(
            state.get("label") or record.get("title") or source_path
        )
        try:
            shown = bool(
                self.show_raw_text(
                    self.read_effective_text(source_path).text,
                    label,
                    readonly=bool(state.get("readonly", False)),
                    source_path=source_path,
                    notice=state.get("notice") or None,
                    tab_id=tab_id,
                    owner=record.get("owner") or None,
                )
            )
        except Exception:
            logger.exception(
                "Не удалось восстановить именованную вкладку %s",
                tab_id,
            )
            shown = False
        if not shown:
            self.log(
                "Проект: вкладка не восстановлена: %s"
                % (record.get("title") or source_path)
            )
            return
        if self.document_change_ranges(source_path) is None:
            self._schedule_change_map("text", Path(source_path))

    def _restore_resolved_tab(self, record):
        editor = self._editor_widget()
        tab_id = str(record.get("tab_id") or "")
        owner = record.get("owner") or None

        if self.project.is_active:
            draft = self.project.get_resolved_draft(tab_id)
            if draft is not None:
                opener = getattr(self, "open_resolved_document", None)
                if callable(opener) and opener(tab_id, owner=owner):
                    self._restore_tab_title(editor, record)
                    return True

        source_path = record.get("source_path")
        if source_path:
            # Текст resolved-вкладки не хранится отдельно: при отсутствии
            # черновика собираем его заново штатным обработчиком файла.
            self.open_document(source_path, context="view")
            self._restore_tab_title(editor, record)
            return True

        return False

    def _restore_module_tab(self, record):
        editor = self._editor_widget()
        tab_id = str(record.get("tab_id") or "")
        title = str(record.get("title") or tab_id)

        requested = bool(self.request_tab(tab_id))
        has_tab = getattr(editor, "has_tab", None)
        opened = bool(callable(has_tab) and has_tab(tab_id))
        if requested or opened:
            self._restore_tab_title(editor, record)
            return

        self._open_missing_owner_tab(
            tab_id,
            title,
            record.get("owner"),
        )

    def _restore_tab_title(self, editor, record):
        setter = getattr(editor, "set_tab_title", None)
        title = record.get("title")
        if callable(setter) and title:
            setter(record.get("tab_id"), str(title))

    def _open_missing_owner_tab(self, tab_id, title, owner=None):
        editor = self._editor_widget()
        opener = getattr(editor, "open_missing_owner_tab", None)
        if callable(opener):
            opener(tab_id, title, owner=owner)

    def _activate_project_state(
        self,
        project,
        message,
        preserve_tabs=None,
        saved_tabs=None,
    ):
        """Привести VFS и вкладки к состоянию активированного проекта.

        Вызывается между :meth:`_begin_project_activation` и
        :meth:`_end_project_activation`, пока правка ещё заблокирована.
        ``preserve_tabs`` используется при создании проекта: вкладки не
        закрываются, а инвалидируются и переназначаются. ``saved_tabs`` —
        записи, прочитанные фоновой задачей загрузки; UI-поток не читает
        ``tabs.json`` сам.
        """
        self._restore_project_virtual_files(invalidate=False)
        self._invalidate_project_cache()
        self._update_project_status()
        # Сначала освобождаем старые живые документы, затем заново
        # привязываем открытые вкладки к черновикам нового проекта.
        self.events.publish(
            Events.PROJECT_CHANGED,
            ProjectChanged(
                project_id=str(getattr(project, "id", "") or ""),
                name=str(getattr(project, "name", "") or ""),
                active=True,
            ),
        )
        if preserve_tabs is None:
            # Загрузка проекта: вкладки принадлежат конкретному проекту,
            # поэтому старые закрываем и восстанавливаем сохранённые.
            # Повторно обновлять закрытые вкладки не нужно — иначе одна
            # и та же resolved-вкладка восстановится дважды.
            self._reset_editor_tabs()
        else:
            try:
                self._reload_open_documents()
            except Exception:
                logger.exception("Не удалось обновить открытые документы")
                self.log(
                    "Проект: не удалось обновить открытые документы "
                    "(crash.log)"
                )
        self._start_project_prebuild()
        if preserve_tabs is None:
            self._restore_editor_tabs(saved_tabs or ())
        elif preserve_tabs:
            self._reassign_open_tabs(preserve_tabs)
        else:
            editor = self._editor_widget()
            ensure = getattr(editor, "ensure_default_tab", None)
            if callable(ensure):
                ensure()
        # Восстановленные вкладки могли получить черновик без готовой
        # карты строк (её не сохранили или она устарела) — считаем в фоне.
        self._restore_change_maps()
        self.log(message)
        self.set_status(message, 5000)

    def _require_project_tree(self):
        """Проектные операции требуют уже собранный VFS-лес.

        На старте приложения сканирование идёт в фоне. Если открыть
        проект раньше, его виртуальные файлы не попадут в лес.
        """
        if self.has_forest():
            return True
        if self.operations.is_active("vfs.rebuild"):
            self.show_error(
                "Дерево строится: дождитесь окончания сборки VFS."
            )
        else:
            self.show_error(
                "Дерево не построено: дождитесь окончания сборки."
            )
        return False

    def _project_tree_dependency(self):
        """Зависимость проектной операции от построения VFS.

        Активная пересборка важна даже при наличии старого forest: он
        может быть снимком до изменений проекта/модов. ``None`` — дерева
        нет и сборка не идёт; ``()`` — дерево готово и не пересобирается;
        иначе — ключ операции, после которой можно продолжать.
        """
        dependencies = active_vfs_dependencies(
            self.operations,
            include_prebuild=False,
        )
        if dependencies:
            return dependencies
        if self.has_forest():
            return ()
        return None

    def _project_tree_dependency_provider(self):
        """Callable для TaskService: зависимости или ``None``.

        ``None`` означает «дерево не построено». Сценарий, который
        запускает задачу, обязан проверить ``_project_tree_dependency()``
        до ``tasks.run``; провайдер не подменяет ``None`` пустым кортежем.
        """
        return self._project_tree_dependency

    def _patch_preview_dependency(self):
        """Зависимость предпросмотра патча от сборки VFS.

        Пересборка заменяет лес, а предсборка наполняет резолв-кэш,
        который использует патч-конвейер. ``None`` — дерева нет и
        сборка не идёт; ``()`` — можно строить сразу.
        """
        dependencies = active_vfs_dependencies(self.operations)
        if dependencies:
            return dependencies
        if self.has_forest():
            return ()
        return None

    def _patch_preview_dependency_provider(self):
        """Callable для TaskService: зависимости или ``None``.

        ``None`` означает «дерево не построено». Сценарий предпросмотра
        проверяет ``_patch_preview_dependency()`` до ``tasks.run``;
        провайдер не подменяет ``None`` пустым кортежем.
        """
        return self._patch_preview_dependency

    def create_project(self):
        if self.window is None:
            return
        if self.operations.is_active("project.create"):
            self.set_status("Создание проекта уже выполняется", 5000)
            self.log("Проект: создание уже выполняется")
            return

        dependency = self._project_tree_dependency()
        if dependency is None:
            self._require_project_tree()
            return

        setting_definitions = self.project_setting_registry.settings()
        setting_values = {
            setting.key: setting.default
            for setting in setting_definitions
        }
        setting_owners, module_titles = self._project_setting_owner_data(
            setting_definitions
        )
        dialog = ProjectCreateDialog(
            self.window,
            settings=setting_definitions,
            setting_values=setting_values,
            setting_owners=setting_owners,
            module_titles=module_titles,
            base_dir=self.project.base_dir,
            suggest_dir=self.project.suggest_project_dir,
        )
        if not dialog.exec_():
            return

        name = dialog.project_name()
        project_dir = dialog.project_directory() or None
        save_mode = dialog.save_mode()
        xml_patch_mode = dialog.xml_patch_mode()
        module_settings = dict(dialog.module_setting_values())

        dependency = self._project_tree_dependency()
        if dependency is None:
            self._require_project_tree()
            return

        open_tabs = self._collect_open_tabs()
        previous_project = self.project.active
        activation_started = [False]
        activation_finished = [False]
        activation_ready = threading.Event()

        def on_log(message):
            if activation_finished[0]:
                return
            if not activation_started[0]:
                activation_started[0] = True
                try:
                    self._begin_project_activation()
                finally:
                    activation_ready.set()
            self.log(message)

        def work(log):
            log("Создание проекта: подготовка")
            if not activation_ready.wait(5):
                raise RuntimeError(
                    "UI не подтвердил начало активации проекта"
                )
            self._save_project_tabs_worker(
                previous_project,
                open_tabs,
                log,
            )
            return self.project.create(
                name,
                [],
                save_mode,
                xml_patch_mode=xml_patch_mode,
                project_dir=project_dir,
            )

        def done(project, error):
            try:
                if error is not None:
                    if not getattr(self, "_closing", False):
                        self.set_status("Ошибка создания проекта")
                        self.log("Проект: ошибка создания: %s" % error)
                        self.show_error(str(error))
                    return
                if getattr(self, "_closing", False):
                    # Окно уже закрывается: не собираем UI нового
                    # проекта, но созданный проект останется на диске и
                    # будет сохранён при повторном close.
                    return
                for key, value in module_settings.items():
                    self.set_project_setting(key, value)
                self._activate_project_state(
                    project,
                    "Проект создан: %s" % project.name,
                    preserve_tabs=open_tabs,
                )
            finally:
                activation_finished[0] = True
                if activation_started[0]:
                    self._end_project_activation()
                if getattr(self, "_closing", False):
                    close = getattr(self.window, "close", None)
                    if callable(close):
                        close()

        if dependency:
            self.set_status("Создание проекта: ожидание сборки VFS…")

        def start_error(exc):
            activation_finished[0] = True
            if activation_started[0]:
                self._end_project_activation()
            self.show_error(
                "Не удалось запустить создание проекта: %s" % exc
            )

        self._run_task(
            work,
            done,
            on_log=on_log,
            operation_key="project.create",
            title="Создание проекта",
            depends_on=self._project_tree_dependency_provider(),
            owner=PLATFORM_OWNER,
            on_error=start_error,
        )

    def load_project(self):
        """Загрузить проект в фоне.

        Поиск сохранённых проектов и сама загрузка идут через
        `TaskService`: UI-поток не сканирует каталоги и не читает
        `project.json`. `operation_key='project.load'` защищает от
        параллельных загрузок, `project.list` — от параллельного поиска.
        """
        if getattr(self, "_closing", False):
            return
        if self.window is None:
            return
        if self.operations.is_active("project.load"):
            self.set_status("Загрузка проекта уже выполняется", 5000)
            self.log("Проект: загрузка уже выполняется")
            return
        if self.operations.is_active("project.list"):
            self.set_status("Поиск проектов уже выполняется", 5000)
            self.log("Проект: поиск уже выполняется")
            return

        dependency = self._project_tree_dependency()
        if dependency is None:
            self._require_project_tree()
            return

        canceled = [False]

        def work(_log):
            projects = self.project.list_projects(
                should_stop=self._task_cancelled,
            )
            if self._task_cancelled():
                canceled[0] = True
            return projects

        def done(projects, error):
            if canceled[0] or getattr(self, "_closing", False):
                return
            if error is not None:
                self.set_status("Ошибка поиска проектов")
                self.log("Проект: ошибка поиска: %s" % error)
                self.show_error(
                    "Не удалось получить список проектов: %s" % error
                )
                return
            self._open_project_load_dialog(projects)

        self.set_status("Поиск проектов…")

        def start_error(exc):
            self.set_status("Ошибка поиска проектов")
            self.log("Проект: не удалось запустить поиск: %s" % exc)
            self.show_error(
                "Не удалось запустить поиск проектов: %s" % exc
            )

        self._run_task(
            work,
            done,
            owner=PLATFORM_OWNER,
            operation_key="project.list",
            title="Поиск проектов",
            on_error=start_error,
        )

    def _open_project_load_dialog(self, projects):
        if not projects:
            QMessageBox.information(
                self.window,
                "Проект",
                "Сохранённых проектов пока нет.",
            )
            return

        dialog = ProjectLoadDialog(projects, self.window)
        if not dialog.exec_():
            return

        project_id = dialog.selected_id()
        if not project_id:
            return

        dependency = self._project_tree_dependency()
        if dependency is None:
            self._require_project_tree()
            return

        current = self.project.active
        owner = (
            current.id if current is not None else PLATFORM_OWNER
        )
        open_tabs = self._collect_open_tabs()
        self._begin_project_activation()
        if dependency:
            self.set_status(
                "Загрузка проекта: ожидание сборки VFS…",
            )

        def work(log):
            self._save_project_tabs_worker(current, open_tabs, log)
            loaded = self.project.load(project_id)
            return loaded, self.project.load_tabs()

        def done(result, error):
            try:
                if getattr(self, "_closing", False):
                    # Окно уже закрывается: не показываем ошибку и не
                    # перестраиваем UI под новый проект. Сам проект уже
                    # активирован ProjectService.load; закрытие сохранит
                    # его.
                    return
                if error is not None:
                    self.set_status("Ошибка загрузки проекта")
                    self.log(
                        "Проект: ошибка загрузки: %s" % error
                    )
                    self.show_error(str(error))
                    return
                project, saved_tabs = result
                if not self.has_forest():
                    self.show_error(
                        "Дерево не построено: проект не активирован."
                    )
                    return
                self._activate_project_state(
                    project,
                    "Проект загружен: %s" % project.name,
                    saved_tabs=saved_tabs,
                )
            finally:
                self._end_project_activation()
                if getattr(self, "_closing", False):
                    close = getattr(self.window, "close", None)
                    if callable(close):
                        close()

        def start_error(exc):
            self._end_project_activation()
            self.show_error(
                "Не удалось запустить загрузку проекта: %s" % exc
            )

        self._run_task(
            work,
            done,
            on_log=self.log,
            operation_key="project.load",
            title="Загрузка проекта",
            depends_on=self._project_tree_dependency_provider(),
            owner=owner,
            on_error=start_error,
        )

    def _delete_project(self):
        project = self.project.active
        if project is None:
            return False
        operation_key = "project.delete:%s" % project.id
        if self.operations.is_active(operation_key):
            self.set_status("Удаление проекта уже выполняется", 5000)
            self.log("Проект: удаление уже выполняется")
            return True

        self._begin_project_activation()

        def work(_log):
            return self.project.delete_active_project(
                expected_project=project,
            )

        def done(_result, error):
            try:
                if error is not None:
                    self.set_status("Ошибка удаления проекта")
                    self.log(
                        "Проект: ошибка удаления: %s" % error
                    )
                    self.show_error(str(error))
                    return
                self._after_project_deleted()
            finally:
                self._end_project_activation()
                if getattr(self, "_closing", False):
                    close = getattr(self.window, "close", None)
                    if callable(close):
                        close()

        def start_error(exc):
            self._end_project_activation()
            self.show_error(
                "Не удалось запустить удаление проекта: %s" % exc
            )

        launched = self._run_task(
            work,
            done,
            owner=project.id,
            operation_key=operation_key,
            title="Удаление проекта",
            on_error=start_error,
        )
        if launched is False:
            return False
        self.set_status("Удаление проекта…")
        return True

    def _after_project_deleted(self):
        self._restore_project_virtual_files(invalidate=False)
        self._invalidate_resolver_cache()
        self._update_project_status()
        self.events.publish(
            Events.PROJECT_CHANGED,
            ProjectChanged(active=False),
        )
        self._reset_editor_tabs()
        editor = self._editor_widget()
        ensure = getattr(editor, "ensure_default_tab", None)
        if callable(ensure):
            ensure()
        self.log("Проект удалён")
        self.set_status("Проект удалён", 5000)

    def project_settings(self):
        if self.window is None:
            return

        if not self.project.is_active:
            QMessageBox.information(
                self.window,
                "Проект",
                "Сначала создайте или загрузите проект.",
            )
            return

        setting_definitions = self.project_setting_registry.settings()
        setting_values = {
            setting.key: self.project_setting(setting.key)
            for setting in setting_definitions
        }
        setting_owners, module_titles = self._project_setting_owner_data(
            setting_definitions
        )
        dialog = ProjectSettingsDialog(
            self.project.active,
            self.window,
            on_delete=self._delete_project,
            settings=setting_definitions,
            setting_values=setting_values,
            setting_owners=setting_owners,
            module_titles=module_titles,
        )
        if not dialog.exec_():
            return

        if dialog.deleted:
            return

        try:
            project = self.project.set_patch_mode(dialog.save_mode())
            project = self.project.set_xml_patch_mode(
                dialog.xml_patch_mode()
            )
        except ProjectError as exc:
            self.show_error(str(exc))
            return

        for key, value in dialog.module_setting_values().items():
            self.set_project_setting(key, value)

        self._mark_patch_preview_stale()
        self._update_project_status()
        self.log(
            "Проект: DLTX=%s; DXML=%s"
            % (project.save_mode, project.xml_patch_mode)
        )
        self.set_status(
            "Проект: DLTX=%s; DXML=%s"
            % (project.save_mode, project.xml_patch_mode),
            5000,
        )

    def _reload_open_documents(self):
        """Перезагрузить открытые вкладки из активного проекта.

        Resolved-вкладки обновляются одним проходом по id вкладок:
        каждая вкладка обрабатывается ровно один раз через
        ``refresh_resolved_view`` с сохранением насечек, источников,
        dirty и позиции просмотра.
        """
        if self.window is None:
            return
        self._flush_editor_pending()
        editor = getattr(self.window, "editor", None)
        if editor is None:
            return

        for path in editor.open_paths():
            text = self.read_effective_text(path).text
            editor.reload_path(
                path,
                text,
                baseline_text=self.document_original_text(path),
                change_ranges=self.document_change_ranges(path),
            )
            editor.mark_clean(path, text)

        from ..editor import ResolvedView

        resolved_views = {
            str(tab_id): view
            for tab_id, view in editor.resolved_tabs()
            if isinstance(view, ResolvedView)
        }
        live_documents = self._resolved_documents
        tab_ids = list(live_documents)
        for tab_id in resolved_views:
            if tab_id not in live_documents:
                tab_ids.append(tab_id)

        for tab_id in tab_ids:
            view = resolved_views.get(str(tab_id))
            draft = (
                self.project.get_resolved_draft(tab_id)
                if self.project.is_active
                else None
            )

            if draft is None:
                if view is None:
                    continue
                view.unbind_document()
                # Без черновика правки сохранить некуда: оставляем
                # вкладку только для чтения, иначе пользователь
                # редактирует текст, который молча потеряется.
                view.set_editing_supported(False)
                view.set_editable(False)
                editor.set_tab_busy(tab_id, True)
                # Черновика в новом проекте нет, но сам корень может
                # принадлежать ему: соберём вкладку заново в фоне, чтобы
                # она стала проектной, а не осталась «устаревшей».
                refreshed = bool(
                    self._refresh_orphan_resolved_tab(tab_id, view)
                )
                if not refreshed:
                    # Пересборка невозможна (корень вне проекта или VFS
                    # ещё не готов). Не оставляем вкладку с вечными
                    # «часиками»: она остаётся нередактируемой, но busy
                    # снимается.
                    editor.set_tab_busy(tab_id, False)
                editor.set_tab_dirty(tab_id, False)
                continue

            document = live_documents.get(tab_id)
            if document is None:
                if view is None:
                    continue
                document = self._ensure_resolved_document(
                    tab_id,
                    root_path=draft.root_path,
                    title=draft.title,
                    text=draft.current_text,
                    line_sources=draft.line_sources,
                    document_format=self._resolved_document_format(
                        draft.root_path
                    ),
                    sections=draft.sections,
                )
                if document is None:
                    continue
            else:
                document.apply(
                    ResetIntent(
                        draft.current_text,
                        line_sources=draft.line_sources,
                        saved_text=draft.saved_text,
                        original_text=draft.original_text,
                        persist=False,
                        semantic_sections=tuple(draft.sections or ()),
                    )
                )

            if view is not None:
                if view.document is not document:
                    view.bind_document(document)
                view.set_editing_supported(True)
                view.set_editable(self.can_edit_documents())
                self.refresh_resolved_view(
                    view,
                    document.current_text,
                    document.line_sources,
                    document.root_path,
                    change_ranges=self._resolved_change_ranges(tab_id),
                    dirty=document.is_dirty,
                )
                editor.set_tab_busy(tab_id, False)
            editor.set_tab_dirty(tab_id, document.is_dirty)

    def autosave_project(self):
        """Запрос автосохранения (таймер)."""
        return self.request_project_save("autosave")

    def request_project_save(self, reason="manual"):
        """Поставить сохранение в очередь: один проход + один отложенный.

        Пока проход выполняется, повторные запросы не создают работу:
        запоминается только факт, что после текущей записи нужно проверить
        изменения ещё раз. Когда проход заканчивается и изменений нет,
        отложенный проход отменяется.
        """
        project = self.project.active
        if project is None:
            return 0

        if (
            self._save_queue.autosave_running
            or self._save_queue.has_jobs()
            or self._save_queue.has_pending()
        ):
            self._autosave_pending = True
            self._autosave_pending_project = project
            if reason == "manual" or not self._save_pending_reason:
                self._save_pending_reason = reason
            self._update_project_status()
            return self._dirty_draft_count()

        if (
            not self.project.has_dirty()
            and not self.project.has_pending_cleanup()
        ):
            self._save_pending_reason = ""
            if reason == "manual":
                self.set_status("Нечего сохранять: изменений нет", 4000)
            self._update_project_status()
            return 0

        editor = self._editor_widget()
        tab_edit_states = (
            editor.edit_states() if editor is not None else {}
        )

        count = self._dirty_draft_count()
        if reason == "manual":
            self.set_status("Сохранение проекта…")
        elif reason == "tab_close":
            self.set_status("Сохранение изменений закрытой вкладки…")

        self._save_queue.autosave_running = True
        self._autosave_project = project
        self._autosave_pending = False
        self._autosave_pending_project = None
        self._save_reason = reason
        self._save_pending_reason = ""
        self._update_project_status()

        title = (
            "Сохранение проекта: %s" % project.name
            if reason in ("manual", "tab_close")
            else "Автосохранение: %s" % project.name
        )

        def work(_log):
            return self.project.autosave(
                expected_project=project,
                should_stop=self._task_cancelled,
            )

        def start_error(exc):
            self._save_queue.autosave_running = False
            self._autosave_project = None
            self._save_reason = ""
            self._update_project_status()
            self.log(
                "Проект: не удалось запустить сохранение: %s" % exc
            )

        launched = self._run_task(
            work,
            lambda saved, err: self._on_autosave_done(
                project,
                saved,
                err,
                reason,
                tab_edit_states,
            ),
            operation_key="project.autosave:%s" % project.id,
            title=title,
            owner=project.id,
            on_error=start_error,
        )
        if launched is False:
            return 0
        return count

    def _on_autosave_done(
        self,
        project,
        saved,
        err,
        reason="autosave",
        tab_edit_states=None,
    ):
        self._save_queue.autosave_running = False
        self._autosave_project = None
        self._save_reason = ""

        # События старого проекта не применяются и не публикуются:
        # подписчики не должны видеть чужой PROJECT_SAVED.
        more_pending = bool(
            self._autosave_pending
            or self._save_queue.has_jobs()
            or self._save_queue.has_pending()
        )
        if self.project.active is project:
            if err is not None:
                if reason in ("manual", "tab_close"):
                    self.log("Проект: ошибка сохранения: %s" % err)
                else:
                    self.log("Проект: ошибка автосохранения: %s" % err)
            elif saved:
                self._apply_autosave(
                    project,
                    saved,
                    reason,
                    tab_edit_states,
                )
            elif reason == "manual":
                self.set_status("Нечего сохранять: изменений нет", 4000)
            self._resolve_save_waiters(
                project,
                saved,
                err,
                more_pending=more_pending,
            )
        else:
            self._fail_save_waiters(
                project,
                "Во время сохранения открыт другой проект",
            )

        pending_reason = self._save_pending_reason or "autosave"
        if self._autosave_pending:
            pending = self._autosave_pending_project
            self._autosave_pending = False
            self._autosave_pending_project = None
            self._save_pending_reason = ""
            if pending is not None and self.project.active is pending:
                # Отложенный проход сам проверит dirty и отменится, если
                # за время записи сохранять стало нечего.
                self.request_project_save(pending_reason)
        else:
            self._save_pending_reason = ""

        self._start_deferred_text_saves()
        self._update_project_status()
        self._resume_patch_preview_after_save(project, err)

    def _apply_autosave(
        self,
        project,
        saved,
        reason="autosave",
        tab_edit_states=None,
    ):
        if self.project.active is not project:
            return
        events = [
            event for event in saved
            if self._autosave_event_exists(event)
            and self._saved_event_current(event)
        ]
        if not events:
            return
        self._invalidate_saved(events)

        if self.window is not None:
            saved_texts = {}
            for event in events:
                if event.kind == "file":
                    if not self._file_saved_current(event):
                        continue
                    draft = self.project.get_draft(event.path)
                    if draft is not None:
                        saved_texts[event.path] = draft.current_text
                elif event.kind == "resolved":
                    if not self._resolved_saved_current(event):
                        continue
                    draft = self.project.get_resolved_draft(event.key)
                    if draft is None:
                        continue
                    saved_text = draft.current_text
                    document = self._resolved_documents.get(str(event.key))
                    if document is not None:
                        # Устаревший текст не должен переносить baseline
                        # документа: mark_saved проверяет актуальность.
                        document.mark_saved(saved_text)
                        self.window.editor.mark_tab_clean(
                            event.key,
                            saved_text,
                        )
                        view = self.window.editor.get_tab(document.tab_id)
                        if view is not None and hasattr(
                            view,
                            "set_dirty_state",
                        ):
                            # Документ — источник истины; view не должен
                            # заново копировать многомегабайтный текст.
                            view.set_dirty_state(document.is_dirty)
                    else:
                        self.window.editor.mark_tab_clean(event.key)
            if saved_texts:
                self.window.editor.mark_clean_many(
                    saved_texts,
                    tab_edit_states,
                )

        for event in events:
            self.events.publish(Events.PROJECT_SAVED, event)

        if reason == "manual":
            status = "Проект сохранён: %d файл(ов)" % len(events)
            log_message = "Проект: сохранено файлов %d" % len(events)
        elif reason == "tab_close":
            status = (
                "Сохранено при закрытии вкладки: %d файл(ов)"
                % len(events)
            )
            log_message = (
                "Проект: сохранено при закрытии вкладки файлов %d"
                % len(events)
            )
        else:
            status = "Автосохранение проекта: %d файл(ов)" % len(events)
            log_message = "Проект: автосохранено файлов %d" % len(events)
        self.set_status(status, 4000)
        self.log(log_message)

    def _resume_patch_preview_after_save(self, project, error):
        """Продолжить отложенное «Сформировать патч» после сохранения."""
        if not self._patch_preview_after_save:
            return
        if self.project.active is not project:
            self._patch_preview_after_save = False
            return
        if error is not None:
            self._patch_preview_after_save = False
            self.set_status(
                "Патч не сформирован: не удалось сохранить проект",
                6000,
            )
            return
        if self.project_is_saving() or self.project_has_pending_edits():
            # Идёт следующий проход, запись другого черновика или
            # фоновая правка resolved-документа.
            return
        if self.project.has_dirty():
            # Пока шла запись, появились новые изменения.
            self.request_project_save("manual")
            return
        self._patch_preview_after_save = False
        self.build_patch_preview()

    def _autosave_event_exists(self, event) -> bool:
        """Черновик события всё ещё принадлежит текущему проекту."""
        if event.kind == "file":
            return self.project.get_draft(event.path) is not None
        if event.kind == "asset":
            return self.project.get_asset_draft(event.path) is not None
        if event.kind == "resolved":
            return self.project.get_resolved_draft(event.key) is not None
        return False

    def _file_saved_current(self, event) -> bool:
        """Событие относится к актуальной версии черновика."""
        draft = self.project.get_draft(event.path)
        if draft is None:
            return False
        return (
            int(draft.revision) == int(event.revision)
            and not draft.is_dirty
        )

    def _resolved_saved_current(self, event) -> bool:
        draft = self.project.get_resolved_draft(event.key)
        if draft is None:
            return False
        return (
            int(draft.revision) == int(event.revision)
            and not draft.is_dirty
        )

    def _asset_saved_current(self, event) -> bool:
        draft = self.project.get_asset_draft(event.path)
        if draft is None:
            return False
        return (
            int(draft.revision) == int(event.revision)
            and not draft.is_dirty
        )

    def _saved_event_current(self, event) -> bool:
        """Событие относится к актуальной ревизии, а не к устаревшему снимку."""
        kind = str(getattr(event, "kind", "") or "")
        if kind == "file":
            return self._file_saved_current(event)
        if kind == "resolved":
            return self._resolved_saved_current(event)
        if kind == "asset":
            return self._asset_saved_current(event)
        return False

    def on_app_close(self):
        self._closing = True
        if self.operations.is_active("vfs.rebuild"):
            self.tasks.cancel_operation("vfs.rebuild")
        if self.operations.is_active("project.create"):
            self.tasks.cancel_operation("project.create")
            self.set_status("Создание проекта: ожидание завершения…")
            return False
        if not self.project.is_active:
            # Активного проекта нет, но отложенные удаления могли
            # остаться от прошлого проекта. Разбираем их фоновой
            # задачей, не блокируя закрытие UI-потоком.
            if not self.project.has_pending_cleanup():
                return True
            if self._close_cleanup_active():
                return False

            def cleanup_work(_log):
                self.project.flush()
                return True

            def cleanup_done(_result, error):
                if error is not None:
                    self.log(
                        "Проект: не удалось разобрать отложенные удаления "
                        "при закрытии: %s" % error
                    )
                close = getattr(self.window, "close", None)
                if callable(close):
                    close()

            launched = self._run_task(
                cleanup_work,
                cleanup_done,
                owner=PLATFORM_OWNER,
                operation_key="project.close_cleanup",
                title="Очистка очереди проекта",
                on_error=lambda exc: self.log(
                    "Проект: не удалось запустить очистку при закрытии: %s"
                    % exc
                ),
            )
            return False if launched is not False else True
        active = self.project.active
        if self.operations.is_active(
            "project.delete:%s" % active.id
        ):
            self.set_status("Удаление проекта…")
            return False
        if self._patch_write_active():
            # Не блокируем UI и не разбираем окно: отменяем запись и
            # повторим закрытие из _on_patch_write_done.
            self._close_pending = True
            project = self.project.active
            if project is not None:
                try:
                    self.tasks.cancel_owner(project.id)
                except Exception:
                    pass
            self.set_status("Отмена записи патч-мода…")
            return False
        if self._close_flush_active():
            # Первое закрытие уже ждёт фонового сохранения.
            return False

        project = self.project.active
        self._flush_editor_pending()
        if project is not None:
            # Pending-замена должна попасть в черновик до flush().
            self._flush_pending_text_saves(project)

        # Сохранение уже завершилось. Если пользователь ничего не менял
        # после него, окно можно закрывать без повторной синхронной
        # записи. Ошибку flush не повторяем: старый контракт закрытия
        # всё равно завершал приложение после одной попытки.
        if getattr(self, "_close_flush_project", None) is project:
            failed = bool(getattr(self, "_close_flush_failed", False))
            self._close_flush_project = None
            self._close_flush_failed = False
            if failed or not self.project.has_dirty():
                return True

        tabs = self._collect_open_tabs()
        if project is not None:
            try:
                self.tasks.cancel_owner(project.id)
            except Exception:
                pass
            self._abandon_text_saves(
                project,
                "Проект закрывается: сохранение отменено",
            )
        self._autosave_pending = False
        self._autosave_pending_project = None
        # Старый фоновый проход не должен записать снимок после flush().
        self.project.invalidate_autosave()

        def work(log):
            if self.project.active is not project:
                # Пока задача ждала, пользователь сменил проект: старый
                # уже сохранён через ProjectService.close().
                return []
            saved = self.project.flush()
            if self.project.active is project:
                self._save_project_tabs_worker(project, tabs, log)
            return saved

        def done(_saved, error):
            self._close_flush_project = project
            self._close_flush_failed = error is not None
            if error is not None:
                self.log(
                    "Проект: ошибка сохранения при закрытии: %s" % error
                )
            close = getattr(self.window, "close", None)
            if callable(close):
                close()

        launched = self._run_task(
            work,
            done,
            owner=project.id,
            operation_key="project.close:%s" % project.id,
            title="Сохранение перед закрытием",
            on_error=lambda exc: self.log(
                "Проект: не удалось запустить сохранение при закрытии: %s"
                % exc
            ),
        )
        if launched is False:
            return True
        self.set_status("Сохранение проекта перед закрытием…")
        return False

    def _collect_open_tabs(self):
        """Собрать записи вкладок в UI-потоке для фоновой записи."""
        editor = self._editor_widget()
        collector = getattr(editor, "session_tabs", None)
        if not callable(collector):
            return None
        try:
            return collector()
        except Exception:
            logger.exception("Не удалось собрать список вкладок")
            return None

    def _reset_patch_log(self):
        self._patch_log_lines = []
        dialog = getattr(self, "_patch_preview_dialog", None)
        if dialog is not None:
            try:
                dialog.set_log_lines(())
            except RuntimeError:
                self._patch_preview_dialog = None

    def _patch_log(self, message):
        text = str(message)
        self.log(text)
        lines = getattr(self, "_patch_log_lines", None)
        if lines is None:
            lines = []
            self._patch_log_lines = lines
        if len(lines) < 5000:
            lines.append(text)
        dialog = getattr(self, "_patch_preview_dialog", None)
        if dialog is not None:
            try:
                dialog.append_log(text)
            except RuntimeError:
                self._patch_preview_dialog = None

    def build_patch_preview(self):
        if self.window is None:
            return

        project = self.project.active
        if project is None:
            self.show_error("Создайте или загрузите проект.")
            return

        dependency = self._patch_preview_dependency()
        if dependency is None:
            self.show_error(
                "Дерево не построено: сначала выполните «Пересобрать VFS»."
            )
            return

        self._flush_editor_pending()
        if not self.project.has_changes():
            QMessageBox.information(
                self.window,
                "Проект",
                "В проекте нет изменённых файлов.",
            )
            return

        if (
            self.project_has_dirty()
            or self.project_is_saving()
            or self.project_has_pending_edits()
        ):
            # Патч собирается по сохранённому снимку проекта. Пока идёт
            # запись, правка документа или вкладка ещё dirty, запускать
            # его нельзя: предпросмотр и фиксация разойдутся.
            self._patch_preview_after_save = True
            self.set_status(
                "Сохранение проекта перед формированием патча…"
            )
            self.log(
                "Проект: формирование патча отложено до сохранения"
            )
            self.request_project_save("manual")
            return

        self._patch_preview_after_save = False
        dialog = getattr(self, "_patch_preview_dialog", None)
        if dependency and dialog is not None:
            # Старый предпросмотр собран для другого снимка VFS.
            self._mark_patch_preview_stale(
                "Снимок VFS изменился: предпросмотр устарел. "
                "Дождитесь пересборки и сформируйте патч заново."
            )
        if (
            not dependency
            and dialog is not None
            and not getattr(self, "_patch_preview_stale", False)
            and self._patch_preview_is_current(dialog)
        ):
            if self._present_patch_preview():
                return

        preview_key = "project.patch_preview:%s:%s" % (
            project.id,
            getattr(self.workspace.forest, "cache_id", "") or "",
        )
        if self.operations.is_active(preview_key):
            self.set_status("Предпросмотр патча уже выполняется", 5000)
            self.log("Проект: предпросмотр патча уже выполняется")
            return

        self._reset_patch_log()
        if dependency:
            self.set_status("Подготовка патча: ожидание сборки VFS…")
            self._patch_log("Проект: ожидание пересборки VFS…")
        else:
            self.set_status("Подготовка патча проекта…")
            self._patch_log("Проект: подготовка патча…")

        # Снимок VFS берётся после зависимости: пересборка могла
        # заменить лес, и предпросмотр обязан строиться по актуальному.
        forest_holder = {"value": None}
        preview_epoch = self._patch_preview_epoch

        def work(log):
            forest = self.workspace.forest
            if forest is None:
                raise RuntimeError(
                    "Дерево не построено: сначала выполните "
                    "«Пересобрать VFS»."
                )
            forest_holder["value"] = forest
            return self.project.build_preview(
                self.services.patch,
                forest,
                log=log,
                expected_project=project,
            )

        self._run_task(
            work,
            lambda preview, err: self._on_preview_ready(
                preview,
                err,
                project=project,
                forest=forest_holder["value"],
                preview_epoch=preview_epoch,
            ),
            on_log=self._patch_log,
            operation_key=preview_key,
            title="Предпросмотр патча: %s" % project.name,
            owner=project.id,
            depends_on=self._patch_preview_dependency_provider(),
        )

    def _patch_preview_content_is_current(self, preview):
        """Дешёвая проверка ревизии содержимого без пересчёта хешей."""
        expected = int(
            getattr(preview, "content_revision", 0) or 0
        )
        if not expected:
            return True
        current = int(
            getattr(self.project, "content_revision", 0) or 0
        )
        return current == expected

    def _patch_preview_is_current(self, dialog):
        preview = getattr(dialog, "preview", None)
        project = self.project.active
        if preview is None or project is None:
            return False
        if getattr(preview, "project", None) is not project:
            return False
        remembered_token = str(
            getattr(self, "_patch_preview_token", "") or ""
        )
        preview_token = str(
            getattr(preview, "revision_token", "") or ""
        )
        if not remembered_token or preview_token != remembered_token:
            return False
        if not self._patch_preview_content_is_current(preview):
            return False
        expected = str(
            getattr(self, "_patch_preview_snapshot", "") or ""
        )
        current = str(getattr(self.workspace.forest, "cache_id", "") or "")
        return not expected or not current or expected == current

    def _on_preview_ready(
        self,
        preview,
        err,
        project=None,
        forest=None,
        preview_epoch=None,
    ):
        if err is not None:
            self.set_status("Ошибка подготовки патча")
            self._patch_log("Патч: ошибка подготовки: %s" % err)
            self.show_error(str(err))
            return

        if preview is None:
            return

        if (
            preview.project is not self.project.active
            or (project is not None and preview.project is not project)
        ):
            self.set_status("Проект изменён: предпросмотр устарел", 6000)
            self.log(
                "Проект: предпросмотр отменён — активный проект изменился"
            )
            return

        if forest is not None and not self._forest_is_current(forest):
            self.set_status("Лес устарел: предпросмотр отменён", 6000)
            self.log(
                "Проект: предпросмотр отменён — изменился снимок VFS"
            )
            return

        if (
            preview_epoch is not None
            and preview_epoch != self._patch_preview_epoch
        ):
            self.set_status(
                "Проект изменён: предпросмотр устарел",
                6000,
            )
            self.log(
                "Проект: предпросмотр отменён — проект изменился "
                "во время сборки"
            )
            return

        if not self._patch_preview_content_is_current(preview):
            self.set_status(
                "Проект изменён: предпросмотр устарел",
                6000,
            )
            self.log(
                "Проект: предпросмотр отменён — содержимое проекта "
                "изменилось во время сборки"
            )
            return

        self.set_status(
            "Патч подготовлен: %d файл(ов)" % len(preview.items),
            5000,
        )

        self._patch_preview_ready = True
        self._apply_patch_action_label()
        self._verify_preview_roundtrip(
            preview,
            project,
            forest,
            preview_epoch=preview_epoch,
        )

    def _verify_preview_roundtrip(
        self,
        preview,
        project,
        forest,
        preview_epoch=None,
    ):
        """Полный round-trip в фоне; результат прикладывается к элементам."""
        verifier = self.services.patch.patch_roundtrip
        resolver_script = None
        adapter = getattr(verifier, "adapter", None)
        if adapter is None:
            resolver = getattr(verifier, "resolver_service", None)
            if resolver is not None:
                adapter = resolver.get_adapter()
        if adapter is not None:
            resolver_script = adapter.resolver_script
        process_executor = getattr(self, "process_executor", None)

        def work(log):
            reports = verify_preview_roundtrip(
                preview,
                verifier,
                log,
                process_executor=process_executor,
                resolver_script=resolver_script,
            )
            updated = apply_roundtrip_reports(preview, reports)
            # Плоская проекция для UI строится здесь, в фоне.
            return reports, updated, updated.view

        self.set_status("Полная проверка патча…")

        def start_error(exc):
            self._patch_log(
                "Патч: не удалось запустить полную проверку: %s" % exc
            )
            if (
                preview_epoch is not None
                and preview_epoch != self._patch_preview_epoch
            ):
                self.set_status(
                    "Проект изменён: предпросмотр устарел",
                    6000,
                )
                return
            if not self._patch_preview_content_is_current(preview):
                self.set_status(
                    "Проект изменён: предпросмотр устарел",
                    6000,
                )
                return
            self._patch_preview_stale = False
            self._patch_preview_snapshot = str(
                getattr(forest, "cache_id", "") or ""
            )
            self._show_preview_dialog(
                preview,
                log_lines=self._patch_log_lines,
            )

        self._run_task(
            work,
            lambda result, error: self._on_roundtrip_done(
                preview,
                result,
                error,
                project,
                forest,
                preview_epoch=preview_epoch,
            ),
            on_log=self._patch_log,
            operation_key="project.roundtrip:%s:%s" % (
                project.id,
                getattr(forest, "cache_id", "") or "",
            ),
            title="Проверка патча: %s" % project.name,
            owner=project.id,
            on_error=start_error,
        )

    def _on_roundtrip_done(
        self,
        preview,
        result,
        error,
        project,
        forest,
        preview_epoch=None,
    ):
        if preview.project is not self.project.active:
            self.set_status("Проект изменён: проверка отменена", 6000)
            return
        if not self._forest_is_current(forest):
            self.set_status("Лес устарел: проверка отменена", 6000)
            return
        if (
            preview_epoch is not None
            and preview_epoch != self._patch_preview_epoch
        ):
            self.set_status(
                "Проект изменён: предпросмотр устарел",
                6000,
            )
            self.log(
                "Проект: предпросмотр отменён — проект изменился "
                "во время проверки"
            )
            return
        if not self._patch_preview_content_is_current(preview):
            self.set_status(
                "Проект изменён: предпросмотр устарел",
                6000,
            )
            self.log(
                "Проект: предпросмотр отменён — содержимое проекта "
                "изменилось во время проверки"
            )
            return
        if error is not None:
            self._patch_log(
                "Патч: полная проверка не выполнена: %s" % error
            )
            self.show_error(
                "Полная проверка патча не выполнена:\n%s" % error
            )
            return

        _reports, updated, view = result
        self._patch_preview_stale = False
        self._patch_preview_snapshot = str(
            getattr(forest, "cache_id", "") or ""
        )
        self._show_preview_dialog(
            updated,
            log_lines=getattr(self, "_patch_log_lines", []),
            view=view,
        )

    def _present_patch_preview(self):
        dialog = getattr(self, "_patch_preview_dialog", None)
        if dialog is None:
            return False
        try:
            spec = WindowSpec(
                key=self.PATCH_PREVIEW_WINDOW_KEY,
                title=dialog.windowTitle() or "Предпросмотр патча",
                kind="floating",
                owner=PLATFORM_OWNER,
                state_key=self.PATCH_PREVIEW_WINDOW_KEY,
            )
            shown = self.open_window(
                spec,
                dialog,
                owner=PLATFORM_OWNER,
            )
        except RuntimeError:
            self._patch_preview_dialog = None
            return False
        if not shown:
            return False
        return True

    def _ensure_patch_preview_theme_subscription(self):
        if getattr(self, "_patch_preview_theme_sub", None) is not None:
            return
        self._patch_preview_theme_sub = self.events.subscribe(
            Events.UI_THEME_CHANGED,
            self._on_patch_preview_theme_changed,
        )

    def _on_patch_preview_theme_changed(self, _payload=None):
        dialog = getattr(self, "_patch_preview_dialog", None)
        if dialog is None:
            return
        try:
            dialog.refresh_theme()
        except RuntimeError:
            self._patch_preview_dialog = None

    def _show_preview_dialog(self, preview, log_lines=None, view=None):
        self._patch_preview_token = str(
            getattr(preview, "revision_token", "") or ""
        )
        self._patch_preview_content_revision = int(
            getattr(preview, "content_revision", 0) or 0
        )
        self._patch_preview_stale = False
        self._ensure_patch_preview_theme_subscription()
        risk_provider = lambda view: preview_risk_keys(
            view,
            self.services.patch.patch_commit,
        )
        dialog = getattr(self, "_patch_preview_dialog", None)
        if dialog is None:
            dialog = ProjectPreviewDialog(
                preview,
                self.window,
                on_write=self.write_preview,
                on_rollback=self.rollback_preview_item,
                on_cancel=self.cancel_patch_write,
                write_enabled=patch_write_enabled(),
                log_lines=(
                    getattr(self, "_patch_log_lines", [])
                    if log_lines is None
                    else log_lines
                ),
                view=view,
                risk_provider=risk_provider,
                paths=self.paths,
            )
            self._patch_preview_dialog = dialog
        else:
            dialog.set_preview(
                preview,
                log_lines=(
                    getattr(self, "_patch_log_lines", [])
                    if log_lines is None
                    else log_lines
                ),
                view=view,
                risk_provider=risk_provider,
            )
        self._present_patch_preview()

    def close_patch_preview_dialog(self):
        """Закрыть живое окно предпросмотра при завершении приложения."""
        dialog = getattr(self, "_patch_preview_dialog", None)
        self._patch_preview_dialog = None
        subscription = getattr(self, "_patch_preview_theme_sub", None)
        self._patch_preview_theme_sub = None
        if subscription is not None:
            try:
                subscription.unsubscribe()
            except Exception:
                pass
        if dialog is None:
            return
        try:
            self.close_module_window(
                self.PATCH_PREVIEW_WINDOW_KEY,
                owner=PLATFORM_OWNER,
            )
        except Exception:
            pass
        try:
            dialog.force_close()
        except RuntimeError:
            pass

    def _forest_is_current(self, forest) -> bool:
        current = self.workspace.forest
        if current is None:
            return False
        current_id = getattr(current, "cache_id", "")
        if current_id:
            return current_id == getattr(forest, "cache_id", "")
        return forest is current

    def write_preview(self, preview):
        if not patch_write_enabled():
            self.show_error(
                "Запись патчей отключена: доступен только предпросмотр."
            )
            return False
        if self._patch_write_active():
            self.show_error(
                "Запись патч-мода уже выполняется: дождитесь завершения."
            )
            return False

        project = self.project.active
        if project is None:
            self.show_error("Создайте или загрузите проект.")
            return False
        forest = self.workspace.forest
        if forest is None:
            self.show_error(
                "Дерево не построено: сначала выполните «Пересобрать VFS»."
            )
            return False

        if getattr(self, "_patch_preview_stale", False):
            self.show_error(
                "Предпросмотр устарел: проект изменился. "
                "Сформируйте патч заново."
            )
            return False

        if not self._patch_preview_content_is_current(preview):
            self._mark_patch_preview_stale(
                "Содержимое проекта изменилось: предпросмотр устарел. "
                "Сформируйте патч заново."
            )
            self.show_error(
                "Предпросмотр устарел: состояние проекта изменилось. "
                "Сформируйте патч заново."
            )
            return False

        preview_token = str(
            getattr(preview, "revision_token", "") or ""
        )
        expected_token = str(
            getattr(self, "_patch_preview_token", "") or ""
        )
        if (
            not preview_token
            or not expected_token
            or preview_token != expected_token
        ):
            self._mark_patch_preview_stale(
                "Предпросмотр не соответствует текущему проекту: "
                "сформируйте патч заново."
            )
            self.show_error(
                "Предпросмотр устарел: состояние проекта изменилось. "
                "Сформируйте патч заново."
            )
            return False

        risks = preview_risk_keys(
            preview,
            self.services.patch.patch_commit,
        )
        if risks:
            # Подтверждение — само нажатие «Записать» в окне
            # предпросмотра: список опасных изменений показан там же.
            # Прямой вызов без окна (тесты, автоматика) не подтверждает
            # ничего, поэтому опасный патч не пишется.
            dialog = self._patch_preview_dialog
            confirmed = tuple(dialog.confirmed_risks()) if dialog else ()
            missing = [risk for risk in risks if risk not in confirmed]
            if missing:
                self.show_error(
                    "Опасные изменения не подтверждены в окне "
                    "предпросмотра:\n- %s" % "\n- ".join(missing)
                )
                return False

        directory = QFileDialog.getExistingDirectory(
            self.window,
            "Выберите каталог, в котором будет создан патч-мод",
            self.app_settings.last_patch_dir(),
            QFileDialog.ShowDirsOnly,
        )
        if not directory:
            return False
        self.app_settings.set_last_patch_dir(directory)

        asset_rules = self.asset_types.patch_rules()
        owner = project.id
        self.set_status("Запись патч-мода…")

        def cancelled():
            return self._task_cancelled()

        def work(log):
            return write_preview_use_case(
                self.project,
                self.services.patch,
                preview,
                directory,
                forest=forest,
                asset_rules=asset_rules,
                allow_write=True,
                confirmed_risks=risks,
                log=log,
                cancel_check=cancelled,
                # План предпросмотра привязан к снимку леса (ADR-22:
                # expected_snapshot_id — текущий forest.cache_id).
                # workspace.snapshot_id включает ревизию overlay и после
                # правки проекта опережает лес, из которого собран план:
                # сверка с ним отклоняла бы корректный патч. Правки
                # проекта ловит revision_token предпросмотра, а подмену
                # леса во время записи — живое чтение self.workspace.forest.
                snapshot_provider=lambda: str(
                    getattr(self.workspace.forest, "cache_id", "") or ""
                ),
            )

        launched = self._run_task(
            work,
            self._on_patch_write_done,
            on_log=self._patch_log,
            owner=owner,
            operation_key="project.patch_write:%s" % project.id,
            title="Запись патча: %s" % project.name,
            on_error=lambda exc: self.show_error(
                "Не удалось запустить запись патч-мода: %s" % exc
            ),
        )
        return launched is not False

    def _patch_report_lines(self, result):
        lines = []
        for record in result.audit:
            report = record.roundtrip_report
            if report is None:
                continue
            for check in report.checks:
                if (
                    check.ok
                    and check.name not in (
                        "full_diff",
                        "source",
                        "dltx_artifacts",
                        "parents",
                        "roundtrip",
                    )
                ):
                    continue
                lines.append(
                    "%s: %s"
                    % (
                        check.name,
                        check.detail or ("OK" if check.ok else "ОШИБКА"),
                    )
                )
        return lines

    def cancel_patch_write(self):
        """Явно попросить фоновую запись завершиться."""
        project = self.project.active
        if project is None or not self._patch_write_active(project):
            return False
        try:
            self.tasks.cancel_owner(project.id)
        except Exception as exc:
            self.log("Проект: не удалось отменить запись: %s" % exc)
            return False
        self.set_status("Отмена записи патч-мода…")
        return True

    def _on_patch_write_done(self, result, error):
        dialog = getattr(self, "_patch_preview_dialog", None)
        if dialog is not None:
            try:
                dialog.finish_write(result, error)
            except RuntimeError:
                pass
        if isinstance(error, PreviewStaleError):
            self._mark_patch_preview_stale(str(error))
        if getattr(self, "_close_pending", False):
            self._close_pending = False
            if dialog is not None:
                try:
                    dialog.accept()
                except RuntimeError:
                    pass
            if error is not None:
                self.log("Проект: ошибка записи при закрытии: %s" % error)
            if self.window is not None:
                self.window.close()
            return
        if error is not None:
            self.set_status("Ошибка записи патча", 6000)
            self._patch_log("Патч: ошибка записи патча: %s" % error)
            self.show_error(str(error))
            return
        if result is None:
            return

        self._mark_patch_preview_stale(
            "Патч записан: предпросмотр устарел. "
            "Сформируйте патч заново."
        )
        self.set_status(
            "Патч-мод создан: %s" % result.mod_dir.name,
            7000,
        )
        self._patch_log(
            "Патч: записано файлов %d" % len(result.written)
        )
        for record in result.audit:
            self._patch_log(
                "Патч: план %s, снимок %s, файлов %d"
                % (
                    record.plan_id,
                    record.snapshot_id,
                    len(record.paths),
                )
            )
        report_lines = self._patch_report_lines(result)
        for line in report_lines:
            self._patch_log("Патч: " + line)

        if result.excluded_count:
            self._patch_log(
                "Патч: исключено файлов %d"
                % result.excluded_count
            )

        report_text = (
            "\n\nПолная проверка:\n%s" % "\n".join(report_lines)
            if report_lines
            else ""
        )
        if result.skipped:
            text = (
                "Записаны не все файлы. Пропущены:\n%s"
                % "\n".join(result.skipped)
            )
            if result.excluded_count:
                text += (
                    "\n\nИсключено из патча: %d."
                    % result.excluded_count
                )
            text += report_text
            QMessageBox.warning(self.window, "Проект", text)
        else:
            text = "Патч-мод создан:\n%s" % result.mod_dir
            if result.excluded_count:
                text += "\n\nИсключено из патча: %d." % result.excluded_count
            text += report_text
            QMessageBox.information(self.window, "Проект", text)

    def rollback_preview_item(self, item):
        """Удалить черновики файлов, из которых собран пункт патча."""
        try:
            result = project_use_cases.rollback_preview_item(
                self.project,
                item,
            )
        except ProjectError as exc:
            self.show_error(str(exc))
            return False

        try:
            self.refresh_workspace(invalidate=False)
        except Exception as exc:
            self.log(
                "Проект: не удалось обновить VFS после отката: %s" % exc
            )
        paths = list(result.invalidate_paths)
        paths.extend(self._workspace_delta_paths())
        try:
            self._invalidate_paths(
                paths,
                preview_stale_reason=(
                    "Изменения проекта отменены: предпросмотр устарел. "
                    "Сформируйте патч заново."
                ),
            )
        except Exception as exc:
            self.log(
                "Проект: не удалось сбросить кэш после отката: %s" % exc
            )
        try:
            self._reload_open_documents()
        except Exception:
            logger.exception("Не удалось обновить документы после отката")

        self._update_project_status()
        name = Path(item.source_path).name or item.title
        self.log("Проект: изменения отменены: %s" % name)
        self.set_status("Изменения отменены: %s" % name, 5000)
        self._patch_preview_ready = True
        self._apply_patch_action_label()
        return True

    def _apply_patch_action_label(self):
        if self.window is None:
            return
        setter = getattr(self.window, "set_patch_rebuild_label", None)
        if callable(setter):
            setter(bool(getattr(self, "_patch_preview_ready", False)))

    def _update_project_status(self):
        if self.window is None:
            return
        setter = getattr(self.window, "set_project_status", None)
        if callable(setter):
            setter(
                self.project.status_text(
                    pending_resolved=self._pending_resolved_edit_tabs()
                )
            )

        # Держим доступность «Сформировать патч» в актуальном состоянии,
        # не дожидаясь повторного открытия меню.
        updater = getattr(self.window, "refresh_project_actions", None)
        if callable(updater):
            updater()

    # -------------------------------------------------- ui-сервисы

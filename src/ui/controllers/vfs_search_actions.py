# -*- coding: utf-8 -*-
"""UI-сценарий поиска по содержимому собранного VFS.

Поиск выполняется в фоновой задаче; файлы проверяет процессный адаптер
единого движка ``VfsSearchService``. Окно не читает файлы и не знает о
ядре: сценарий передаёт ему готовые совпадения и открывает выбранный
файл через штатный маршрутизатор. Собственного синхронного fallback'а у
UI нет.
"""

from __future__ import annotations

import hashlib
import time

from sdk.contracts.events import Events, PLATFORM_OWNER
from sdk.ui import WindowSpec

from ..platform.operations import CANCELLED
from ..platform.task_runner import TaskRunnerMixin, active_vfs_dependencies
from ..platform.tasks import current_task
from ..vfs_search import VfsSearchDialog


class VfsSearchAction(TaskRunnerMixin):
    """Фоновый поиск строки по содержимому всех текстовых файлов VFS."""

    COMMAND = "platform.vfs_search"
    WINDOW_KEY = "platform.vfs_search.window"

    def __init__(self, api, services, tasks, search_service=None):
        self.api = api
        self.tasks = tasks
        self.search_service = search_service
        self._dialog = None
        self._result_snapshot = ""
        self._result_overlay = ""
        self._subscriptions = [
            self.api.events.subscribe(
                Events.TREE_READY,
                self._on_snapshot_changed,
            ),
            self.api.events.subscribe(
                Events.PROJECT_CHANGED,
                self._on_snapshot_changed,
            ),
            self.api.events.subscribe(
                Events.PROJECT_SAVED,
                self._on_snapshot_changed,
            ),
        ]

    # -------------------------------------------------- окно
    def show(self):
        if self.api.workspace.forest is None:
            self.api.show_error(
                "Дерево не построено: дождитесь окончания сборки."
            )
            return False
        dialog = self._ensure_dialog()
        shown = self.api.open_window(
            WindowSpec(
                key=self.WINDOW_KEY,
                title="Поиск по VFS",
                kind="floating",
                state_key=self.WINDOW_KEY,
            ),
            dialog,
        )
        if shown:
            dialog.focus_query()
        return bool(shown)

    def _ensure_dialog(self):
        if self._dialog is None:
            self._dialog = VfsSearchDialog(
                self._search,
                self._open_match,
                on_close=self._on_dialog_closed,
            )
        return self._dialog

    def _on_snapshot_changed(self, _payload=None):
        self._invalidate_results(
            "Снимок VFS или проект изменились: результаты поиска сброшены."
        )

    def _on_dialog_closed(self):
        self._cancel_active_searches()
        self._result_snapshot = ""
        self._result_overlay = ""

    def _invalidate_results(self, message):
        self._cancel_active_searches()
        self._result_snapshot = ""
        self._result_overlay = ""
        if self._dialog is not None:
            self._dialog.show_stale(message)

    def _cancel_active_searches(self, keep=None):
        for snapshot in self.api.operations.active():
            key = str(snapshot.key or "")
            if not key.startswith("vfs.search:") or key == keep:
                continue
            self.api.cancel_operation(key)

    def _current_tokens(self):
        forest = self.api.workspace.forest
        if forest is None:
            return "", ""
        snapshot = str(getattr(forest, "cache_id", "") or "")
        return snapshot, str(self.api.project.content_revision)

    def _result_is_current(self):
        if not self._result_snapshot and not self._result_overlay:
            return True
        snapshot, overlay = self._current_tokens()
        if self._result_snapshot and self._result_snapshot != snapshot:
            return False
        if self._result_overlay and self._result_overlay != overlay:
            return False
        return True

    # -------------------------------------------------- поиск
    def _search(self, query, case_sensitive):
        forest = self.api.workspace.forest
        if forest is None:
            self.api.show_error(
                "Дерево не построено: дождитесь окончания сборки."
            )
            return

        overlay = self.api.project_overlay()
        source_files = overlay.source_files
        # Ревизия overlay для ключа/снимка — монотонная ревизия
        # содержимого проекта; полный SHA1 overlay не считаем в UI.
        overlay_revision = str(self.api.project.content_revision)
        operation_key = self._operation_key(
            forest,
            overlay_revision,
            query,
            case_sensitive,
        )
        self._result_snapshot = ""
        self._result_overlay = ""

        already_running = self.api.operations.is_active(operation_key)
        self._cancel_active_searches(keep=operation_key)
        dialog = self._ensure_dialog()
        dialog.set_busy(query, already_running=already_running)
        self.api.set_status("Поиск по VFS: %s…" % query)
        self.api.log("Поиск по VFS: %s" % query)
        if already_running:
            self.api.log("Поиск по VFS уже выполняется.")

        started = time.monotonic()

        def work(log):
            current_forest = self.api.workspace.forest
            if current_forest is None:
                raise RuntimeError("Дерево не построено.")
            snapshot_id = str(
                getattr(current_forest, "cache_id", "") or ""
            )
            if self.search_service is None:
                raise RuntimeError("Процессный поиск по VFS недоступен")
            return self.search_service.search_text(
                current_forest,
                query,
                source_files=source_files,
                case_sensitive=case_sensitive,
                log=log,
                progress=self._progress,
                should_stop=self._cancelled,
                snapshot_id=snapshot_id,
                overlay_revision=overlay_revision,
            )

        def done(result, err):
            if self._was_cancelled(operation_key):
                dialog.show_cancelled()
                self.api.set_status("Поиск по VFS отменён", 5000)
                return
            if self._superseded(operation_key):
                return

            if err is not None:
                dialog.show_error(str(err))
                self.api.set_status("Ошибка поиска по VFS")
                self.api.log("Ошибка поиска по VFS: %s" % err)
                self.api.show_error(str(err))
                return

            snapshot_now, overlay_now = self._current_tokens()
            result_snapshot = str(
                getattr(result, "snapshot_id", "") or ""
            )
            result_overlay = str(
                getattr(result, "overlay_revision", "") or ""
            )
            if (
                (result_snapshot and result_snapshot != snapshot_now)
                or (result_overlay and result_overlay != overlay_now)
            ):
                self._result_snapshot = ""
                self._result_overlay = ""
                dialog.show_stale(
                    "Снимок VFS или проект изменились: "
                    "результаты поиска устарели."
                )
                self.api.set_status(
                    "Поиск по VFS: результаты устарели",
                    5000,
                )
                self.api.log(
                    "Поиск по VFS: результат отброшен — снимок изменился"
                )
                return

            self._result_snapshot = result_snapshot
            self._result_overlay = result_overlay
            elapsed = time.monotonic() - started
            dialog.show_results(result, elapsed)
            if result.matches:
                status = (
                    "Поиск по VFS: файлов %d, совпадений %d"
                    % (result.files_matched, result.total_matches)
                )
                self.api.log(
                    "Поиск по VFS '%s': файлов %d, совпадений %d"
                    % (
                        query,
                        result.files_matched,
                        result.total_matches,
                    )
                )
            else:
                status = "Поиск по VFS: совпадений не найдено"
                self.api.log(
                    "Поиск по VFS '%s': совпадений не найдено" % query
                )
            self.api.set_status(status, 5000)

        def start_error(exc):
            self._result_snapshot = ""
            self._result_overlay = ""
            dialog.show_error(str(exc))
            self.api.set_status("Ошибка поиска по VFS")
            self.api.log("Не удалось запустить поиск по VFS: %s" % exc)

        launched = self._run_task(
            work,
            done,
            operation_key=operation_key,
            title="Поиск по VFS: %s" % _short_query(query),
            owner=PLATFORM_OWNER,
            on_log=self.api.log,
            depends_on=self._dependencies,
            on_error=start_error,
        )
        if launched is False:
            return

    def _dependencies(self):
        return active_vfs_dependencies(self.api.operations)

    @staticmethod
    def _operation_key(forest, overlay_revision, query, case_sensitive):
        digest = hashlib.sha1(
            str(query).encode("utf-8", "replace")
        ).hexdigest()[:16]
        snapshot = str(forest.cache_id or "")[:16]
        overlay = str(overlay_revision or "")[:16]
        return "vfs.search:%s:%s:%s:%s" % (
            "1" if case_sensitive else "0",
            digest,
            snapshot,
            overlay,
        )

    def _was_cancelled(self, operation_key):
        snapshot = self.api.operations.get(operation_key)
        return snapshot is not None and snapshot.state == CANCELLED

    def _superseded(self, operation_key):
        for snapshot in self.api.operations.active():
            key = str(snapshot.key or "")
            if (
                key.startswith("vfs.search:")
                and key != operation_key
            ):
                return True
        return False

    @staticmethod
    def _cancelled():
        handle = current_task()
        return bool(handle is not None and handle.is_cancelled)

    @staticmethod
    def _progress(done, total, message):
        handle = current_task()
        if handle is not None:
            handle.progress(done=done, total=total, message=message)

    # -------------------------------------------------- открытие
    def _open_match(self, match, query):
        if not query:
            return
        if not self._result_is_current():
            self._invalidate_results(
                "Снимок VFS или проект изменились: "
                "результаты поиска устарели."
            )
            self.api.set_status(
                "Поиск по VFS: результаты устарели",
                5000,
            )
            return
        self.api.log(
            "Поиск по VFS: открытие %s:%s"
            % (match.relative_path, match.first_line)
        )
        self.api.set_status(
            "Открытие: %s…" % match.relative_path,
            5000,
        )
        self.api.open_document(
            match.path,
            context="edit",
            raw=True,
            search=query,
        )


def _short_query(query):
    text = str(query or "").strip()
    if len(text) <= 60:
        return text
    return text[:59] + "…"


__all__ = ["VfsSearchAction"]

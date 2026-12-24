# -*- coding: utf-8 -*-
"""Открытие LTX-файлов: резолв базовых файлов и просмотр DLTX-патчей."""

from pathlib import Path

from sdk import FileOpenHandler, RawTextMetadata
from sdk.features.documents import ResolvedLtxResult, make_tab_id

from .tasks import TaskRunnerMixin


class LtxFileOpener(TaskRunnerMixin):
    """Показывает .ltx так, как его видит игра, либо как исходный патч."""

    def __init__(self, ctx, session):
        self.ctx = ctx
        self.session = session

    def _project_overlay(self):
        return self.ctx.ui.project_overlay()

    def open(self, path) -> bool:
        path = Path(path)
        if not self.session.has_tree:
            self._open_failed(path)
            self.ctx.ui.show_error(
                "Дерево не построено: дождитесь окончания сборки."
            )
            return False

        if path.name.lower().startswith("mod_"):
            return bool(
                self.ctx.ui.open_document(
                    path,
                    context="view",
                    raw=True,
                    request_id=self._current_request_id() or None,
                )
            )

        return self._open_resolved(path)

    def _current_request_id(self):
        """id запроса открытия для асинхронного продолжения."""
        return int(self.ctx.ui.current_file_request_id() or 0)

    def _open_failed(self, path, request_id=0, reason=""):
        """Сообщить платформе, что открытие этого пути не состоится."""
        self.ctx.ui.notify_file_open_failed(
            path,
            reason=reason,
            request_id=request_id or None,
        )

    def _relative(self, path) -> str:
        """Относительный путь файла в текущем лесу (имя как запасной)."""
        forest = self.session.forest
        if forest is None:
            return Path(path).name
        try:
            return self.ctx.services.relative_path(forest, path)
        except Exception:
            return Path(path).name

    def _focus_open_tab(self, tab_id, line_number=None) -> bool:
        """Активировать уже открытую resolved-вкладку без пересборки.

        ``request_tab`` возвращает ``True`` только если вкладка существует;
        ``open_resolved_document`` публикует ``FILE_OPENED`` с текущим
        ``request_id`` (нужен для отложенного перехода) и переходит к
        строке. Повторный резолв и перерисовка не выполняются.
        """
        ui = self.ctx.ui
        try:
            if not ui.request_tab(tab_id):
                return False
        except Exception as exc:
            ui.log("Не удалось переключиться на вкладку %s: %s" % (tab_id, exc))
            return False

        try:
            activated = bool(
                self.ctx.documents.open_resolved_document(
                    tab_id,
                    line_number,
                )
            )
        except Exception as exc:
            ui.log("Не удалось активировать вкладку %s: %s" % (tab_id, exc))
            return False
        if not activated:
            # Вкладка осиротела (нет живого документа и черновика):
            # обычный резолв восстановит её содержимое.
            return False
        return True

    def _activate_existing(self, path, line_number=None) -> bool:
        """Переключиться на уже открытую вкладку файла, если она есть."""
        rel = self._relative(path)
        tab_id = make_tab_id("resolved", rel)
        if not self._focus_open_tab(tab_id, line_number):
            return False
        self.ctx.ui.set_status("Файл уже открыт: %s" % rel, 3000)
        self.ctx.ui.log("Файл уже открыт: %s" % rel)
        return True

    # -------------------------------------------------- сырой просмотр
    def raw_metadata(self, path) -> RawTextMetadata:
        """Метаданные сырого просмотра; текст читает платформа.

        Для ``mod_*`` добавляется шапка DLTX-патча, для остальных —
        шапка исходного файла. Сырой LTX редактируется в черновике
        активного проекта; без проекта вкладка остаётся только для
        чтения через общий ``can_edit_documents()``. Обработчик не читает
        файл и не показывает вкладку: показ идёт через
        ``ctx.ui.show_raw_text``.
        """
        path = Path(path)
        is_patch = path.name.lower().startswith("mod_")
        rel = self._relative(path)
        header, title = self._raw_header(path, rel, is_patch)
        return RawTextMetadata(
            title=title,
            tab_id=make_tab_id("raw", rel),
            readonly=False,
            notice="\n".join(header).strip(),
        )

    def _raw_header(self, path: Path, rel: str, is_patch: bool):
        """Шапка сырого просмотра. Одна для патчей и обычных файлов."""
        if not is_patch:
            return [
                "; ═══════════════════════════════════════════════════════════",
                ";                СЫРОЙ ФАЙЛ (РЕДАКТИРУЕМЫЙ)",
                "; ═══════════════════════════════════════════════════════════",
                "; Файл: %s" % rel,
                "; Это исходный файл без include, DLTX и итоговых значений.",
                "; Итоговые значения: откройте %s двойным кликом." % rel,
                "; ═══════════════════════════════════════════════════════════",
                "",
            ], "[Raw]%s" % rel

        forest = self.session.forest
        root = None
        if forest is not None:
            root = self.ctx.services.patch_target(forest, path)
        header = [
            "; ═══════════════════════════════════════════════════════════",
            ";                    DLTX-ПАТЧ",
            "; ═══════════════════════════════════════════════════════════",
            "; Файл: %s" % rel,
            "; Тип: Патч (не загружается отдельно движком)",
            "; Правка в проекте идёт в черновик полной заменой файла.",
        ]
        if root is not None:
            header += [
                "; Применяется к: %s"
                % self.ctx.services.relative_path(forest, root),
                "; ",
                "; Чтобы увидеть итоговое состояние с применённым патчем,",
                ";   откройте корневой файл: %s" % Path(root).name,
            ]
        else:
            header += [
                "; ",
                "; ⚠️ Патч не подключился ни к одному базовому файлу!",
                "; Проверьте имя (должно быть mod_<имя_базы>_<что-то>.ltx)",
            ]
        header += [
            "; ═══════════════════════════════════════════════════════════",
            "",
        ]
        title = "DLTX PATCH: %s" % rel
        if root is None:
            title = "⚠️ " + title
        return header, title

    # -------------------------------------------------- резолв
    def _open_resolved(self, path: Path, line_number=None) -> bool:
        # Уже открытая вкладка не требует повторного резолва: достаточно
        # сделать её активной (и перейти к строке, если он задан).
        if self._activate_existing(path, line_number):
            return True

        self.ctx.ui.set_status("Резолв: %s…" % path.name)
        self.ctx.ui.log("Резолв файла: %s" % path.name)

        request_id = self._current_request_id()
        forest = self.session.forest
        config_dir = self.session.config_dir
        overlay = self._project_overlay()

        def work(log):
            # ВАЖНО: именно assemble_resolved, а не assemble_text —
            # он возвращает текст, источники и семантическую модель секций.
            return self.ctx.services.assemble_resolved(
                path,
                forest,
                config_dir,
                log=log,
                overlay=overlay,
                include_sections=True,
            )

        def start_error(exc):
            self._open_failed(path, request_id)
            self.ctx.ui.show_error(
                "Не удалось запустить сборку %s:\n%s" % (path.name, exc)
            )

        handle = self._run_task(
            work,
            lambda result, err: self._on_resolved(
                path,
                result,
                err,
                line_number,
                request_id,
            ),
            operation_key="base.ltx.resolve:%s" % self.ctx.paths.key(path),
            title="LTX-резолв: %s" % path.name,
            on_log=self.ctx.ui.log,
            on_error=start_error,
        )
        return handle is not False

    def _on_resolved(self, path: Path, result, err, line_number=None,
                     request_id=0):
        if err is not None:
            self._open_failed(path, request_id)
            self.ctx.ui.set_status("Ошибка")
            self.ctx.ui.log(
                "Ошибка резолва %s: %s" % (path.name, err)
            )
            self.ctx.ui.show_error(
                "Не удалось разрешить %s:\n%s\n\n"
                "Исправьте файл через ПКМ -> Открыть исходный файл"
                % (path.name, err)
            )
            return

        if isinstance(result, ResolvedLtxResult):
            text = result.text
            line_sources = result.line_sources
            sections = tuple(result.sections or ())
        else:
            text, line_sources = result
            sections = ()
        rel = self._relative(path)

        # Уникальный tab_id — чтобы можно было держать несколько резолвов открытыми
        tab_id = make_tab_id("resolved", rel)
        self.ctx.documents.open_resolved_tab(
            tab_id,
            "[Res]%s" % rel,
            text,
            line_sources,
            str(path),
            line_number=line_number,
            request_id=request_id or None,
            document_format="ltx",
            sections=sections,
        )
        self.ctx.ui.set_status("Открыт резолв: %s" % rel, 5000)
        self.ctx.ui.log("Резолв готов: %s" % rel)


class ResolvedLtxHandler(FileOpenHandler):
    """Перехватывает открытие .ltx и делегирует его :class:`LtxFileOpener`."""

    priority = 200

    def __init__(self, opener: LtxFileOpener):
        self._opener = opener

    def can_open(self, path):
        return Path(path).suffix.lower() == ".ltx"

    def open(self, path, api):
        return self._opener.open(path)

    def raw_metadata(self, path):
        return self._opener.raw_metadata(path)

# -*- coding: utf-8 -*-
"""Открытие XML-файлов: сырое и после XmlResolver (include + DXML)."""

from pathlib import Path

from sdk import FileOpenHandler, RawTextMetadata
from sdk.features.documents import make_tab_id

from .tasks import TaskRunnerMixin


class XmlFileOpener(TaskRunnerMixin):
    """Открывает .xml как сырой текст или как результат XmlResolver."""

    def __init__(self, ctx, session=None):
        self.ctx = ctx
        self.session = session

    def _current_request_id(self):
        """id запроса открытия для асинхронного продолжения."""
        return int(self.ctx.ui.current_file_request_id() or 0)

    def _open_failed(self, path, reason="", request_id=0):
        self.ctx.ui.notify_file_open_failed(
            path,
            reason=reason,
            request_id=request_id or None,
        )

    def _focus_open_tab(self, tab_id, line_number=None) -> bool:
        """Активировать уже открытую resolved-вкладку без повторного резолва."""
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
        return activated

    def _activate_existing(self, path, line_number=None) -> bool:
        """Переключиться на уже открытую XML-вкладку, если она есть."""
        rel = self._relative(path)
        tab_id = make_tab_id(
            "resolved",
            rel,
            document_format="xml",
        )
        if not self._focus_open_tab(tab_id, line_number):
            return False
        self.ctx.ui.set_status("Файл уже открыт: %s" % rel, 3000)
        self.ctx.ui.log("Файл уже открыт: %s" % rel)
        return True

    # -------------------------------------------------- сырой текст
    def raw_metadata(self, path) -> RawTextMetadata:
        """Метаданные сырого XML; текст читает платформа."""
        path = Path(path)
        rel = self._relative(path)
        header = [
            "; ═══════════════════════════════════════════════════════════",
            ";                СЫРОЙ XML (БЕЗ RESOLVE)",
            "; ═══════════════════════════════════════════════════════════",
            "; Файл: %s" % rel,
            "; Это исходный XML без include и DXML.",
            "; Правка в проекте идёт в черновик (оригинал не меняется).",
            "; Обработанный XML откройте %s двойным кликом." % rel,
            "; ═══════════════════════════════════════════════════════════",
            "",
        ]
        return RawTextMetadata(
            title="[Raw]%s" % rel,
            tab_id=make_tab_id("raw", rel),
            readonly=False,
            notice="\n".join(header).strip(),
        )

    def open_default(self, path) -> bool:
        """Открытие по умолчанию: резолв, если дерево/конфиги доступны."""
        if (
            self.session is not None
            and self.session.has_tree
            and self.session.config_dir is not None
        ):
            if self.open_resolved(path):
                return True
        path = Path(path)
        request_id = self._current_request_id()
        self.ctx.ui.set_status("XML (без резолва): %s…" % path.name)
        self.ctx.ui.log("XML (без резолва): %s" % path.name)
        opened = bool(
            self.ctx.ui.open_document(
                path,
                context="edit",
                raw=True,
                request_id=request_id or None,
            )
        )
        if opened:
            self.ctx.ui.set_status("Открыт XML: %s" % path.name, 5000)
        return opened

    # -------------------------------------------------- XmlResolver
    def open_resolved(self, path, line_number=None) -> bool:
        path = Path(path)
        request_id = self._current_request_id()

        if not self._check_session(path, request_id):
            return False

        # Уже открытая вкладка не требует повторного XML-резолва.
        if self._activate_existing(path, line_number):
            return True

        self.ctx.ui.set_status("XML-резолв: %s…" % path.name)
        self.ctx.ui.log("XML-резолв: %s" % path.name)

        config_dir = self.session.config_dir
        overlay = self.ctx.ui.project_overlay()

        def work(log):
            return self.ctx.services.resolve_xml(
                path,
                config_dir,
                log=log,
                overlay=overlay,
            )

        def start_error(exc):
            self._open_failed(
                path,
                "Не удалось запустить XML-резолв",
                request_id,
            )
            self.ctx.ui.show_error(
                "Не удалось запустить XML-резолв %s:\n%s" % (path.name, exc)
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
            operation_key="base.xml.resolve:%s" % self.ctx.paths.key(path),
            title="XML-резолв: %s" % path.name,
            on_log=self.ctx.ui.log,
            on_error=start_error,
        )
        return handle is not False

    def open_resolved_in_external_editor(self, path) -> bool:
        path = Path(path)
        request_id = self._current_request_id()

        if not self._check_session(path, request_id):
            return False

        self.ctx.ui.set_status("XML-резолв: %s…" % path.name)
        self.ctx.ui.log("XML-резолв: %s" % path.name)
        config_dir = self.session.config_dir
        overlay = self.ctx.ui.project_overlay()

        def work(log):
            out = self.ctx.services.resolve_xml_to_file(
                path,
                config_dir,
                log=log,
                overlay=overlay,
            )
            ok, message = self.ctx.services.open_external_editor(out)
            if not ok:
                raise RuntimeError(message)
            return out

        def start_error(exc):
            self._open_failed(
                path,
                "Не удалось запустить XML-резолв",
                request_id,
            )
            self.ctx.ui.show_error(
                "Не удалось запустить XML-резолв %s:\n%s" % (path.name, exc)
            )

        handle = self._run_task(
            work,
            lambda out, err: self._on_resolved_external(
                path,
                out,
                err,
                request_id,
            ),
            operation_key="base.xml.external:%s" % self.ctx.paths.key(path),
            title="XML-резолв: %s" % path.name,
            on_log=self.ctx.ui.log,
            on_error=start_error,
        )
        return handle is not False

    # -------------------------------------------------- служебное
    def _check_session(self, path, request_id=0):
        if self.session is None or not self.session.has_tree:
            self._open_failed(
                path,
                "Дерево не построено",
                request_id,
            )
            self.ctx.ui.show_error(
                "Дерево не построено: дождитесь окончания сборки."
            )
            return False

        if self.session.config_dir is None:
            self._open_failed(
                path,
                "Не определён каталог configs",
                request_id,
            )
            self.ctx.ui.show_error(
                "Не определён каталог configs — XML-резолв невозможен."
            )
            return False
        return True

    def _relative(self, path) -> str:
        if self.session is not None and self.session.forest:
            try:
                return self.ctx.services.relative_path(
                    self.session.forest,
                    path,
                )
            except Exception:
                pass
        return Path(path).name

    def _on_resolved(self, path, result, err, line_number=None,
                     request_id=0):
        if err is not None:
            self._open_failed(
                path,
                "Ошибка XML-резолва",
                request_id,
            )
            self.ctx.ui.set_status("Ошибка")
            self.ctx.ui.log("Ошибка XML-резолва %s: %s" % (Path(path).name, err))
            self.ctx.ui.show_error(
                "Не удалось разрешить XML %s:\n%s" % (Path(path).name, err)
            )
            return

        for note in getattr(result, "notes", ()) or ():
            self.ctx.ui.log("[xml-resolved] %s" % note)

        rel = self._relative(path)
        tab_id = make_tab_id(
            "resolved",
            rel,
            document_format="xml",
        )
        mode = " + DXML" if getattr(result, "dxml_applied", False) else ""
        self.ctx.documents.open_resolved_tab(
            tab_id,
            "RESOLVED XML%s: %s" % (mode, rel),
            result.text,
            getattr(result, "line_sources", ()) or (),
            str(path),
            line_number=line_number,
            request_id=request_id or None,
            document_format="xml",
        )
        self.ctx.ui.set_status(
            "Открыт XML-резолв%s: %s" % (mode, rel),
            5000,
        )
        self.ctx.ui.log("XML-резолв готов%s: %s" % (mode, rel))

    def _on_resolved_external(self, path, out, err, request_id=0):
        if err is not None:
            self._open_failed(
                path,
                "Ошибка XML-резолва",
                request_id,
            )
            self.ctx.ui.set_status("Ошибка")
            self.ctx.ui.log("Ошибка XML-резолва: %s" % err)
            self.ctx.ui.show_error(str(err))
            return
        self.ctx.ui.set_status("Открыт: %s" % Path(out).name, 5000)
        self.ctx.ui.log("XML-резолв открыт в редакторе: %s" % Path(out).name)


class XmlOpenHandler(FileOpenHandler):
    """Перехватывает открытие .xml: по умолчанию — XmlResolver."""

    priority = 200

    def __init__(self, opener: XmlFileOpener):
        self._opener = opener

    def can_open(self, path):
        return Path(path).suffix.lower() == ".xml"

    def open(self, path, api):
        return self._opener.open_default(path)

    def raw_metadata(self, path):
        return self._opener.raw_metadata(path)

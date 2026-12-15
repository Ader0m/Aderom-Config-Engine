# -*- coding: utf-8 -*-
"""Базовый модуль.

Модуль — композиция LTX/XML-возможностей:

- :class:`LtxFileOpener` — открытие .ltx (резолв/DLTX-патч);
- :class:`XmlFileOpener` — открытие .xml (сырое и после XmlResolver);
- :class:`SectionGraphFeature` — граф связей секции.

Workspace-бутстрап и общие действия дерева/редактора принадлежат
платформе (ADR-33). Все внешние возможности берутся через SDK-контекст
(``ctx.services``, ``ctx.ui``, ``ctx.tasks``). Модуль не импортирует
``core``, ``ui`` и другие модули; PyQt используется только для
собственных окон.
"""

from pathlib import Path

from sdk import ModuleBase
from sdk.contracts.events import Events

from .actions import is_ltx_or_xml_path, is_ltx_path, is_xml_path
from .ltx_open import LtxFileOpener, ResolvedLtxHandler
from .section_graph import SectionGraphFeature
from .session import ModuleSession
from .xml_open import XmlFileOpener, XmlOpenHandler


class _SectionGraphProvider:
    """``section.graph`` capability поверхности базового модуля."""

    def __init__(self, ctx, feature):
        self._ctx = ctx
        self._feature = feature

    def register_contributor(self, contributor):
        return self._ctx.services.register_section_graph_contributor(
            contributor
        )

    def unregister_contributor(self, handle) -> None:
        handle.unsubscribe()

    def show(self) -> None:
        self._feature.show()

    def request(self, request):
        return self._ctx.services.collect_section_graph_contribution(
            request
        )


class BaseModule(ModuleBase):
    # -------------------------------------------------- жизненный цикл
    def init(self, ctx):
        super().init(ctx)

        self.session = ModuleSession(ctx)
        self._ltx_opener = LtxFileOpener(ctx, self.session)
        self._xml_opener = XmlFileOpener(ctx, self.session)
        self._section_graph = SectionGraphFeature(
            ctx,
            self.session,
            open_raw=self._open_raw_at_line,
        )
        self._config_sub = ctx.events.subscribe(
            Events.CLEAN_RUN_STARTED,
            self._on_config_selected,
        )
        self._theme_sub = ctx.events.subscribe(
            Events.UI_THEME_CHANGED,
            lambda payload: self._on_theme_changed(),
        )

    def _on_config_selected(self, payload=None):
        if payload:
            self.session.config_dir = Path(str(payload))
            self.ctx.log("Каталог конфигов (VFS игры): %s" % payload)

    def _on_theme_changed(self):
        try:
            self._section_graph.refresh_theme()
        except Exception:
            self.ctx.log("base: не удалось обновить тему графа")

    def register(self, ctx):
        self._register_menus(ctx)
        self._register_commands(ctx)
        self._register_open_handler(ctx)
        self._register_tree_actions(ctx)
        ctx.capabilities.provide(
            "section.graph",
            "1.0.0",
            _SectionGraphProvider(ctx, self._section_graph),
        )

    def activate(self, ctx):
        ctx.log("Базовый модуль активирован.")

    def deactivate(self, ctx):
        sub = getattr(self, "_config_sub", None)
        if sub is not None and hasattr(sub, "unsubscribe"):
            sub.unsubscribe()
        self._config_sub = None
        theme_sub = getattr(self, "_theme_sub", None)
        if theme_sub is not None and hasattr(theme_sub, "unsubscribe"):
            theme_sub.unsubscribe()
        self._theme_sub = None
        self._section_graph.close()
        ctx.log("Базовый модуль деактивирован.")

    # -------------------------------------------------- регистрации
    def _register_menus(self, ctx):
        ctx.ui.register_menu(
            "Инструменты",
            "Связи секции",
            self._section_graph.show,
            "Ctrl+G",
        )

    def _register_commands(self, ctx):
        ctx.commands.register(
            "base.section_graph",
            self._section_graph.show,
        )

    def _register_open_handler(self, ctx):
        ctx.ui.register_open_handler(ResolvedLtxHandler(self._ltx_opener))
        ctx.ui.register_open_handler(XmlOpenHandler(self._xml_opener))

    def _open_document(self, path):
        return self.ctx.ui.open_document(path, context="view")

    def _open_raw_at_line(self, path, line_number=None):
        return self.ctx.ui.open_document(
            path,
            context="edit",
            raw=True,
            line=line_number,
        )

    def _assemble_and_open(self, path):
        """Делегировать сборку и открытие единой платформенной команде."""
        return self.ctx.commands.execute("platform.assemble_open", path)

    def _open_resolved_in_notepad(self, path):
        if is_xml_path(path):
            return self._xml_opener.open_resolved_in_external_editor(path)
        if is_ltx_path(path):
            return self._assemble_and_open(path)
        return False

    def _register_tree_actions(self, ctx):
        ui = ctx.ui

        # LTX-путь: сборка resolved и открытие во внешнем редакторе.
        ui.register_tree_context_action(
            "Собрать и открыть в Notepad++",
            self._assemble_and_open,
            predicate=is_ltx_path,
        )

        # XML-путь: include-сборка + DXML.
        ui.register_tree_context_action(
            "Открыть обработанный XML",
            self._open_document,
            predicate=is_xml_path,
        )
        ui.register_tree_context_action(
            "Открыть обработанный XML в Notepad++",
            self._xml_opener.open_resolved_in_external_editor,
            predicate=is_xml_path,
        )

        # Действия для контекстного меню вкладок. Исходный файл и
        # исходный Notepad++ принадлежат платформе и не дублируются здесь.
        ui.register_file_action(
            "Открыть resolved",
            self._open_document,
            predicate=is_ltx_or_xml_path,
        )
        ui.register_file_action(
            "Открыть resolved в Notepad++",
            self._open_resolved_in_notepad,
            predicate=is_ltx_or_xml_path,
        )


MODULE = BaseModule()

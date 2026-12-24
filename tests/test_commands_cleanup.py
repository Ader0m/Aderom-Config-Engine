# -*- coding: utf-8 -*-
"""P1-07: одна команда на действие и один канонический обработчик."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from main import _register_platform_actions
from modules.base.module import BaseModule
from modules.death_loot.module import DeathLootModule
from modules.item_browser.module import ItemBrowserModule
from ui.bus import CommandBus, EventBus
from ui.platform_api import PlatformApi


class _RecordingUi:
    def __init__(self):
        self.menus = []
        self.tree_actions = []
        self.file_actions = []
        self.editor_actions = []
        self.drop_mimes = []

    def register_menu(
        self,
        menu_title,
        label,
        callback,
        shortcut=None,
        action=None,
    ):
        self.menus.append((menu_title, label, callback, shortcut, action))

    def register_editor_section_action(
        self,
        label,
        handler,
        shortcut=None,
        predicate=None,
    ):
        self.editor_actions.append((label, handler, shortcut, predicate))

    def register_drop_mime(self, mime_type):
        self.drop_mimes.append(mime_type)

    def register_tree_context_action(
        self,
        label,
        handler,
        predicate=None,
    ):
        self.tree_actions.append((label, handler, predicate))

    def register_file_action(self, label, handler, predicate=None):
        self.file_actions.append((label, handler, predicate))


class _RecordingCommands:
    def __init__(self):
        self.handlers = {}
        self.calls = []

    def register(self, name, handler):
        if name in self.handlers:
            raise AssertionError("Повторная регистрация команды: %s" % name)
        self.handlers[name] = handler

    def has(self, name):
        return name in self.handlers

    def execute(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        return self.handlers[name](*args, **kwargs)


class PlatformActionsCleanupTest(unittest.TestCase):
    def _register(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        paths = SimpleNamespace(projects_dir=root, app_dir=root)
        events = EventBus()
        commands = CommandBus()
        services = SimpleNamespace(
            tree=SimpleNamespace(
                tree_query=SimpleNamespace(sort_nodes=lambda nodes: nodes),
            ),
        )
        api = PlatformApi(events, commands, None, services, paths)

        class Workspace:
            def choose_directory(self):
                return "dir"

            def run(self):
                return "rebuild"

        class Common:
            def open_raw(self, path):
                return ("open_raw", path)

            def open_in_external_editor(self, path):
                return ("notepad", path)

            def assemble_and_open(self, path):
                return ("assemble", path)

            def copy_relative_path(self, path):
                return ("copy", path)

        class VfsSearch:
            COMMAND = "platform.vfs_search"

            def show(self):
                return "search"

        workspace = Workspace()
        common = Common()
        vfs_search = VfsSearch()
        _register_platform_actions(
            api,
            commands,
            workspace,
            common,
            vfs_search,
        )
        return api, commands, workspace, common, vfs_search

    def test_platform_commands_are_canonical_and_unique(self):
        _api, commands, workspace, common, vfs_search = self._register()

        expected = {
            "workspace.choose_dir",
            "workspace.rebuild",
            "platform.open_raw",
            "platform.open_notepad",
            "platform.assemble_open",
            "platform.copy_relative_path",
            "platform.sort_tree_files_desc",
            "platform.vfs_search",
        }
        self.assertTrue(expected.issubset(commands._handlers))
        self.assertEqual(commands._handlers["workspace.choose_dir"][0],
                         workspace.choose_directory)
        self.assertEqual(commands._handlers["workspace.rebuild"][0],
                         workspace.run)
        self.assertEqual(commands._handlers["platform.open_raw"][0],
                         common.open_raw)
        self.assertEqual(commands._handlers["platform.open_notepad"][0],
                         common.open_in_external_editor)
        self.assertEqual(commands._handlers["platform.assemble_open"][0],
                         common.assemble_and_open)
        self.assertEqual(
            commands._handlers["platform.copy_relative_path"][0],
            common.copy_relative_path,
        )
        self.assertEqual(
            commands._handlers["platform.vfs_search"][0],
            vfs_search.show,
        )

    def test_dead_command_aliases_are_not_registered(self):
        _api, commands, *_rest = self._register()

        for name in (
            "common.open_raw",
            "common.open_notepad",
            "common.assemble_open",
            "common.copy_rel_path",
            "common.sort_tree_files_desc",
            "common.edit_undo",
            "common.edit_redo",
            "common.edit_find",
            "base.assemble_open",
            "base.open_ltx_resolved_at_line",
            "base.open_xml_resolved",
            "base.open_xml_resolved_at_line",
            "base.open_xml_resolved_notepad",
            "ui.open_file",
            "ui.open_file_raw",
            "ui.open_file_at_line",
            "ui.open_file_raw_at_line",
            "ui.open_file_with_search",
        ):
            self.assertFalse(commands.has(name), name)

    def test_menu_context_and_command_use_one_handler(self):
        api, commands, workspace, common, vfs_search = self._register()

        def handlers():
            return {
                name: entry[0]
                for name, entry in commands._handlers.items()
            }

        registered = handlers()
        menus = {
            (title, label): (callback, shortcut)
            for title, label, callback, shortcut, _action in (
                api.menu_registrations
            )
        }
        self.assertEqual(
            menus[("Файл", "Открыть папку...")],
            (workspace.choose_directory, "Ctrl+O"),
        )
        self.assertEqual(menus[("Файл", "Открыть папку...")][0],
                         registered["workspace.choose_dir"])
        self.assertEqual(
            menus[("Файл", "Пересобрать VFS")],
            (workspace.run, "Ctrl+Shift+R"),
        )
        self.assertEqual(menus[("Файл", "Пересобрать VFS")][0],
                         registered["workspace.rebuild"])
        self.assertEqual(
            menus[("Вид", "Сортировать по убыванию (Файлов в дереве)")][0],
            api.sort_file_tree_by_files_desc,
        )
        self.assertEqual(
            menus[("Вид", "Сортировать по убыванию (Файлов в дереве)")][0],
            registered["platform.sort_tree_files_desc"],
        )
        for label, command_name in (
            ("Отменить", "ui.editor_undo"),
            ("Повторить", "ui.editor_redo"),
            ("Найти в файле", "ui.editor_find"),
        ):
            self.assertEqual(
                menus[("Правка", label)][0],
                registered[command_name],
            )
        self.assertEqual(
            menus[("Инструменты", "Поиск по файловой системе")],
            (vfs_search.show, "Ctrl+Shift+F"),
        )
        self.assertEqual(
            menus[("Инструменты", "Поиск по файловой системе")][0],
            registered["platform.vfs_search"],
        )
        self.assertNotIn(("Правка", "Найти в файлах VFS…"), menus)

        tree = {
            label: handler
            for label, handler, _predicate in api.context_actions
        }
        self.assertEqual(tree["Открыть исходный файл"],
                         common.open_raw)
        self.assertEqual(
            tree["Открыть исходный файл"],
            registered["platform.open_raw"],
        )
        self.assertEqual(tree["Открыть в Notepad++"],
                         common.open_in_external_editor)
        self.assertEqual(
            tree["Открыть в Notepad++"],
            registered["platform.open_notepad"],
        )
        self.assertEqual(tree["Копировать относительный путь"],
                         common.copy_relative_path)
        self.assertEqual(
            tree["Копировать относительный путь"],
            registered["platform.copy_relative_path"],
        )

        files = {
            label: handler
            for label, handler, _predicate in api.file_actions
        }
        self.assertEqual(files["Открыть исходный файл"],
                         common.open_raw)
        self.assertEqual(
            files["Открыть исходный файл"],
            registered["platform.open_raw"],
        )
        self.assertEqual(files["Открыть в Notepad++"],
                         common.open_in_external_editor)
        self.assertEqual(
            files["Открыть в Notepad++"],
            registered["platform.open_notepad"],
        )


class BaseModuleCommandsCleanupTest(unittest.TestCase):
    def _module(self):
        commands = _RecordingCommands()
        ui = _RecordingUi()
        ctx = SimpleNamespace(commands=commands, ui=ui)
        module = object.__new__(BaseModule)
        module.ctx = ctx
        module._section_graph = SimpleNamespace(
            show=lambda: "graph",
        )
        module._ltx_opener = SimpleNamespace()
        module._xml_opener = SimpleNamespace(
            open_resolved_in_external_editor=lambda path: (
                "xml-notepad",
                path,
            ),
        )
        commands.handlers["platform.assemble_open"] = (
            lambda path: ("assemble", path)
        )
        module._register_menus(ctx)
        module._register_commands(ctx)
        module._register_tree_actions(ctx)
        return module, commands, ui

    def test_base_registers_only_canonical_section_graph_command(self):
        _module, commands, ui = self._module()

        self.assertEqual(
            set(commands.handlers),
            {"base.section_graph", "platform.assemble_open"},
        )
        self.assertEqual(
            ui.menus[0][2],
            commands.handlers["base.section_graph"],
        )
        self.assertFalse(commands.has("base.assemble_open"))
        for name in (
            "base.open_ltx_resolved_at_line",
            "base.open_xml_resolved",
            "base.open_xml_resolved_at_line",
            "base.open_xml_resolved_notepad",
        ):
            self.assertFalse(commands.has(name), name)

    def test_base_has_one_action_per_surface_without_raw_duplicates(self):
        module, commands, ui = self._module()

        tree_labels = [label for label, _handler, _pred in ui.tree_actions]
        file_labels = [label for label, _handler, _pred in ui.file_actions]
        self.assertEqual(
            tree_labels,
            [
                "Собрать и открыть в Notepad++",
                "Открыть обработанный XML",
                "Открыть обработанный XML в Notepad++",
            ],
        )
        self.assertEqual(
            file_labels,
            [
                "Открыть resolved",
                "Открыть resolved в Notepad++",
            ],
        )
        self.assertEqual(len(tree_labels), len(set(tree_labels)))
        self.assertEqual(len(file_labels), len(set(file_labels)))

        ltx = Path("configs") / "a.ltx"
        xml = Path("configs") / "a.xml"
        ogg = Path("sounds") / "a.ogg"
        file_predicates = {
            label: predicate for label, _handler, predicate in ui.file_actions
        }
        for label in file_labels:
            predicate = file_predicates[label]
            self.assertTrue(predicate(ltx))
            self.assertTrue(predicate(xml))
            self.assertFalse(predicate(ogg))

        handler = ui.file_actions[1][1]
        self.assertEqual(handler(ltx), ("assemble", ltx))
        self.assertEqual(handler(xml), ("xml-notepad", xml))
        self.assertFalse(handler(ogg))
        self.assertEqual(
            commands.calls,
            [("platform.assemble_open", (ltx,), {})],
        )


class ItemBrowserCommandsCleanupTest(unittest.TestCase):
    def test_item_browser_registers_only_canonical_command_and_editor_action(self):
        commands = _RecordingCommands()
        ui = _RecordingUi()

        class Capabilities:
            def provide(self, *_args, **_kwargs):
                return None

        ctx = SimpleNamespace(
            commands=commands,
            ui=ui,
            capabilities=Capabilities(),
            projects=SimpleNamespace(
                register_project_setting=lambda _setting: True,
            ),
        )
        module = object.__new__(ItemBrowserModule)
        module.ctx = ctx
        module._domain = SimpleNamespace()
        module._item_viewer = SimpleNamespace(show=lambda: "show")
        module._setting_registered = False

        module.register(ctx)

        self.assertEqual(
            set(commands.handlers),
            {"item_browser.item_viewer"},
        )
        self.assertEqual(
            commands.handlers["item_browser.item_viewer"],
            module._item_viewer.show,
        )
        labels = [label for _title, label, _cb, _sc, _act in ui.menus]
        self.assertEqual(labels, ["Просмотр игровых предметов"])
        self.assertNotIn("ui.item_card_at_cursor", commands.handlers)
        self.assertNotIn("item_browser.open_item_card", commands.handlers)
        self.assertEqual(
            [item[0] for item in ui.editor_actions],
            [ItemBrowserModule.OPEN_CARD_LABEL],
        )
        self.assertEqual(ui.editor_actions[0][2], "Ctrl+Shift+I")
        self.assertIn("application/x-ace-item-section+json", ui.drop_mimes)
        self.assertEqual(commands.calls, [])


class DeathLootMenuCleanupTest(unittest.TestCase):
    def test_death_loot_menu_is_named_configure(self):
        commands = _RecordingCommands()
        ui = _RecordingUi()
        ctx = SimpleNamespace(commands=commands, ui=ui)
        module = object.__new__(DeathLootModule)
        module.ctx = ctx
        module._feature = SimpleNamespace(show=lambda: "show")

        module.register(ctx)

        self.assertEqual(
            ui.menus,
            [
                (
                    "Инструменты",
                    "Настроить лут из трупов",
                    module._feature.show,
                    "Ctrl+D",
                    None,
                )
            ],
        )
        self.assertEqual(
            commands.handlers,
            {"death_loot.window": module._feature.show},
        )


if __name__ == "__main__":
    unittest.main()

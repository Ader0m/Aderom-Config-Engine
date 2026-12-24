# -*- coding: utf-8 -*-
"""Настройки проекта, которые модули добавляют через SDK."""

import json
import tempfile
import unittest
from pathlib import Path

from PyQt5.QtWidgets import QFormLayout, QGroupBox, QLabel

from tests.qt_support import qapp
from tests.support import SRC  # noqa: F401

from sdk.features.projects import ProjectSetting, ProjectSettingChoice
from ui.platform.sdk_bridge import ProjectApiAdapter
from app.projects import Project, ProjectService
from ui.project_dialogs import (
    ProjectCreateDialog,
    ProjectSettingsDialog,
)
from app.projects import ProjectSettingError, ProjectSettingsRegistry

_app = qapp()


def _choice_setting(
    key="test.mode",
    default="override",
    label="Режим теста",
):
    return ProjectSetting(
        key=key,
        label=label,
        kind="choice",
        default=default,
        choices=(
            ProjectSettingChoice(value="override", label="Override"),
            ProjectSettingChoice(value="merge", label="Merge"),
        ),
        description="Тестовая настройка",
    )


class ProjectSettingsRegistryTest(unittest.TestCase):
    def test_register_normalize_and_unregister(self):
        registry = ProjectSettingsRegistry()
        registered = registry.register(_choice_setting())

        self.assertEqual(registered.default, "override")
        self.assertEqual(
            [item.key for item in registry.settings()],
            ["test.mode"],
        )
        self.assertEqual(
            registry.normalize("test.mode", "merge"),
            "merge",
        )
        with self.assertRaises(ProjectSettingError):
            registry.normalize("test.mode", "unknown")

        self.assertEqual(registry.owner("test.mode"), "")

        self.assertTrue(registry.unregister("test.mode"))
        self.assertIsNone(registry.get("test.mode"))

    def test_owner_is_kept_per_setting(self):
        registry = ProjectSettingsRegistry()
        platform_setting = _choice_setting("platform.mode")
        module_setting = _choice_setting("demo.mode")
        registry.register(platform_setting, owner="platform")
        registry.register(module_setting, owner="demo")

        self.assertEqual(registry.owner("platform.mode"), "platform")
        self.assertEqual(registry.owner("demo.mode"), "demo")
        self.assertEqual(registry.owner("missing"), "")

    def test_duplicate_is_rejected(self):
        registry = ProjectSettingsRegistry()
        registry.register(_choice_setting())
        with self.assertRaises(ProjectSettingError):
            registry.register(_choice_setting())

    def test_bool_and_text_are_normalized(self):
        registry = ProjectSettingsRegistry()
        registry.register(
            ProjectSetting(
                key="test.flag",
                label="Флаг",
                kind="bool",
                default=False,
            )
        )
        registry.register(
            ProjectSetting(
                key="test.text",
                label="Текст",
                kind="text",
                default="",
            )
        )

        self.assertTrue(registry.normalize("test.flag", 1))
        self.assertEqual(registry.normalize("test.text", 42), "42")


class ProjectSettingPersistenceTest(unittest.TestCase):
    def test_value_is_saved_and_loaded_with_project(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            project = service.create("settings", save_mode="root")
            service.set_module_setting("test.mode", "merge")

            self.assertEqual(
                service.module_setting("test.mode"),
                "merge",
            )
            self.assertEqual(
                service.module_setting("missing", "fallback"),
                "fallback",
            )

            meta = json.loads(
                (project.root_dir / "project.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                meta["module_settings"],
                {"test.mode": "merge"},
            )

            project_id = project.id
            service.close()
            loaded = service.load(project_id)
            self.assertEqual(
                loaded.module_setting("test.mode"),
                "merge",
            )

class _Platform:
    def __init__(self):
        self.settings = {}
        self.values = {}

    def register_project_setting(self, setting, owner=None):
        self.settings[setting.key] = setting
        return True

    def unregister_project_setting(self, key, owner=None):
        return self.settings.pop(key, None) is not None

    def project_setting_definitions(self):
        return tuple(self.settings.values())

    def project_setting(self, key, default=None):
        if key in self.values:
            return self.values[key]
        setting = self.settings.get(key)
        if setting is not None:
            return setting.default
        return default

    def set_project_setting(self, key, value):
        self.values[key] = value
        return True


class ProjectApiSettingsTest(unittest.TestCase):
    def test_adapter_registers_and_reads_settings(self):
        platform = _Platform()
        ui = ProjectApiAdapter(platform)
        setting = _choice_setting()

        self.assertTrue(ui.register_project_setting(setting))
        self.assertEqual(
            [item.key for item in ui.project_settings()],
            ["test.mode"],
        )
        self.assertEqual(
            ui.project_settings()[0].choices[0].value,
            "override",
        )

        self.assertEqual(ui.project_setting("test.mode"), "override")
        self.assertTrue(ui.set_project_setting("test.mode", "merge"))
        self.assertEqual(ui.project_setting("test.mode"), "merge")

        self.assertTrue(ui.unregister_project_setting("test.mode"))
        self.assertEqual(ui.project_settings(), ())


class ProjectSettingsDialogTest(unittest.TestCase):
    def test_dialog_renders_and_returns_module_setting(self):
        project = Project(
            id="p",
            name="P",
            root_dir=Path("."),
        )
        dialog = ProjectSettingsDialog(
            project,
            settings=(_choice_setting(),),
            setting_values={"test.mode": "merge"},
        )
        try:
            self.assertEqual(
                dialog.module_setting_values(),
                {"test.mode": "merge"},
            )
            setting, combo = dialog._setting_widgets["test.mode"]
            self.assertEqual(setting.key, "test.mode")
            self.assertEqual(combo.currentData(), "merge")
            self.assertEqual(combo.count(), 2)
        finally:
            dialog.deleteLater()

    def test_platform_setting_is_under_dxml_and_modules_are_grouped(self):
        platform_setting = _choice_setting(
            "platform.mode",
            label="Режим платформы",
        )
        first_module_setting = _choice_setting(
            "alpha.mode",
            label="Режим альфы",
        )
        second_module_setting = _choice_setting(
            "beta.mode",
            label="Режим беты",
        )
        dialog = ProjectSettingsDialog(
            Project(id="p", name="P", root_dir=Path(".")),
            settings=(
                platform_setting,
                first_module_setting,
                second_module_setting,
            ),
            setting_values={
                "platform.mode": "override",
                "alpha.mode": "merge",
                "beta.mode": "override",
            },
            setting_owners={
                "platform.mode": "platform",
                "alpha.mode": "alpha",
                "beta.mode": "beta",
            },
            module_titles={
                "alpha": "Альфа-модуль",
                "beta": "Бета-модуль",
            },
        )
        try:
            groups = {
                group.title(): group
                for group in dialog.findChildren(QGroupBox)
            }
            self.assertEqual(set(groups), {"Настройки модулей"})

            module_group = groups["Настройки модулей"]
            group_labels = {
                label.text()
                for label in module_group.findChildren(QLabel)
            }
            self.assertIn("Режим альфы", group_labels)
            self.assertIn("Режим беты", group_labels)
            self.assertIn("Альфа-модуль", group_labels)
            self.assertIn("Бета-модуль", group_labels)
            self.assertNotIn("Режим платформы", group_labels)
            self.assertEqual(
                len(module_group.findChildren(QFormLayout)),
                2,
            )

            main_form = dialog.layout().itemAt(0).layout()
            self.assertIsInstance(main_form, QFormLayout)
            row_labels = []
            for row in range(main_form.rowCount()):
                item = main_form.itemAt(row, QFormLayout.LabelRole)
                widget = item.widget() if item is not None else None
                if widget is not None:
                    row_labels.append(widget.text())
            self.assertEqual(row_labels[-2:], ["DXML-патчи:", "Режим платформы"])
            self.assertEqual(
                dialog.module_setting_values(),
                {
                    "platform.mode": "override",
                    "alpha.mode": "merge",
                    "beta.mode": "override",
                },
            )
        finally:
            dialog.deleteLater()


class _Sub:
    def unsubscribe(self):
        pass


class _OggUi:
    def __init__(self):
        self.settings = []
        self.logs = []

    def register_project_asset_type(self, _asset_type):
        return True

    def register_project_setting(self, setting):
        self.settings.append(setting)
        return True

    def unregister_project_setting(self, _key):
        return True

    def register_file_reader(self, _reader):
        return _Sub()

    def register_menu(self, *_args, **_kwargs):
        pass

    def register_open_handler(self, _handler):
        pass

    def register_tree_context_action(self, *_args, **_kwargs):
        pass

    def unregister_project_asset_type(self, _key):
        return True

    def log(self, message):
        self.logs.append(message)


class _OggCommands:
    def register(self, *_args, **_kwargs):
        pass


class _OggGraphApi:
    class _Handle:
        def unsubscribe(self):
            pass

    def register_contributor(self, _contributor):
        return self._Handle()

    def unregister_contributor(self, _handle):
        pass


class _OggCapabilities:
    def provide(self, *_args, **_kwargs):
        pass

    def require(self, name, min_version="1.0.0"):
        if name == "section.graph":
            return _OggGraphApi()
        raise AssertionError("unexpected capability: %s" % name)

    def optional(self, name, min_version="1.0.0"):
        if name == "item.section.dragdrop":
            return object()
        return None


class _OggServices:
    def register_section_graph_contributor(self, _contributor):
        pass


class _OggCtx:
    def __init__(self):
        self.ui = _OggUi()
        self.commands = _OggCommands()
        self.services = _OggServices()
        self.capabilities = _OggCapabilities()
        self.documents = self.ui
        self.items = self.services
        self.projects = self.ui

    def log(self, message):
        self.ui.log(message)


class UnifiedProjectDialogTest(unittest.TestCase):
    def test_create_and_settings_share_one_dialog(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            service = ProjectService(base)

            create = ProjectCreateDialog(
                settings=(_choice_setting(),),
                setting_values={"test.mode": "override"},
                base_dir=service.base_dir,
                suggest_dir=service.suggest_project_dir,
            )
            try:
                self.assertEqual(create.windowTitle(), "Создать проект")
                self.assertFalse(create.name_edit.isReadOnly())
                self.assertFalse(create.path_edit.isReadOnly())
                self.assertIsNone(create.delete_button)
                self.assertEqual(
                    create.module_setting_values(),
                    {"test.mode": "override"},
                )

                create.name_edit.setText("My Project")
                self.assertIn(
                    "my_project",
                    create.project_directory(),
                )

                self.assertEqual(create.save_mode(), "override")
                # Описания живут в hover-метках «?», а не в кнопках.
                help_labels = [
                    label
                    for label in create.findChildren(QLabel)
                    if label.objectName() == "fieldHelp"
                ]
                help_tips = [label.toolTip() for label in help_labels]
                self.assertTrue(
                    any("DLTX" in tip for tip in help_tips),
                    help_tips,
                )
                labels = create.findChildren(QLabel)
                self.assertFalse(
                    any(
                        "Root — один DLTX-патч на корень загрузки"
                        in label.text()
                        for label in labels
                    )
                )
            finally:
                create.deleteLater()

            project = service.create("My Project", save_mode="root")
            edit = ProjectSettingsDialog(project)
            try:
                self.assertEqual(edit.windowTitle(), "Настройки проекта")
                self.assertTrue(edit.name_edit.isReadOnly())
                self.assertTrue(edit.path_edit.isReadOnly())
                self.assertIsNotNone(edit.delete_button)
            finally:
                edit.deleteLater()


class OggProjectSettingTest(unittest.TestCase):
    def test_ogg_module_registers_setting_via_sdk(self):
        from modules.ogg_editor.module import (
            OGG_SAVE_SETTING,
            OggEditorModule,
        )

        ctx = _OggCtx()
        module = OggEditorModule()
        module.ctx = ctx
        module._subs = []
        module._tabs = {}
        module._window = None
        module._forest = None
        module._asset_type_registered = False
        module._setting_registered = False
        module._file_reader_sub = None
        module._section_graph_contributor = None
        module._suspend_refresh = False

        module.register(ctx)

        self.assertTrue(module._dragdrop_enabled)
        self.assertIsNotNone(module._section_graph_handle)

        self.assertEqual(
            [setting.key for setting in ctx.ui.settings],
            [OGG_SAVE_SETTING.key],
        )

    def test_ogg_module_declares_override_setting(self):
        from modules.ogg_editor.module import (
            OGG_SAVE_SETTING,
            OggEditorModule,
        )

        self.assertEqual(OGG_SAVE_SETTING.key, "ogg_editor.save_mode")
        self.assertEqual(OGG_SAVE_SETTING.kind, "choice")
        self.assertEqual(OGG_SAVE_SETTING.default, "override")
        self.assertEqual(
            [choice.value for choice in OGG_SAVE_SETTING.choices],
            ["override"],
        )

        registry = ProjectSettingsRegistry()
        registered = registry.register(OGG_SAVE_SETTING)
        self.assertEqual(registered.default, "override")
        self.assertEqual(
            registry.normalize(OGG_SAVE_SETTING.key, "override"),
            "override",
        )

        # Модуль обязан уметь снять свою настройку при выгрузке.
        self.assertTrue(
            hasattr(OggEditorModule, "deactivate")
        )


if __name__ == "__main__":
    unittest.main()

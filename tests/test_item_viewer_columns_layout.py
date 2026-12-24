# -*- coding: utf-8 -*-
"""Сохранение положения столбцов: глобально и в проекте."""

import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401
from tests.item_domain_support import make_viewer_feature

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLabel
from tests.qt_support import qapp
from sdk.contracts.events import Events
from sdk.features.items import ItemCatalog, ItemEntry, ItemField
from sdk.features.projects import ProjectSetting, ProjectSettingChoice
from ui.bus import EventBus
from ui.project_dialogs import ProjectCreateDialog
from modules.item_browser.item_viewer import (
    GLOBAL_COLUMNS_LAYOUT_STATE_KEY,
    ITEM_BROWSER_COLUMNS_SETTING_KEY,
    ItemViewerFeature,
    ItemViewerWindow,
)
from modules.item_browser.module import (
    ITEM_BROWSER_COLUMNS_SETTING,
    ItemBrowserModule,
)

_app = qapp()


def _item(section, fields):
    values = [
        ItemField("kind", "i_food"),
        ItemField("inv_name", "name_%s" % section),
        ItemField("description", "desc_%s" % section),
    ]
    values.extend(fields)
    return ItemEntry(section=section, fields=tuple(values), name_text=section)


def _catalog():
    return ItemCatalog(
        items=(
            _item(
                "a",
                (
                    ItemField("alpha", "1"),
                    ItemField("cost", "10"),
                    ItemField("zeta", "9"),
                ),
            ),
            _item(
                "b",
                (
                    ItemField("alpha", "2"),
                    ItemField("cost", "20"),
                    ItemField("zeta", "8"),
                ),
            ),
        )
    )


class _Ui:
    def __init__(self):
        self.state = {}
        self.windows = []
        self.logs = []

    def save_state(self, key, state):
        self.state[str(key)] = dict(state)
        return True

    def load_state(self, key):
        return dict(self.state.get(str(key), {}))

    def register_action_handler(self, action, handler, priority=0):
        return SimpleNamespace(unsubscribe=lambda: None)

    def theme_color(self, name, fallback=None):
        return fallback

    def project_overlay(self):
        return None

    def workspace_generation(self):
        return 0

    def is_project_active(self):
        return True

    def log(self, message):
        self.logs.append(str(message))

    def set_status(self, *args, **kwargs):
        pass

    def show_error(self, message):
        raise AssertionError("unexpected error: %s" % message)

    def open_window(self, spec, window):
        self.windows.append((spec, window))
        return True

    def close_module_window(self, key):
        return True


class _Projects:
    def __init__(self):
        self.values = {}

    def project_setting(self, key, default=None):
        return self.values.get(str(key), default)


class _Ctx:
    def __init__(self):
        self.ui = _Ui()
        self.events = EventBus()
        self.projects = _Projects()
        self.paths = SimpleNamespace(
            key=lambda value: str(Path(value)).lower()
        )
        self.tasks = SimpleNamespace(operation_active=lambda key: False)
        self.documents = None
        self.items = None
        self.services = None


class _Session:
    has_tree = True
    forest = object()
    config_dir = None


class ItemBrowserColumnSettingTest(unittest.TestCase):
    def test_setting_definition(self):
        setting = ITEM_BROWSER_COLUMNS_SETTING
        self.assertEqual(setting.key, ITEM_BROWSER_COLUMNS_SETTING_KEY)
        self.assertEqual(
            setting.label,
            "Положение столбцов в просмотре предметов",
        )
        self.assertEqual(setting.kind, "choice")
        self.assertEqual(
            [(choice.value, choice.label) for choice in setting.choices],
            [
                ("current", "Как сейчас"),
                ("default", "По умолчанию"),
            ],
        )
        self.assertEqual(setting.default, "current")

    def test_project_create_dialog_shows_setting(self):
        dialog = ProjectCreateDialog(
            settings=(ITEM_BROWSER_COLUMNS_SETTING,),
            setting_values={
                ITEM_BROWSER_COLUMNS_SETTING_KEY: "current",
            },
            base_dir=Path("."),
        )
        try:
            labels = [
                label.text()
                for label in dialog.findChildren(QLabel)
            ]
            self.assertIn(
                "Положение столбцов в просмотре предметов",
                labels,
            )
            _setting, combo = dialog._setting_widgets[
                ITEM_BROWSER_COLUMNS_SETTING_KEY
            ]
            self.assertEqual(
                [combo.itemText(i) for i in range(combo.count())],
                ["Как сейчас", "По умолчанию"],
            )
            combo.setCurrentIndex(1)
            self.assertEqual(
                dialog.module_setting_values(),
                {ITEM_BROWSER_COLUMNS_SETTING_KEY: "default"},
            )
        finally:
            dialog.deleteLater()

    def test_module_registers_and_unregisters_setting(self):
        registered = []

        class _ProjectsApi:
            def register_project_setting(self, setting):
                registered.append(setting)
                return True

            def unregister_project_setting(self, key):
                registered[:] = [
                    item for item in registered if item.key != key
                ]
                return True

        class _Capabilities:
            def provide(self, *_args, **_kwargs):
                pass

        class _Commands:
            def register(self, *_args, **_kwargs):
                pass

        class _MenuUi:
            def register_menu(self, *_args, **_kwargs):
                pass

            def register_editor_section_action(
                self, *_args, **_kwargs
            ):
                pass

            def register_drop_mime(self, *_args, **_kwargs):
                pass

        ctx = SimpleNamespace(
            projects=_ProjectsApi(),
            capabilities=_Capabilities(),
            commands=_Commands(),
            ui=_MenuUi(),
            items=SimpleNamespace(),
            log=lambda _message: None,
        )
        module = object.__new__(ItemBrowserModule)
        module.ctx = ctx
        module._domain = SimpleNamespace()
        module._subs = []
        module._item_viewer = SimpleNamespace(
            show=lambda: None,
            close=lambda: None,
            accept_item_section=lambda data: True,
        )
        module.register(ctx)
        try:
            self.assertEqual(
                registered,
                [ITEM_BROWSER_COLUMNS_SETTING],
            )
        finally:
            module.deactivate(ctx)
        self.assertEqual(registered, [])

    def test_setting_is_valid_choice_in_registry(self):
        from app.projects import ProjectSettingsRegistry

        registry = ProjectSettingsRegistry()
        registry.register(ITEM_BROWSER_COLUMNS_SETTING)
        self.assertEqual(
            registry.normalize(
                ITEM_BROWSER_COLUMNS_SETTING_KEY,
                "default",
            ),
            "default",
        )
        with self.assertRaises(Exception):
            registry.normalize(
                ITEM_BROWSER_COLUMNS_SETTING_KEY,
                "unknown",
            )


class ItemBrowserColumnsPersistenceTest(unittest.TestCase):
    def setUp(self):
        self.ctx = _Ctx()
        self.feature = make_viewer_feature(self.ctx, _Session())
        self.feature._tab_id = ""
        self.feature._root_path = None
        self.feature._window = None

    def tearDown(self):
        self.feature.close()

    def test_current_copies_global_layout_into_new_project(self):
        global_layout = {
            "order": ["cost", "alpha"],
            "pinned": ["cost"],
        }
        self.ctx.ui.state[GLOBAL_COLUMNS_LAYOUT_STATE_KEY] = global_layout
        self.ctx.projects.values[ITEM_BROWSER_COLUMNS_SETTING_KEY] = "current"
        self.feature._project_id = "project_a"

        layout = self.feature._current_columns_layout()

        self.assertEqual(layout, global_layout)
        self.assertEqual(
            self.ctx.ui.state[
                "item_browser.item_viewer.columns:project_a"
            ],
            global_layout,
        )

    def test_default_resets_project_layout(self):
        self.ctx.ui.state[GLOBAL_COLUMNS_LAYOUT_STATE_KEY] = {
            "order": ["cost", "alpha"],
            "pinned": ["cost"],
        }
        self.ctx.projects.values[ITEM_BROWSER_COLUMNS_SETTING_KEY] = "default"
        self.feature._project_id = "project_b"

        layout = self.feature._current_columns_layout()

        self.assertEqual(layout, {"order": [], "pinned": []})
        self.assertEqual(
            self.ctx.ui.state[
                "item_browser.item_viewer.columns:project_b"
            ],
            {"order": [], "pinned": []},
        )

    def test_each_project_keeps_own_layout_and_global_updates(self):
        self.ctx.projects.values[ITEM_BROWSER_COLUMNS_SETTING_KEY] = "default"
        self.feature._project_id = "project_a"
        self.assertEqual(
            self.feature._current_columns_layout(),
            {"order": [], "pinned": []},
        )
        self.feature._on_columns_layout_changed(
            {"order": ["kind", "cost"], "pinned": ["kind"]}
        )
        self.assertEqual(
            self.ctx.ui.state[
                "item_browser.item_viewer.columns:project_a"
            ],
            {"order": ["kind", "cost"], "pinned": ["kind"]},
        )
        self.assertEqual(
            self.ctx.ui.state[GLOBAL_COLUMNS_LAYOUT_STATE_KEY],
            {"order": ["kind", "cost"], "pinned": ["kind"]},
        )

        self.feature._project_id = "project_b"
        self.assertEqual(
            self.feature._current_columns_layout(),
            {"order": [], "pinned": []},
        )
        self.feature._project_id = "project_a"
        self.assertEqual(
            self.feature._current_columns_layout(),
            {"order": ["kind", "cost"], "pinned": ["kind"]},
        )

    def test_project_change_applies_saved_layout_to_window(self):
        self.ctx.projects.values[ITEM_BROWSER_COLUMNS_SETTING_KEY] = "current"
        self.ctx.ui.state[GLOBAL_COLUMNS_LAYOUT_STATE_KEY] = {
            "order": ["zeta", "cost"],
            "pinned": [],
        }
        applied = []
        self.feature._window = SimpleNamespace(
            set_columns_layout=applied.append,
            set_refresh_pending=lambda *_args: None,
        )
        self.feature._on_project_changed(
            SimpleNamespace(project_id="project_a")
        )
        self.assertEqual(
            applied,
            [{"order": ["zeta", "cost"], "pinned": []}],
        )
        self.feature._window = None

    def test_project_setting_change_resets_active_project_layout(self):
        self.ctx.projects.values[ITEM_BROWSER_COLUMNS_SETTING_KEY] = "current"
        self.ctx.ui.state[GLOBAL_COLUMNS_LAYOUT_STATE_KEY] = {
            "order": ["cost", "alpha"],
            "pinned": [],
        }
        self.feature._project_id = "project_a"
        self.feature._current_columns_layout()
        applied = []
        self.feature._window = SimpleNamespace(
            set_columns_layout=applied.append,
        )
        self.ctx.projects.values[ITEM_BROWSER_COLUMNS_SETTING_KEY] = "default"
        self.feature._on_project_settings_changed(
            {ITEM_BROWSER_COLUMNS_SETTING_KEY: "default"}
        )
        _app.processEvents()
        self.assertEqual(applied[-1], {"order": [], "pinned": []})
        self.assertEqual(
            self.ctx.ui.state[
                "item_browser.item_viewer.columns:project_a"
            ],
            {"order": [], "pinned": []},
        )
        self.feature._window = None


class ItemViewerColumnLayoutUiTest(unittest.TestCase):
    def test_external_layout_applied_and_changes_reported(self):
        events = []
        window = ItemViewerWindow(
            on_columns_layout_changed=events.append,
        )
        self.addCleanup(window.close)
        window.set_catalog(_catalog(), {})
        window.set_columns_layout(
            {
                "order": ["cost", "alpha", "kind", "zeta"],
                "pinned": ["cost"],
            }
        )
        window.table_view_btn.click()
        _app.processEvents()
        model = window.table_model
        headers = [
            model.headerData(column, Qt.Horizontal)
            for column in range(model.columnCount())
        ]
        self.assertEqual(
            headers,
            ["Имя секции", "cost", "alpha", "kind", "zeta"],
        )
        self.assertTrue(model.is_pinned("cost"))
        self.assertEqual(model.column_index_of("cost"), 1)

        window._enter_column_order_mode(0)
        controls = window.column_order_panels["kind"]
        controls["left"].click()
        self.assertTrue(events)
        self.assertEqual(
            events[-1],
            {
                "order": ["cost", "kind", "alpha", "zeta"],
                "pinned": ["cost"],
                "auto_empty": False,
            },
        )

        window.set_columns_layout({"order": [], "pinned": []})
        self.assertEqual(
            [
                model.headerData(column, Qt.Horizontal)
                for column in range(model.columnCount())
            ],
            ["Имя секции", "alpha", "cost", "kind", "zeta"],
        )
        self.assertFalse(model.is_pinned("cost"))
        self.assertTrue(model.is_pinned(""))


if __name__ == "__main__":
    unittest.main()

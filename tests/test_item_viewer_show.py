# -*- coding: utf-8 -*-
"""Сборка каталога и создание окна просмотра предметов."""

import unittest
from pathlib import Path
from types import SimpleNamespace
import time

from tests.support import SRC  # noqa: F401
from tests.item_domain_support import make_viewer_feature

from tests.qt_support import qapp
from sdk.features.items import ItemCatalog, ItemEntry, ItemField, ItemSection
from sdk.features.projects import ProjectChanged
from modules.item_browser.item_viewer import ItemViewerFeature

from sdk.contracts.events import Events
from ui.bus import EventBus

_app = qapp()


class _Sub:
    def unsubscribe(self):
        pass


class _Events:
    def __init__(self):
        self.handlers = {}

    def subscribe(self, event, handler, priority=0):
        self.handlers[event] = handler
        return _Sub()

    def publish(self, event, payload=None):
        handler = self.handlers.get(event)
        if handler is not None:
            handler(payload)


class _Ui:
    def __init__(self):
        self.ensured = []
        self.ensured_sections = []
        self.prebuild_ensures = []
        self.prebuild_waits = []
        self.retained = []
        self.released = []
        self.window = None
        self.status = []
        self.logs = []
        self.errors = []
        self.active = True
        self.document = None
        self.overlay = None
        self.generation = 0
        self._last_overlay = object()
        self.assemble_calls = []
        self.assemble_result = ("[item]\nkind = i_food\n", (None, None))
        self.assemble_by_overlay = None
        self.catalog_texts = []

    def ensure_prebuild(self, forest, config_dir, overlay=None):
        self.prebuild_ensures.append((forest, config_dir, overlay))
        return False

    def wait_prebuild(self, log=None, timeout=None):
        self.prebuild_waits.append((log, timeout))
        return None

    def item_catalog_root(self, forest):
        return Path("system.ltx")

    def relative_path(self, forest, root):
        return "system.ltx"

    def assemble_resolved(self, root, forest, config_dir, log=None,
                          overlay=None, include_sections=False):
        self.assemble_calls.append((Path(root), overlay, bool(include_sections)))
        if self.assemble_by_overlay is not None:
            key = getattr(overlay, "revision_token", "")
            if key in self.assemble_by_overlay:
                return self.assemble_by_overlay[key]
        return self.assemble_result

    def build_item_catalog(self, forest, log=None, resolved_text=None,
                           reuse_snapshot_cache=False, overlay=None):
        self.catalog_texts.append(resolved_text)
        return ItemCatalog(
            source_path=Path("system.ltx"),
            items=(
                ItemEntry(
                    section="item",
                    fields=(ItemField("kind", "i_food", 2),),
                    line_number=1,
                ),
            ),
            sections=(ItemSection(name="item", fields=("kind",)),),
        )

    def load_item_icons(self, catalog, log=None, progress=None):
        return ()

    def resolved_draft(self, tab_id):
        return self.document

    def resolved_document_title(self, tab_id):
        return ""

    def has_resolved_document(self, tab_id):
        return self.document is not None

    def open_resolved_document(self, tab_id, line_number=None):
        return True

    def update_resolved_draft(
        self,
        tab_id,
        root_path,
        title,
        original_text,
        current_text,
        line_sources=(),
        line_edit=None,
        sections=(),
    ):
        self.ensured.append((tab_id, Path(root_path), current_text))
        self.ensured_sections.append(tuple(sections or ()))
        return True

    def retain_resolved_document(self, tab_id):
        self.retained.append(tab_id)
        return True

    def release_resolved_document(self, tab_id):
        self.released.append(tab_id)
        return True

    def item_entry(self, tab_id, section):
        return None

    def build_item_entry(self, forest, text, section, log=None, overlay=None):
        return None

    def build_item_entry_from_block(
        self,
        forest,
        block_text,
        section,
        offset=0,
        log=None,
        overlay=None,
    ):
        return None

    def color_definitions(self, forest, overlay=None, config_dir=None):
        return {}

    def open_tab(self, spec, widget):
        pass

    def open_window(self, spec, window):
        self.window = window
        if getattr(spec, "kind", "") == "dialog" and hasattr(window, "exec_"):
            return bool(window.exec_())
        return True

    def close_module_window(self, key):
        pass

    def theme_color(self, name, fallback=None):
        return fallback

    def set_status(self, *args, **kwargs):
        self.status.append(args)

    def log(self, message):
        self.logs.append(str(message))

    def show_error(self, message):
        self.errors.append(str(message))

    def is_project_active(self):
        return self.active

    def project_overlay(self):
        if self.overlay is not self._last_overlay:
            self._last_overlay = self.overlay
            self.generation += 1
        return self.overlay

    def workspace_generation(self):
        return self.generation

    def register_action_handler(self, action, handler, priority=0):
        return _Sub()


class _Tasks:
    def run(self, work, on_done, on_log=None, **kwargs):
        def log(message):
            if on_log is not None:
                on_log(message)

        result = work(log)
        on_done(result, None)

    def progress(self, done=None, total=None, message=None):
        return True

    def operation_active(self, operation_key):
        return False


class _Session:
    has_tree = True
    forest = object()
    config_dir = None


class _CountingTasks(_Tasks):
    def __init__(self):
        self.calls = []

    def run(self, work, on_done, on_log=None, **kwargs):
        self.calls.append(kwargs)
        return super().run(
            work,
            on_done,
            on_log=on_log,
            **kwargs,
        )


class _WaitingTasks:
    def __init__(self, active=()):
        self.active = set(active)
        self.calls = []

    def run(self, work, on_done, on_log=None, **kwargs):
        self.calls.append((work, on_done, kwargs))
        return None

    def progress(self, done=None, total=None, message=None):
        return True

    def operation_active(self, operation_key):
        return operation_key in self.active


class _Ctx:
    def __init__(self):
        self.ui = _Ui()
        self.tasks = _Tasks()
        self.events = _Events()
        self.services = self.ui
        self.documents = self.ui
        self.items = self.ui
        self.projects = self.ui
        self.paths = SimpleNamespace(
            key=lambda value: str(Path(value)).lower(),
        )


class ItemViewerShowTest(unittest.TestCase):
    def test_show_waits_for_vfs_rebuild(self):
        ctx = _Ctx()
        ctx.tasks = _WaitingTasks(("vfs.rebuild",))
        session = _Session()
        session.has_tree = False
        session.forest = None
        feature = make_viewer_feature(ctx, session)
        try:
            feature.show()

            self.assertEqual(ctx.ui.errors, [])
            self.assertEqual(len(ctx.tasks.calls), 1)
            kwargs = ctx.tasks.calls[0][2]
            depends_on = kwargs.get("depends_on")
            if callable(depends_on):
                depends_on = depends_on()
            self.assertEqual(
                depends_on,
                ("vfs.rebuild",),
            )
            self.assertEqual(
                kwargs.get("operation_key"),
                "items.catalog",
            )
        finally:
            feature.close()

    def test_catalog_work_waits_for_prebuild_without_starting_it(self):
        ctx = _Ctx()
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()

            self.assertEqual(ctx.ui.prebuild_ensures, [])
            self.assertEqual(len(ctx.ui.prebuild_waits), 1)
            self.assertEqual(ctx.ui.prebuild_waits[0][1], 300)
            logs = "\n".join(ctx.ui.logs)
            self.assertNotIn("Предметы: prebuild ensure", logs)
            self.assertIn("Предметы: prebuild wait", logs)
            self.assertIn("Предметы: catalog work", logs)
        finally:
            feature.close()

    def test_depends_on_active_prebuild(self):
        ctx = _Ctx()
        ctx.tasks = _WaitingTasks(("vfs.prebuild",))
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()

            depends_on = ctx.tasks.calls[0][2].get("depends_on")
            if callable(depends_on):
                depends_on = depends_on()
            self.assertEqual(depends_on, ("vfs.prebuild",))
        finally:
            feature.close()

    def test_show_waits_for_rebuild_even_with_old_tree(self):
        ctx = _Ctx()
        ctx.tasks = _WaitingTasks(("vfs.rebuild",))
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()

            self.assertEqual(ctx.ui.errors, [])
            self.assertEqual(len(ctx.tasks.calls), 1)
            depends_on = ctx.tasks.calls[0][2].get("depends_on")
            if callable(depends_on):
                depends_on = depends_on()
            self.assertEqual(
                depends_on,
                ("vfs.rebuild",),
            )
        finally:
            feature.close()

    def test_show_keeps_waiting_status_while_vfs_rebuild_runs(self):
        ctx = _Ctx()
        ctx.tasks = _WaitingTasks(("vfs.rebuild",))
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()

            self.assertEqual(
                ctx.ui.status,
                [("Предметы: ожидание сборки VFS…",)],
            )
            self.assertFalse(
                any("сборка каталога" in str(item) for item in ctx.ui.status)
            )
        finally:
            feature.close()

    def test_show_sets_catalog_status_without_vfs_wait(self):
        ctx = _Ctx()
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()

            self.assertTrue(
                any("сборка каталога" in str(item) for item in ctx.ui.status)
            )
            self.assertEqual(ctx.ui.errors, [])
            self.assertIsNotNone(feature._window)
            self.assertEqual(feature._window.card.section(), "item")
        finally:
            feature.close()

    def test_show_does_not_duplicate_active_catalog(self):
        ctx = _Ctx()
        ctx.tasks = _WaitingTasks(("items.catalog",))
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()

            self.assertEqual(ctx.tasks.calls, [])
            self.assertTrue(
                any("уже выполняется" in message for message in ctx.ui.logs)
            )
        finally:
            feature.close()

    def test_refresh_theme_updates_window_and_cards(self):
        ctx = _Ctx()
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()
            calls = []
            feature._window.refresh_theme = lambda: calls.append("window")

            class _Card:
                def refresh_theme(self):
                    calls.append("card")

            feature._cards["card"] = ("tab", "section", _Card())
            feature.refresh_theme()
            self.assertEqual(calls, ["window", "card"])
        finally:
            feature.close()

    def test_catalog_build_uses_live_resolved_draft_without_resolving(self):
        ctx = _Ctx()
        ctx.ui.document = SimpleNamespace(
            text="[item]\nkind = i_med\n",
            saved_text="[item]\nkind = i_food\n",
            original_text="[item]\nkind = i_food\n",
            line_sources=(None, None),
            sections=(),
        )
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()

            self.assertEqual(ctx.ui.assemble_calls, [])
            self.assertEqual(
                ctx.ui.catalog_texts,
                ["[item]\nkind = i_med\n"],
            )
        finally:
            feature.close()

    def test_show_builds_catalog_and_creates_window(self):
        ctx = _Ctx()
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()

            self.assertIsNotNone(feature._window)
            self.assertIs(ctx.ui.window, feature._window)
            self.assertEqual(feature._tab_id, "base.resolved:system.ltx")
            self.assertIn(feature._tab_id, ctx.ui.retained)
            self.assertEqual(
                ctx.ui.ensured[0][0],
                "base.resolved:system.ltx",
            )
            self.assertEqual(
                ctx.ui.ensured[0][2],
                "[item]\nkind = i_food\n",
            )
            self.assertEqual(
                ctx.ui.window.card.section(),
                "item",
            )
        finally:
            feature.close()

    def test_item_browser_uses_common_resolved_service_and_tab_factory(self):
        import modules.base.ltx_open as ltx_open
        import modules.base.xml_open as xml_open
        import modules.item_browser.session as item_session
        from sdk.features.documents import make_tab_id

        for module, name in (
            (ltx_open, "resolved_tab_id"),
            (ltx_open, "raw_tab_id"),
            (xml_open, "xml_resolved_tab_id"),
            (item_session, "resolved_tab_id"),
        ):
            self.assertFalse(hasattr(module, name), name)

        ctx = _Ctx()
        feature = make_viewer_feature(ctx, _Session())
        try:
            self.assertFalse(
                hasattr(ctx.ui, "ensure_resolved_document")
            )
            feature.show()
            self.assertEqual(
                feature._tab_id,
                make_tab_id("resolved", "system.ltx"),
            )
            self.assertEqual(
                ctx.ui.ensured,
                [
                    (
                        make_tab_id("resolved", "system.ltx"),
                        Path("system.ltx"),
                        "[item]\nkind = i_food\n",
                    )
                ],
            )
        finally:
            feature.close()


class ItemViewerReopenTest(unittest.TestCase):
    def _feature(self):
        ctx = _Ctx()
        ctx.tasks = _CountingTasks()
        ctx.events = _Events()
        return ctx, make_viewer_feature(ctx, _Session())

    def test_reopen_shows_existing_window_without_rebuild(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            window = feature._window
            self.assertEqual(len(ctx.tasks.calls), 1)

            window.hide()
            feature.show()

            self.assertEqual(len(ctx.tasks.calls), 1)
            self.assertIs(feature._window, window)
            self.assertIs(ctx.ui.window, window)
        finally:
            feature.close()

    def test_invalidation_marks_refresh_and_reopen_rebuilds(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            window = feature._window
            window.show()

            ctx.events.publish(Events.TREE_READY, None)

            self.assertTrue(feature._catalog_stale)
            self.assertEqual(window.refresh_btn.text(), "Обновить*")
            self.assertEqual(len(ctx.tasks.calls), 1)

            # Пока окно видно, повторный вызов только поднимает его.
            feature.show()
            self.assertEqual(len(ctx.tasks.calls), 1)

            window.hide()
            feature.show()

            self.assertEqual(len(ctx.tasks.calls), 2)
            self.assertFalse(feature._catalog_stale)
            self.assertEqual(window.refresh_btn.text(), "Обновить")
        finally:
            feature.close()

    def test_refresh_button_forces_rebuild(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            window = feature._window
            window.show()
            ctx.events.publish(Events.TREE_READY, None)

            window.refresh_btn.click()

            self.assertEqual(len(ctx.tasks.calls), 2)
            self.assertFalse(feature._catalog_stale)
            self.assertEqual(window.refresh_btn.text(), "Обновить")
        finally:
            feature.close()

    def test_close_during_refresh_keeps_window_hidden(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            window = feature._window
            window.show()

            ctx.tasks = _WaitingTasks()
            window.refresh_btn.click()
            self.assertEqual(len(ctx.tasks.calls), 1)

            window.close()
            self.assertFalse(window.isVisible())

            work, on_done, _kwargs = ctx.tasks.calls[0]
            result = work(lambda _message: None)
            on_done(result, None)

            self.assertFalse(window.isVisible())
            self.assertFalse(feature._show_on_done)
        finally:
            feature.close()

    def test_project_saved_ltx_marks_stale_but_binary_does_not(self):
        ctx, feature = self._feature()
        try:
            feature.show()

            ctx.events.publish(
                Events.PROJECT_SAVED,
                SimpleNamespace(path=Path("textures/item.dds")),
            )
            self.assertFalse(feature._catalog_stale)

            ctx.events.publish(
                Events.PROJECT_SAVED,
                SimpleNamespace(path=Path("system.ltx")),
            )
            self.assertTrue(feature._catalog_stale)
            self.assertEqual(
                feature._window.refresh_btn.text(),
                "Обновить*",
            )
        finally:
            feature.close()

    def test_partial_document_change_does_not_mark_catalog_stale(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            feature._window.show()

            ctx.events.publish(
                Events.RESOLVED_DOCUMENT_CHANGED,
                SimpleNamespace(
                    tab_id=feature._tab_id,
                    revision=1,
                    sections=("0kp2",),
                    full=False,
                    focus_line=0,
                ),
            )

            self.assertFalse(feature._catalog_stale)
            self.assertEqual(feature._pending_sections, {"0kp2"})
        finally:
            feature.close()

    def test_partial_resolved_save_updates_section_without_full_rebuild(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            saved = SimpleNamespace(
                kind="resolved",
                key=feature._tab_id,
                path=Path("system.ltx"),
                revision=2,
                size=1,
                sections=("0kp2",),
                full=False,
            )
            ctx.events.publish(Events.PROJECT_SAVED, saved)

            self.assertFalse(feature._catalog_stale)
            self.assertEqual(feature._pending_sections, {"0kp2"})
        finally:
            feature.close()

    def test_own_xml_save_does_not_mark_catalog_stale(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            own_path = Path("text/rus/ru.xml")
            feature._own_text_paths[
                feature._path_key(own_path)
            ] = time.monotonic()

            ctx.events.publish(
                Events.PROJECT_SAVED,
                SimpleNamespace(path=own_path),
            )
            self.assertFalse(feature._catalog_stale)

            # Чужой XML меняет отображаемый текст: каталог устарел.
            ctx.events.publish(
                Events.PROJECT_SAVED,
                SimpleNamespace(path=Path("text/rus/other.xml")),
            )
            self.assertTrue(feature._catalog_stale)
        finally:
            feature.close()


class ProjectSwitchRebindTest(unittest.TestCase):
    def _feature(self):
        ctx = _Ctx()
        ctx.events = _Events()
        return ctx, make_viewer_feature(ctx, _Session())

    def test_project_created_after_show_rebinds_root_document(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            ctx.ui.ensured.clear()
            ctx.ui.retained.clear()

            ctx.events.publish(
                Events.PROJECT_CHANGED,
                ProjectChanged(active=True),
            )

            self.assertEqual(
                ctx.ui.ensured,
                [
                    (
                        "base.resolved:system.ltx",
                        Path("system.ltx"),
                        "[item]\nkind = i_food\n",
                    )
                ],
            )
            self.assertIn(feature._tab_id, ctx.ui.retained)
            self.assertIn(feature._tab_id, feature._retained)
        finally:
            feature.close()

    def test_project_closed_does_not_rebind_documents(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            ctx.ui.ensured.clear()
            ctx.ui.active = False

            ctx.events.publish(
                Events.PROJECT_CHANGED,
                ProjectChanged(active=False),
            )

            self.assertEqual(ctx.ui.ensured, [])
        finally:
            feature.close()

    def test_rebind_runs_after_platform_released_documents(self):
        # Порядок важен: платформа сначала сбрасывает живые документы,
        # и только затем модуль возвращает корень каталога.
        bus = EventBus()
        ctx = _Ctx()
        ctx.events = bus

        def platform_changed(_project):
            ctx.ui.document = None

        bus.subscribe(Events.PROJECT_CHANGED, platform_changed)
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()
            ctx.ui.ensured.clear()
            ctx.ui.retained.clear()
            ctx.ui.document = object()

            bus.publish(
                Events.PROJECT_CHANGED,
                ProjectChanged(active=True),
            )

            self.assertEqual(len(ctx.ui.ensured), 1)
            self.assertEqual(
                ctx.ui.ensured[0][0],
                "base.resolved:system.ltx",
            )
            self.assertIn(feature._tab_id, ctx.ui.retained)
        finally:
            feature.close()

    def test_project_change_re_resolves_root_text(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            self.assertEqual(len(ctx.ui.assemble_calls), 1)
            old_text = "[item]\nkind = i_food\n"
            ctx.ui.assemble_result = (
                "[item]\nkind = i_med\ncost = 25\n",
                (None, None, None),
            )
            ctx.ui.ensured.clear()
            ctx.ui.retained.clear()

            ctx.events.publish(
                Events.PROJECT_CHANGED,
                ProjectChanged(active=True, project_id="project-2"),
            )

            self.assertEqual(len(ctx.ui.assemble_calls), 2)
            self.assertEqual(
                ctx.ui.ensured,
                [
                    (
                        "base.resolved:system.ltx",
                        Path("system.ltx"),
                        "[item]\nkind = i_med\ncost = 25\n",
                    )
                ],
            )
            self.assertNotIn(
                old_text,
                [item[2] for item in ctx.ui.ensured],
            )
            self.assertFalse(hasattr(feature, "_root_text"))
            self.assertFalse(hasattr(feature, "_root_sources"))
        finally:
            feature.close()

    def test_project_change_discards_stale_resolution(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            ctx.tasks = _WaitingTasks()
            ctx.ui.ensured.clear()
            ctx.ui.retained.clear()
            old_overlay = SimpleNamespace(revision_token="old")
            new_overlay = SimpleNamespace(revision_token="new")
            ctx.ui.assemble_by_overlay = {
                "old": ("[item]\nkind = i_old\n", (None, None)),
                "new": ("[item]\nkind = i_new\n", (None, None)),
            }

            ctx.ui.overlay = old_overlay
            ctx.events.publish(
                Events.PROJECT_CHANGED,
                ProjectChanged(active=True, project_id="project-old"),
            )
            self.assertEqual(len(ctx.tasks.calls), 1)
            old_work, old_done, old_kwargs = ctx.tasks.calls[0]

            ctx.ui.overlay = new_overlay
            ctx.events.publish(
                Events.PROJECT_CHANGED,
                ProjectChanged(active=True, project_id="project-new"),
            )
            self.assertEqual(len(ctx.tasks.calls), 2)
            new_work, new_done, new_kwargs = ctx.tasks.calls[1]
            self.assertNotEqual(
                old_kwargs["operation_key"],
                new_kwargs["operation_key"],
            )

            old_result = old_work(lambda _message: None)
            old_done(old_result, None)
            self.assertEqual(ctx.ui.ensured, [])

            new_result = new_work(lambda _message: None)
            new_done(new_result, None)
            self.assertEqual(
                ctx.ui.ensured,
                [
                    (
                        "base.resolved:system.ltx",
                        Path("system.ltx"),
                        "[item]\nkind = i_new\n",
                    )
                ],
            )
        finally:
            feature.close()

    def test_project_change_does_not_replace_existing_document(self):
        ctx, feature = self._feature()
        try:
            feature.show()
            ctx.tasks = _WaitingTasks()
            ctx.ui.ensured.clear()
            ctx.ui.retained.clear()

            ctx.events.publish(
                Events.PROJECT_CHANGED,
                ProjectChanged(active=True, project_id="project-2"),
            )
            self.assertEqual(len(ctx.tasks.calls), 1)
            work, done, _kwargs = ctx.tasks.calls[0]

            result = work(lambda _message: None)
            # Пока шёл резолв, платформа/base уже восстановили документ.
            ctx.ui.document = object()
            done(result, None)

            self.assertEqual(ctx.ui.ensured, [])
            self.assertEqual(
                ctx.ui.retained,
                ["base.resolved:system.ltx"],
            )
        finally:
            feature.close()

    def test_project_change_discards_inflight_catalog_build(self):
        ctx = _Ctx()
        ctx.events = _Events()
        ctx.tasks = _WaitingTasks()
        ctx.ui.overlay = SimpleNamespace(revision_token="old")
        ctx.ui.assemble_by_overlay = {
            "old": ("[item]\nkind = i_old\n", (None, None)),
            "new": ("[item]\nkind = i_new\n", (None, None)),
        }
        feature = make_viewer_feature(ctx, _Session())
        try:
            feature.show()
            self.assertEqual(len(ctx.tasks.calls), 1)
            old_work, old_done, _kwargs = ctx.tasks.calls[0]

            ctx.ui.overlay = SimpleNamespace(revision_token="new")
            ctx.events.publish(
                Events.PROJECT_CHANGED,
                ProjectChanged(active=True, project_id="project-new"),
            )
            self.assertIsNone(feature._window)
            self.assertEqual(ctx.ui.ensured, [])

            old_result = old_work(lambda _message: None)
            old_done(old_result, None)
            self.assertIsNone(feature._window)
            self.assertEqual(ctx.ui.ensured, [])
            self.assertEqual(len(ctx.tasks.calls), 2)

            new_work, new_done, _kwargs = ctx.tasks.calls[1]
            new_result = new_work(lambda _message: None)
            new_done(new_result, None)
            self.assertIsNotNone(feature._window)
            self.assertEqual(
                ctx.ui.ensured,
                [
                    (
                        "base.resolved:system.ltx",
                        Path("system.ltx"),
                        "[item]\nkind = i_new\n",
                    )
                ],
            )
        finally:
            feature.close()


if __name__ == "__main__":
    unittest.main()

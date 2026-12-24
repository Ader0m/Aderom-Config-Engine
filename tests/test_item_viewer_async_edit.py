# -*- coding: utf-8 -*-
"""Асинхронная очередь правок полей карточки предмета."""

import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401
from tests.item_domain_support import make_viewer_feature

from tests.qt_support import qapp
from sdk.features.items import ItemEntry, ItemField
from sdk.features.documents import ResolvedDraftInfo, ResolvedFieldEdit
from ui.bus import EventBus
from modules.item_browser.item_viewer import ItemCardView, ItemViewerFeature

_app = qapp()


class _Ui:
    """Только UI-API: документы проекта живут в отдельном адаптере."""

    def __init__(self):
        self.errors = []
        self.logs = []
        self.statuses = []
        self.busy = []

    def is_project_active(self):
        return True

    def item_entry(self, tab_id, section):
        raise AssertionError("синхронная сборка не должна вызываться")

    def show_error(self, message):
        self.errors.append(str(message))

    def log(self, message):
        self.logs.append(str(message))

    def set_status(self, message, timeout=0):
        self.statuses.append(str(message))

    def set_editor_tab_busy(self, tab_id, busy):
        self.busy.append((str(tab_id), bool(busy)))

    def project_overlay(self):
        return None

    def register_action_handler(self, action, handler, priority=0):
        return SimpleNamespace(unsubscribe=lambda: None)


class _Documents:
    """DocumentApi: правки resolved-документа и их асинхронная очередь."""

    def __init__(self):
        self.text = "[item]\nkind = i_food\n"
        self.calls = []
        self.pending = []
        self.started = []
        self.batch_started = []

    def has_resolved_document(self, tab_id):
        return True

    def resolved_document_title(self, tab_id):
        return ""

    def resolved_draft(self, tab_id):
        return ResolvedDraftInfo(
            text=self.text,
            saved_text="",
            original_text="",
            line_sources=(None, None),
        )

    def apply_resolved_field_edit(self, tab_id, section, key, value):
        self.calls.append((section, key, value))
        self.text = "[item]\n%s = %s\n" % (key, value)
        return True

    def rename_resolved_field(
        self,
        tab_id,
        section,
        old_key,
        new_key,
        value,
    ):
        self.calls.append((section, new_key, value))
        self.text = "[item]\n%s = %s\n" % (new_key, value)
        return True

    def apply_resolved_field_edit_async(
        self,
        tab_id,
        section,
        key,
        value,
        on_done=None,
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        self.started.append(("field", section, key, value))
        self.pending.append((section, key, value, on_done))
        return True

    def apply_resolved_line_edit_async(
        self,
        tab_id,
        action,
        line_number,
        text="",
        section="",
        on_done=None,
    ):
        self.started.append(("line", section, line_number, text))
        if on_done is not None:
            on_done(True, None)
        return True

    def rename_resolved_field_async(
        self,
        tab_id,
        section,
        old_key,
        new_key,
        value,
        on_done=None,
        *,
        inheritance_mode=None,
        blocking_value="",
    ):
        self.started.append(("rename", section, new_key, value))
        self.pending.append((section, new_key, value, on_done))
        return True

    def apply_resolved_edits_async(
        self,
        tab_id,
        edits,
        *,
        on_done=None,
        on_progress=None,
        owner=None,
    ):
        edits = tuple(edits)
        self.batch_started.append((tab_id, edits))
        if on_done is not None:
            on_done(True, None)
        return object()

    def complete_next(self, ok=True):
        section, key, value, on_done = self.pending.pop(0)
        if ok:
            self.text = "[item]\n%s = %s\n" % (key, value)
        if on_done is not None:
            on_done(ok, None if ok else "ошибка")


class _Services:
    def build_item_entry(
        self,
        forest,
        text,
        section,
        log=None,
        overlay=None,
    ):
        value = ""
        for line in str(text).split("\n"):
            if "=" in line:
                value = line.split("=", 1)[1].strip()
                break
        return ItemEntry(
            section=section,
            fields=(ItemField("kind", value, 2),),
        )

    def build_item_entry_from_block(
        self,
        forest,
        block_text,
        section,
        offset=0,
        log=None,
        overlay=None,
    ):
        return self.build_item_entry(
            forest,
            block_text,
            section,
            log=log,
            overlay=overlay,
        )

    def item_entry(self, tab_id, section):
        raise AssertionError("синхронная сборка не должна вызываться")


class _Tasks:
    """Запоминает фоновые задачи, чтобы тест сам их выполнил."""

    def __init__(self):
        self.jobs = []

    def run(self, work, on_done=None, on_log=None, **kwargs):
        self.jobs.append((work, on_done))
        return None

    def operation_active(self, operation_key):
        return False

    def flush(self):
        jobs, self.jobs = self.jobs, []
        for work, on_done in jobs:
            try:
                result = work(lambda _message: None)
            except Exception as exc:  # pragma: no cover - защита теста
                if on_done is not None:
                    on_done(None, exc)
                continue
            if on_done is not None:
                on_done(result, None)


class _Ctx:
    def __init__(self, ui, documents, tasks):
        self.ui = ui
        self.tasks = tasks
        self.services = _Services()
        self.events = EventBus()
        self.documents = documents
        self.items = self.services
        self.projects = ui
        self.paths = SimpleNamespace(
            key=lambda value: str(Path(value)).lower(),
        )


class _Session:
    forest = object()


class _FakeCard:
    def __init__(self, section):
        self._section = section
        self.entries = []

    def section(self):
        return self._section

    def refresh(self, entry=None):
        self.entries.append(entry)


class AsyncFieldQueueTest(unittest.TestCase):
    def setUp(self):
        self.ui = _Ui()
        self.documents = _Documents()
        self.tasks = _Tasks()
        self.feature = make_viewer_feature(
            _Ctx(self.ui, self.documents, self.tasks),
            _Session(),
        )
        self.feature._tab_id = "tab"
        self.feature._root_path = Path("system.ltx")
        self.card = _FakeCard("item")
        self.feature._cards["card-tab"] = ("tab", "item", self.card)

    def tearDown(self):
        self.feature.close()

    def test_field_edit_is_queued_before_background_build(self):
        self.assertTrue(
            self.feature._apply_field("tab", "item", "kind", "i_med")
        )

        self.assertEqual(
            self.documents.started,
            [("field", "item", "kind", "i_med")],
        )
        self.assertEqual(self.documents.calls, [])
        # Проекция ещё считается в фоне — карточка не обновляется
        # синхронно в UI-потоке.
        self.assertEqual(self.card.entries, [])
        self.assertEqual(self.tasks.jobs, [])

        self.documents.complete_next(True)

        self.assertEqual(len(self.tasks.jobs), 1)
        self.tasks.flush()

        self.assertEqual(len(self.card.entries), 1)
        self.assertEqual(self.card.entries[0].field("kind"), "i_med")

    def test_known_field_line_still_uses_canonical_semantic_field_edits(self):
        self.feature._entry_by_section["item"] = ItemEntry(
            section="item",
            fields=(ItemField("kind", "i_food", 2),),
        )

        self.assertTrue(
            self.feature._apply_field("tab", "item", "kind", "i_med")
        )
        self.assertTrue(
            self.feature._rename_field(
                "tab",
                "item",
                "kind",
                "item_kind",
                "i_heavy",
            )
        )

        # Известный номер строки не превращает правку поля в сырую
        # line-edit: модуль идёт через семантические входы платформы.
        self.assertEqual(
            self.documents.started,
            [
                ("field", "item", "kind", "i_med"),
                ("rename", "item", "item_kind", "i_heavy"),
            ],
        )
        self.assertFalse(
            [call for call in self.documents.started if call[0] == "line"]
        )

    def test_delete_field_uses_batch_resolved_edits_async(self):
        self.assertTrue(
            self.feature._delete_field("tab", "item", "cost")
        )
        self.assertEqual(
            self.documents.batch_started,
            [
                (
                    "tab",
                    (
                        ResolvedFieldEdit(
                            "item",
                            "cost",
                            "delete",
                            "",
                        ),
                    ),
                ),
            ],
        )
        self.assertEqual(self.documents.started, [])

    def test_module_has_no_local_field_queue_and_delegates_platform(self):
        self.assertFalse(hasattr(self.feature, "_field_jobs"))
        self.assertTrue(
            self.feature._apply_field("tab", "item", "kind", "i_med")
        )
        self.assertTrue(
            self.feature._apply_field("tab", "item", "kind", "i_food")
        )

        # Модуль не держит очередь и не сериализует правки сам:
        # обе транзакции переданы платформенному ctx.documents.
        self.assertEqual(
            self.documents.started,
            [
                ("field", "item", "kind", "i_med"),
                ("field", "item", "kind", "i_food"),
            ],
        )

    def test_failed_edit_reports_error_and_refreshes(self):
        def fail_async(
            tab_id,
            section,
            key,
            value,
            on_done=None,
        ):
            if on_done is not None:
                on_done(False, "ошибка")
            return True

        self.documents.apply_resolved_field_edit_async = fail_async

        self.assertTrue(
            self.feature._apply_field("tab", "item", "kind", "i_med")
        )

        self.assertTrue(self.ui.errors)
        self.assertEqual(len(self.tasks.jobs), 1)
        self.tasks.flush()
        self.assertEqual(len(self.card.entries), 1)


class AsyncQueueBackendTest(unittest.TestCase):
    def setUp(self):
        self.ui = _Ui()
        self.documents = _Documents()
        self.tasks = _Tasks()
        self.feature = make_viewer_feature(
            _Ctx(self.ui, self.documents, self.tasks),
            _Session(),
        )
        self.feature._tab_id = "tab"
        self.feature._root_path = Path("system.ltx")
        self.card = _FakeCard("item")
        self.feature._cards["card-tab"] = ("tab", "item", self.card)

    def tearDown(self):
        self.feature.close()

    def test_field_edit_does_not_block_on_platform_save(self):
        self.assertTrue(
            self.feature._apply_field("tab", "item", "kind", "i_med")
        )

        self.assertEqual(
            self.documents.started,
            [("field", "item", "kind", "i_med")],
        )
        # Транзакция ещё выполняется в фоне: синхронного применения нет,
        # и пересборка карточки ещё не запускалась.
        self.assertEqual(self.documents.calls, [])
        self.assertEqual(self.tasks.jobs, [])

        self.documents.complete_next(True)

        self.assertEqual(len(self.tasks.jobs), 1)
        self.tasks.flush()
        self.assertEqual(len(self.card.entries), 1)

    def test_next_transaction_is_delegated_to_platform_queue(self):
        self.assertTrue(
            self.feature._apply_field("tab", "item", "kind", "i_med")
        )
        self.assertTrue(
            self.feature._apply_field("tab", "item", "cost", "10")
        )

        # Порядок и сериализацию обеспечивает платформенная очередь
        # ctx.documents; модуль лишь передаёт обе транзакции.
        self.assertEqual(
            [item[2] for item in self.documents.started],
            ["kind", "cost"],
        )
        self.assertEqual(len(self.documents.pending), 2)
        self.documents.complete_next(True)
        self.documents.complete_next(True)

    def test_failed_enqueue_does_not_fall_back_to_sync(self):
        def fail_enqueue(
            tab_id,
            section,
            key,
            value,
            on_done=None,
        ):
            return False

        self.documents.apply_resolved_field_edit_async = fail_enqueue

        self.assertFalse(
            self.feature._apply_field("tab", "item", "kind", "i_med")
        )

        self.assertEqual(self.documents.calls, [])
        self.assertTrue(self.ui.errors)
        self.assertEqual(len(self.tasks.jobs), 1)
        self.tasks.flush()
        self.assertEqual(len(self.card.entries), 1)


class DeferredCardRefreshTest(unittest.TestCase):
    def _entry(self, name="Старое имя"):
        from sdk.features.localization import LocalizationEntry

        return ItemEntry(
            section="item",
            fields=(ItemField("kind", "i_food", 2),),
            name_text=name,
            name_source=LocalizationEntry(
                "st_name",
                name,
                Path("text/rus/ru.xml"),
            ),
        )

    def test_card_does_not_rebuild_itself_after_queued_edit(self):
        entry = self._entry()
        calls = []

        def get_entry():
            calls.append(True)
            return entry

        def edit(*_args):
            return True

        card = ItemCardView(
            get_entry=get_entry,
            get_image=lambda section: None,
            can_edit=lambda: True,
            on_field_edit=edit,
            defer_field_refresh=True,
        )
        card.refresh()
        self.assertEqual(len(calls), 1)

        card.fields_table.item(0, 1).setText("i_med")

        # Карточку обновит владелец очереди готовой проекцией, а не
        # синхронный refresh прямо из обработчика ячейки.
        self.assertEqual(len(calls), 1)

    def test_refresh_waits_while_user_is_editing_name(self):
        card = ItemCardView(
            get_entry=lambda: self._entry(),
            get_image=lambda section: None,
            can_edit=lambda: True,
        )
        card.refresh()
        self.assertTrue(card.name_label.begin_editing())
        card.name_label.setText("Пользовательский ввод")

        card.refresh(self._entry("Новое имя"))

        self.assertEqual(card.name_label.text(), "Пользовательский ввод")

        card.name_label.end_editing()
        card._apply_pending_entry()

        self.assertEqual(card.name_label.text(), "Новое имя")


if __name__ == "__main__":
    unittest.main()

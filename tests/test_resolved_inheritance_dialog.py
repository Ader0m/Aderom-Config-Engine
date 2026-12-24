# -*- coding: utf-8 -*-
"""Generic-диалог подтверждения наследования resolved-полей."""

import unittest

from tests.support import SRC  # noqa: F401

from tests.qt_support import qapp
from sdk.features.documents import ResolvedImpactEntry
from ui.resolved_inheritance_dialog import ResolvedInheritanceDialog

_app = qapp()


def _entry(section, key, old_value, new_value):
    return ResolvedImpactEntry(
        section=section,
        key=key,
        action="set",
        old_value=old_value,
        new_value=new_value,
        kind="inherited",
        target=False,
        needs_decision=True,
    )


class ResolvedInheritanceDialogTest(unittest.TestCase):
    def _dialog(self):
        context = {
            "tab_id": "base.resolved:system.ltx",
            "mode": "ask",
            "targets": (
                {
                    "section": "base",
                    "key": "k",
                    "action": "set",
                    "value": "2",
                },
            ),
            "entries": (
                _entry("child", "k", "1", "2"),
                _entry("leaf", "k", "1", "2"),
            ),
        }
        dialog = ResolvedInheritanceDialog(
            context=context,
            theme_color=lambda name, fallback=None: (
                "#3592E4" if name == "accent" else fallback
            ),
        )
        self.addCleanup(dialog.close)
        return dialog

    def test_defaults_toggle_manual_preservation_and_decisions(self):
        dialog = self._dialog()
        self.assertEqual(len(dialog._rows), 2)
        values = dialog.values()
        self.assertEqual(values[0], ("child", "1", "2"))
        self.assertEqual(values[1], ("leaf", "1", "2"))
        self.assertEqual(
            dialog.decisions(),
            {("child", "k"): "2", ("leaf", "k"): "2"},
        )

        # Ручная правка сохраняется при переключении «не применять».
        child_edit = dialog._rows[0][2]
        child_edit.setText("7")
        child_edit.textEdited.emit("7")
        dialog.not_apply_btn.click()
        self.assertEqual(dialog._rows[0][2].text(), "7")
        self.assertEqual(dialog._rows[1][2].text(), "1")
        self.assertEqual(
            dialog.decisions(),
            {("child", "k"): "7", ("leaf", "k"): "1"},
        )

        # Снятие режима возвращает не-ручные поля к предложенному значению.
        dialog.not_apply_btn.click()
        self.assertEqual(dialog._rows[0][2].text(), "7")
        self.assertEqual(dialog._rows[1][2].text(), "2")
        self.assertEqual(
            dialog.decisions(),
            {("child", "k"): "7", ("leaf", "k"): "2"},
        )

    def test_header_shows_target_generically(self):
        dialog = self._dialog()
        text = dialog._header_text()
        self.assertIn("[base]", text)
        self.assertIn("k", text)
        self.assertIn("2", text)
        self.assertNotIn("предмет", text.lower())
        self.assertEqual(dialog.windowTitle(), "Изменение поля и наследники")

    def test_new_key_not_apply_maps_empty_to_absence_none(self):
        context = {
            "tab_id": "base.resolved:system.ltx",
            "mode": "ask",
            "targets": (
                {
                    "section": "base",
                    "key": "newkey",
                    "action": "set",
                    "value": "5",
                },
            ),
            "entries": (
                _entry("child", "newkey", None, "5"),
                _entry("leaf", "newkey", None, "5"),
            ),
        }
        dialog = ResolvedInheritanceDialog(
            context=context,
            theme_color=lambda name, fallback=None: fallback,
        )
        self.addCleanup(dialog.close)

        # По умолчанию предлагается новое значение ключа.
        self.assertEqual(
            dialog.decisions(),
            {("child", "newkey"): "5", ("leaf", "newkey"): "5"},
        )

        # «Не применять» для отсутствующего старого ключа = сохранить
        # отсутствие (None), а не записать пустое значение.
        dialog.not_apply_btn.click()
        self.assertEqual(
            [edit.text() for _s, _o, edit in dialog._rows],
            ["", ""],
        )
        self.assertEqual(
            dialog.decisions(),
            {("child", "newkey"): None, ("leaf", "newkey"): None},
        )

        # Ручное значение сохраняется и не превращается в None.
        child_edit = dialog._rows[0][2]
        child_edit.setText("0.0")
        child_edit.textEdited.emit("0.0")
        self.assertEqual(
            dialog.decisions(),
            {("child", "newkey"): "0.0", ("leaf", "newkey"): None},
        )

        dialog.not_apply_btn.click()
        self.assertEqual(
            dialog.decisions(),
            {("child", "newkey"): "0.0", ("leaf", "newkey"): "5"},
        )

    def test_existing_key_cleared_manually_stays_empty_string(self):
        context = {
            "targets": (
                {"section": "base", "key": "k", "action": "set", "value": "2"},
            ),
            "entries": (_entry("child", "k", "1", "2"),),
        }
        dialog = ResolvedInheritanceDialog(context=context)
        self.addCleanup(dialog.close)
        edit = dialog._rows[0][2]
        edit.setText("")
        edit.textEdited.emit("")
        self.assertEqual(dialog.decisions(), {("child", "k"): ""})


if __name__ == "__main__":
    unittest.main()

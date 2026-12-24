# -*- coding: utf-8 -*-
"""Платформенный generic-диалог подтверждения impact-правки поля.

Показывает целевую правку и затронутых наследников (секция, ключ, было,
станет). Значения наследников редактируются; «НЕ применять к наследникам»
возвращает нетронутые вручную поля к старым значениям. Диалог не знает
доменных понятий модулей: только плоский impact-контекст.
"""

from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)


def _style_action_button(button, color_token, theme_color):
    if not callable(theme_color):
        return
    color = str(theme_color(color_token, "") or "")
    if not color:
        return
    hover_token = "accent_hover" if color_token == "accent" else color_token
    hover = str(theme_color(hover_token, "") or color)
    text = str(theme_color("text_bright", "") or "")
    text_css = ("color: %s; " % text) if text else ""
    button.setStyleSheet(
        "QPushButton { background-color: %s; border: 1px solid %s; "
        "%spadding: 6px 14px; }"
        "QPushButton:hover { background-color: %s; border-color: %s; }"
        "QPushButton:checked { background-color: %s; border-color: %s; }"
        % (color, color, text_css, hover, hover, hover, hover)
    )


class ResolvedInheritanceDialog(QDialog):
    """Generic-подтверждение правки поля и значений наследников."""

    def __init__(self, parent=None, context=None, *, theme_color=None):
        super().__init__(parent)
        self._theme_color = theme_color or (
            lambda _name, fallback=None: fallback
        )
        self._context = dict(context or {})
        self._targets = tuple(self._context.get("targets") or ())
        self._entries = tuple(self._context.get("entries") or ())
        self._not_apply_mode = False
        self._rows = []
        self._row_meta = []
        self.setWindowTitle("Изменение поля и наследники")
        self.setModal(True)

        layout = QVBoxLayout(self)
        header = QLabel(self._header_text())
        header.setTextFormat(Qt.RichText)
        header.setWordWrap(True)
        layout.addWidget(header)

        hint = QLabel(
            "Ниже — значения, которые получат наследники. По умолчанию "
            "предложено новое значение; его можно поправить отдельно. "
            "«НЕ применять к наследникам» вернёт старые значения "
            "(ручные правки сохраняются)."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setAlignment(Qt.AlignTop)
        grid.addWidget(QLabel("Секция"), 0, 0)
        grid.addWidget(QLabel("Ключ"), 0, 1)
        grid.addWidget(QLabel("Было"), 0, 2)
        grid.addWidget(QLabel("Станет"), 0, 3)
        for row_index, entry in enumerate(self._entries, 1):
            section = str(entry.section)
            key = str(entry.key)
            old_value = (
                "" if entry.old_value is None else str(entry.old_value)
            )
            default_value = (
                "" if entry.new_value is None else str(entry.new_value)
            )
            name_label = QLabel("[%s]" % section)
            key_label = QLabel(key)
            old_label = QLabel(old_value)
            edit = QLineEdit(default_value)
            edit._manual = False
            edit._row_index = len(self._rows)
            edit.textEdited.connect(
                lambda _text, field=edit: setattr(field, "_manual", True)
            )
            grid.addWidget(name_label, row_index, 0)
            grid.addWidget(key_label, row_index, 1)
            grid.addWidget(old_label, row_index, 2)
            grid.addWidget(edit, row_index, 3)
            self._rows.append((section, old_value, edit))
            self._row_meta.append(
                {
                    "key": key,
                    "old_value": entry.old_value,
                    "old_text": old_value,
                    "default": default_value,
                }
            )
        self.scroll.setWidget(grid_host)
        layout.addWidget(self.scroll, 1)

        controls = QHBoxLayout()
        self.not_apply_btn = QPushButton("НЕ применять к наследникам")
        self.not_apply_btn.setCheckable(True)
        self.not_apply_btn.clicked.connect(self._on_not_apply_toggled)
        _style_action_button(
            self.not_apply_btn,
            "accent",
            self._theme_color,
        )
        controls.addWidget(self.not_apply_btn)
        controls.addStretch(1)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.clicked.connect(self.reject)
        controls.addWidget(self.cancel_btn)
        self.apply_btn = QPushButton("Применить")
        self.apply_btn.clicked.connect(self.accept)
        controls.addWidget(self.apply_btn)
        self._update_apply_button()
        layout.addLayout(controls)
        self.resize(720, 460)

    def _header_text(self):
        lines = []
        for target in self._targets:
            lines.append(
                "Секция <b>[%s]</b>, поле <b>%s</b>, новое значение: "
                "<b>%s</b>"
                % (
                    str(target.get("section", "")),
                    str(target.get("key", "")),
                    str(target.get("value", "")),
                )
            )
        if not lines:
            lines.append("Затронутые наследники")
        return "<br>".join(lines)

    def _update_apply_button(self):
        token = "accent" if self._not_apply_mode else "accent_red"
        _style_action_button(
            self.apply_btn,
            token,
            self._theme_color,
        )

    def _on_not_apply_toggled(self, checked):
        self._not_apply_mode = bool(checked)
        for meta, (_section, _old_text, edit) in zip(
            self._row_meta,
            self._rows,
        ):
            if edit._manual:
                continue
            edit.setText(
                meta["old_text"]
                if self._not_apply_mode
                else meta["default"]
            )
        self._update_apply_button()

    def values(self):
        return [
            (section, old_value, edit.text().strip())
            for section, old_value, edit in self._rows
        ]

    def decisions(self):
        result = {}
        for meta, (section, _old_text, edit) in zip(
            self._row_meta,
            self._rows,
        ):
            text = edit.text().strip()
            if meta["old_value"] is None and text == "":
                value = None
            else:
                value = text
            result[
                (
                    str(section).strip().lower(),
                    str(meta["key"]).strip().lower(),
                )
            ] = value
        return result


__all__ = ["ResolvedInheritanceDialog"]

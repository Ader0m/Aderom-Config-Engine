# -*- coding: utf-8 -*-
"""Диалог общих настроек приложения."""

from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QSlider,
    QVBoxLayout,
)


class AppSettingsDialog(QDialog):
    """Настройки, не привязанные к конкретному проекту."""

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self._settings = settings
        self.setWindowTitle("Настройки приложения")
        self.setModal(True)
        self.resize(520, 190)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        cpu = settings.cpu_count()
        minimum, maximum, _default = settings.process_limits()
        self._minimum = minimum
        self._maximum = maximum
        self._cpu = cpu

        intro = QLabel(
            "Количество процессов для фоновых вычислений.\n"
            "Логических процессоров в системе: %d." % cpu
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self._slider = QSlider(Qt.Horizontal, self)
        self._slider.setRange(minimum, maximum)
        self._slider.setSingleStep(1)
        self._slider.setPageStep(1)
        self._slider.setValue(settings.process_workers())
        self._slider.valueChanged.connect(self._update_value)
        layout.addWidget(self._slider)

        self._value = QLabel(self)
        layout.addWidget(self._value)

        hint = QLabel(
            "По умолчанию — 75% процессоров. Верхняя граница — 90%: "
            "часть ядер остаётся системе и интерфейсу."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._slider.setEnabled(minimum < maximum)
        self._update_value(self._slider.value())

    def workers(self) -> int:
        return int(self._slider.value())

    def _update_value(self, value):
        percent = int(round(value * 100.0 / max(1, self._cpu)))
        self._value.setText(
            "Процессов: %d из %d (%d%%)"
            % (value, self._cpu, percent)
        )

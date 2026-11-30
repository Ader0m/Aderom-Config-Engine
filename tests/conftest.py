# -*- coding: utf-8 -*-
"""Стабильный порядок Qt-тестов.

PyQt5 на Windows допускает порчу heap, если тяжёлые окна QScintilla
впервые создаются после hint-popup. Запускаем тесты окна предпросмотра
патча первыми, не меняя набор и содержание проверок.
"""

from tests.support import SRC  # noqa: F401


def pytest_collection_modifyitems(config, items):
    if not any(
        "test_hint_controller.py" in item.nodeid for item in items
    ):
        return
    first = [
        item
        for item in items
        if "test_patch_preview_window.py" in item.nodeid
    ]
    if not first:
        return
    rest = [item for item in items if item not in first]
    items[:] = first + rest

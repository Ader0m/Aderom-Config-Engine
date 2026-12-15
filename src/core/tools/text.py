# -*- coding: utf-8 -*-
"""Общие текстовые helpers ядра."""

from __future__ import annotations

import re


_SAFE_FILENAME_RE = re.compile(r"[^\w.~-]+", re.UNICODE)
_WINDOWS_UNSAFE_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def safe_filename_component(value, fallback="", *, allow_spaces=False) -> str:
    """Единый безопасный компонент имени файла/тега.

    В обычном режиме — нижний регистр, только буквы/цифры/``_.~-``,
    недопустимые символы заменяются на ``_``, краевые ``._-``
    отбрасываются. При ``allow_spaces=True`` сохраняются регистр,
    пробелы и отображаемое имя, но убираются запрещённые Windows-
    символы и краевые пробелы/точки.
    """
    if allow_spaces:
        text = _WINDOWS_UNSAFE_RE.sub("_", str(value or ""))
        text = text.strip(" .")
        return text or str(fallback)
    text = str(value or "").strip().lower()
    text = _SAFE_FILENAME_RE.sub("_", text)
    text = text.strip("._-")
    return text or str(fallback)

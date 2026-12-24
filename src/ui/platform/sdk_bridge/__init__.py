# -*- coding: utf-8 -*-
"""Transitional bridge между SDK-контрактами и core/ui.

Адаптеры живут вне ``sdk``: SDK не импортирует внутренние слои.
"""

from .assets import AssetsApiAdapter
from .cache import CacheApiAdapter
from .commands import CommandApiAdapter
from .context import build_module_context
from .core import CoreApiAdapter
from .documents import DocumentApiAdapter
from .events import EventApiAdapter
from .localization import LocalizationApiAdapter
from .patch import PatchApiAdapter
from .projects import ProjectApiAdapter
from .tasks import TaskApiAdapter
from .textures import TextureApiAdapter
from .ui import UiApiAdapter

__all__ = [
    "AssetsApiAdapter",
    "CacheApiAdapter",
    "CommandApiAdapter",
    "CoreApiAdapter",
    "DocumentApiAdapter",
    "EventApiAdapter",
    "LocalizationApiAdapter",
    "PatchApiAdapter",
    "ProjectApiAdapter",
    "TaskApiAdapter",
    "TextureApiAdapter",
    "UiApiAdapter",
    "build_module_context",
]

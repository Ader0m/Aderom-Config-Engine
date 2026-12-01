# -*- coding: utf-8 -*-
"""Порт параллельных утилит ядра."""

from core.tools.parallel import (
    ProcessBudget,
    can_spawn_processes,
    default_workers,
)

__all__ = ["ProcessBudget", "can_spawn_processes", "default_workers"]

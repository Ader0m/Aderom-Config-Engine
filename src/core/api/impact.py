# -*- coding: utf-8 -*-
"""Публичный core API семантического impact-анализа правок LTX.

Тонкий фасад без собственной реализации: владелец —
``core.semantic.impact``. Приложение импортирует impact-анализ только
через ``core.api.impact``.
"""

from core.resolver.ltx import ResolvedSection, ResolvedSectionValue
from core.semantic.impact import (
    IMPACT_DEFAULT_MODE,
    IMPACT_MODES,
    IMPACT_MODE_ASK,
    IMPACT_MODE_PRESERVE_CHILDREN,
    IMPACT_MODE_PROPAGATE_CHILDREN,
    ImpactEdit,
    ImpactEntry,
    ImpactPlan,
    ImpactUnavailableError,
    analyze_edit,
    analyze_edits,
    apply_impact_edits,
    plan_edit,
    plan_edits,
    refresh_resolved_sections,
)

__all__ = [
    "IMPACT_DEFAULT_MODE",
    "IMPACT_MODES",
    "IMPACT_MODE_ASK",
    "IMPACT_MODE_PRESERVE_CHILDREN",
    "IMPACT_MODE_PROPAGATE_CHILDREN",
    "ImpactEdit",
    "ImpactEntry",
    "ImpactPlan",
    "ImpactUnavailableError",
    "ResolvedSection",
    "ResolvedSectionValue",
    "analyze_edit",
    "analyze_edits",
    "apply_impact_edits",
    "plan_edit",
    "plan_edits",
    "refresh_resolved_sections",
]

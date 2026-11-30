# -*- coding: utf-8 -*-
"""DTO предпросмотра и записи патча.

Эти модели принадлежат патч-сценарию, а не проекту: ``PreviewItem`` и
``ProjectPatchPreview`` — временная проекция предпросмотра, а не данные
``project.json``. ``app.projects.models`` намеренно не импортирует
патч-модели (DATA-4).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Tuple

from core.api.patches import (
    GeneratedPatch,
    PatchPlan,
    RoundTripReport,
)

from app.projects.change_ranges import (
    expand_change_ranges,
    line_numbers_to_ranges,
)
from app.projects.models import (
    Project,
    ProjectDraft,
    ProjectError,
    ProjectResolvedDraft,
)


class PreviewStaleError(ProjectError):
    """Предпросмотр собран для другого состояния проекта."""


def patch_display_path(path) -> Path:
    """Путь патч-мода без служебного корня ``gamedata``."""
    parts = Path(path).parts
    if parts and parts[0].lower() == "gamedata":
        parts = parts[1:]
    return Path(*parts) if parts else Path(path)


def preview_item_patch_paths(item: "PreviewItem") -> Tuple[Path, ...]:
    """Фактические пути файлов, которые элемент добавит в патч-мод."""
    generated = getattr(item, "generated", None)
    files = tuple(getattr(generated, "files", ()) or ())
    if files:
        paths = []
        for patch_file in files:
            relative = getattr(patch_file, "relative_path", None)
            if relative is not None:
                paths.append(Path(relative))
        return tuple(paths)

    plan = getattr(item, "plan", None)
    if plan is None:
        return ()
    relative = getattr(plan, "patch_file_rel", None)
    if relative is None:
        return ()
    target_dir = getattr(plan, "patch_target_dir", "") or "configs"
    return (Path("gamedata") / target_dir / relative,)


@dataclass(frozen=True)
class PatchTreeProjection:
    """Лёгкая проекция дерева патч-мода для UI.

    Содержит только заголовок и пути файлов. UI рисует из неё дерево,
    не создавая второй ``LtxForest`` и не повторяя модель VFS.
    """

    title: str
    paths: Tuple[Path, ...] = ()


@dataclass(frozen=True)
class PreviewCheckView:
    """Плоская проверка предпросмотра для UI."""

    name: str
    ok: bool
    detail: str = ""


@dataclass(frozen=True)
class PreviewPatchFileView:
    """Файл патч-мода в плоской проекции для UI."""

    relative_path: Path
    text: str = ""
    data: Optional[bytes] = None
    change_ranges: Optional[Tuple[Tuple[int, int], ...]] = None


@dataclass(frozen=True)
class PreviewItemView:
    """Плоская проекция элемента предпросмотра.

    UI не видит ``PatchPlan``, ``GeneratedPatch`` и ``RoundTripReport``:
    только готовые пути, тексты, проверки и диапазоны строк.
    """

    title: str
    source_path: Path
    kind: str
    error: str = ""
    excluded: bool = False
    ok: bool = False
    is_patch: bool = False
    can_rollback: bool = False
    notes: Tuple[str, ...] = ()
    has_plan: bool = False
    changes_count: int = 0
    target_root: Optional[Path] = None
    patch_file_rel: Optional[Path] = None
    patch_target_dir: str = "configs"
    patch_files: Tuple[PreviewPatchFileView, ...] = ()
    patch_paths: Tuple[Path, ...] = ()
    fallback_text: str = ""
    fallback_change_ranges: Optional[Tuple[Tuple[int, int], ...]] = None
    plan_errors: Tuple[str, ...] = ()
    plan_warnings: Tuple[str, ...] = ()
    verification_ok: Optional[bool] = None
    verification_checks: Tuple[PreviewCheckView, ...] = ()
    verification_errors: Tuple[str, ...] = ()
    roundtrip_ok: Optional[bool] = None
    roundtrip_checks: Tuple[PreviewCheckView, ...] = ()
    roundtrip_errors: Tuple[str, ...] = ()
    rollback_paths: Tuple[Path, ...] = ()
    rollback_resolved_ids: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ProjectPatchPreviewView:
    """Плоская проекция всего предпросмотра для UI."""

    project_name: str
    save_mode: str
    xml_patch_mode: str
    items: Tuple[PreviewItemView, ...]
    revision_token: str = ""
    content_revision: int = 0

    @property
    def tree_projection(self) -> PatchTreeProjection:
        """Готовое дерево патч-мода по плоским путям элементов."""
        seen = set()
        paths = []
        for item in self.items:
            for path in item.patch_paths:
                display = patch_display_path(path)
                key = str(display)
                if key in seen:
                    continue
                seen.add(key)
                paths.append(display)
        return PatchTreeProjection(title="Патч-мод", paths=tuple(paths))


@dataclass(frozen=True)
class AssetChange:
    """Изменение двоичного ресурса (для PatchPlan.changes)."""

    kind: str
    path: Path
    description: str
    risk: str = "safe"


@dataclass(frozen=True)
class PreviewItem:
    """Один файл проекта в предпросмотре патча."""

    title: str
    source_path: Path
    plan: Optional[PatchPlan]
    generated: Optional[GeneratedPatch]
    error: str = ""
    kind: str = "file"
    draft: Optional[ProjectDraft] = None
    resolved: Optional[ProjectResolvedDraft] = None
    notes: Tuple[str, ...] = ()
    text: str = ""
    # Полный round-trip, полученный в фоне до записи. None — ещё не
    # проверялся; неуспешный отчёт делает элемент неготовым к записи.
    roundtrip: Optional[RoundTripReport] = None
    # DLTX-планы, которые несёт XML-форк: уровень проекта в режиме Root
    # объединяет их с планами того же корня.
    plans: Tuple[PatchPlan, ...] = ()
    # Файл исключён из записи в патч-мод. Черновик и правки проекта при
    # этом не меняются: исключение действует только на этот предпросмотр.
    excluded: bool = False
    # Что откатывает «Откатить изменения»: черновики этих путей и ключи
    # resolved-черновиков. Для Root/XML-строк это объединённый набор
    # всех файлов, из которых собрана строка.
    rollback_paths: Tuple[Path, ...] = ()
    rollback_resolved_ids: Tuple[str, ...] = ()

    @property
    def can_rollback(self) -> bool:
        return bool(self.rollback_paths or self.rollback_resolved_ids)

    @property
    def is_patch(self) -> bool:
        return self.kind not in ("info", "script")

    @property
    def ok(self) -> bool:
        if not self.is_patch:
            return not self.error
        if self.error:
            return False
        if self.plan is None or self.generated is None:
            return False
        if self.roundtrip is not None and not self.roundtrip.ok:
            return False
        return bool(
            self.generated.verification
            and self.generated.verification.ok
        )

    @property
    def view(self) -> PreviewItemView:
        """Плоская проекция без patch-моделей для UI."""
        plan = self.plan
        generated = self.generated
        verification = (
            generated.verification if generated is not None else None
        )
        roundtrip = self.roundtrip
        if generated is not None and generated.text:
            fallback_text = str(generated.text)
        elif self.text:
            fallback_text = str(self.text)
        elif plan is not None and plan.preview:
            fallback_text = str(plan.preview)
        else:
            fallback_text = str(
                self.error or "Нет данных для отображения"
            )
        return PreviewItemView(
            title=str(self.title),
            source_path=Path(self.source_path),
            kind=str(self.kind),
            error=str(self.error or ""),
            excluded=bool(self.excluded),
            ok=bool(self.ok),
            is_patch=bool(self.is_patch),
            can_rollback=bool(self.can_rollback),
            notes=tuple(str(note) for note in self.notes),
            has_plan=plan is not None,
            changes_count=len(plan.changes) if plan is not None else 0,
            target_root=(
                plan.target.root_path if plan is not None else None
            ),
            patch_file_rel=(
                plan.patch_file_rel if plan is not None else None
            ),
            patch_target_dir=(
                str(plan.patch_target_dir or "configs")
                if plan is not None
                else "configs"
            ),
            patch_files=_patch_file_views(self, generated),
            patch_paths=preview_item_patch_paths(self),
            fallback_text=fallback_text,
            fallback_change_ranges=_fallback_change_ranges(
                self,
                fallback_text,
            ),
            plan_errors=(
                tuple(issue.message for issue in plan.errors())
                if plan is not None
                else ()
            ),
            plan_warnings=(
                tuple(issue.message for issue in plan.warnings)
                if plan is not None
                else ()
            ),
            verification_ok=(
                None if verification is None else bool(verification.ok)
            ),
            verification_checks=_check_views(
                verification.checks if verification is not None else ()
            ),
            verification_errors=_error_messages(
                verification.issues if verification is not None else ()
            ),
            roundtrip_ok=(
                None if roundtrip is None else bool(roundtrip.ok)
            ),
            roundtrip_checks=_check_views(
                roundtrip.checks if roundtrip is not None else ()
            ),
            roundtrip_errors=_error_messages(
                roundtrip.issues if roundtrip is not None else ()
            ),
            rollback_paths=tuple(self.rollback_paths),
            rollback_resolved_ids=tuple(self.rollback_resolved_ids),
        )


def _check_views(checks) -> Tuple[PreviewCheckView, ...]:
    return tuple(
        PreviewCheckView(
            name=str(check.name),
            ok=bool(check.ok),
            detail=str(check.detail or ""),
        )
        for check in checks or ()
    )


def _error_messages(issues) -> Tuple[str, ...]:
    return tuple(
        str(issue.message)
        for issue in issues or ()
        if str(getattr(issue, "severity", "")) == "error"
    )


def _is_new_text_item(item) -> bool:
    """Новый текстовый файл: всё его содержимое является изменением."""
    if item.kind == "new_file":
        return True
    draft = item.draft
    return isinstance(draft, ProjectDraft) and bool(draft.is_new)


def _patch_file_views(
    item,
    generated,
) -> Tuple[PreviewPatchFileView, ...]:
    if generated is None:
        return ()
    views = []
    for patch_file in (generated.files or ()):
        text = str(patch_file.text or "")
        display = patch_display_path(patch_file.relative_path)
        if patch_file.change_lines:
            ranges = line_numbers_to_ranges(patch_file.change_lines)
        else:
            ranges = _text_change_ranges(item, text)
            if ranges is None:
                ranges = _mapped_change_ranges(item, display)
        if ranges is None and text and _is_new_text_item(item):
            line_count = len(text.splitlines())
            if line_count:
                ranges = line_numbers_to_ranges(range(line_count))
        views.append(
            PreviewPatchFileView(
                relative_path=Path(patch_file.relative_path),
                text=text,
                data=patch_file.data,
                change_ranges=ranges,
            )
        )
    return tuple(views)


def _same_text(left, right) -> bool:
    left = str(left or "").replace("\r\n", "\n").replace("\r", "\n")
    right = str(right or "").replace("\r\n", "\n").replace("\r", "\n")
    return left == right or left.rstrip("\n") == right.rstrip("\n")


def _source_matches(source_path, output_path) -> bool:
    source = str(Path(source_path)).replace("\\", "/").lower()
    output = str(Path("gamedata") / Path(output_path)).replace(
        "\\",
        "/",
    ).lower()
    return (
        source == output
        or source.endswith("/" + output)
        or output.endswith("/" + source)
    )


def _plan_change_lines(item) -> set:
    """Строки after-документа, которые план реально изменил (0-based).

    У больших resolved-текстов посекундный line-diff может не сойтись:
    кэш ``change_map`` тогда пуст, хотя план уже нашёл изменения по
    ключам/секциям. ``DocumentChange.line_after`` — та же координата
    after-документа, что и ``line_sources``, поэтому по ней можно
    восстановить диапазоны без повторного diff.
    """
    plan = item.plan
    if plan is None or plan.is_xml:
        return set()
    lines = set()
    for change in plan.changes or ():
        # LTX-план отдаёт DocumentChange с line_after в after-документе.
        line = int(change.line_after or 0)
        if line > 0:
            lines.add(line - 1)
    return lines


def _plan_change_ranges(item):
    lines = _plan_change_lines(item)
    if not lines:
        return None
    return line_numbers_to_ranges(lines)


def _text_change_ranges(item, text):
    """Диапазоны, если показан полный текст черновика/item."""
    if not text:
        return None
    if isinstance(item.resolved, ProjectResolvedDraft) and _same_text(
        item.resolved.current_text,
        text,
    ):
        if item.resolved.change_ranges:
            return item.resolved.change_ranges
        return _plan_change_ranges(item)
    if isinstance(item.draft, ProjectDraft) and _same_text(
        item.draft.current_text,
        text,
    ):
        return item.draft.change_ranges
    return None


def _mapped_change_ranges(item, output_path):
    """Правки resolved-текста, спроецированные на файл-победитель."""
    lines = []
    for source_path, line in _resolved_sources(item):
        if _source_matches(source_path, output_path):
            lines.append(line - 1)
    if not lines:
        return None
    return line_numbers_to_ranges(lines)


def _fallback_change_ranges(item, text):
    ranges = _text_change_ranges(item, text)
    if ranges is not None:
        return ranges
    for path in preview_item_patch_paths(item):
        ranges = _mapped_change_ranges(item, patch_display_path(path))
        if ranges is not None:
            return ranges
    return None


def _resolved_sources(item) -> Tuple[Tuple[Path, int], ...]:
    """Строки источника, затронутые правкой resolved-текста.

    Mapping выполняется в app: UI получает готовые пары путь/строка и не
    разворачивает диапазоны и не знает про ``line_sources``.
    """
    resolved = item.resolved
    if resolved is None:
        return ()
    sources = tuple(resolved.line_sources or ())
    if not sources:
        return ()
    changed = set()
    if resolved.change_ranges:
        changed.update(
            expand_change_ranges(
                resolved.change_ranges,
                len(sources),
            )
        )
    changed.update(_plan_change_lines(item))
    result = []
    for index in sorted(changed):
        if index < 0 or index >= len(sources):
            continue
        source = sources[index]
        if source is None:
            continue
        if source.path is None or int(source.line or 0) <= 0:
            continue
        result.append((Path(source.path), int(source.line)))
    return tuple(result)


@dataclass(frozen=True)
class ProjectPatchPreview:
    """Результат подготовки патча по проекту.

    ``revision_token`` — подпись состояния, по которому собран
    предпросмотр: проект, режимы, настройки, изменённые черновики и
    снимок VFS. ``content_revision`` — дешёвая монотонная ревизия
    содержимого проекта, входящая в токен; по ней проверяется каждый
    элемент записи без повторного хеширования текстов.
    """

    project: Project
    items: Tuple[PreviewItem, ...] = ()
    revision_token: str = ""
    content_revision: int = 0
    # Готовая плоская проекция, собранная в фоне (builder/roundtrip).
    view_cache: Optional[ProjectPatchPreviewView] = field(
        default=None,
        repr=False,
        compare=False,
    )

    @property
    def tree_projection(self) -> PatchTreeProjection:
        """Готовая проекция дерева патч-мода для UI."""
        seen = set()
        paths = []
        for item in self.items:
            for path in preview_item_patch_paths(item):
                display = patch_display_path(path)
                key = str(display)
                if key in seen:
                    continue
                seen.add(key)
                paths.append(display)
        return PatchTreeProjection(
            title="Патч-мод",
            paths=tuple(paths),
        )

    @property
    def ok_items(self) -> Tuple[PreviewItem, ...]:
        return tuple(
            item for item in self.items
            if item.is_patch and item.ok
        )

    @property
    def included_items(self) -> Tuple[PreviewItem, ...]:
        """Элементы, которые попадут в патч-мод (без исключённых)."""
        return tuple(item for item in self.items if not item.excluded)

    @property
    def has_errors(self) -> bool:
        return any(
            item.is_patch and not item.ok
            for item in self.items
        )

    @property
    def patch_count(self) -> int:
        return len(self.ok_items)

    @property
    def view(self) -> ProjectPatchPreviewView:
        """Плоская проекция предпросмотра для UI."""
        if self.view_cache is not None:
            return self.view_cache
        return ProjectPatchPreviewView(
            project_name=str(self.project.name),
            save_mode=str(self.project.save_mode),
            xml_patch_mode=str(self.project.xml_patch_mode),
            items=tuple(item.view for item in self.items),
            revision_token=str(self.revision_token or ""),
            content_revision=int(self.content_revision or 0),
        )


__all__ = [
    "AssetChange",
    "PatchTreeProjection",
    "PreviewCheckView",
    "PreviewItem",
    "PreviewItemView",
    "PreviewPatchFileView",
    "PreviewStaleError",
    "ProjectPatchPreview",
    "ProjectPatchPreviewView",
    "patch_display_path",
    "preview_item_patch_paths",
]

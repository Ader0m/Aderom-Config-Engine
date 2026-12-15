# -*- coding: utf-8 -*-
"""Проект пользователя: черновики файлов и подготовка патча.

Проект — это сессия редактирования. Он хранит новые версии файлов, но не
меняет оригиналы. Пока проект активен, файлы можно редактировать; без
проекта редактор работает только для чтения.

Проект не требует ручного «Сохранить проект»: изменения автоматически
пишутся в каталог проекта при Ctrl+S, раз в минуту и при закрытии
приложения. Это защищает черновики от потери, но не создаёт патч-мод.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import shutil
import threading
import time
import traceback
from functools import wraps
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from runtime_guard import heavy_operation

from core.api.documents import analyze_multiline_edit
from core.api.parallel import can_spawn_processes
from core.api.vfs import (
    read_text_safe,
    read_xml_text,
    safe_filename_component,
)

from sdk.contracts import ProjectOverlay
from sdk.features.projects import SavedDraft

from app.documents import collapse_duplicated_text
from app.json_io import write_json_atomic

from .assets import ProjectAssetRegistry
from .change_ranges import line_numbers_to_ranges
from .readers import ProjectFileReaderRegistry
from .drafts import DraftStore
from .line_changes import changed_line_ranges, changed_line_ranges_job
from .overlay import OverlayBuilder
from .section_index import SectionIndex
from .session import ProjectSession
from .repository import (
    ASSETS_DIR as PROJECT_ASSETS_DIR,
    CHANGE_MAP_MARKER,
    DRAFTS_DIR as PROJECT_DRAFTS_DIR,
    META_NAME as PROJECT_META_NAME,
    RESOLVED_DIR as PROJECT_RESOLVED_DIR,
    TABS_NAME as PROJECT_TABS_NAME,
    ProjectRepository,
)


from .models import (
    Project,
    ProjectAssetDraft,
    ProjectDraft,
    ProjectError,
    ProjectInfo,
    ProjectResolvedDraft,
    normalize_save_mode,
    resolved_key,
)

log = logging.getLogger(__name__)


class _StagedTextDraft:
    """Лёгкий снимок для фоновой подготовки payload.

    Сериализация дельты и section-scope намеренно не выполняются в
    UI-потоке: ``stage_text_draft`` только фиксирует неизменяемый снимок,
    а тяжёлую часть делает worker через ``_persist_text_draft``.
    """

    __slots__ = ("saved_text", "saved_at", "change_ranges")

    def __init__(self, saved_text, saved_at, change_ranges):
        self.saved_text = str(saved_text)
        self.saved_at = float(saved_at)
        self.change_ranges = change_ranges


# Отличает отсутствующий ключ настройки от сохранённого значения None.
_MISSING_SETTING = object()

# Короткие подписи режимов XML-патча для строки состояния. Значения
# режимов остаются машинными ("xml", "dxml_lua", "xml_override").
_XML_MODE_LABELS = {
    "dxml_lua": "DXML-Lua",
    "xml": "подмена",
    "xml_override": "override",
}


def _serialized_lifecycle(method):
    """Сериализовать создание/загрузку/закрытие/удаление проекта."""
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lifecycle_lock:
            return method(self, *args, **kwargs)

    return wrapper


_SEMANTIC_PROCESS_THRESHOLD = 2 * 1024 * 1024
_LINE_DIFF_PROCESS_THRESHOLD = 256 * 1024


def _semantic_ranges_impl(original, current, line_sources=()):
    """Семантический diff в текущем потоке/процессе."""
    analysis = analyze_multiline_edit(original, current, line_sources)
    current_lines = max(1, len(str(current or "").splitlines()))
    lines = []
    for change in analysis.changes:
        line = int(change.line_after or 0)
        if line <= 0:
            line = int(change.line_before or 0)
        if line > 0:
            lines.append(min(line, current_lines) - 1)
    return line_numbers_to_ranges(lines)


def _semantic_worker(payload):
    """Точка входа spawn-процесса: только тексты, без UI и сервисов."""
    original, current = payload
    return _semantic_ranges_impl(original, current, ())


def _semantic_resolved_change_ranges(
    original,
    current,
    line_sources=(),
    process_executor=None,
):
    """Карта строк resolved-текста по семантическому diff.

    Линейный diff на огромных resolved-файлах с перестановками блоков
    может не сойтись (``changed_line_ranges`` возвращает ``None``).
    Семантический разбор секций/ключей даёт именно те строки, которые
    пользователь изменил, и не зависит от порядка блоков.

    На больших текстах разбор уходит в spawn-процесс: CPU-bound Python
    в фоновом потоке всё равно держит GIL и блокирует UI.
    """
    large = len(original) + len(current) > _SEMANTIC_PROCESS_THRESHOLD
    if not large:
        return _semantic_ranges_impl(original, current, line_sources)
    if (
        process_executor is not None
        and process_executor.workers() > 1
        and can_spawn_processes()
    ):
        try:
            result = process_executor.map(
                _semantic_worker,
                [(original, current)],
                chunksize=1,
                label="Карта resolved",
            )
            return result[0]
        except Exception:
            log.exception("Карта resolved: процессный diff не удался")
            return ()
    log.warning(
        "Карта resolved: большой текст без процессного исполнителя — "
        "пропускаю семантический diff"
    )
    return ()


class ProjectService:
    """Хранилище проектов и черновиков."""

    META_NAME = PROJECT_META_NAME
    DRAFTS_DIR = PROJECT_DRAFTS_DIR
    RESOLVED_DIR = PROJECT_RESOLVED_DIR
    ASSETS_DIR = PROJECT_ASSETS_DIR
    ROOTS_NAME = "project_roots.json"
    # Сессия редактора: какие вкладки были открыты при прошлом закрытии.
    TABS_NAME = PROJECT_TABS_NAME
    TABS_VERSION = 1

    def __init__(
        self,
        base_dir,
        asset_registry=None,
        file_readers=None,
        process_executor=None,
        cache_service=None,
    ):
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._process_executor = process_executor
        self._cache_service = cache_service
        self.repository = ProjectRepository()
        self.session = ProjectSession()
        self._roots_lock = threading.RLock()
        self._project_roots = self._load_project_roots()
        self._lifecycle_lock = threading.RLock()
        # Нельзя использовать ``or``: пустой реестр — валидный объект,
        # а ``ProjectAssetRegistry`` определяет ``__len__`` и поэтому
        # ложен, пока в нём нет типов.
        self.asset_registry = (
            asset_registry
            if asset_registry is not None
            else ProjectAssetRegistry()
        )
        self.file_readers = (
            file_readers
            if file_readers is not None
            else ProjectFileReaderRegistry()
        )
        self.preview_builder = self._create_preview_builder()
        # Сериализует запись файлов черновиков: фоновая запись текста и
        # автосохранение не должны одновременно писать один файл.
        self._write_lock = threading.RLock()
        self.draft_store = DraftStore(self._write_lock)
        # Защищает словари проекта и кэш overlay от чтения во время
        # фонового предпросмотра/автосохранения.
        self._state_lock = threading.RLock()
        # Монотонная ревизия содержимого проекта. Растёт только при
        # реальном изменении черновиков, режимов или настроек; запись
        # того же содержимого её не меняет. Нужна для дешёвой проверки
        # актуальности предпросмотра без пересчёта хешей в UI.
        self._content_revision = 0
        self._content_revision_lock = threading.Lock()
        # Эпоха автосохранения: close/flush/смена проекта запрещают
        # старым фоновым проходам писать после этой точки.
        self._autosave_epoch = 0
        # Файлы удалённых черновиков, которые не удалось убрать сразу:
        # _write_lock занят фоновой записью. Очередь разбирается следующим
        # autosave/flush/load в фоновом потоке, UI не ждёт запись.
        self._pending_deletes = {}
        self.overlay_builder = OverlayBuilder(self._state_lock)
        # Путь фактического JSON-файла resolved-черновика. Нужен для
        # миграции старых имён файлов: при сохранении перезаписываем
        # именно исходный файл, а не создаём рядом второй.
        self._resolved_draft_files = {}
        # Единый индекс секций на платформу и кэш области сохранённых
        # снимков для revision-aware уведомлений модулей.
        self.section_index = SectionIndex()
        self._save_scopes = {}

    # -------------------------------------------------- свойства
    @property
    def active(self) -> Optional[Project]:
        """Активный проект. Меняется только через ``ProjectSession``."""
        return self.session.active

    @property
    def is_active(self) -> bool:
        return self.session.is_active

    @property
    def content_revision(self) -> int:
        """Монотонная ревизия содержимого активного проекта."""
        with self._content_revision_lock:
            return self._content_revision

    def _bump_content_revision(self):
        with self._content_revision_lock:
            self._content_revision += 1

    def _clear_overlay_cache(self):
        self.overlay_builder.clear()

    def _reset_project_runtime(self):
        """Единый сброс производного состояния при смене/закрытии проекта."""
        self.invalidate_preview_cache()
        self._resolved_draft_files.clear()
        self._clear_overlay_cache()
        self._save_scopes.clear()
        self.section_index.invalidate()

    def _activate_project(self, project, resolved_files=None):
        """Единственная точка активации нового проекта в сессии."""
        self._reset_project_runtime()
        if resolved_files:
            self._resolved_draft_files.update(resolved_files)
        self.session.activate(project)
        self._bump_content_revision()

    def _deactivate_project(self):
        """Единственная точка деактивации активного проекта."""
        self.session.deactivate()
        self._bump_content_revision()
        self._reset_project_runtime()

    def _switch_active_project(self, project, prepare=None):
        """Единый сценарий смены активного проекта для create/load.

        Старый проект сначала сохраняется и закрывается штатным ``close``;
        в случае ошибки подготовки/активации он восстанавливается в памяти
        без повторного чтения с диска и без вызова ``load``.
        """
        previous = self.active
        previous_resolved = dict(self._resolved_draft_files)
        if previous is not None:
            self.close()
        else:
            self._reset_project_runtime()
        try:
            resolved_files = prepare() if prepare is not None else None
            self._activate_project(project, resolved_files)
        except Exception:
            if previous is not None:
                self._activate_project(previous, previous_resolved)
            raise
        return project

    def project_overlay(self) -> ProjectOverlay:
        """Снимок правок проекта. Собирается один раз на состояние."""
        return self.overlay_builder.build(
            self.active,
            is_current=lambda project: self.active is project,
        )

    def patch_mode(self) -> str:
        state = self.session.state()
        if state is None:
            return "root"
        return normalize_save_mode(state.save_mode or "root")

    def is_root_mode(self) -> bool:
        return self.patch_mode() == "root"

    def is_on_file_mode(self) -> bool:
        return self.patch_mode() == "on_file"

    @staticmethod
    def path_key(path) -> str:
        from core.api.paths import path_key

        return path_key(path)

    def _load_project_roots(self):
        roots = [self.base_dir]
        path = self.base_dir / self.ROOTS_NAME
        if not path.is_file():
            return roots
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return roots
        for value in data if isinstance(data, list) else ():
            try:
                root = Path(value).expanduser().resolve()
            except (OSError, TypeError, ValueError):
                continue
            if root not in roots:
                roots.append(root)
        return roots

    def _save_project_roots(self):
        with self._roots_lock:
            data = [
                str(root)
                for root in self._project_roots
                if root != self.base_dir
            ]
            try:
                write_json_atomic(
                    self.base_dir / self.ROOTS_NAME,
                    data,
                )
            except OSError:
                pass

    def _register_project_root(self, root) -> bool:
        try:
            root = Path(root).expanduser().resolve()
        except (OSError, TypeError, ValueError):
            return False
        with self._roots_lock:
            if root in self._project_roots:
                return False
            self._project_roots.append(root)
            self._save_project_roots()
            return True

    def _unregister_empty_root(self, root) -> bool:
        """Убрать root из реестра, если в нём не осталось проектов."""
        try:
            root = Path(root).expanduser().resolve()
        except (OSError, TypeError, ValueError):
            return False
        with self._roots_lock:
            if root == self.base_dir or root not in self._project_roots:
                return False
            try:
                has_projects = any(
                    (child / self.META_NAME).is_file()
                    for child in root.iterdir()
                    if child.is_dir()
                )
            except OSError:
                has_projects = True
            if has_projects:
                return False
            self._project_roots.remove(root)
            self._save_project_roots()
            return True

    def _project_dir(self, project_id: str) -> Path:
        with self._roots_lock:
            roots = tuple(self._project_roots)
        for root in roots:
            candidate = root / project_id
            if (candidate / self.META_NAME).is_file():
                return candidate
        return self.base_dir / project_id

    def suggest_project_dir(self, name: str) -> Path:
        """Предложить каталог нового проекта по его названию."""
        return self.base_dir / self._make_project_id(name)

    def _cleanup_failed_create(self, root_dir, created_dir):
        """Убрать следы неудачного создания нового проекта."""
        for name in (self.DRAFTS_DIR, self.RESOLVED_DIR, self.ASSETS_DIR):
            try:
                shutil.rmtree(root_dir / name)
            except OSError:
                pass
        try:
            (root_dir / self.META_NAME).unlink()
        except OSError:
            pass
        if created_dir:
            try:
                shutil.rmtree(root_dir)
            except OSError:
                pass

    # -------------------------------------------------- создание / загрузка
    @_serialized_lifecycle
    def create(
        self,
        name: str,
        modules: Optional[Iterable[str]] = None,
        save_mode: str = "root",
        xml_patch_mode: str = "xml",
        project_dir=None,
    ) -> Project:
        name = (name or "").strip()
        if not name:
            raise ProjectError("Название проекта не может быть пустым")

        save_mode = normalize_save_mode(save_mode)
        xml_patch_mode = str(xml_patch_mode or "xml").lower()
        if xml_patch_mode not in ("dxml_lua", "xml", "xml_override"):
            raise ProjectError(
                "Неизвестный режим XML-патча: %s" % xml_patch_mode
            )

        if project_dir:
            root_dir = Path(project_dir).expanduser()
            if not root_dir.is_absolute():
                raise ProjectError(
                    "Каталог проекта должен быть абсолютным: %s"
                    % root_dir
                )
            root_dir = root_dir.resolve()
            if root_dir.parent == root_dir:
                raise ProjectError(
                    "Нельзя сохранить проект в корень диска"
                )
            if root_dir.exists():
                if not root_dir.is_dir():
                    raise ProjectError(
                        "Каталог проекта не является папкой: %s"
                        % root_dir
                    )
                if any(root_dir.iterdir()):
                    raise ProjectError(
                        "Каталог проекта уже существует и не пуст: %s"
                        % root_dir
                    )
            project_id = root_dir.name
            create_dir = not root_dir.exists()
        else:
            project_id = self._make_project_id(name)
            root_dir = self._project_dir(project_id)
            if root_dir.exists():
                raise ProjectError(
                    "Каталог проекта уже существует: %s" % root_dir
                )
            create_dir = True

        # Инициализированы до try: ошибка mkdir/register не должна
        # маскироваться UnboundLocalError в обработчике.
        prepared = False
        root_added = False
        try:
            if create_dir:
                try:
                    root_dir.mkdir(
                        parents=True,
                        exist_ok=bool(project_dir),
                    )
                except OSError as exc:
                    raise ProjectError(
                        "Не удалось создать каталог проекта: %s" % exc
                    )

            prepared = True
            root_added = self._register_project_root(root_dir.parent)
            (root_dir / self.DRAFTS_DIR).mkdir(parents=True, exist_ok=True)
            (root_dir / self.RESOLVED_DIR).mkdir(parents=True, exist_ok=True)
            (root_dir / self.ASSETS_DIR).mkdir(parents=True, exist_ok=True)

            project = Project(
                id=project_id,
                name=name,
                root_dir=root_dir,
                modules=list(modules or []),
                save_mode=save_mode,
                xml_patch_mode=xml_patch_mode,
                created_at=self._timestamp(),
                drafts={},
            )
            # Сначала фиксируем новый проект на диске. Старый активный
            # проект не закрываем, пока новый не готов: ошибка записи
            # оставляет пользователя в прежнем проекте.
            self.repository.write_meta(project)
            self._switch_active_project(project)
            return project
        except Exception:
            if prepared:
                self._cleanup_failed_create(root_dir, create_dir)
            if root_added:
                self._unregister_empty_root(root_dir.parent)
            raise

    @_serialized_lifecycle
    def load(self, project_id: str) -> Project:
        # Отложенные удаления могли остаться от прошлого проекта: до
        # чтения черновиков убираем их, чтобы не воскресить старый файл.
        self._drain_pending_deletes()
        root_dir = self._project_dir(project_id)
        meta = self.repository.read_meta(root_dir)
        self.repository.validate_meta(meta)

        save_mode = normalize_save_mode(meta["save_mode"])
        xml_patch_mode = str(meta["xml_patch_mode"]).lower()
        if xml_patch_mode not in ("dxml_lua", "xml", "xml_override"):
            raise ProjectError("Неизвестный режим XML-патча: %s" % xml_patch_mode)
        # Схема переводится только после проверки: повреждённый или
        # чужой проект не перезаписывается. Ошибка чтения, проверки или
        # миграции не закрывает уже активный проект.
        meta = self.repository.ensure_current(root_dir, meta)

        module_settings = {}
        raw_settings = meta.get("module_settings") or {}
        if isinstance(raw_settings, dict):
            for key, value in raw_settings.items():
                if not isinstance(key, str) or not key.strip():
                    continue
                if value is None or isinstance(
                    value,
                    (str, bool, int, float),
                ):
                    module_settings[key] = value

        project = Project(
            id=str(meta["id"]),
            name=str(meta["name"]),
            root_dir=root_dir,
            modules=list(meta.get("modules") or []),
            save_mode=save_mode,
            xml_patch_mode=xml_patch_mode,
            created_at=str(meta.get("created_at") or ""),
            drafts={},
            resolved_drafts={},
            assets={},
            module_settings=module_settings,
        )

        def prepare_drafts():
            for draft in self.draft_store.read_text_drafts(root_dir):
                project.drafts[self.path_key(draft.path)] = draft

            resolved_files = {}
            for draft_path, draft in self.draft_store.read_resolved_drafts(
                root_dir
            ):
                key = resolved_key(draft.tab_id, draft.root_path)
                existing = project.resolved_drafts.get(key)
                # В старых проектах имя файла не совпадало с ключом,
                # поэтому после миграции могли остаться два файла на один
                # черновик. Выбираем более свежий по saved_at.
                if (
                    existing is not None
                    and existing.saved_at > draft.saved_at
                ):
                    continue
                project.resolved_drafts[key] = draft
                resolved_files[key] = draft_path

            for draft in self.draft_store.read_asset_drafts(root_dir):
                project.assets[self.path_key(draft.path)] = draft

            self._resolved_draft_files.update(resolved_files)

            # Карты изменений — производные данные. Старые проекты могли
            # не хранить: считаем в памяти и при первом обнаружении
            # выполняем явную one-time миграцию с backup и маркером. Без
            # маркера файлы черновиков при загрузке не перезаписываются.
            text_maps = []
            resolved_maps = []
            legacy_text = []
            legacy_resolved = []
            for draft in project.drafts.values():
                if getattr(draft, "_legacy_storage", False):
                    legacy_text.append(draft)
                if draft.change_ranges is None:
                    draft.change_ranges = self._draft_change_ranges(draft)
                    text_maps.append(draft)
            for draft in project.resolved_drafts.values():
                if getattr(draft, "_legacy_storage", False):
                    legacy_resolved.append(draft)
                if draft.change_ranges is None:
                    draft.change_ranges = self._draft_change_ranges(draft)
                    resolved_maps.append(draft)

            if legacy_text or legacy_resolved:
                if self._migrate_delta_storage(
                    project,
                    legacy_text,
                    legacy_resolved,
                ):
                    migrated_text = {id(draft) for draft in legacy_text}
                    migrated_resolved = {
                        id(draft) for draft in legacy_resolved
                    }
                    text_maps = [
                        draft
                        for draft in text_maps
                        if id(draft) not in migrated_text
                    ]
                    resolved_maps = [
                        draft
                        for draft in resolved_maps
                        if id(draft) not in migrated_resolved
                    ]

            if text_maps or resolved_maps:
                marker = project.root_dir / CHANGE_MAP_MARKER
                if marker.is_file():
                    log.debug(
                        "Проект %s: карты строк уже мигрированы, "
                        "файлы черновиков не перезаписываются",
                        project.id,
                    )
                else:
                    self._migrate_change_maps(
                        project,
                        text_maps,
                        resolved_maps,
                        marker,
                    )
            return resolved_files

        return self._switch_active_project(
            project,
            prepare=prepare_drafts,
        )

    @_serialized_lifecycle
    def list_projects(self, should_stop=None) -> List[ProjectInfo]:
        """Список проектов; сканирование не пересекается с create/load/delete."""
        result: List[ProjectInfo] = []
        seen = set()
        entries = []

        def stopped():
            return bool(should_stop is not None and should_stop())

        with self._roots_lock:
            # Снимок корней и обход каталогов — под одним lock. Чтение
            # project.json идёт после него: список не держит roots-lock
            # на время тяжёлого чтения.
            for root in tuple(self._project_roots):
                if stopped():
                    return []
                if not root.is_dir():
                    continue
                for entry in root.iterdir():
                    if stopped():
                        return []
                    if not entry.is_dir():
                        continue
                    try:
                        key = entry.resolve()
                    except OSError:
                        key = entry
                    if key in seen:
                        continue
                    seen.add(key)
                    entries.append(entry)

        for entry in sorted(entries, key=lambda item: str(item).lower()):
            if stopped():
                return []
            try:
                meta = self.repository.read_meta(entry)
            except ProjectError:
                continue

            drafts_dir = entry / self.DRAFTS_DIR
            resolved_dir = entry / self.RESOLVED_DIR
            assets_dir = entry / self.ASSETS_DIR
            draft_count = 0
            if drafts_dir.is_dir():
                draft_count += len(list(drafts_dir.glob("*.json")))
            if resolved_dir.is_dir():
                draft_count += len(list(resolved_dir.glob("*.json")))
            if assets_dir.is_dir():
                draft_count += len(list(assets_dir.glob("*.json")))

            try:
                self.repository.validate_meta(meta)
                project_id = str(meta["id"])
                project_name = str(meta["name"])
                save_mode = normalize_save_mode(meta["save_mode"])
                xml_patch_mode = str(meta["xml_patch_mode"]).lower()
                if xml_patch_mode not in ("dxml_lua", "xml", "xml_override"):
                    continue
            except (KeyError, TypeError, ProjectError) as exc:
                log.warning(
                    "Проект: пропущен %s: %s",
                    entry / self.META_NAME,
                    exc,
                )
                continue

            result.append(
                ProjectInfo(
                    id=project_id,
                    name=project_name,
                    root_dir=entry,
                    created_at=str(meta.get("created_at") or ""),
                    draft_count=draft_count,
                    save_mode=save_mode,
                    xml_patch_mode=xml_patch_mode,
                )
            )

        return result

    @_serialized_lifecycle
    def close(self) -> None:
        if self.active is None:
            self._drain_pending_deletes()
            self._reset_project_runtime()
            return
        # Запрещаем фоновым проходам писать старый снимок; их запись
        # будет отвергнута, а flush ниже запишет актуальный текст.
        self.invalidate_autosave()
        try:
            self.flush()
        except Exception as exc:
            # Не теряем проект молча: вызывающая сторона должна показать
            # ошибку и оставить текущий проект активным.
            raise ProjectError(
                "Не удалось сохранить проект перед закрытием: %s" % exc
            ) from exc
        self._deactivate_project()

    def _update_project_metadata(self, mutate):
        """Единственный путь изменения метаданных активного проекта.

        Мутация и запись ``project.json`` выполняются под одной командой
        сессии. При ошибке записи все поля метаданных возвращаются к
        прежним значениям (включая частично изменённые писателем), а
        ревизия сессии не растёт.
        """
        def command(project):
            previous = (
                project.id,
                project.name,
                list(project.modules),
                project.save_mode,
                project.xml_patch_mode,
                project.created_at,
                dict(project.module_settings),
            )
            try:
                result = mutate(project)
                self.repository.write_meta(project)
            except Exception:
                project.id = previous[0]
                project.name = previous[1]
                project.modules[:] = previous[2]
                project.save_mode = previous[3]
                project.xml_patch_mode = previous[4]
                project.created_at = previous[5]
                project.module_settings.clear()
                project.module_settings.update(previous[6])
                raise
            return result

        return self.session.write(command)

    def set_patch_mode(self, mode: str) -> Project:
        """Переключить режим формирования патча у активного проекта."""
        mode = normalize_save_mode(mode)
        state = self.session.state()
        previous_mode = state.save_mode if state is not None else None

        def mutate(project):
            project.save_mode = mode
            return project

        project = self._update_project_metadata(mutate)
        if previous_mode != mode:
            self._bump_content_revision()
        self.invalidate_preview_cache()
        return project

    def set_xml_patch_mode(self, mode: str) -> Project:
        """Переключить способ формирования XML-патча."""
        mode = str(mode or "xml").lower()
        if mode not in ("dxml_lua", "xml", "xml_override"):
            raise ProjectError("Неизвестный режим XML-патча: %s" % mode)
        state = self.session.state()
        previous_mode = (
            state.xml_patch_mode if state is not None else None
        )

        def mutate(project):
            project.xml_patch_mode = mode
            return project

        project = self._update_project_metadata(mutate)
        if previous_mode != mode:
            self._bump_content_revision()
        self.invalidate_preview_cache()
        return project

    def module_setting(self, key, default=None):
        """Текущее значение настройки модуля у активного проекта."""
        state = self.session.state()
        if state is None:
            return default
        return state.module_settings.get(str(key or "").strip(), default)

    def module_settings(self) -> Dict[str, object]:
        """Копия всех сохранённых настроек модулей активного проекта."""
        state = self.session.state()
        if state is None:
            return {}
        return dict(state.module_settings)

    def set_module_setting(self, key, value):
        """Сохранить значение настройки модуля в активном проекте."""
        key = str(key or "").strip()
        if not key:
            raise ProjectError("Ключ настройки проекта не может быть пустым")
        state = self.session.state()
        previous_value = (
            state.module_settings.get(key, _MISSING_SETTING)
            if state is not None
            else _MISSING_SETTING
        )

        def mutate(project):
            project.module_settings[key] = value
            return value

        result = self._update_project_metadata(mutate)
        if previous_value is _MISSING_SETTING or previous_value != value:
            self._bump_content_revision()
        self.invalidate_preview_cache()
        return result

    # -------------------------------------------------- сессия вкладок
    def _tabs_path(self, project=None) -> Path:
        project = self._require_active() if project is None else project
        return Path(project.root_dir) / self.TABS_NAME

    @staticmethod
    def _normalize_tab_record(record):
        """Привести запись вкладки к безопасному виду для JSON."""
        if not isinstance(record, dict):
            return None

        tab_id = str(record.get("tab_id") or "").strip()
        if not tab_id:
            return None

        kind = str(record.get("kind") or "module").strip().lower()
        if kind not in ("editor", "resolved", "module"):
            kind = "module"

        source_path = record.get("source_path")
        source_path = str(source_path) if source_path else None

        state = {}
        raw_state = record.get("state")
        if isinstance(raw_state, dict):
            for key, value in raw_state.items():
                if value is None or isinstance(
                    value,
                    (str, bool, int, float),
                ):
                    state[str(key)[:64]] = value

        return {
            "tab_id": tab_id[:512],
            "title": str(record.get("title") or tab_id)[:512],
            "kind": kind,
            "owner": str(record.get("owner") or "")[:128],
            "source_path": source_path,
            "state": state,
            "active": bool(record.get("active")),
        }

    def save_tabs(self, tabs) -> bool:
        """Сохранить список открытых вкладок активного проекта."""
        project = self._require_active()
        records = []
        for record in tabs or ():
            normalized = self._normalize_tab_record(record)
            if normalized is not None:
                records.append(normalized)

        payload = {
            "version": self.TABS_VERSION,
            "tabs": records,
        }
        with self._write_lock:
            write_json_atomic(self._tabs_path(project), payload)
        return True

    def load_tabs(self) -> List[dict]:
        """Прочитать сохранённые вкладки активного проекта."""
        with self._state_lock:
            if self.active is None:
                return []
            path = self._tabs_path(self.active)

        if not path.is_file():
            return []

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning(
                "Проект: не удалось прочитать вкладки %s: %s",
                path,
                exc,
            )
            return []

        if isinstance(data, dict):
            values = data.get("tabs") or ()
        elif isinstance(data, list):
            values = data
        else:
            values = ()

        result = []
        for record in values:
            normalized = self._normalize_tab_record(record)
            if normalized is not None:
                result.append(normalized)
        return result

    @_serialized_lifecycle
    def delete_active_project(self, expected_project=None) -> bool:
        """Удалить активный проект со всеми черновиками.

        Это разрушительная операция: проект не сохраняется и не переносится
        в корзину. Каталог удаляется только если он находится внутри
        хранилища проектов. ``expected_project`` не даёт фоновой задаче
        удалить уже сменившийся проект.
        """
        project = self._require_active()
        if (
            expected_project is not None
            and project is not expected_project
        ):
            raise ProjectError(
                "Активный проект изменился: удаление отменено"
            )
        root = Path(project.root_dir)
        target = root.resolve()

        inside = False
        with self._roots_lock:
            roots = tuple(self._project_roots)
        for allowed in roots:
            allowed_path = allowed.resolve()
            if target == allowed_path:
                continue
            try:
                common = os.path.commonpath(
                    [str(target), str(allowed_path)]
                )
            except (ValueError, OSError):
                continue
            if self.path_key(common) == self.path_key(allowed_path):
                inside = True
                break

        if not inside:
            raise ProjectError(
                "Отказ: каталог проекта находится вне известных "
                "каталогов проектов"
            )

        self.invalidate_autosave()

        # Удаление каталога не должно пересечься с фоновой записью
        # черновика. autosave проверяет эпоху под этим же lock, поэтому
        # после invalidation старый снимок уже не запишется.
        with self._write_lock:
            if target.exists():
                try:
                    shutil.rmtree(str(target))
                except OSError as exc:
                    raise ProjectError(
                        "Не удалось удалить проект: %s" % exc
                    )
            self._deactivate_project()
        return True

    # -------------------------------------------------- карта изменений
    @staticmethod
    def _draft_change_ranges(draft):
        if draft.change_ranges is not None:
            return draft.change_ranges
        return changed_line_ranges(
            draft.original_text,
            draft.current_text,
        ) or ()

    def _changed_line_ranges(self, original, current):
        """Diff строк: крупный текст считается в ProcessExecutor.

        TaskService-поток не должен держать GIL на difflib: иначе UI
        перестаёт получать heartbeat watchdog'а.
        """
        executor = self._process_executor
        size = len(str(original or "")) + len(str(current or ""))
        if (
            executor is not None
            and size >= _LINE_DIFF_PROCESS_THRESHOLD
            and executor.workers() > 1
            and can_spawn_processes()
        ):
            try:
                results = executor.map(
                    changed_line_ranges_job,
                    [(original, current)],
                    chunksize=1,
                    label="Карта изменений",
                )
                return results[0]
            except Exception:
                log.exception("Карта изменений: процессный diff недоступен")
        return changed_line_ranges(original, current)

    def _migrate_change_maps(
        self,
        project,
        text_maps,
        resolved_maps,
        marker,
    ) -> bool:
        """One-time backfill карт строк с backup и маркером."""
        try:
            backup_dir = self.repository.create_backup(project.root_dir)
        except ProjectError as exc:
            log.warning(
                "Проект %s: backup перед миграцией карт не создан; "
                "файлы черновиков не изменены: %s",
                project.id,
                exc,
            )
            return False

        complete = True
        for draft in text_maps:
            try:
                self._write_draft(project, draft)
            except Exception as exc:
                complete = False
                log.warning(
                    "Проект: не удалось сохранить карту изменений %s: %s",
                    draft.path,
                    exc,
                )
        for draft in resolved_maps:
            try:
                self._write_resolved_draft(
                    project,
                    draft,
                    saved_text=draft.saved_text,
                    saved_at=draft.saved_at,
                    change_ranges=draft.change_ranges,
                    allow_inactive=True,
                )
            except Exception as exc:
                complete = False
                log.warning(
                    "Проект: не удалось сохранить карту изменений %s: %s",
                    draft.tab_id or draft.root_path,
                    exc,
                )

        if not complete:
            log.warning(
                "Проект %s: миграция карт строк неполная, маркер не записан; "
                "backup %s",
                project.id,
                backup_dir.name,
            )
            return False

        try:
            write_json_atomic(
                marker,
                {
                    "version": 1,
                    "created_at": time.time(),
                    "backup": backup_dir.name,
                },
            )
        except Exception as exc:
            log.warning(
                "Проект %s: не удалось записать маркер миграции карт: %s",
                project.id,
                exc,
            )
            return False

        log.info(
            "Проект %s: one-time миграция карт строк, backup %s",
            project.id,
            backup_dir.name,
        )
        return True

    def _record_save_scope(
        self,
        project,
        kind,
        key,
        revision,
        base_text,
        current_text,
        suffix,
    ):
        """Запомнить секции, затронутые переходом от прошлого сохранения."""
        if project is None:
            return
        cache_key = (
            str(project.id),
            str(kind),
            str(key),
            int(revision),
        )
        with self._state_lock:
            if cache_key in self._save_scopes:
                return
        suffix = str(suffix or "").lower()
        if suffix in (".ltx", ".dltx"):
            try:
                sections = self.section_index.changed_sections(
                    "%s:%s" % (project.id, key),
                    base_text,
                    current_text,
                )
                full = False
            except Exception:
                sections = ()
                full = True
        else:
            sections = ()
            full = True
        with self._state_lock:
            if len(self._save_scopes) > 512:
                self._save_scopes.clear()
            self._save_scopes[cache_key] = (tuple(sections), bool(full))

    def save_event_scope(self, project_id, kind, key, revision):
        """Секции и признак полной пересборки для ``SavedDraft``."""
        cache_key = (
            str(project_id or ""),
            str(kind or ""),
            str(key or ""),
            int(revision or 0),
        )
        with self._state_lock:
            return self._save_scopes.get(cache_key, ((), True))

    def _migrate_delta_storage(
        self,
        project,
        text_drafts,
        resolved_drafts,
    ) -> bool:
        """One-time перевод старых полных черновиков в базу + дельту.

        Перед перезаписью создаётся backup. Если запись не удалась,
        старый черновик остаётся читаемым и будет мигрирован позже.
        """
        try:
            backup_dir = self.repository.create_backup(project.root_dir)
        except ProjectError as exc:
            log.warning(
                "Проект %s: backup перед миграцией дельт не создан; "
                "черновики не изменены: %s",
                project.id,
                exc,
            )
            return False

        complete = True
        for draft in text_drafts:
            try:
                if not self._persist_text_draft(
                    project,
                    draft,
                    allow_inactive=True,
                ):
                    complete = False
                    continue
                legacy_path = getattr(
                    draft,
                    "_legacy_storage_path",
                    None,
                )
                if legacy_path is not None:
                    target = self.draft_store.text_target(
                        project.root_dir,
                        draft.path,
                    )
                    if self.path_key(legacy_path) != self.path_key(target):
                        try:
                            Path(legacy_path).unlink()
                        except OSError:
                            pass
            except Exception as exc:
                complete = False
                log.warning(
                    "Проект: не удалось перевести черновик в дельту %s: %s",
                    draft.path,
                    exc,
                )
        for draft in resolved_drafts:
            try:
                if not self._write_resolved_draft(
                    project,
                    draft,
                    saved_text=draft.saved_text,
                    saved_at=draft.saved_at,
                    change_ranges=draft.change_ranges,
                    allow_inactive=True,
                ):
                    complete = False
            except Exception as exc:
                complete = False
                log.warning(
                    "Проект: не удалось перевести resolved-черновик "
                    "в дельту %s: %s",
                    draft.tab_id or draft.root_path,
                    exc,
                )
        if complete:
            log.info(
                "Проект %s: one-time миграция черновиков в дельту, backup %s",
                project.id,
                backup_dir.name,
            )
        else:
            log.warning(
                "Проект %s: миграция черновиков в дельту неполная, backup %s",
                project.id,
                backup_dir.name,
            )
        return complete

    # -------------------------------------------------- черновики
    def update_draft(
        self,
        path,
        text: str,
        original_text=None,
    ) -> ProjectDraft:
        # Правка меняет только словари проекта; файловый ввод-вывод
        # сериализуется отдельным замком, чтобы не блокировать UI на
        # время записи многомегабайтного черновика.
        with self._state_lock:
            return self._update_draft_locked(
                path,
                text,
                original_text=original_text,
            )

    def _update_draft_locked(
        self,
        path,
        text: str,
        original_text=None,
    ) -> ProjectDraft:
        project = self._require_active()
        path = Path(path)
        key = self.path_key(path)
        draft = project.drafts.get(key)

        new_text = str(text or "")

        if draft is None:
            self._cancel_deferred_delete_locked(
                self.draft_store.text_target(project.root_dir, path)
            )
            if original_text is not None:
                original = str(original_text)
            elif path.is_file():
                original = (
                    read_xml_text(path)
                    if path.suffix.lower() == ".xml"
                    else read_text_safe(path)
                )
            else:
                original = ""
            draft = ProjectDraft(
                path=path,
                original_text=original,
                current_text=new_text,
                saved_text=original,
                is_new=not path.is_file(),
                revision=0,
                updated_at=time.time(),
                saved_at=0.0,
            )
            project.drafts[key] = draft
            self._bump_content_revision()
            self._invalidate_preview_cache(path)
        elif draft.current_text != new_text:
            draft.current_text = new_text
            draft.revision += 1
            draft.updated_at = time.time()
            draft.change_ranges = None
            self._bump_content_revision()
            self._invalidate_preview_cache(path)

        return draft

    def save_draft(
        self,
        path,
        text: Optional[str] = None,
        *,
        defer_change_map: bool = False,
    ) -> ProjectDraft:
        """Записать текстовый черновик.

        По умолчанию карта строк считается сразу (для app-вызовов и
        тестов). UI Ctrl+S передаёт ``defer_change_map=True`` и считает
        diff в :meth:`refresh_change_map` в фоне.

        Запись идёт по снимку черновика: если во время сериализации
        пользователь успел изменить текст, устаревший снимок не
        затирает более свежий, а отметка ``saved_text`` ставится только
        для реально записанной ревизии.
        """
        project = self._require_active()
        draft = self.update_draft(
            path,
            text if text is not None else self.get_text(path) or "",
        )
        saved_at = time.time()
        with self._state_lock:
            if self.active is not project:
                return draft
            current = project.drafts.get(self.path_key(draft.path))
            if current is not draft:
                return draft
            revision = int(draft.revision)
        self._persist_text_draft(
            project,
            draft,
            revision=revision,
            saved_at=saved_at,
            defer_change_map=defer_change_map,
            mark_saved=True,
        )
        return draft

    def stage_text_draft(
        self,
        path,
        text: str,
        original_text=None,
    ):
        """Зафиксировать неизменяемый снимок черновика для worker'а.

        Возвращает ``(target, payload, revision, saved_at)``. Здесь нет
        сериализации дельты и пересчёта секций: иначе Ctrl+S снова
        выполнял бы тяжёлую работу в UI-потоке. Payload — компактный
        снимок; полный payload строится в :meth:`write_staged_draft`.
        """
        with self._state_lock:
            project = self._require_active()
            draft = self._update_draft_locked(
                path,
                text,
                original_text=original_text,
            )
            saved_at = time.time()
            revision = int(draft.revision)
            target = self.draft_store.text_target(
                project.root_dir,
                draft.path,
            )
            snapshot = _StagedTextDraft(
                draft.current_text,
                saved_at,
                draft.change_ranges,
            )
            return target, snapshot, revision, saved_at

    def write_staged_draft(self, path, target, payload, revision) -> bool:
        """Записать снимок, если черновик не изменился с момента подготовки.

        Проверка ревизии, цели записи и запись выполняются под замком
        записи проекта: автосохранение или новая правка не могут
        вклиниться и записать устаревший текст поверх свежего, а запись
        после смены проекта не попадёт в каталог чужого проекта.
        """
        with self._state_lock:
            project = self.active
            if project is None:
                return False
            draft = project.drafts.get(self.path_key(path))
            # Черновик удалён или изменён после подготовки снимка:
            # не воскрешаем его старым текстом.
            if draft is None or int(draft.revision) != int(revision):
                return False
        if isinstance(payload, _StagedTextDraft):
            # Тяжёлая часть (дельта + section-scope) выполняется здесь,
            # уже в worker'е. ``prepared`` затем передаётся в единый
            # писатель, чтобы не обходить канонический путь сохранения.
            prepared = self._prepare_text_draft_write(
                project,
                draft,
                revision=revision,
                saved_text=payload.saved_text,
                saved_at=payload.saved_at,
                change_ranges=payload.change_ranges,
                defer_change_map=True,
            )
            if prepared is None:
                return False
            _snapshot, prepared_target, prepared_payload, _rev, _at, _r = (
                prepared
            )
            if self.path_key(prepared_target) != self.path_key(target):
                return False
            return self._persist_text_draft(
                project,
                draft,
                revision=revision,
                prepared=(prepared_target, prepared_payload),
            )
        return self._persist_text_draft(
            project,
            draft,
            revision=revision,
            prepared=(target, payload),
        )

    @heavy_operation("ProjectService.refresh_change_map")
    def refresh_change_map(self, path, revision) -> bool:
        """Пересчитать карту строк текстового черновика в фоне.

        ``revision`` фиксирует сохранённую версию: если пользователь
        успел изменить файл, карта для старой версии не пишется.
        """
        with self._state_lock:
            project = self._require_active()
            draft = self.get_draft(path)
            if (
                draft is None
                or int(draft.revision) != int(revision)
                or draft.change_ranges is not None
            ):
                return False
            original = str(draft.original_text or "")
            current = str(draft.current_text or "")

        change_ranges = self._changed_line_ranges(original, current) or ()
        return self._persist_text_draft(
            project,
            draft,
            revision=revision,
            change_ranges=change_ranges,
        )

    @heavy_operation("ProjectService.refresh_resolved_change_map")
    def refresh_resolved_change_map(self, tab_id, revision) -> bool:
        """Пересчитать карту строк resolved-черновика в фоне."""
        with self._state_lock:
            project = self._require_active()
            draft = self.get_resolved_draft(tab_id)
            if draft is None or int(draft.revision) != int(revision):
                return False
            if draft.change_ranges:
                return False
            original = str(draft.original_text or "")
            current = str(draft.current_text or "")
            if original == current:
                return False
            line_sources = tuple(draft.line_sources or ())
            saved_text = draft.saved_text
            saved_at = draft.saved_at

        ranges = self._changed_line_ranges(original, current)
        if (
            ranges is None
            and Path(draft.root_path).suffix.lower() != ".xml"
        ):
            ranges = _semantic_resolved_change_ranges(
                original,
                current,
                line_sources,
                process_executor=self._process_executor,
            )
        change_ranges = ranges or ()
        return self._write_resolved_draft(
            project,
            draft,
            saved_text=saved_text,
            saved_at=saved_at,
            change_ranges=change_ranges,
            revision=revision,
        )

    def mark_draft_saved(self, path, revision, saved_at=None) -> bool:
        """Зафиксировать успешную фоновую запись в памяти проекта."""
        with self._state_lock:
            draft = self.get_draft(path)
            if draft is None or int(draft.revision) != int(revision):
                return False
            draft.saved_text = draft.current_text
            draft.saved_at = (
                time.time() if saved_at is None else float(saved_at)
            )
            return True

    def mark_drafts_saved(self, entries) -> bool:
        """Атомарно отметить пачку записанных черновиков.

        ``entries`` — последовательность ``(path, revision, saved_at)``.
        Если хотя бы один черновик изменился после подготовки снимка,
        не отмечается ни один: частично сохранённая пачка не должна
        выглядеть сохранённой.
        """
        items = list(entries)
        with self._state_lock:
            project = self.active
            if project is None:
                return False
            snapshots = {}
            for path, revision, _saved_at in items:
                draft = project.draft(path)
                if draft is None or int(draft.revision) != int(revision):
                    return False
                snapshots[(self.path_key(path), int(revision))] = (
                    draft.saved_text,
                    draft.saved_at,
                )
        marked = []
        for path, revision, saved_at in items:
            if not self.mark_draft_saved(path, revision, saved_at):
                with self._state_lock:
                    project = self.active
                    if project is not None:
                        for marked_path, marked_rev in reversed(marked):
                            draft = project.draft(marked_path)
                            if (
                                draft is None
                                or int(draft.revision) != int(marked_rev)
                            ):
                                continue
                            old_text, old_at = snapshots[
                                (self.path_key(marked_path), int(marked_rev))
                            ]
                            draft.saved_text = old_text
                            draft.saved_at = old_at
                return False
            marked.append((path, revision))
        return True

    def restore_draft(self, draft: ProjectDraft) -> ProjectDraft:
        """Вернуть снимок черновика (откат транзакции)."""
        project = self._require_active()
        with self._state_lock:
            self._cancel_deferred_delete_locked(
                self.draft_store.text_target(project.root_dir, draft.path)
            )
            project.drafts[self.path_key(draft.path)] = draft
            self._bump_content_revision()
            self._clear_overlay_cache()
        self._invalidate_preview_cache(draft.path)
        self._write_draft(project, draft)
        return draft

    def rollback_text_draft(
        self,
        path,
        snapshot: Optional[ProjectDraft],
        revision,
        expected_project=None,
    ) -> bool:
        """Откатить staged-черновик, если он не изменился после stage.

        Возвращает ``False``, если проект/черновик сменился или
        пользователь успел изменить черновик после подготовки снимка:
        более новая правка не должна затираться откатом пачки.
        """
        key = self.path_key(path)
        with self._write_lock:
            with self._state_lock:
                project = self.active
                if project is None:
                    return False
                if (
                    expected_project is not None
                    and project is not expected_project
                ):
                    return False
                draft = project.drafts.get(key)
                if draft is None or int(draft.revision) != int(revision):
                    return False
                target = self.draft_store.text_target(
                    project.root_dir,
                    draft.path,
                )
                self._cancel_deferred_delete_locked(target)
                if snapshot is None:
                    project.drafts.pop(key, None)
                    restore_draft = None
                else:
                    restore_draft = snapshot
                    project.drafts[key] = restore_draft
                self._bump_content_revision()
                self._clear_overlay_cache()
            if restore_draft is None:
                self.draft_store.delete_target(target)
            else:
                self._write_draft(project, restore_draft)
        self._invalidate_preview_cache(path)
        return True

    @heavy_operation("ProjectService.autosave")
    def autosave(
        self,
        expected_project=None,
        should_stop=None,
    ) -> List[SavedDraft]:
        """Записать грязные черновики.

        ``expected_project`` фиксирует проект, для которого запущен проход:
        если активный проект сменился, проход ничего не делает. ``epoch``
        защищает от записи старого снимка после close/flush или смены
        проекта. ``should_stop`` — кооперативная отмена.
        """
        try:
            return self._autosave_pass(
                expected_project=expected_project,
                should_stop=should_stop,
            )
        finally:
            # Удаления, отложенные из UI, разбираются здесь: write-lock
            # уже свободен или освободится сразу после прохода.
            try:
                self._drain_pending_deletes()
            except Exception:
                log.exception(
                    "Проект: не удалось убрать отложенные файлы черновиков"
                )

    @heavy_operation("ProjectService._autosave_pass")
    def _autosave_pass(
        self,
        expected_project=None,
        should_stop=None,
    ) -> List[SavedDraft]:
        saved: List[SavedDraft] = []
        self._drain_pending_deletes()

        # Снимок списков — под state-lock. Сама запись идёт под
        # write-lock, чтобы не держать блокировку состояния на время
        # сериализации десятков мегабайт (иначе UI встанет).
        with self._state_lock:
            project = self._require_active()
            if (
                expected_project is not None
                and project is not expected_project
            ):
                return []
            epoch = self._autosave_epoch
            drafts = [
                (draft, int(draft.revision))
                for draft in project.drafts.values()
                if draft.is_dirty
            ]
            assets = [
                (draft, int(draft.revision))
                for draft in project.assets.values()
                if draft.is_dirty
            ]
            resolved = [
                (draft, int(draft.revision))
                for draft in project.resolved_drafts.values()
                if draft.is_dirty
            ]

        def stopped():
            return bool(should_stop is not None and should_stop())

        # Отметки в памяти откатываются, если проход завершился общей
        # ошибкой: частично записанная пачка не должна считаться
        # сохранённой в проекте.
        undo = []

        def mark_text(draft, key, revision, text, saved_at, change_ranges):
            with self._state_lock:
                if project.drafts.get(key) is not draft:
                    # Черновик удалён во время записи: не публикуем
                    # событие о восстановленном файле.
                    return
                old = (
                    draft.saved_text,
                    draft.saved_at,
                    draft.change_ranges,
                )
                if int(draft.revision) != revision:
                    # Пока шла запись, пользователь изменил черновик.
                    # Диск получил старый снимок, но событие о сохранении
                    # текущей ревизии публиковать нельзя.
                    return
                draft.change_ranges = change_ranges
                if draft.current_text != text:
                    return
                draft.saved_text = text
                draft.saved_at = saved_at
                if (
                    draft.saved_text,
                    draft.saved_at,
                    draft.change_ranges,
                ) != old:
                    undo.append(("text", draft, old))
                sections, full = self.save_event_scope(
                    project.id,
                    "file",
                    key,
                    revision,
                )
                saved.append(
                    SavedDraft(
                        kind="file",
                        key=key,
                        path=draft.path,
                        revision=int(revision),
                        size=len(text),
                        sections=sections,
                        full=full,
                    )
                )

        def mark_asset(draft, key, revision, data, saved_at):
            with self._state_lock:
                if project.assets.get(key) is not draft:
                    return
                if int(draft.revision) != revision:
                    return
                if draft.current_bytes != data:
                    return
                old = (draft.saved_bytes, draft.saved_at)
                draft.saved_bytes = data
                draft.saved_at = saved_at
                if (draft.saved_bytes, draft.saved_at) != old:
                    undo.append(("asset", draft, old))
                saved.append(
                    SavedDraft(
                        kind="asset",
                        key=key,
                        path=draft.path,
                        revision=int(revision),
                        size=len(data),
                        sections=(),
                        full=True,
                    )
                )

        def mark_resolved(
            draft,
            key,
            revision,
            text,
            saved_at,
            change_ranges,
        ):
            with self._state_lock:
                if project.resolved_drafts.get(key) is not draft:
                    return
                old = (
                    draft.saved_text,
                    draft.saved_at,
                    draft.change_ranges,
                )
                if int(draft.revision) != revision:
                    return
                draft.change_ranges = change_ranges
                if draft.current_text != text:
                    return
                draft.saved_text = text
                draft.saved_at = saved_at
                if (
                    draft.saved_text,
                    draft.saved_at,
                    draft.change_ranges,
                ) != old:
                    undo.append(("resolved", draft, old))
                sections, full = self.save_event_scope(
                    project.id,
                    "resolved",
                    key,
                    revision,
                )
                saved.append(
                    SavedDraft(
                        kind="resolved",
                        key=key,
                        path=draft.root_path,
                        revision=int(draft.revision),
                        size=len(text),
                        sections=sections,
                        full=full,
                    )
                )

        try:
            for draft, revision in drafts:
                if stopped():
                    break
                key = self.path_key(draft.path)
                with self._state_lock:
                    if project.drafts.get(key) is not draft:
                        continue
                    if int(draft.revision) != revision:
                        continue
                    snapshot = copy.copy(draft)
                text = str(snapshot.current_text or "")
                saved_at = time.time()
                change_ranges = snapshot.change_ranges
                if change_ranges is None:
                    change_ranges = self._changed_line_ranges(
                        snapshot.original_text,
                        text,
                    ) or ()
                wrote = self._persist_text_draft(
                    project,
                    draft,
                    revision=revision,
                    saved_text=text,
                    saved_at=saved_at,
                    change_ranges=change_ranges,
                    update_change_ranges=False,
                    can_write=lambda: self._autosave_can_write(
                        project,
                        epoch,
                    ),
                )
                if not wrote:
                    if not self._autosave_can_write(project, epoch):
                        return saved
                    continue
                mark_text(
                    draft,
                    key,
                    revision,
                    text,
                    saved_at,
                    change_ranges,
                )

            for draft, revision in assets:
                if stopped():
                    break
                key = self.path_key(draft.path)
                with self._write_lock:
                    with self._state_lock:
                        if not self._autosave_can_write(project, epoch):
                            return saved
                        if project.assets.get(key) is not draft:
                            continue
                        if int(draft.revision) != revision:
                            continue
                        data = bytes(draft.current_bytes)
                        saved_at = time.time()
                    wrote = self._write_asset_draft(
                        project,
                        draft,
                        saved_bytes=data,
                        saved_at=saved_at,
                        revision=revision,
                        can_write=lambda: self._autosave_can_write(
                            project,
                            epoch,
                        ),
                    )
                if not wrote:
                    if not self._autosave_can_write(project, epoch):
                        return saved
                    continue
                mark_asset(draft, key, revision, data, saved_at)

            for draft, revision in resolved:
                if stopped():
                    break
                text = str(draft.current_text or "")
                saved_at = time.time()
                key = resolved_key(draft.tab_id, draft.root_path)
                change_ranges = draft.change_ranges
                if change_ranges is None:
                    change_ranges = self._changed_line_ranges(
                        draft.original_text,
                        text,
                    ) or ()
                wrote = self._write_resolved_draft(
                    project,
                    draft,
                    saved_text=text,
                    saved_at=saved_at,
                    change_ranges=change_ranges,
                    revision=revision,
                    can_write=lambda: self._autosave_can_write(
                        project,
                        epoch,
                    ),
                )
                if not wrote:
                    if not self._autosave_can_write(project, epoch):
                        return saved
                    continue
                mark_resolved(
                    draft,
                    key,
                    revision,
                    text,
                    saved_at,
                    change_ranges,
                )
        except BaseException:
            with self._state_lock:
                for kind, draft, old in reversed(undo):
                    if kind == "asset":
                        draft.saved_bytes, draft.saved_at = old
                    else:
                        (
                            draft.saved_text,
                            draft.saved_at,
                            draft.change_ranges,
                        ) = old
            raise

        return saved

    def invalidate_autosave(self) -> None:
        """Запретить фоновым проходам писать после этой точки."""
        with self._state_lock:
            self._autosave_epoch += 1

    def _autosave_can_write(self, project, epoch) -> bool:
        """Проверка под state-lock: проход всё ещё для того проекта."""
        return (
            self._autosave_epoch == epoch
            and self.active is project
        )

    def _queue_deferred_delete(self, target) -> None:
        key = self.path_key(target)
        with self._state_lock:
            self._pending_deletes[key] = Path(target)

    def _cancel_deferred_delete_locked(self, target) -> None:
        # Вызывается под state-lock: новый черновик по тому же пути
        # отменяет отложенное удаление старого файла.
        self._pending_deletes.pop(self.path_key(target), None)

    def _remove_or_defer(self, mutate) -> bool:
        """Удалить черновик сейчас или атомарно отложить удаление.

        ``mutate`` вызывается под ``state-lock``: он убирает черновик из
        проекта и возвращает target либо ``None``. Если write-lock занят,
        target попадает в очередь до отпускания state-lock. Поэтому
        параллельный ``update_draft`` либо видит очередь и отменяет её,
        либо выполняется до remove и сам становится объектом удаления —
        окна, где новый черновик остаётся без защиты, нет.
        """
        if self._write_lock.acquire(blocking=False):
            try:
                with self._state_lock:
                    target = mutate()
                if target is None:
                    return False
                self.draft_store.delete_target(target)
                return True
            finally:
                self._write_lock.release()

        with self._state_lock:
            target = mutate()
            if target is None:
                return False
            self._pending_deletes[self.path_key(target)] = Path(target)
        return True

    def _drain_pending_deletes(self) -> None:
        """Убрать отложенные файлы под write-lock (фоновый поток)."""
        while True:
            with self._write_lock:
                with self._state_lock:
                    if not self._pending_deletes:
                        return
                    targets = list(self._pending_deletes.values())
                    self._pending_deletes.clear()
                for target in targets:
                    self.draft_store.delete_target(target)

    def has_pending_cleanup(self) -> bool:
        with self._state_lock:
            return bool(self._pending_deletes)

    def flush(self) -> List[SavedDraft]:
        if self.active is None:
            self._drain_pending_deletes()
            return []
        return self.autosave()

    def get_text(self, path) -> Optional[str]:
        with self._state_lock:
            if self.active is None:
                return None
            draft = self.active.draft(path)
            return draft.current_text if draft is not None else None

    def get_draft(self, path) -> Optional[ProjectDraft]:
        with self._state_lock:
            if self.active is None:
                return None
            return self.active.draft(path)

    def remove_draft(self, path) -> bool:
        project = self._require_active()
        key = self.path_key(path)

        def mutate():
            if self.active is not project:
                return None
            draft = project.drafts.pop(key, None)
            if draft is None:
                return None
            self._bump_content_revision()
            self.invalidate_autosave()
            self._clear_overlay_cache()
            return self.draft_store.text_target(project.root_dir, path)

        if not self._remove_or_defer(mutate):
            return False
        self._invalidate_preview_cache(path)
        return True

    def changed_paths(self) -> List[Path]:
        """Файлы, изменения которых влияют на резолв и кэш."""
        paths = []
        for draft in self.changed_drafts():
            paths.append(Path(draft.path))
        for draft in self.changed_resolved_drafts():
            paths.append(Path(draft.root_path))
        for draft in self.changed_asset_drafts():
            paths.append(Path(draft.path))
        return paths

    def changed_drafts(self) -> List[ProjectDraft]:
        with self._state_lock:
            if self.active is None:
                return []
            return [
                draft
                for draft in self.active.drafts.values()
                if draft.has_changes
            ]

    def dirty_drafts(self) -> List[ProjectDraft]:
        with self._state_lock:
            if self.active is None:
                return []
            return [
                draft
                for draft in self.active.drafts.values()
                if draft.is_dirty
            ]

    # -------------------------------------------------- двоичные черновики
    def update_asset_draft(
        self,
        path,
        data: bytes,
        is_new: Optional[bool] = None,
    ) -> ProjectAssetDraft:
        """Обновить двоичный черновик в памяти (без записи в проект)."""
        with self._state_lock:
            return self._update_asset_draft_locked(path, data, is_new)

    def _update_asset_draft_locked(self, path, data, is_new=None):
        project = self._require_active()
        path = Path(path)
        key = self.path_key(path)
        draft = project.assets.get(key)
        payload = bytes(data or b"")

        if draft is None:
            self._cancel_deferred_delete_locked(
                self.draft_store.asset_target(project.root_dir, path)
            )
            if path.is_file():
                try:
                    original = path.read_bytes()
                except OSError:
                    original = b""
                original_sha1 = hashlib.sha1(original).hexdigest()
                saved = original
                new_flag = False
            else:
                original_sha1 = ""
                saved = b""
                new_flag = True

            if is_new is not None:
                new_flag = bool(is_new)

            draft = ProjectAssetDraft(
                path=path,
                original_sha1=original_sha1,
                current_bytes=payload,
                saved_bytes=saved,
                is_new=new_flag,
                revision=0,
                updated_at=time.time(),
                saved_at=0.0,
            )
            project.assets[key] = draft
            self._bump_content_revision()
            self._clear_overlay_cache()
        elif draft.current_bytes != payload:
            draft.current_bytes = payload
            draft.current_sha1_cached = hashlib.sha1(payload).hexdigest()
            draft.revision += 1
            draft.updated_at = time.time()
            if is_new is not None:
                draft.is_new = bool(is_new)
            self._bump_content_revision()
            self._clear_overlay_cache()
            self._invalidate_preview_cache(path)

        return draft

    def save_asset_draft(
        self,
        path,
        data: Optional[bytes] = None,
    ) -> ProjectAssetDraft:
        """Обновить и записать двоичный черновик одним вызовом.

        Если передан ``data``, черновик обновляется в памяти и сразу
        пишется в каталог проекта. Запись идёт по снимку ревизии: более
        новая правка, пришедшая во время сериализации, не затирается
        устаревшим снимком.
        """
        project = self._require_active()
        key = self.path_key(path)
        with self._state_lock:
            existing = project.assets.get(key)
            if data is None:
                if existing is None:
                    raise ProjectError(
                        "Двоичный черновик не найден: %s" % path
                    )
                draft = existing
            else:
                draft = self._update_asset_draft_locked(path, data)
            saved_at = time.time()
            revision = int(draft.revision)
            snapshot = copy.copy(draft)
            current_bytes = bytes(snapshot.current_bytes)
        wrote = self._write_asset_draft(
            project,
            draft,
            saved_bytes=current_bytes,
            saved_at=saved_at,
            revision=revision,
        )
        if wrote:
            with self._state_lock:
                if (
                    self.active is project
                    and project.assets.get(key) is draft
                    and int(draft.revision) == revision
                ):
                    draft.saved_bytes = current_bytes
                    draft.saved_at = saved_at
        return draft

    def get_asset_draft(self, path) -> Optional[ProjectAssetDraft]:
        with self._state_lock:
            if self.active is None:
                return None
            return self.active.assets.get(self.path_key(path))

    def get_asset_bytes(self, path) -> Optional[bytes]:
        draft = self.get_asset_draft(path)
        return draft.current_bytes if draft is not None else None

    def remove_asset_draft(self, path) -> bool:
        project = self._require_active()
        key = self.path_key(path)

        def mutate():
            if self.active is not project:
                return None
            draft = project.assets.pop(key, None)
            if draft is None:
                return None
            self._bump_content_revision()
            self._clear_overlay_cache()
            self.invalidate_autosave()
            return self.draft_store.asset_target(project.root_dir, path)

        if not self._remove_or_defer(mutate):
            return False
        self._invalidate_preview_cache(path)
        return True

    def changed_asset_drafts(self) -> List[ProjectAssetDraft]:
        with self._state_lock:
            if self.active is None:
                return []
            return [
                draft
                for draft in self.active.assets.values()
                if draft.has_changes
            ]

    def dirty_asset_drafts(self) -> List[ProjectAssetDraft]:
        with self._state_lock:
            if self.active is None:
                return []
            return [
                draft
                for draft in self.active.assets.values()
                if draft.is_dirty
            ]

    # -------------------------------------------------- resolved-черновики
    def update_resolved_draft(
        self,
        tab_id,
        root_path,
        title,
        original_text,
        current_text,
        line_sources=None,
        sources_edit=None,
    ) -> ProjectResolvedDraft:
        project = self._require_active()
        key = resolved_key(tab_id, root_path)
        if not key:
            raise ProjectError(
                "Не задан идентификатор resolved-черновика"
            )
        original_text = str(original_text or "")
        raw_current = str(current_text or "")
        current_text = collapse_duplicated_text(
            raw_current,
            original_text,
        )
        if current_text != raw_current:
            logging.getLogger(__name__).warning(
                "Resolved-черновик %s получил двойной текст; "
                "оставлена одна половина.\n%s",
                tab_id,
                "".join(traceback.format_stack(limit=12)),
            )

        with self._state_lock:
            draft = project.resolved_drafts.get(key)
            if draft is None:
                draft = ProjectResolvedDraft(
                    root_path=Path(root_path),
                    title=str(title or ""),
                    original_text=original_text,
                    current_text=current_text,
                    saved_text=original_text,
                    tab_id=str(tab_id or ""),
                    line_sources=tuple(line_sources or ()),
                    revision=1,
                    updated_at=time.time(),
                )
                self._cancel_deferred_delete_locked(
                    self.draft_store.resolved_target(
                        project.root_dir,
                        draft,
                        existing=self._resolved_draft_files.get(key),
                    )
                )
                project.resolved_drafts[key] = draft
                self._bump_content_revision()
            else:
                content_changed = draft.current_text != current_text
                if line_sources is not None:
                    # Не сравниваем миллион источников в UI-потоке:
                    # новая последовательность считается изменением.
                    # Одиночную вставку/удаление можно применить к
                    # уже сжатой карте без полной пересборки.
                    if self.draft_store.update_line_sources(
                        draft,
                        line_sources,
                        sources_edit,
                    ):
                        content_changed = True
                draft.current_text = current_text
                draft.title = str(title or draft.title)
                if content_changed:
                    draft.change_ranges = None
                    self._bump_content_revision()
                    draft.revision += 1
                    draft.updated_at = time.time()

        self._invalidate_preview_cache(Path(root_path))
        return draft

    def save_resolved_draft(
        self,
        tab_id,
        text: Optional[str] = None,
        *,
        defer_change_map: bool = False,
    ) -> ProjectResolvedDraft:
        """Записать resolved-черновик.

        По умолчанию карта строк считается сразу. UI Ctrl+S передаёт
        ``defer_change_map=True`` и считает diff в фоне.
        """
        project = self._require_active()
        key = resolved_key(tab_id)
        with self._state_lock:
            draft = project.resolved_drafts.get(key) if key else None
            if draft is None:
                raise ProjectError(
                    "Resolved-черновик не найден: %s" % tab_id
                )
            if text is not None:
                next_text = collapse_duplicated_text(
                    str(text),
                    draft.original_text,
                )
                content_changed = next_text != draft.current_text
                if content_changed:
                    draft.change_ranges = None
                    self._bump_content_revision()
                    draft.revision += 1
                    draft.updated_at = time.time()
                    draft.current_text = next_text
            saved_text = draft.current_text
        saved_at = time.time()
        written = self._write_resolved_draft(
            project,
            draft,
            saved_text=saved_text,
            saved_at=saved_at,
            defer_change_map=defer_change_map,
        )
        if written:
            with self._state_lock:
                if draft.current_text == saved_text:
                    draft.saved_text = saved_text
                    draft.saved_at = saved_at
        return draft

    def get_resolved_text(self, tab_id) -> Optional[str]:
        draft = self.get_resolved_draft(tab_id)
        return draft.current_text if draft is not None else None

    def get_resolved_draft(self, tab_id) -> Optional[ProjectResolvedDraft]:
        key = resolved_key(tab_id)
        if not key:
            return None
        with self._state_lock:
            if self.active is None:
                return None
            return self.active.resolved_drafts.get(key)

    def remove_resolved_draft(self, tab_id) -> bool:
        project = self._require_active()
        key = resolved_key(tab_id)
        if not key:
            return False

        def mutate():
            if self.active is not project:
                return None
            draft = project.resolved_drafts.pop(key, None)
            if draft is None:
                return None
            self._bump_content_revision()
            self.invalidate_autosave()
            self._clear_overlay_cache()
            target = self._resolved_draft_files.pop(key, None)
            if target is None:
                target = self.draft_store.resolved_target(
                    project.root_dir,
                    draft,
                )
            return target

        return self._remove_or_defer(mutate)

    def changed_resolved_drafts(self) -> List[ProjectResolvedDraft]:
        with self._state_lock:
            if self.active is None:
                return []
            return [
                draft
                for draft in self.active.resolved_drafts.values()
                if draft.has_changes
            ]

    def dirty_resolved_drafts(self) -> List[ProjectResolvedDraft]:
        with self._state_lock:
            if self.active is None:
                return []
            return [
                draft
                for draft in self.active.resolved_drafts.values()
                if draft.is_dirty
            ]

    # -------------------------------------------------- статус
    def has_changes(self) -> bool:
        """Есть ли изменения относительно исходных файлов."""
        return bool(
            self.changed_drafts()
            or self.changed_resolved_drafts()
            or self.changed_asset_drafts()
        )

    def has_dirty(self) -> bool:
        """Есть ли изменения, ещё не записанные в каталог проекта."""
        return bool(
            self.dirty_drafts()
            or self.dirty_resolved_drafts()
            or self.dirty_asset_drafts()
        )

    def status_text(self, pending_resolved=()) -> str:
        state = self.session.state()
        if state is None:
            return "Проект: не создан"
        changed = (
            len(self.changed_drafts())
            + len(self.changed_resolved_drafts())
            + len(self.changed_asset_drafts())
        )
        dirty_resolved = self.dirty_resolved_drafts()
        dirty_resolved_keys = {
            resolved_key(draft.tab_id, draft.root_path)
            for draft in dirty_resolved
        }
        # Правка resolved-документа применяется в фоне: до фиксации в
        # черновике она уже является несохранённым изменением. Тот же
        # документ не считаем дважды, если он уже dirty.
        pending_keys = {
            resolved_key(tab_id)
            for tab_id in (pending_resolved or ())
        }
        pending_keys.discard("")
        pending_only = len(pending_keys - dirty_resolved_keys)
        dirty = (
            len(self.dirty_drafts())
            + len(dirty_resolved)
            + len(self.dirty_asset_drafts())
            + pending_only
        )
        mode = normalize_save_mode(state.save_mode or "root")
        xml_mode = str(state.xml_patch_mode or "xml")
        xml_mode = _XML_MODE_LABELS.get(xml_mode, xml_mode)
        return (
            "Проект: %s | LTX: %s | XML: %s | изменённых файлов: %d | "
            "несохранённых: %d"
            % (
                state.name,
                mode,
                xml_mode,
                changed,
                dirty,
            )
        )

    # -------------------------------------------------- предпросмотр
    def _create_preview_builder(self):
        # Локальный импорт разрывает цикл app.projects <-> app.patching.
        from app.patching.preview import ProjectPreviewBuilder

        return ProjectPreviewBuilder(
            self.asset_registry,
            self.file_readers,
            process_executor=self._process_executor,
            cache_service=self._cache_service,
        )

    def invalidate_preview_cache(self):
        """Сбросить кэш предпросмотра (например, после смены типов)."""
        self.preview_builder.invalidate()

    def _invalidate_preview_cache(self, path=None):
        self.preview_builder.invalidate(path)

    @heavy_operation("ProjectService._capture_preview_snapshot")
    def _capture_preview_snapshot(
        self,
        expected_project=None,
        *,
        missing_ok=False,
    ):
        """Единственная точка снятия снимка для preview и commit."""
        from app.patching.preview import PreviewSnapshot

        project, state = self.session.snapshot()
        if project is None or state is None:
            if missing_ok or expected_project is not None:
                return None
            raise ProjectError("Проект не создан")
        if expected_project is not None and project is not expected_project:
            return None
        with self._state_lock:
            return PreviewSnapshot.capture(
                project,
                save_mode=state.save_mode,
                xml_patch_mode=state.xml_patch_mode,
                module_settings=state.module_settings,
                content_revision=self.content_revision,
            )

    @heavy_operation("ProjectService.build_preview")
    def build_preview(
        self,
        patch_services,
        forest,
        log=None,
        expected_project=None,
    ):
        """Собрать предпросмотр по снимку активного проекта.

        ``patch_services`` — узкий патч-компонент, а не широкий
        композиционный объект. ``expected_project`` — проект, для которого
        запущен фон: если активный проект сменился, возвращается ``None``.
        """
        snapshot = self._capture_preview_snapshot(expected_project)
        if snapshot is None:
            if expected_project is not None:
                return None
            raise ProjectError("Проект не создан")
        # Предпросмотр собирается в фоновой задаче: здесь можно
        # досчитать карты для ещё не сохранённых правок, не блокируя UI.
        for draft in snapshot.drafts:
            if draft.change_ranges is None:
                draft.change_ranges = self._draft_change_ranges(draft)
        for draft in snapshot.resolved_drafts:
            if draft.change_ranges is None:
                draft.change_ranges = self._draft_change_ranges(draft)
        return self.preview_builder.build(
            patch_services,
            forest,
            snapshot,
            log=log,
        )

    @heavy_operation("ProjectService.preview_revision_token")
    def preview_revision_token(self, snapshot_id="") -> str:
        """Токен текущего состояния проекта для проверки предпросмотра.

        Использует тот же снимок и алгоритм, что и сборка предпросмотра,
        поэтому совпадает с ``ProjectPatchPreview.revision_token``, пока
        проект и снимок VFS не изменились.
        """
        snapshot = self._capture_preview_snapshot(missing_ok=True)
        if snapshot is None:
            return ""
        return snapshot.revision_token(snapshot_id)

    def _require_active(self) -> Project:
        return self.session.require_active()

    def _project_current_locked(
        self,
        project: Project,
        allow_inactive: bool = False,
    ) -> bool:
        if self.active is project:
            return True
        return bool(allow_inactive and self.active is None)

    def _prepare_text_draft_write(
        self,
        project: Project,
        draft: ProjectDraft,
        *,
        revision=None,
        saved_text=None,
        saved_at=None,
        change_ranges=None,
        defer_change_map=False,
        mark_saved=False,
        prepared=None,
        allow_inactive=False,
        can_write=None,
    ):
        """Подготовить снимок и payload текстового черновика без I/O."""
        with self._state_lock:
            if not self._project_current_locked(project, allow_inactive):
                return None
            key = self.path_key(draft.path)
            if project.drafts.get(key) is not draft:
                return None
            expected_revision = int(
                draft.revision if revision is None else revision
            )
            if int(draft.revision) != expected_revision:
                return None
            if can_write is not None and not can_write():
                return None
            snapshot = copy.copy(draft)
            if saved_at is None:
                effective_saved_at = (
                    time.time() if mark_saved else snapshot.saved_at
                )
            else:
                effective_saved_at = float(saved_at)
            if saved_text is None:
                effective_saved = (
                    snapshot.current_text
                    if mark_saved
                    else snapshot.saved_text
                )
            else:
                effective_saved = str(saved_text)
            effective_ranges = (
                change_ranges
                if change_ranges is not None
                else snapshot.change_ranges
            )
            target = self.draft_store.text_target(
                project.root_dir,
                snapshot.path,
            )
            if prepared is not None:
                prepared_target, _prepared_payload = prepared
                if self.path_key(prepared_target) != self.path_key(target):
                    return None

        if effective_ranges is None and not defer_change_map:
            effective_ranges = self._draft_change_ranges(snapshot)
        self._record_save_scope(
            project,
            "file",
            self.path_key(snapshot.path),
            expected_revision,
            snapshot.saved_text,
            snapshot.current_text,
            getattr(snapshot.path, "suffix", ""),
        )
        if prepared is not None:
            payload = self.draft_store.apply_change_map(
                prepared[1],
                effective_ranges,
                expected_revision,
            )
        else:
            payload = self.draft_store.build_text_payload(
                snapshot,
                saved_text=effective_saved,
                saved_at=effective_saved_at,
                change_ranges=effective_ranges,
                revision=expected_revision,
            )
        return (
            snapshot,
            target,
            payload,
            expected_revision,
            effective_saved_at,
            effective_ranges,
        )

    def _persist_text_draft(
        self,
        project: Project,
        draft: ProjectDraft,
        *,
        revision=None,
        saved_text=None,
        saved_at=None,
        change_ranges=None,
        defer_change_map=False,
        mark_saved=False,
        update_change_ranges=True,
        prepared=None,
        allow_inactive=False,
        can_write=None,
    ) -> bool:
        """Единственный путь записи текстового черновика на диск."""
        plan = self._prepare_text_draft_write(
            project,
            draft,
            revision=revision,
            saved_text=saved_text,
            saved_at=saved_at,
            change_ranges=change_ranges,
            defer_change_map=defer_change_map,
            mark_saved=mark_saved,
            prepared=prepared,
            allow_inactive=allow_inactive,
            can_write=can_write,
        )
        if plan is None:
            return False
        (
            snapshot,
            target,
            payload,
            expected_revision,
            effective_saved_at,
            effective_ranges,
        ) = plan
        key = self.path_key(snapshot.path)
        with self._write_lock:
            with self._state_lock:
                if not self._project_current_locked(
                    project,
                    allow_inactive,
                ):
                    return False
                if project.drafts.get(key) is not draft:
                    return False
                if int(draft.revision) != expected_revision:
                    # Пока готовился снимок, черновик изменился:
                    # устаревший текст записывать нельзя.
                    return False
                if can_write is not None and not can_write():
                    return False
                if prepared is not None:
                    expected_target = self.draft_store.text_target(
                        project.root_dir,
                        draft.path,
                    )
                    if self.path_key(expected_target) != self.path_key(
                        target
                    ):
                        return False
            self.draft_store.write_payload(target, payload)
            with self._state_lock:
                if (
                    self._project_current_locked(project, allow_inactive)
                    and project.drafts.get(key) is draft
                    and int(draft.revision) == expected_revision
                ):
                    if update_change_ranges:
                        draft.change_ranges = effective_ranges
                    if (
                        mark_saved
                        and draft.current_text == snapshot.current_text
                    ):
                        draft.saved_text = snapshot.current_text
                        draft.saved_at = effective_saved_at
        return True

    def _write_draft(self, project: Project, draft: ProjectDraft) -> None:
        self._persist_text_draft(
            project,
            draft,
            allow_inactive=True,
        )

    def _write_asset_draft(
        self,
        project: Project,
        draft: ProjectAssetDraft,
        saved_bytes=None,
        saved_at=None,
        *,
        revision=None,
        allow_inactive=False,
        can_write=None,
    ) -> bool:
        with self._state_lock:
            if not self._project_current_locked(project, allow_inactive):
                return False
            key = self.path_key(draft.path)
            if project.assets.get(key) is not draft:
                return False
            expected_revision = int(
                draft.revision if revision is None else revision
            )
            if int(draft.revision) != expected_revision:
                return False
            if can_write is not None and not can_write():
                return False
            snapshot = copy.copy(draft)
            effective_saved_at = (
                snapshot.saved_at
                if saved_at is None
                else float(saved_at)
            )
            target = self.draft_store.asset_target(
                project.root_dir,
                snapshot.path,
            )
        payload = self.draft_store.build_asset_payload(
            snapshot,
            saved_bytes=saved_bytes,
            saved_at=effective_saved_at,
        )
        with self._write_lock:
            with self._state_lock:
                if not self._project_current_locked(
                    project,
                    allow_inactive,
                ):
                    return False
                if project.assets.get(key) is not draft:
                    return False
                if int(draft.revision) != expected_revision:
                    # Пока готовился снимок, черновик изменился:
                    # устаревший снимок писать нельзя.
                    return False
                if can_write is not None and not can_write():
                    return False
            self.draft_store.write_payload(target, payload)
        return True

    def _write_resolved_draft(
        self,
        project: Project,
        draft: ProjectResolvedDraft,
        saved_text=None,
        saved_at=None,
        change_ranges=None,
        defer_change_map=False,
        *,
        revision=None,
        allow_inactive=False,
        can_write=None,
    ) -> bool:
        """Единственный путь записи resolved-черновика на диск."""
        with self._state_lock:
            if not self._project_current_locked(project, allow_inactive):
                return False
            key = resolved_key(draft.tab_id, draft.root_path)
            if project.resolved_drafts.get(key) is not draft:
                return False
            expected_revision = int(
                draft.revision if revision is None else revision
            )
            if int(draft.revision) != expected_revision:
                return False
            if can_write is not None and not can_write():
                return False
            # Не даём записать уже испорченный «двойной» текст.
            compact = collapse_duplicated_text(
                draft.current_text,
                draft.original_text,
            )
            if compact != draft.current_text:
                draft.current_text = compact
                draft.change_ranges = None
                change_ranges = None
                # Текст изменился без роста ревизии: кэш overlay
                # больше не соответствует состоянию.
                self._bump_content_revision()
                self._clear_overlay_cache()
            saved = compact if saved_text is None else str(saved_text)
            effective_saved_at = (
                draft.saved_at if saved_at is None else float(saved_at)
            )
            target = self.draft_store.resolved_target(
                project.root_dir,
                draft,
                existing=self._resolved_draft_files.get(key),
            )
            # Снимок для сериализации: тяжёлое сжатие 40 МБ не должно
            # держать state-lock, за которым ждёт UI.
            snapshot = copy.copy(draft)
            effective_ranges = change_ranges
            if effective_ranges is None and not defer_change_map:
                effective_ranges = snapshot.change_ranges
        if effective_ranges is None and not defer_change_map:
            effective_ranges = self._draft_change_ranges(snapshot)
        self._record_save_scope(
            project,
            "resolved",
            key,
            expected_revision,
            snapshot.saved_text,
            snapshot.current_text,
            getattr(snapshot.root_path, "suffix", ""),
        )
        payload = self.draft_store.build_resolved_payload(
            snapshot,
            saved_text=saved,
            saved_at=effective_saved_at,
            change_ranges=effective_ranges,
            revision=expected_revision,
        )
        with self._write_lock:
            with self._state_lock:
                if not self._project_current_locked(
                    project,
                    allow_inactive,
                ):
                    return False
                if project.resolved_drafts.get(key) is not draft:
                    return False
                if int(draft.revision) != expected_revision:
                    # Пока шла сериализация, черновик или проект изменился:
                    # запись устаревшего снимка запрещена.
                    return False
                if can_write is not None and not can_write():
                    return False
                expected_target = self.draft_store.resolved_target(
                    project.root_dir,
                    draft,
                    existing=self._resolved_draft_files.get(key),
                )
                if self.path_key(expected_target) != self.path_key(target):
                    return False
            self.draft_store.write_payload(target, payload)
            with self._state_lock:
                if (
                    self._project_current_locked(project, allow_inactive)
                    and project.resolved_drafts.get(key) is draft
                    and int(draft.revision) == expected_revision
                ):
                    self.draft_store.adopt_resolved_cache(
                        draft,
                        snapshot,
                    )
                    draft.change_ranges = effective_ranges
                    self._resolved_draft_files[key] = target
        return True

    def _make_project_id(self, name: str) -> str:
        slug = safe_filename_component(name, "project")
        base = "%s_%s" % (slug, time.strftime("%Y%m%d_%H%M%S"))
        candidate = base
        index = 2
        while (self.base_dir / candidate).exists():
            candidate = "%s_%d" % (base, index)
            index += 1
        return candidate

    @staticmethod
    def _timestamp() -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S")

# -*- coding: utf-8 -*-
"""Общие DTO SDK: снимки, дерево, граф, события файлов."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Optional  # noqa: F401

from .forest import ForestRef, forest_ref
from .heavy import heavy_operation


_OVERLAY_SIGNATURE_VERSION = "ace-overlay-v2"
_SOURCE_DIGEST_MIN_CACHE = 1024
_EMPTY_SOURCE_DIGEST = hashlib.sha1(b"").digest()


def _canonical_path_key(path) -> str:
    """Канонический ключ пути для подписи overlay.

    Формула совпадает с ``core.tools.paths.path_key``: SDK не может
    импортировать ядро, поэтому зеркальная функция проверяется
    parity-тестом.
    """
    try:
        value = os.fspath(path)
    except TypeError:
        value = str(path)
    if isinstance(value, bytes):
        value = os.fsdecode(value)
    return os.path.normcase(
        os.path.normpath(os.path.abspath(value))
    )


def _signature_update(digest, value) -> None:
    if isinstance(value, str):
        value = value.encode("utf-8", "replace")
    elif not isinstance(value, (bytes, bytearray)):
        value = str(value).encode("utf-8", "replace")
    payload = bytes(value)
    digest.update(len(payload).to_bytes(8, "big"))
    digest.update(payload)


def _line_sources_digest(sources, cache=None) -> bytes:
    """Быстрый канонический digest последовательности line_sources.

    ``cache`` — внутренний кэш ProjectOverlay, общий для полного и его
    scoped-проекций: одна и та же неизменяемая последовательность
    LineSource не пересчитывается на каждый ключ/сборку.
    """
    if not sources:
        return _EMPTY_SOURCE_DIGEST
    if cache is None:
        cache = {}
    cacheable = (
        isinstance(sources, tuple)
        and len(sources) >= _SOURCE_DIGEST_MIN_CACHE
    )
    if cacheable:
        cached = cache.get(id(sources))
        if cached is not None and cached[0] is sources:
            return cached[1]

    digest = hashlib.sha1()
    for source in sources:
        if source is None:
            digest.update(b"N\n")
            continue
        path = getattr(source, "path", None)
        if path not in (None, ""):
            try:
                path = _canonical_path_key(path)
            except Exception:
                path = str(path)
        record = (
            repr(
                (
                    getattr(source, "kind", None),
                    getattr(source, "display", None),
                    path,
                    getattr(source, "line", None),
                    getattr(source, "open_raw", None),
                )
            ).encode("utf-8", "replace")
        )
        digest.update(b"L")
        digest.update(record)
        digest.update(b"\n")
    result = digest.digest()
    if cacheable:
        cache[id(sources)] = (sources, result)
    return result


@dataclass(frozen=True)
class ProjectOverlay:
    """Единый слой правок проекта поверх VFS.

    ``source_files`` — черновики реальных файлов ``{path: text}``.
    ``resolved_edits`` — правки resolved-корней:
    ``{root_path: (original_text, current_text, line_sources)}``.
    ``asset_files`` — двоичные черновики ``{path: bytes}``,
    ``new_assets`` — пути новых двоичных файлов.

    ``revision_token`` — единственная подпись состояния overlay: всегда
    непустая, считается каноническим алгоритмом по содержимому и не
    принимается извне. ``revision`` — то же значение (совместимое
    чтение).
    """

    source_files: dict = field(default_factory=dict)
    resolved_edits: dict = field(default_factory=dict)
    new_files: frozenset = field(default_factory=frozenset)
    asset_files: dict = field(default_factory=dict)
    new_assets: frozenset = field(default_factory=frozenset)
    # Внутренний кэш digest line_sources; исключён из сравнения/repra и
    # общий между полным overlay и его scoped-проекциями.
    _source_digest_cache: dict = field(
        default_factory=dict,
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self):
        # Слой правок — снимок. После создания его нельзя менять:
        # иначе ключ кэша, уже посчитанный по revision, разойдётся с
        # данными, а один модуль сможет испортить overlay другому.
        object.__setattr__(
            self,
            "source_files",
            MappingProxyType(
                {
                    path: str(text)
                    for path, text in (self.source_files or {}).items()
                }
            ),
        )
        normalized_edits = {}
        for path, value in (self.resolved_edits or {}).items():
            original = str(value[0] or "")
            current = str(value[1] or "")
            sources = value[2] if len(value) > 2 else ()
            normalized_edits[path] = (
                original,
                current,
                tuple(sources or ()),
            )
        object.__setattr__(
            self,
            "resolved_edits",
            MappingProxyType(normalized_edits),
        )
        object.__setattr__(
            self,
            "new_files",
            frozenset(self.new_files or ()),
        )
        normalized_assets = {}
        for path, data in (self.asset_files or {}).items():
            if isinstance(data, str):
                normalized_assets[path] = data.encode("utf-8")
            else:
                normalized_assets[path] = bytes(data or b"")
        object.__setattr__(
            self,
            "asset_files",
            MappingProxyType(normalized_assets),
        )
        object.__setattr__(
            self,
            "new_assets",
            frozenset(self.new_assets or ()),
        )
        object.__setattr__(self, "_revision", None)

    def __reduce__(self):
        # MappingProxyType не picklable, а overlay передаётся в
        # процессы предсборки. Восстанавливаем его из обычных словарей.
        return (
            self.__class__,
            (
                dict(self.source_files),
                dict(self.resolved_edits),
                frozenset(self.new_files),
                dict(self.asset_files),
                frozenset(self.new_assets),
            ),
        )

    def scoped(
        self,
        *,
        source_files=None,
        resolved_edits=None,
        new_files=None,
        asset_files=None,
        new_assets=None,
    ) -> "ProjectOverlay":
        """Проекция overlay: те же данные, суженные вызывающим слоем.

        Подпись проекции считается тем же каноническим алгоритмом.
        """
        result = ProjectOverlay(
            source_files=(
                self.source_files
                if source_files is None
                else source_files
            ),
            resolved_edits=(
                self.resolved_edits
                if resolved_edits is None
                else resolved_edits
            ),
            new_files=(
                self.new_files if new_files is None else new_files
            ),
            asset_files=(
                self.asset_files
                if asset_files is None
                else asset_files
            ),
            new_assets=(
                self.new_assets
                if new_assets is None
                else new_assets
            ),
        )
        # Кэш digest line_sources общий с родителем: scoped-копия не
        # пересчитывает миллион источников заново.
        object.__setattr__(
            result,
            "_source_digest_cache",
            self._source_digest_cache,
        )
        return result

    @heavy_operation("ProjectOverlay.revision_token")
    def _compute_revision(self) -> str:
        digest = hashlib.sha1()
        _signature_update(digest, _OVERLAY_SIGNATURE_VERSION)

        for path, text in sorted(
            self.source_files.items(),
            key=lambda item: _canonical_path_key(item[0]),
        ):
            _signature_update(digest, "S")
            _signature_update(digest, _canonical_path_key(path))
            _signature_update(digest, str(text))

        for path, value in sorted(
            self.resolved_edits.items(),
            key=lambda item: _canonical_path_key(item[0]),
        ):
            _signature_update(digest, "R")
            _signature_update(digest, _canonical_path_key(path))
            _signature_update(digest, str(value[0]))
            _signature_update(digest, str(value[1]))
            # Карта источников входит в ревизию по содержимому, а не по
            # длине: иначе смена владельца строки оставляла бы старый
            # resolved-кэш. Digest последовательности считается один раз
            # на неизменяемый кортеж и переиспользуется scoped-проекциями.
            sources = value[2] if len(value) > 2 else ()
            _signature_update(digest, str(len(sources)))
            digest.update(
                _line_sources_digest(
                    sources,
                    self._source_digest_cache,
                )
            )

        for path in sorted(
            self.new_files or (),
            key=_canonical_path_key,
        ):
            _signature_update(digest, "N")
            _signature_update(digest, _canonical_path_key(path))

        for path in sorted(
            self.new_assets or (),
            key=_canonical_path_key,
        ):
            _signature_update(digest, "A+")
            _signature_update(digest, _canonical_path_key(path))

        new_asset_keys = {
            _canonical_path_key(item) for item in self.new_assets
        }
        for path, data in sorted(
            self.asset_files.items(),
            key=lambda item: _canonical_path_key(item[0]),
        ):
            key = _canonical_path_key(path)
            _signature_update(digest, "A")
            _signature_update(digest, key)
            _signature_update(
                digest,
                "1" if key in new_asset_keys else "0",
            )
            _signature_update(digest, bytes(data or b""))

        return digest.hexdigest()

    @property
    @heavy_operation("ProjectOverlay.revision_token")
    def revision_token(self) -> str:
        """Каноническая подпись overlay. Всегда непустая."""
        token = self._revision
        if token is None:
            token = self._compute_revision()
            object.__setattr__(self, "_revision", token)
        return token

    @property
    @heavy_operation("ProjectOverlay.revision")
    def revision(self) -> str:
        """То же значение подписи, что ``revision_token``."""
        return self.revision_token

    def source_map(self) -> dict:
        return dict(self.source_files)

    def resolved_map(self) -> dict:
        return dict(self.resolved_edits)

    def asset_map(self) -> dict:
        return dict(self.asset_files)

@dataclass(frozen=True)
class SnapshotChanged:
    """Сменилось поколение снимка VFS."""

    snapshot_id: str
    generation: int = 0


@dataclass(frozen=True)
class TreeSummary:
    """Краткая сводка по построенному дереву."""

    roots: int
    total_files: int
    system_tree_files: int
    resolver_sections: Optional[int] = None
    xml_files: int = 0

@dataclass(frozen=True)
class TreeReady:
    """Лёгкий payload события ``ui.tree_ready``.

    Сам ``LtxForest`` живёт в ``WorkspaceSession`` платформы; подписчики
    получают стабильный ключ поколения и сводку, а лес — через
    ``ctx.ui.workspace_forest()``/``workspace``.
    """

    cache_id: str
    generation: int = 0
    summary: Optional[TreeSummary] = None

@dataclass(frozen=True)
class GraphMatch:
    """Одно совпадение в графе связей секции."""

    edge_type: str
    line_number: int
    line_text: str = ""
    # Второй участник связи: для наследования — имя родителя или
    # дочерней секции.
    related: Optional[str] = None
    # True — related является родителем (искомая секция от него
    # унаследована); False — related является дочерней секцией.
    related_is_parent: bool = False
    # exact | probable | heuristic. Обязательное keyword-only поле:
    # модуль должен явно указать уверенность своей связи.
    confidence: str = field(kw_only=True)

@dataclass(frozen=True)
class GraphNode:
    """Узел графа связей в терминах SDK, а не внутренних моделей ядра."""

    display_name: str
    file_path: Optional[Path]
    first_match_line: int
    matches: tuple[GraphMatch, ...] = field(default_factory=tuple)
    raw_ref: Optional[str] = None
    resolved: bool = False
    # Полный путь к бинарному ресурсу (dds/ogf). file_path при этом
    # указывает на файл, где записана ссылка (icons_texture/visual).
    target_path: Optional[Path] = None
    # Реальный путь на диске для запуска внешней программы. Может
    # отличаться от target_path, если тот получен через VFS (MO2/usvfs)
    # или собран junction-ами.
    physical_path: Optional[Path] = None
    # True — physical_path является временной копией VFS-ресурса.
    materialized: bool = False
    # Объявление связанной секции (родителя): файл, строка и признак
    # того, что строка относится к результату резолва.
    related_file_path: Optional[Path] = None
    related_line: Optional[int] = None
    related_resolved: bool = False

    @property
    def matches_count(self) -> int:
        return len(self.matches)

    @property
    def edge_types(self) -> tuple[str, ...]:
        return tuple(sorted({m.edge_type for m in self.matches}))

    @property
    def primary_edge_type(self) -> str:
        """Тип связи первой строки совпадения (для маркера в окне)."""
        if self.matches:
            return self.matches[0].edge_type
        return "declaration"

    @property
    def primary_confidence(self) -> str:
        """Уверенность основной связи: exact/probable/heuristic."""
        if self.matches:
            return str(
                getattr(self.matches[0], "confidence", "")
                or "probable"
            )
        return "probable"

    @property
    def related_name(self) -> Optional[str]:
        """Имя второго участника связи (родитель/дочерняя секция)."""
        for match in self.matches:
            related = getattr(match, "related", None)
            if related:
                return related
        return None

    @property
    def is_texture(self) -> bool:
        return "texture_reference" in self.edge_types

    @property
    def is_visual(self) -> bool:
        return "visual_reference" in self.edge_types

    @property
    def is_asset(self) -> bool:
        """Узел ссылается на бинарный ресурс (текстура/модель)."""
        return self.is_texture or self.is_visual

@dataclass(frozen=True)
class GraphEdgeStyle:
    """Подпись и цвет маркера связи, который добавляет модуль."""

    label: str
    color_key: Optional[str] = None

@dataclass(frozen=True)
class SectionGraphContribution:
    """Дополнительные связи от модуля и их оформление."""

    children: tuple[GraphNode, ...] = field(default_factory=tuple)
    lost_children: tuple[GraphNode, ...] = field(default_factory=tuple)
    edge_styles: Mapping = field(default_factory=dict)
    # edge_type -> callable(node): модуль сам открывает свои узлы.
    openers: Mapping = field(default_factory=dict)

    def __post_init__(self):
        # Модуль собирает contribution сам, но после возврата платформа
        # и другие потребители должны видеть неизменяемый снимок.
        object.__setattr__(
            self,
            "edge_styles",
            MappingProxyType(dict(self.edge_styles or {})),
        )
        object.__setattr__(
            self,
            "openers",
            MappingProxyType(dict(self.openers or {})),
        )

@dataclass(frozen=True)
class SectionGraph:
    """Граф связей секции."""

    section_name: str
    root: GraphNode
    children: tuple[GraphNode, ...] = field(default_factory=tuple)
    # Заполняется только в режиме VFS: связи, отсутствующие в итоговом дереве.
    lost_children: tuple[GraphNode, ...] = field(default_factory=tuple)

@dataclass(frozen=True)
class SectionGraphRequest:
    """Контекст для модулей, дополняющих граф связей секции."""

    forest: ForestRef
    section_name: str
    graph: SectionGraph
    vfs_mode: bool = False
    overlay: Optional[ProjectOverlay] = None

    def __post_init__(self):
        # Даже если вызывающий передал сырой LtxForest, модуль получает
        # только read-only handle.
        object.__setattr__(self, "forest", forest_ref(self.forest))

@dataclass(frozen=True)
class FileOpened:
    """Факт открытия файла в конкретной вкладке.

    ``request_id`` — id запроса из ``UiApi.current_file_request_id()``;
    ``0`` для открытий вне запроса.
    """

    path: Path
    tab_id: str = ""
    request_id: int = 0

@dataclass(frozen=True)
class FileOpenFailed:
    """Открытие файла не состоялось.

    ``request_id`` позволяет отменить ровно тот запрос, который упал.
    """

    path: Path
    request_id: int = 0
    reason: str = ""

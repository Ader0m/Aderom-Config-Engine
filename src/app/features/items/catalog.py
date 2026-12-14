# -*- coding: utf-8 -*-
"""Каталог игровых предметов из резолва ``system.ltx``.

Модуль решает одну задачу: по уже построенному дереву VFS прочитать
корневой файл так, как его видит игра (include + DLTX + наследование
через Resolver4), и вернуть плоский список предметных секций с их полями
и координатами иконки в атласе.

Основной источник — ``system.ltx``: только его резолв учитывает
``mod_system_*.ltx`` и остальные DLTX-патчи. Старые корни
``items.ltx``/``item_base.ltx`` оставлены как fallback для урезанных VFS.

Правила движка, которые здесь воспроизводятся:

- ``icons_texture`` по умолчанию ``ui\\ui_icon_equipment``;
- ``inv_grid_x``/``inv_grid_y`` по умолчанию 0;
- ``inv_grid_width``/``inv_grid_height`` по умолчанию 1;
- одна ячейка инвентаря — 50×50 пикселей.

Служебные секции (``tch_*``, ``mp_*``, ``*_base``) в список не попадают,
как и в debug-меню игры.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional, Tuple

from core.api.documents import (
    parse_ltx_document,
    parse_section_header,
)
from core.api.localization import LocalizationEntry
from core.api.vfs import read_text_safe, resolve_asset_path
from core.api.documents import strip_comments
from core.api.cache import (
    ObjectCache,
    file_subtree_signature,
    project_overlay_signature,
)
from core.api.paths import path_key

from sdk.features.items.models import ItemWeaponScopeGroup

from .scope_variants import build_weapon_scope_model


# Меняется при изменении правил разбора: старый кэш станет недоступен.
# 2 — локализованные name_text/description_text.
# 3 — ItemField.line_number для правки system.ltx.
# 4 — список всех секций (поля и родители) для создания предметов.
# 5 — имена родителей из исходных LTX (resolved-текст уже без наследования).
# 6 — источник строки локализации для правки XML из карточки.
# 7 — прицельные варианты оружия, сгруппированные по базовой секции.
ITEM_CATALOG_VERSION = 8

ITEM_CATALOG_NAMESPACE = "item.catalog"
ITEM_CATALOG_TEXT_NAMESPACE = "item.catalog.text"

DEFAULT_ICON_TEXTURE = r"ui\ui_icon_equipment"
GRID_SIZE = 50

GRID_KEYS = (
    "inv_grid_x",
    "inv_grid_y",
    "inv_grid_width",
    "inv_grid_height",
)

# Корневые файлы предметов. В Anomaly корень — item_base.ltx, но
# пользовательские сборки часто кладут объединённый items.ltx.
ROOT_NAMES = ("items.ltx", "item.ltx", "item_base.ltx")

# Приоритет путей: сначала ожидаемые места, затем любой файл с таким именем.
ROOT_PATH_RANK = {
    "items/items.ltx": 0,
    "items/item.ltx": 1,
    "items/item_base.ltx": 2,
    "items.ltx": 3,
    "item.ltx": 4,
    "item_base.ltx": 5,
}

_EXCLUDED_PATH_PARTS = ("/settings/", "/trade/", "/plugins/")


@dataclass(frozen=True)
class ItemField:
    """Одно поле предмета (ключ, значение и строка в resolved-тексте)."""

    key: str
    value: str
    line_number: int = 0


@dataclass(frozen=True)
class ItemRecord:
    """Предмет из корневого файла предметов."""

    section: str
    fields: Tuple[ItemField, ...]
    icon_texture: str
    icon_path: Optional[Path]
    icon_x: int
    icon_y: int
    icon_width: int
    icon_height: int
    line_number: int = 0
    # Локализованные значения inv_name/description из text/<lang>.
    name_text: str = ""
    description_text: str = ""
    # Ключи и победившие XML-объявления: карточка правит именно их.
    name_key: str = ""
    description_key: str = ""
    name_source: Optional[LocalizationEntry] = None
    description_source: Optional[LocalizationEntry] = None
    # XML-объявления текстовых полей: ``inv_name``, ``inv_name_short``,
    # ``description``. Нужны для контекстного меню «Открыть XML».
    text_sources: dict = field(default_factory=dict)

    def field(self, name: str, default: Optional[str] = None) -> Optional[str]:
        wanted = str(name).lower()
        for item in self.fields:
            if item.key.lower() == wanted:
                return item.value
        return default

    @property
    def icon_rect(self) -> Tuple[int, int, int, int]:
        """Прямоугольник иконки в пикселях атласа."""
        return (
            self.icon_x * GRID_SIZE,
            self.icon_y * GRID_SIZE,
            self.icon_width * GRID_SIZE,
            self.icon_height * GRID_SIZE,
        )


@dataclass(frozen=True)
class ItemSection:
    """Секция resolved-файла предметов и её собственные поля.

    Нужна при создании нового предмета: по имени секции можно найти
    родителя и перечислить все его поля, чтобы записать их пустыми.
    """

    name: str
    fields: Tuple[str, ...] = ()
    parents: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ItemCatalog:
    """Результат разбора корневого файла предметов."""

    source_path: Optional[Path]
    items: Tuple[ItemRecord, ...] = ()
    warnings: Tuple[str, ...] = ()
    # Идентификатор снимка каталога: используется кэшем иконок.
    cache_key: str = ""
    # Все объявленные секции документа, включая служебные базы.
    sections: Tuple[ItemSection, ...] = ()
    # Родители, объявленные в исходных LTX (``[child]:parent``).
    parent_names: Tuple[str, ...] = ()
    # Базовые оружия и их прицельные варианты.
    scope_groups: Tuple[ItemWeaponScopeGroup, ...] = ()
    # Фиксированная модель ключей карточки прицела.
    scope_field_keys: Tuple[str, ...] = ()


_CATALOG_PROCESS_MIN_CHARS = 300_000


def _is_service_section(name: str) -> bool:
    lowered = str(name).lower()
    if lowered.startswith("tch_") or lowered.startswith("mp_"):
        return True
    return "_base" in lowered


def _looks_like_item(lower_fields) -> bool:
    if "icons_texture" in lower_fields:
        return True
    if any(key in lower_fields for key in GRID_KEYS):
        return True
    # Предмет без сетки/иконки всё равно остаётся предметом: окно
    # покажет для него заглушку 50×50.
    return bool(lower_fields.get("inv_name"))


def _clean(value) -> str:
    return str(value or "").strip().strip('"').strip()


def _to_int(value, default: int) -> int:
    text = str(value if value is not None else "").strip().strip('"')
    if not text:
        return default
    try:
        return int(round(float(text)))
    except (TypeError, ValueError):
        return default


def _set_field(fields: list, key: str, value: str) -> None:
    """Записать эффективное значение, сохранив исходный регистр ключа."""
    for index, field in enumerate(fields):
        if field.key.lower() == key:
            fields[index] = ItemField(
                key=field.key,
                value=value,
                line_number=field.line_number,
            )
            return
    fields.append(ItemField(key=key, value=value, line_number=0))


def _localization_entry(localization, key):
    if localization is None or not key:
        return None
    getter = getattr(localization, "entry", None)
    if not callable(getter):
        return None
    try:
        return getter(key)
    except Exception:
        return None


def _record_for_section(
    name,
    section,
    scan_dir,
    localization=None,
) -> Optional[ItemRecord]:
    """Собрать запись об одном предмете из секции resolved-текста."""
    view = section.view()
    values = view.present
    lower = {str(key).lower(): value for key, value in values.items()}

    if not _looks_like_item(lower):
        return None

    icon_texture = _clean(
        lower.get("icons_texture") or DEFAULT_ICON_TEXTURE
    )
    if not icon_texture:
        icon_texture = DEFAULT_ICON_TEXTURE

    grid_x = _to_int(lower.get("inv_grid_x"), 0)
    grid_y = _to_int(lower.get("inv_grid_y"), 0)
    grid_w = _to_int(lower.get("inv_grid_width"), 1)
    grid_h = _to_int(lower.get("inv_grid_height"), 1)

    if grid_w <= 0:
        grid_w = 1
    if grid_h <= 0:
        grid_h = 1

    line_by_key = {}
    for entry in section.entries:
        key_lower = entry.key.lower()
        if entry.operation == "delete":
            line_by_key.pop(key_lower, None)
        else:
            line_by_key[key_lower] = entry.line_number

    fields = [
        ItemField(
            key=str(key),
            value="" if value is None else str(value),
            line_number=line_by_key.get(str(key).lower(), 0),
        )
        for key, value in values.items()
    ]

    # Показываем эффективные значения даже там, где ключ не задан
    # явно: именно их использует игра (значения по умолчанию).
    _set_field(fields, "icons_texture", icon_texture)
    _set_field(fields, "inv_grid_x", str(grid_x))
    _set_field(fields, "inv_grid_y", str(grid_y))
    _set_field(fields, "inv_grid_width", str(grid_w))
    _set_field(fields, "inv_grid_height", str(grid_h))

    icon_path = resolve_asset_path(
        scan_dir,
        "texture",
        icon_texture,
    )

    name_key = _clean(lower.get("inv_name") or "")
    description_key = _clean(lower.get("description") or "")
    text_keys = {
        "inv_name": name_key,
        "inv_name_short": _clean(
            lower.get("inv_name_short") or ""
        ),
        "description": description_key,
    }
    text_sources = {}
    for text_key, loc_key in text_keys.items():
        source = _localization_entry(localization, loc_key)
        if source is not None:
            text_sources[text_key] = source

    if localization is not None:
        name_text = localization.translate(name_key)
        description_text = localization.translate(description_key)
    else:
        name_text = name_key
        description_text = description_key

    return ItemRecord(
        section=name,
        fields=tuple(fields),
        icon_texture=icon_texture,
        icon_path=icon_path,
        icon_x=grid_x,
        icon_y=grid_y,
        icon_width=grid_w,
        icon_height=grid_h,
        line_number=int(getattr(section, "line_number", 0) or 0),
        name_text=name_text,
        description_text=description_text,
        name_key=name_key,
        description_key=description_key,
        name_source=_localization_entry(localization, name_key),
        description_source=_localization_entry(
            localization,
            description_key,
        ),
        text_sources=text_sources,
    )


def _collect(document, scan_dir, localization=None):
    items = []
    sections = []

    for name, section in document.sections.items():
        view = section.view()
        sections.append(
            ItemSection(
                name=name,
                fields=tuple(str(key) for key in view.present),
                parents=tuple(section.effective_parents()),
            )
        )

        if _is_service_section(name):
            continue

        record = _record_for_section(
            name,
            section,
            scan_dir,
            localization,
        )
        if record is not None:
            items.append(record)

    items.sort(key=lambda item: item.section.lower())
    sections.sort(key=lambda item: item.name.lower())
    return items, sections


def _collect_parent_names_from_files(files) -> Tuple[str, ...]:
    """Собрать имена родителей из исходных LTX-файлов.

    Resolver4 разворачивает наследование, поэтому в resolved-тексте
    заголовков ``[child]:parent`` уже нет. Для выбора родителя нужен
    исходный VFS до резолва.
    """
    names = set()

    for raw_path in files or ():
        path = Path(raw_path)
        try:
            text = read_text_safe(path)
        except OSError:
            continue

        if ":" not in text or "]" not in text:
            continue

        for line in text.splitlines():
            if ":" not in line or "]" not in line:
                continue
            header = parse_section_header(strip_comments(line).strip())
            if header is None:
                continue

            _kind, _name, parents, _rest = header
            for token in parents:
                token = str(token or "").strip().lower()
                if not token or token.startswith("!"):
                    continue
                names.add(token)

    return tuple(sorted(names))


def _build_catalog_result(
    text,
    root_path,
    scan_dir,
    localization,
    catalog_key,
    parent_files,
):
    """Чистая сборка каталога: без сервисов, кэша и UI."""
    source_path = Path(root_path) if root_path else None
    document = parse_ltx_document(text, source_path=source_path)
    items, sections = _collect(document, scan_dir, localization)
    parent_names = _collect_parent_names_from_files(parent_files)
    scope_groups, scope_field_keys = build_weapon_scope_model(items)

    warnings = []
    if not items:
        warnings.append(
            "В %s не найдено секций с иконками или сеткой инвентаря."
            % (source_path.name if source_path is not None else "тексте")
        )

    return ItemCatalog(
        source_path=source_path,
        items=tuple(items),
        warnings=tuple(warnings),
        cache_key=catalog_key,
        sections=tuple(sections),
        parent_names=parent_names,
        scope_groups=scope_groups,
        scope_field_keys=scope_field_keys,
    )


def _worker_build_catalog(payload):
    """Top-level worker для spawn-процесса."""
    return _build_catalog_result(*payload)


class ItemCatalogService:
    """Строит каталог предметов через сервис резолвера."""

    def __init__(
        self,
        resolver_service,
        cache_dir=None,
        max_entries=4,
        localization_service=None,
        max_disk_bytes=None,
        cache_service=None,
        process_executor=None,
    ):
        self._resolver = resolver_service
        self._localization = localization_service
        self._process_executor = process_executor
        if cache_service is None:
            raise ValueError(
                "ItemCatalogService требует общий CacheService"
            )
        self._cache_service = cache_service
        self._catalog_backend = ObjectCache(
            cache_dir=cache_dir,
            max_entries=max_entries,
            max_disk_bytes=max_disk_bytes,
        )
        # Черновик проекта меняется после каждой правки: его кэшируем
        # только в памяти, иначе на диске появятся сотни 40-МБ снимков.
        self._text_backend = ObjectCache(max_entries=1)
        self._cache_service.register_backend(
            ITEM_CATALOG_NAMESPACE,
            self._catalog_backend,
        )
        self._cache_service.register_backend(
            ITEM_CATALOG_TEXT_NAMESPACE,
            self._text_backend,
        )

    # -------------------------------------------------- корневой файл

    def find_root(self, forest) -> Optional[Path]:
        """Найти корневой файл, из которого игра собирает предметы.

        Основной источник — ``system.ltx``: только его резолв учитывает
        ``mod_system_*.ltx`` и остальные DLTX-патчи. Если system.ltx нет
        (например, урезанный тестовый VFS), остаётся старый fallback на
        ``items.ltx``/``item_base.ltx``.
        """
        files = list(getattr(forest, "files", ()) or ())
        if not files:
            return None

        system_root = getattr(forest, "system_root", None)
        if system_root:
            system_path = Path(system_root)
            try:
                if system_path.is_file():
                    return system_path
            except OSError:
                pass

        for path in files:
            path = Path(path)
            if path.name.lower() == "system.ltx":
                return path

        rel_paths = getattr(forest, "rel_paths", {}) or {}
        scan_dir = getattr(forest, "scan_dir", None)
        ranked = []

        for path in files:
            path = Path(path)
            if path.name.lower() not in ROOT_NAMES:
                continue

            rel = str(rel_paths.get(path) or "")
            if not rel and scan_dir:
                try:
                    rel = str(path.relative_to(Path(scan_dir)))
                except ValueError:
                    rel = ""
            if not rel:
                rel = path.name

            rel = rel.replace("\\", "/").lower().lstrip("./")

            if any(part in ("/" + rel) for part in _EXCLUDED_PATH_PARTS):
                continue

            rank = ROOT_PATH_RANK.get(rel)
            if rank is None:
                rank = 4

            ranked.append((rank, len(rel), rel, path))

        if not ranked:
            return None

        ranked.sort(key=lambda item: (item[0], item[1], item[2]))
        return ranked[0][3]

    # -------------------------------------------------- кэш снимка

    def _snapshot_key(self, forest, root, overlay=None):
        """Ключ кэша: версия правил + путь + подпись include/DLTX-дерева."""
        try:
            signature = file_subtree_signature(forest, root)
        except Exception:
            signature = "unknown"

        loc_signature = self._localization_signature(forest, overlay)
        overlay_key = project_overlay_signature(overlay)

        raw = "%s|%s|%s|%s|%s" % (
            ITEM_CATALOG_VERSION,
            path_key(root),
            signature,
            loc_signature,
            overlay_key,
        )
        digest = hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()
        return ("item_catalog", digest), digest

    @staticmethod
    def _digest(parts):
        digest = hashlib.sha1()
        for part in parts:
            digest.update(str(part).encode("utf-8", "replace"))
            digest.update(b"\0")
        return digest.hexdigest()

    def _localization_signature(self, forest, overlay=None):
        if self._localization is None:
            return ""
        try:
            if overlay is None:
                return self._localization.signature(forest)
            return self._localization.signature(forest, overlay=overlay)
        except TypeError:
            try:
                return self._localization.signature(forest)
            except Exception:
                return ""
        except Exception:
            return ""

    def clear_memory(self):
        """Сбросить каталоги в памяти (диск остаётся до смены снимка)."""
        self._cache_service.clear_namespace(ITEM_CATALOG_NAMESPACE)
        self._cache_service.clear_namespace(
            ITEM_CATALOG_TEXT_NAMESPACE
        )

    @staticmethod
    def _effective_overlay(overlay):
        """Overlay только если в нём есть XML/LTX-черновики.

        Пустой ``ProjectOverlay`` не должен отключать дисковый кэш
        снимка: локализация в этом случае читается с диска.
        """
        if overlay is None:
            return None
        sources = getattr(overlay, "source_files", None)
        if sources is None and isinstance(overlay, dict):
            sources = overlay
        return overlay if sources else None

    # -------------------------------------------------- сборка

    def build(
        self,
        forest,
        log=None,
        config_dir=None,
        resolved_text=None,
        reuse_snapshot_cache=False,
        overlay=None,
    ) -> ItemCatalog:
        """Собрать каталог предметов.

        ``resolved_text`` — готовый текст ``system.ltx``. Если он уже
        получен из резолвера, ``reuse_snapshot_cache=True`` позволяет
        использовать дисковый кэш снимка и не вызывать резолвер второй раз.
        Черновик проекта кэшируется только в памяти: он меняется каждую
        правку и не должен плодить 40-МБ файлы на диске.

        ``overlay`` — правки проекта: локализация читается из XML-черновиков,
        поэтому название и описание совпадают с отображаемым текстом ещё до
        сохранения патча.
        """
        overlay = self._effective_overlay(overlay)
        root = self.find_root(forest)
        cfg = config_dir or getattr(forest, "scan_dir", None)

        loc_signature = self._localization_signature(forest, overlay)
        overlay_key = project_overlay_signature(overlay)

        if resolved_text is None:
            if root is None:
                return ItemCatalog(
                    source_path=None,
                    items=(),
                    warnings=(
                        "В VFS не найден system.ltx, items.ltx, item.ltx "
                        "или item_base.ltx.",
                    ),
                )
            cache_key, catalog_key = self._snapshot_key(
                forest,
                root,
                overlay,
            )
            cache_namespace = (
                ITEM_CATALOG_TEXT_NAMESPACE
                if overlay is not None
                else ITEM_CATALOG_NAMESPACE
            )
            snapshot_id = catalog_key
            text = None
        else:
            text = str(resolved_text)
            if (
                reuse_snapshot_cache
                and root is not None
                and overlay is None
            ):
                cache_key, catalog_key = self._snapshot_key(forest, root)
                cache_namespace = ITEM_CATALOG_NAMESPACE
                snapshot_id = catalog_key
            else:
                text_digest = hashlib.sha1(
                    text.encode("utf-8", "replace")
                ).hexdigest()
                cache_key = (
                    "item_catalog_text",
                    ITEM_CATALOG_VERSION,
                    text_digest,
                    path_key(root) if root is not None else "",
                    loc_signature,
                    overlay_key,
                )
                catalog_key = text_digest
                cache_namespace = ITEM_CATALOG_TEXT_NAMESPACE
                snapshot_id = self._digest(cache_key)

        def compute():
            return self._build_catalog(
                forest,
                root,
                cfg,
                log,
                overlay,
                text,
                catalog_key,
            )

        return self._cache_service.get_or_compute(
            cache_namespace,
            cache_key,
            compute,
            snapshot_id=snapshot_id,
        )

    def _build_catalog(
        self,
        forest,
        root,
        cfg,
        log,
        overlay,
        resolved_text,
        catalog_key,
    ):
        if resolved_text is None:
            text = None
            if log:
                log("Предметы: корневой файл %s" % root)

            try:
                text, _sources = self._resolver.assemble_resolved(
                    root,
                    forest,
                    cfg,
                    log=log,
                )
            except Exception as exc:
                if log:
                    log(
                        "Предметы: резолв недоступен (%s), читаю исходный файл"
                        % exc
                    )

            if not text:
                try:
                    text = read_text_safe(root)
                except OSError as exc:
                    return ItemCatalog(
                        source_path=root,
                        items=(),
                        warnings=(
                            "Не удалось прочитать %s: %s" % (root, exc),
                        ),
                    )
        else:
            text = str(resolved_text)
            if log:
                log(
                    "Предметы: готовый resolved-текст, строк: %d"
                    % text.count("\n")
                )

        localization = None
        if self._localization is not None:
            try:
                localization = self._load_localization(
                    forest,
                    cfg,
                    log,
                    overlay,
                )
            except Exception as exc:
                if log:
                    log("Предметы: локализация недоступна: %s" % exc)

        parent_files = tuple(
            str(path) for path in (getattr(forest, "files", ()) or ())
        )
        payload = (
            text,
            str(root) if root is not None else None,
            str(cfg) if cfg is not None else None,
            localization,
            catalog_key,
            parent_files,
        )

        if (
            self._process_executor is not None
            and len(text) >= _CATALOG_PROCESS_MIN_CHARS
        ):
            if log:
                log("Предметы: разбор каталога в отдельном процессе…")
            result = self._process_executor.map(
                _worker_build_catalog,
                [payload],
                chunksize=1,
                label="Каталог предметов",
            )
            catalog = result[0]
        else:
            catalog = _build_catalog_result(*payload)

        if log:
            log(
                "Предметы: секций %d, в каталог попало %d"
                % (len(catalog.sections), len(catalog.items))
            )
        return catalog

    # -------------------------------------------------- один предмет

    def build_entry(
        self,
        forest,
        resolved_text,
        section,
        log=None,
        overlay=None,
    ) -> Optional[ItemRecord]:
        """Собрать одну запись предмета из текущего resolved-текста.

        Дешёвый путь для карточки: разбирается только блок нужной
        секции, а не весь system.ltx.
        """
        text = str(resolved_text or "")
        found = self._section_block(text, section)
        if found is None:
            return None

        block_text, offset = found
        return self.build_entry_from_block(
            forest,
            block_text,
            section,
            offset=offset,
            log=log,
            overlay=overlay,
        )

    def build_entry_from_block(
        self,
        forest,
        block_text,
        section,
        offset=0,
        log=None,
        overlay=None,
    ) -> Optional[ItemRecord]:
        """Собрать запись предмета из готового блока секции."""
        overlay = self._effective_overlay(overlay)
        document = parse_ltx_document(str(block_text or ""))
        model = document.section(section)
        if model is None:
            return None
        if _is_service_section(model.name):
            return None

        scan_dir = getattr(forest, "scan_dir", None)
        localization = self._load_localization(
            forest,
            getattr(forest, "scan_dir", None),
            log,
            overlay,
        )
        record = _record_for_section(
            model.name,
            model,
            scan_dir,
            localization,
        )
        if record is None or not offset:
            return record

        fields = tuple(
            replace(
                field,
                line_number=(
                    field.line_number + offset
                    if field.line_number > 0
                    else 0
                ),
            )
            for field in record.fields
        )
        return replace(
            record,
            line_number=(
                record.line_number + offset
                if record.line_number > 0
                else 0
            ),
            fields=fields,
        )

    @staticmethod
    def _section_block(text, section):
        """Вырезать блок секции из resolved-текста.

        Возвращает ``(block_text, offset)``, где ``offset`` — число
        строк перед блоком (для пересчёта номеров строк).
        """
        wanted = str(section or "").strip().lower()
        if not wanted:
            return None

        text = str(text or "")
        target_re = re.compile(
            r"^[ \t]*(?:!!|!|@)?\[%s\]" % re.escape(wanted),
            re.MULTILINE | re.IGNORECASE,
        )
        matches = list(target_re.finditer(text))
        if not matches:
            return None

        # Последнее объявление секции — эффективное (как в каталоге).
        match = matches[-1]
        next_re = re.compile(
            r"^[ \t]*(?:!!|!|@)?\[",
            re.MULTILINE,
        )
        following = next_re.search(text, match.end())
        end = following.start() if following is not None else len(text)
        offset = text.count("\n", 0, match.start())
        return text[match.start():end], offset

    def _load_localization(self, forest, cfg, log=None, overlay=None):
        if self._localization is None:
            return None
        try:
            if overlay is None:
                return self._localization.load(
                    forest,
                    config_dir=cfg,
                    log=log,
                )
            try:
                return self._localization.load(
                    forest,
                    config_dir=cfg,
                    log=log,
                    overlay=overlay,
                )
            except TypeError:
                return self._localization.load(
                    forest,
                    config_dir=cfg,
                    log=log,
                )
        except Exception as exc:
            if log:
                log("Предметы: локализация недоступна: %s" % exc)
            return None

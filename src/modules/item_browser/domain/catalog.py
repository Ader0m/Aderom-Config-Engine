# -*- coding: utf-8 -*-
"""Каталог игровых предметов из резолва ``system.ltx``.

Модуль ``item_browser`` владеет доменом полностью: каталог строится по
SDK-сервисам ``ctx.services``/``ctx.assets``/``ctx.localization``/
``ctx.cache``/``ctx.documents``/``ctx.tasks`` и не импортирует
внутренние слои платформы.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Optional, Tuple

from sdk.contracts.heavy import heavy_operation
from sdk.features.cache import CacheDeps
from sdk.features.documents import (
    parse_ltx_document,
    parse_section_header,
    section_block,
    strip_comments,
)
from sdk.features.items.models import (
    ItemCatalog,
    ItemEntry,
    ItemField,
    ItemSection,
)

from .scope_variants import build_weapon_scope_model


# Меняется при изменении правил разбора: старый кэш станет недоступен.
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

ROOT_NAMES = ("items.ltx", "item.ltx", "item_base.ltx")

ROOT_PATH_RANK = {
    "items/items.ltx": 0,
    "items/item.ltx": 1,
    "items/item_base.ltx": 2,
    "items.ltx": 3,
    "item.ltx": 4,
    "item_base.ltx": 5,
}

_EXCLUDED_PATH_PARTS = ("/settings/", "/trade/", "/plugins/")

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
    try:
        return localization.entry(key)
    except Exception:
        return None


def _record_for_section(
    name,
    section,
    localization=None,
    view=None,
) -> Optional[ItemEntry]:
    """Собрать запись об одном предмете из секции resolved-текста."""
    if view is None:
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

    _set_field(fields, "icons_texture", icon_texture)
    _set_field(fields, "inv_grid_x", str(grid_x))
    _set_field(fields, "inv_grid_y", str(grid_y))
    _set_field(fields, "inv_grid_width", str(grid_w))
    _set_field(fields, "inv_grid_height", str(grid_h))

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

    return ItemEntry(
        section=name,
        fields=tuple(fields),
        icon_texture=icon_texture,
        icon_path=None,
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


def _collect(document, localization=None):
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
            localization,
            view=view,
        )
        if record is not None:
            items.append(record)

    items.sort(key=lambda item: item.section.lower())
    sections.sort(key=lambda item: item.name.lower())
    return items, sections


def _fill_icon_paths(items, scan_dir, assets):
    """Проставить пути атласов через SDK-сервис ассетов."""
    cache = {}
    result = []
    changed = False
    for item in items or ():
        icon_texture = str(item.icon_texture or "")
        if icon_texture in cache:
            icon_path = cache[icon_texture]
        else:
            icon_path = assets.resolve_asset_path(
                scan_dir,
                "texture",
                icon_texture,
            )
            cache[icon_texture] = icon_path
        if icon_path != item.icon_path:
            item = replace(item, icon_path=icon_path)
            changed = True
        result.append(item)
    return tuple(result), changed


@heavy_operation("_collect_parent_names_from_documents")
def _collect_parent_names_from_documents(files, documents) -> Tuple[str, ...]:
    """Собрать имена родителей из исходных LTX-файлов.

    Resolver4 разворачивает наследование, поэтому в resolved-тексте
    заголовков ``[child]:parent`` уже нет. Для выбора родителя нужен
    исходный VFS до резолва; текст читается каноническим входом
    ``ctx.documents.read_effective_text``.
    """
    names = set()

    for raw_path in files or ():
        path = Path(raw_path)
        try:
            effective = documents.read_effective_text(path)
            if not effective.exists and not effective.has_draft:
                continue
            text = str(effective.text or "")
        except Exception:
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
    parent_names,
):
    """Чистая сборка каталога: без сервисов, кэша и UI."""
    source_path = Path(root_path) if root_path else None
    document = parse_ltx_document(text, source_path=source_path)
    items, sections = _collect(document, localization)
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


def _worker_build_catalog(
    text,
    root_path,
    scan_dir,
    localization,
    catalog_key,
    parent_names,
):
    """Top-level worker для spawn-процесса."""
    return _build_catalog_result(
        text,
        root_path,
        scan_dir,
        localization,
        catalog_key,
        parent_names,
    )


class ItemCatalogService:
    """Строит каталог предметов через SDK-сервисы модуля."""

    def __init__(self, ctx):
        self._cache = ctx.cache
        self._assets = ctx.assets
        self._localization = ctx.localization
        self._documents = ctx.documents
        self._services = ctx.services
        self._tasks = ctx.tasks
        self._paths = ctx.paths
        self._cache.configure_namespace(
            ITEM_CATALOG_NAMESPACE,
            storage="disk",
            max_entries=4,
            max_disk_bytes=256_000_000,
        )
        # Черновик проекта меняется после каждой правки: его кэшируем
        # только в памяти, иначе на диске появятся сотни 40-МБ снимков.
        self._cache.configure_namespace(
            ITEM_CATALOG_TEXT_NAMESPACE,
            storage="memory",
            max_entries=1,
        )

    # -------------------------------------------------- корневой файл

    def find_root(self, forest) -> Optional[Path]:
        """Найти корневой файл, из которого игра собирает предметы."""
        files = list(self._assets.forest_files(forest) or ())
        if not files:
            return None

        system_root = getattr(forest, "system_root", None)
        if system_root:
            system_path = Path(system_root)
            if self._assets.file_exists(system_path):
                return system_path

        for entry in files:
            path = Path(entry.path)
            if path.name.lower() == "system.ltx":
                return path

        ranked = []

        for entry in files:
            path = Path(entry.path)
            if path.name.lower() not in ROOT_NAMES:
                continue

            # Относительный путь приходит из ctx.assets.forest_files по
            # единой политике VFS; имя файла — только защитный fallback.
            rel = str(entry.relative_path or path.name)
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

    def _path_key(self, path) -> str:
        if path is None:
            return ""
        return str(self._paths.key(path))

    def _localization_signature(self, forest, overlay=None):
        if self._localization is None:
            return ""
        try:
            return str(
                self._localization.signature(forest, overlay=overlay)
                or ""
            )
        except Exception:
            return ""

    def _snapshot_token(
        self,
        forest,
        root,
        overlay,
        loc_signature,
    ):
        return self._cache.fingerprint(
            version=str(ITEM_CATALOG_VERSION),
            key=("item_catalog", self._path_key(root)),
            deps=CacheDeps(
                forest=forest,
                subtree_root=root,
                overlay=overlay,
                values=(loc_signature,),
            ),
        )

    def _text_token(
        self,
        root,
        overlay,
        loc_signature,
        text,
    ):
        return self._cache.fingerprint(
            version=str(ITEM_CATALOG_VERSION),
            key=(
                "item_catalog_text",
                self._path_key(root) if root is not None else "",
            ),
            deps=CacheDeps(
                overlay=overlay,
                values=(loc_signature, str(text)),
            ),
        )

    def clear_memory(self):
        """Сбросить каталоги в памяти (диск остаётся до смены снимка)."""
        self._cache.clear_namespace(ITEM_CATALOG_NAMESPACE)
        self._cache.clear_namespace(ITEM_CATALOG_TEXT_NAMESPACE)

    @staticmethod
    def _effective_overlay(overlay):
        """Overlay только если в нём есть XML/LTX-черновики."""
        if overlay is None:
            return None
        sources = getattr(overlay, "source_files", None)
        if sources is None and isinstance(overlay, dict):
            sources = overlay
        return overlay if sources else None

    # -------------------------------------------------- сборка

    @heavy_operation("ItemCatalogService.build")
    def build(
        self,
        forest,
        log=None,
        config_dir=None,
        resolved_text=None,
        reuse_snapshot_cache=False,
        overlay=None,
    ) -> ItemCatalog:
        """Собрать каталог предметов."""
        overlay = self._effective_overlay(overlay)
        root = self.find_root(forest)
        cfg = config_dir or getattr(forest, "scan_dir", None)
        loc_signature = self._localization_signature(forest, overlay)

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
            token = self._snapshot_token(
                forest,
                root,
                overlay,
                loc_signature,
            )
            namespace = (
                ITEM_CATALOG_TEXT_NAMESPACE
                if overlay is not None
                else ITEM_CATALOG_NAMESPACE
            )
            key = ("catalog", self._path_key(root))
            text = None
        else:
            text = str(resolved_text)
            if (
                reuse_snapshot_cache
                and root is not None
                and overlay is None
            ):
                token = self._snapshot_token(
                    forest,
                    root,
                    overlay,
                    loc_signature,
                )
                namespace = ITEM_CATALOG_NAMESPACE
                key = ("catalog", self._path_key(root))
            else:
                token = self._text_token(
                    root,
                    overlay,
                    loc_signature,
                    text,
                )
                namespace = ITEM_CATALOG_TEXT_NAMESPACE
                key = (
                    "catalog_text",
                    self._path_key(root) if root is not None else "",
                )

        def compute():
            return self._build_catalog(
                forest,
                root,
                cfg,
                log,
                overlay,
                text,
                token,
            )

        return self._cache.get_or_compute(
            namespace,
            key,
            compute,
            version=token,
        )

    @heavy_operation("ItemCatalogService._build_catalog")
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
                resolved = self._services.assemble_resolved(
                    root,
                    forest,
                    cfg,
                    log=log,
                    overlay=overlay,
                )
                text, _sources = resolved
            except Exception as exc:
                if log:
                    log(
                        "Предметы: резолв недоступен (%s), читаю исходный файл"
                        % exc
                    )

            if not text:
                try:
                    effective = self._documents.read_effective_text(root)
                    if (
                        not effective.exists
                        and not effective.has_draft
                    ):
                        raise FileNotFoundError(str(root))
                    text = str(effective.text or "")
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
            Path(path) for path in (getattr(forest, "files", ()) or ())
        )
        parent_names = _collect_parent_names_from_documents(
            parent_files,
            self._documents,
        )
        payload = (
            text,
            str(root) if root is not None else None,
            str(cfg) if cfg is not None else None,
            localization,
            catalog_key,
            parent_names,
        )

        if (
            self._tasks is not None
            and len(text) >= _CATALOG_PROCESS_MIN_CHARS
        ):
            if log:
                log("Предметы: разбор каталога в отдельном процессе…")
            result = self._tasks.process_map(
                _worker_build_catalog,
                [payload],
                chunksize=1,
            )
            catalog = result[0]
        else:
            catalog = _build_catalog_result(*payload)

        scan_dir = getattr(forest, "scan_dir", None)
        items, changed = _fill_icon_paths(
            getattr(catalog, "items", ()) or (),
            scan_dir,
            self._assets,
        )
        if changed:
            catalog = replace(catalog, items=items)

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
    ) -> Optional[ItemEntry]:
        """Собрать одну запись предмета из текущего resolved-текста."""
        text = str(resolved_text or "")
        found = section_block(text, section)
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

    @heavy_operation("ItemCatalogService.build_entry_from_block")
    def build_entry_from_block(
        self,
        forest,
        block_text,
        section,
        offset=0,
        log=None,
        overlay=None,
    ) -> Optional[ItemEntry]:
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
            scan_dir,
            log,
            overlay,
        )
        record = _record_for_section(
            model.name,
            model,
            localization,
        )
        if record is not None:
            item, _changed = _fill_icon_paths(
                (record,),
                scan_dir,
                self._assets,
            )
            record = item[0]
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

    def _load_localization(self, forest, cfg, log=None, overlay=None):
        if self._localization is None:
            return None
        try:
            kwargs = {"config_dir": cfg, "log": log}
            if overlay is not None:
                kwargs["overlay"] = overlay
            table = self._localization.load(forest, **kwargs)
            return self._localization.lookup(table)
        except Exception as exc:
            if log:
                log("Предметы: локализация недоступна: %s" % exc)
            return None

# -*- coding: utf-8 -*-
"""Определение цели патча и безопасных путей патч-мода.

Главное правило: патч привязывается к **корню загрузки**, а не к
непосредственному include-родителю. Корень загрузки — файл, который
движок открывает как самостоятельный конфиг и для которого ищет
``mod_<имя>_*.ltx``.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, Optional, Sequence, Tuple

from core.cache.service import CacheService
from core.tools.cache import ObjectCache, project_overlay_signature
from core.tools.fs import forest_config_dir, normalize_path
from core.tools.paths import path_key
from core.tools.text import safe_filename_component
from core.patching.models import PatchTarget
from core.xml.overlay import xml_overlay_scope


_DRIVE_RE = re.compile(r"^[a-zA-Z]:")


def _as_path(value) -> Path:
    return normalize_path(Path(value))


def forest_scan_dir(forest) -> Optional[Path]:
    scan_dir = forest_config_dir(forest)
    if scan_dir is None:
        return None
    return _as_path(scan_dir)


_INDEX_ATTR = "_ace_patch_target_index"
_XML_INDEX_ATTR = "_ace_xml_patch_target_index"

_DERIVED_FOREST_ATTRS = (
    _INDEX_ATTR,
    _XML_INDEX_ATTR,
)


def invalidate_forest_indexes(forest) -> None:
    """Сбросить производные индексы, приклеенные к лесу.

    Лес — разделяемый объект: после добавления/удаления виртуального
    файла его ``files``/``include_parents``/``xml_files`` меняются, и
    старый индекс целей патча уже не соответствует содержимому.
    """
    for attr in _DERIVED_FOREST_ATTRS:
        try:
            delattr(forest, attr)
        except (AttributeError, TypeError):
            pass


def _forest_index(forest):
    """Нормализованные файлы и карта родителей, посчитанные один раз.

    ``root_candidates`` вызывается для каждого изменённого файла проекта.
    При этом раньше на каждый вызов заново нормализовались все пути дерева
    (для больших VFS — десятки тысяч). Индекс хранится на самом forest и
    живёт столько же, сколько дерево.
    """
    cached = getattr(forest, _INDEX_ATTR, None)
    if cached is not None:
        return cached

    files = getattr(forest, "files", None)
    if files is None:
        files = [
            Path(p)
            for p in (getattr(forest, "rel_paths", {}) or {})
            if Path(p).suffix.lower() == ".ltx"
        ]

    normalized_files = tuple(_as_path(p) for p in files)
    file_keys = frozenset(path_key(p) for p in normalized_files)

    parents = {}
    for path, values in (
        getattr(forest, "include_parents", {}) or {}
    ).items():
        parent_path = _as_path(path)
        parents[path_key(parent_path)] = tuple(
            _as_path(p) for p in values
        )

    index = (normalized_files, file_keys, parents)

    try:
        setattr(forest, _INDEX_ATTR, index)
    except Exception:
        # Forest-подобные объекты из тестов могут запрещать атрибуты.
        pass

    return index


def _root_from_patch_name(path, files) -> Optional[Path]:
    """Найти корень по имени DLTX-патча ``mod_<root>_<suffix>.ltx``.

    Нужен для случаев, когда патч ещё не привязан к корню в дереве
    (например, forest из теста или только что созданный виртуальный
    файл). Ищем самый длинный подходящий stem в той же папке.
    """
    path = _as_path(path)
    name = path.stem.lower()
    if not name.startswith("mod_"):
        return None

    remainder = name[4:]
    best = None
    parent_key = path_key(path.parent)

    for candidate in files:
        candidate = _as_path(candidate)
        if path_key(candidate.parent) != parent_key:
            continue
        if candidate.name.lower().startswith("mod_"):
            continue

        stem = candidate.stem.lower()
        if not remainder.startswith(stem + "_"):
            continue

        if best is None or len(stem) > len(best.stem):
            best = candidate

    return best


def root_candidates(forest, source_path) -> Tuple[Path, ...]:
    """Вернуть все корни загрузки, к которым относится файл."""
    source = _as_path(source_path)
    source_key = path_key(source)
    files, file_keys, parents = _forest_index(forest)

    if source_key not in file_keys and source_key not in parents:
        return (source,)

    if not parents.get(source_key) and source.name.lower().startswith("mod_"):
        base = _root_from_patch_name(source, files)
        if base is not None and path_key(base) != source_key:
            return root_candidates(forest, base)

    def walk(node: Path, trail: frozenset) -> set:
        node_key = path_key(node)
        if node_key in trail:
            return {node}

        node_parents = parents.get(node_key, ())

        if not node_parents:
            return {node}

        roots = set()
        for parent in node_parents:
            if parent.name.lower().startswith("mod_"):
                # Непривязанный mod_*.ltx не является корнем загрузки,
                # но и настоящего корня у него нет.
                roots.add(parent)
                continue
            roots.update(walk(parent, trail | {node_key}))
        return roots

    found = walk(source, frozenset())
    return tuple(sorted(found, key=path_key))


def resolve_patch_target(
    forest,
    source_path,
    explicit_root=None,
) -> PatchTarget:
    """Определить корень загрузки для изменения файла."""
    source = _as_path(source_path)
    candidates = root_candidates(forest, source)

    if explicit_root is not None:
        root = _as_path(explicit_root)
        return PatchTarget(
            source_path=source,
            root_path=root,
            candidates=candidates,
            reason="Корень задан явно",
            ambiguous=False,
        )

    if len(candidates) == 1:
        return PatchTarget(
            source_path=source,
            root_path=candidates[0],
            candidates=candidates,
            reason="Единственный корень загрузки",
            ambiguous=False,
        )

    if not candidates:
        return PatchTarget(
            source_path=source,
            root_path=None,
            candidates=(),
            reason="Корень загрузки не найден",
            ambiguous=True,
        )

    return PatchTarget(
        source_path=source,
        root_path=None,
        candidates=candidates,
        reason=(
            "Файл входит в несколько корней загрузки; нужен явный выбор"
        ),
        ambiguous=True,
    )


def _load_last_tail(suffix: str) -> str:
    """Суффикс, который сортируется после обычных имён модов.

    Resolver4 загружает ``mod_<root>_*.ltx`` по возрастанию имени, поэтому
    патч должен стоять в конце списка. Префикс ``~`` (0x7E) старше
    латинских букв, цифр и точки с запятой, которые обычно встречаются
    в именах модов.
    """
    tail = safe_filename_component(suffix, "ace")
    if not tail.startswith("~"):
        tail = "~" + tail
    return tail


def patch_file_name(root_path, suffix: str = "ace") -> str:
    """Имя DLTX-файла для корня: ``mod_<root>_~<suffix>.ltx``."""
    root = Path(root_path)
    stem = safe_filename_component(root.stem, "root")
    tail = _load_last_tail(suffix)
    return "mod_%s_%s.ltx" % (stem, tail)


def _mod_prefix(root_path) -> str:
    return "mod_%s_" % safe_filename_component(Path(root_path).stem, "root")


# Кэш списка mod_*.ltx в каталоге корня. Планирование вызывается для
# каждого изменённого файла, а каталог gamedata/configs может содержать
# тысячи файлов; повторный listdir на каждый план не нужен.
PATCH_NAMES_CACHE_VERSION = "patch-names-v1"
PATCH_NAMES_NAMESPACE = "patching.names"
PATCH_NAMES_CACHE_MAX_ENTRIES = 256

_names_cache_service = None


class _PatchNamesCacheView:
    """Диагностическое представление namespace'а ``patching.names``."""

    def __len__(self):
        stats = _names_cache().backend_stats().get(
            PATCH_NAMES_NAMESPACE,
            {},
        )
        return int(stats.get("entries", 0))

    def clear(self):
        _names_cache().clear_namespace(PATCH_NAMES_NAMESPACE)

    def _mapping(self):
        result = {}
        for key, _snapshot_id, value in _names_cache().namespace_items(
            PATCH_NAMES_NAMESPACE
        ):
            logical = key[-1] if isinstance(key, tuple) else key
            result[logical] = value
        return result

    def __iter__(self):
        return iter(self._mapping())

    def __getitem__(self, key):
        return self._mapping()[key]

    def __bool__(self):
        return len(self) > 0

    def keys(self):
        return self._mapping().keys()

    def update(self, mapping):
        service = _names_cache()
        for logical, value in dict(mapping).items():
            service.set(
                PATCH_NAMES_NAMESPACE,
                (PATCH_NAMES_CACHE_VERSION, logical),
                value,
                snapshot_id="",
            )


def configure_cache_service(cache_service):
    """Назначить общий ``CacheService`` для кэша имён патчей."""
    global _names_cache_service
    _names_cache_service = cache_service
    if cache_service is not None:
        cache_service.register_backend(
            PATCH_NAMES_NAMESPACE,
            ObjectCache(max_entries=PATCH_NAMES_CACHE_MAX_ENTRIES),
        )


def _names_cache():
    global _names_cache_service
    if _names_cache_service is None:
        _names_cache_service = CacheService()
        _names_cache_service.register_backend(
            PATCH_NAMES_NAMESPACE,
            ObjectCache(max_entries=PATCH_NAMES_CACHE_MAX_ENTRIES),
        )
    return _names_cache_service


_PATCH_NAMES_CACHE = _PatchNamesCacheView()


def existing_patch_names(root_path, snapshot_id="") -> list:
    """Имена ``mod_*`` в каталоге корня с кэшем по mtime каталога."""
    parent = Path(root_path).parent
    parent_key = path_key(parent)

    try:
        mtime = parent.stat().st_mtime_ns
    except OSError:
        return []

    cache = _names_cache()
    cache_key = (PATCH_NAMES_CACHE_VERSION, parent_key)
    snapshot = str(snapshot_id or "")
    cached = cache.get(
        PATCH_NAMES_NAMESPACE,
        cache_key,
        snapshot_id=snapshot,
    )
    if cached is not None and cached[0] == mtime:
        return list(cached[1])

    try:
        names = [
            entry.name
            for entry in parent.iterdir()
            if entry.is_file() and entry.name.lower().startswith("mod_")
        ]
    except OSError:
        return []

    cache.set(
        PATCH_NAMES_NAMESPACE,
        cache_key,
        (mtime, tuple(names)),
        deps=(parent,),
        snapshot_id=snapshot,
    )
    return names


def preferred_suffix(options) -> str:
    """Суффикс патча с учётом проекта: ``ace`` или ``ace_<project>``."""
    suffix = getattr(options, "suffix", "") or "ace"
    project_tag = getattr(options, "project_tag", "") or ""
    if project_tag:
        suffix = "%s_%s" % (suffix, project_tag)
    return suffix


def _existing_suffixes(root_path, existing_names) -> list:
    prefix = _mod_prefix(root_path)
    result = []

    for name in existing_names or ():
        low = str(name).lower()
        if not low.startswith(prefix) or not low.endswith(".ltx"):
            continue
        suffix = low[len(prefix):-4]
        if suffix:
            result.append(suffix)

    return result


def choose_load_last_suffix(
    root_path,
    existing_names=(),
    preferred: str = "ace",
) -> str:
    """Выбрать суффикс, который загрузится после существующих патчей."""
    base = _load_last_tail(preferred)
    suffixes = _existing_suffixes(root_path, existing_names)

    if not suffixes:
        return base

    maximum = max(suffixes)

    if base > maximum and base not in suffixes:
        return base

    candidate = maximum + "~"
    while candidate in suffixes:
        candidate += "~"
    return candidate


def patch_file_rel(forest, root_path, suffix: str = "ace") -> Path:
    """Путь патч-файла относительно ``gamedata/configs``."""
    root = _as_path(root_path)
    name = patch_file_name(root, suffix)
    scan_dir = forest_scan_dir(forest)

    if scan_dir is not None:
        try:
            rel_parent = root.parent.relative_to(scan_dir)
        except ValueError:
            rel_parent = Path()
    else:
        rel_parent = Path()

    return rel_parent / name


def patch_mod_file_rel(forest, root_path, suffix: str = "ace") -> Path:
    """Путь файла внутри патч-мода, включая ``gamedata/configs``."""
    return Path("gamedata") / "configs" / patch_file_rel(
        forest,
        root_path,
        suffix,
    )


def suggest_patch_mod_name(root_path) -> str:
    root = Path(root_path)
    return "ACE Patch - %s" % root.stem


def unique_suffix(root_path, existing_names: Iterable[str] = ()) -> str:
    """Суффикс, который не совпадает с существующими патчами и идёт после них."""
    return choose_load_last_suffix(root_path, existing_names, "ace")


def is_under(path: Path, parent: Path) -> bool:
    """True, если ``path`` лежит внутри ``parent``."""
    try:
        path = _as_path(path)
        parent = _as_path(parent)
        path_key_value = path_key(path)
        parent_key_value = path_key(parent)
        return os.path.commonpath(
            [path_key_value, parent_key_value]
        ) == parent_key_value
    except (ValueError, OSError):
        return False


def validate_patch_mod_root(
    patch_mod_root,
    forbidden_roots: Sequence[Path] = (),
) -> Tuple[bool, str]:
    """Проверить, что каталог патч-мода не является оригиналом/Overwrite."""
    root = _as_path(patch_mod_root)

    if not str(root).strip():
        return False, "Не задан каталог патч-мода"

    parts = [part.lower() for part in root.parts]
    if "overwrite" in parts:
        return False, "Каталог Overwrite запрещён для патчей"

    for forbidden in forbidden_roots:
        if forbidden is None:
            continue
        if is_under(root, forbidden):
            return (
                False,
                "Каталог патча находится внутри защищённого каталога: %s"
                % forbidden,
            )

    if _DRIVE_RE.match(str(root)):
        # Абсолютный путь допустим: это отдельный мод, а не VFS.
        return True, ""

    if root.is_absolute():
        return True, ""

    return False, "Каталог патч-мода должен быть абсолютным"


def validate_patch_files(
    generated,
    allowed_configs=(".ltx", ".xml"),
    allow_scripts: bool = False,
    asset_rules=None,
) -> Tuple[bool, str]:
    """Проверить относительные пути файлов сгенерированного патча.

    ``allowed_configs`` — разрешённые расширения в ``gamedata/configs``;
    ``None`` означает «любое расширение». ``allow_scripts`` разрешает
    DXML-скрипт строго в ``gamedata/scripts/modxml_*.script``.
    ``asset_rules`` — ``{каталог: (расширения, ...)}`` для двоичных
    ресурсов, зарегистрированных модулями (например,
    ``{"sounds": (".ogg",)}``).
    """
    rules = {}
    for root, suffixes in (asset_rules or {}).items():
        normalized = {
            str(suffix).lower()
            for suffix in (suffixes or ())
            if str(suffix)
        }
        if normalized:
            rules[str(root).lower()] = normalized

    for file in getattr(generated, "files", ()) or ():
        rel = Path(file.relative_path)

        if rel.is_absolute() or ".." in rel.parts:
            return False, "Небезопасный путь патч-файла: %s" % rel

        parts = [part.lower() for part in rel.parts]
        if "overwrite" in parts:
            return False, "Патч не должен попадать в Overwrite"

        if tuple(parts[:2]) == ("gamedata", "configs"):
            if (
                allowed_configs is not None
                and rel.suffix.lower() not in allowed_configs
            ):
                return False, (
                    "В gamedata/configs недопустимое расширение: %s" % rel
                )
            continue

        if len(parts) >= 2 and parts[0] == "gamedata":
            root = parts[1]
            if root in rules:
                if (
                    rel.suffix.lower() in rules[root]
                    and len(parts) >= 3
                ):
                    continue
                return False, (
                    "В gamedata/%s недопустимый ресурс: %s"
                    % (root, rel)
                )

        if allow_scripts and tuple(parts[:2]) == ("gamedata", "scripts"):
            if rel.suffix.lower() != ".script":
                return False, (
                    "DXML-патч должен иметь расширение .script: %s" % rel
                )
            if len(parts) != 3 or not parts[2].startswith("modxml_"):
                return False, (
                    "DXML-скрипт должен лежать в gamedata/scripts и "
                    "начинаться с modxml_: %s" % rel
                )
            continue

        if allow_scripts:
            return False, (
                "Патч должен лежать в gamedata/configs или "
                "gamedata/scripts: %s" % rel
            )
        return False, "Патч должен лежать в gamedata/configs: %s" % rel

    return True, ""


# ---------------------------------------------------------------- XML


_XML_INCLUDE_RE = re.compile(r'"([^"]*)"')


def xml_relative_path(forest, source_path) -> Path:
    """Путь XML-файла относительно ``gamedata/configs``."""
    source = _as_path(source_path)
    source_key = path_key(source)
    rel_paths = getattr(forest, "rel_paths", None) or {}
    value = rel_paths.get(source)
    if value is None:
        value = rel_paths.get(str(source))
    if value is not None:
        return Path(str(value).replace("/", "\\"))
    for path, candidate in rel_paths.items():
        if path_key(path) == source_key:
            return Path(str(candidate).replace("/", "\\"))
    scan_dir = forest_scan_dir(forest)
    if scan_dir is not None:
        try:
            return source.relative_to(scan_dir)
        except ValueError:
            pass
    return Path(source.name)


def xml_virtual_name(config_dir, path) -> str:
    """Игровое имя XML-файла: ``ui\\file.xml``."""
    path = _as_path(path)
    config_dir = _as_path(config_dir) if config_dir is not None else None
    if config_dir is not None:
        try:
            return str(path.relative_to(config_dir)).replace("/", "\\")
        except ValueError:
            pass
    return str(path.name)


def _xml_include_targets(
    include: str,
    config_dir: Path,
    files: Sequence[Path],
    by_key=None,
    virtual_names=None,
):
    from core.tools.fs import pattern_match

    include = str(include).replace("/", "\\").strip()
    if not include:
        return []

    if "*" in include or "?" in include:
        result = []
        names = virtual_names or {
            path: xml_virtual_name(config_dir, path) for path in files
        }
        for path, rel in names.items():
            if pattern_match(rel, include):
                result.append(path)
        return result

    target = config_dir / include.replace("\\", "/")
    if by_key is not None:
        found = by_key.get(path_key(target))
        return [found] if found is not None else []

    target_key = path_key(target)
    for path in files:
        if path_key(path) == target_key:
            return [path]
    return []


def _xml_overlay_texts(overlay):
    """XML-черновики проекта: ``{path_key: (путь, текст)}``."""
    if overlay is None:
        return {}
    source_files = getattr(overlay, "source_files", None) or {}
    result = {}
    for path, text in source_files.items():
        path = _as_path(path)
        if path.suffix.lower() != ".xml":
            continue
        result[path_key(path)] = (path, str(text))
    return result


def _xml_overlay_key(overlay):
    """Подпись XML-части overlay для кэша индекса."""
    return project_overlay_signature(xml_overlay_scope(overlay))


def _xml_target_index(forest, overlay=None):
    overlay_key = _xml_overlay_key(overlay)
    cached = getattr(forest, _XML_INDEX_ATTR, None)
    if (
        isinstance(cached, tuple)
        and len(cached) == 5
        and cached[3] == overlay_key
    ):
        return cached

    from core.tools.fs import read_xml_text

    overlay_texts = _xml_overlay_texts(overlay)
    file_by_key = {}
    for path in (getattr(forest, "xml_files", None) or ()):
        path = _as_path(path)
        file_by_key[path_key(path)] = path
    for key, (path, _text) in overlay_texts.items():
        file_by_key[key] = path
    for path in (getattr(overlay, "new_files", None) or ()):
        path = _as_path(path)
        if path.suffix.lower() == ".xml":
            file_by_key[path_key(path)] = path
    files = sorted(file_by_key.values(), key=path_key)

    config_dir = forest_scan_dir(forest)
    parents = {}

    if config_dir is not None:
        by_key = {
            key: path for key, path in file_by_key.items()
        }
        virtual_names = {
            path: xml_virtual_name(config_dir, path)
            for path in files
        }
        for path in files:
            entry = overlay_texts.get(path_key(path))
            if entry is None:
                try:
                    text = read_xml_text(path)
                except Exception:
                    continue
            else:
                text = entry[1]
            for line in text.splitlines():
                stripped = line.strip()
                if not (stripped.startswith("#") and "#include" in stripped):
                    continue
                match = _XML_INCLUDE_RE.search(stripped)
                if not match:
                    continue
                for child in _xml_include_targets(
                    match.group(1),
                    config_dir,
                    files,
                    by_key=by_key,
                    virtual_names=virtual_names,
                ):
                    parents.setdefault(path_key(child), set()).add(path)

    index = (
        frozenset(files),
        frozenset(file_by_key),
        config_dir,
        overlay_key,
        parents,
    )
    try:
        setattr(forest, _XML_INDEX_ATTR, index)
    except Exception:
        pass
    return index


def xml_root_candidates(forest, source_path,
                        overlay=None) -> Tuple[Path, ...]:
    """Все XML-корни, в include-дерево которых входит файл.

    ``overlay`` — снимок черновиков проекта: XML-файлы из
    ``source_files`` читаются из него, а не с диска. Это нужно, чтобы
    правка ``#include`` в черновике сразу меняла цель патча.
    """
    source = _as_path(source_path)
    source_key = path_key(source)
    files, file_keys, _config_parts, _overlay_key, parents = (
        _xml_target_index(
            forest,
            overlay=overlay,
        )
    )

    if source_key not in file_keys and source_key not in parents:
        return (source,)

    def walk(node: Path, trail: frozenset) -> set:
        node_key = path_key(node)
        if node_key in trail:
            return {node}
        node_parents = parents.get(node_key, ())
        if not node_parents:
            return {node}
        roots = set()
        for parent in node_parents:
            roots.update(walk(parent, trail | {node_key}))
        return roots

    found = walk(source, frozenset())
    return tuple(sorted(found, key=path_key))


def xml_root_virtual_names(config_dir, roots) -> Tuple[str, ...]:
    return tuple(
        xml_virtual_name(config_dir, root)
        for root in roots
    )


def xml_patch_file_rel(forest, suffix: str = "ace") -> Path:
    """Имя DXML-скрипта в ``gamedata/scripts``."""
    tail = safe_filename_component(suffix, "ace")
    if not tail.startswith("~"):
        tail = "~" + tail
    return Path("modxml_%s.script" % tail)

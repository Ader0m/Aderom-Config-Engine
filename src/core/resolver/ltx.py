# -*- coding: utf-8 -*-
"""LtxResolverAdapter — адаптер к внешнему резолверу Resolver4.py."""

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from core.cache.service import CacheService
from core.models import LineSource
from core.patching.ltx.multiline import analyze_multiline_edit
from core.resolver.attribution import pretty_source
from core.tools.cache import resolver_signature
from core.tools.text import safe_filename_component
from core.tools.fs import (
    find_resolver_script,
    load_resolver_module,
)
from core.tools.paths import path_key

RESOLVED_CHANGES_CACHE_VERSION = "resolved-changes-v1"
RESOLVED_CHANGES_NAMESPACE = "resolver.changes"


@dataclass(frozen=True)
class ResolvedSectionValue:
    """Эффективное значение секции вместе с происхождением."""

    key: str
    value: str = ""
    source_section: str = ""
    parent: str = ""
    chain: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ResolvedSection:
    """Разрешённая секция: значения, упорядоченные родители, происхождение."""

    name: str
    parents: tuple[str, ...] = field(default_factory=tuple)
    values: tuple[ResolvedSectionValue, ...] = field(default_factory=tuple)


class ResolvedAssembly:
    """Результат ``assemble_resolved``: текст, источники и структура секций.

    Сохраняет совместимость с прежним распаковыванием ``text, sources`` и
    добавляет ``sections`` — структуру с родителями и происхождением.
    """

    __slots__ = ("text", "line_sources", "sections")

    def __init__(self, text, line_sources=(), sections=()):
        self.text = str(text or "")
        self.line_sources = tuple(line_sources or ())
        self.sections = tuple(sections or ())

    def __iter__(self):
        yield self.text
        yield self.line_sources

    def __len__(self):
        return 2

    def __getitem__(self, index):
        return (self.text, self.line_sources)[index]

    def section(self, name):
        wanted = str(name or "").strip().lower()
        for section in self.sections:
            if str(section.name).lower() == wanted:
                return section
        return None

    def __reduce__(self):
        return (
            ResolvedAssembly,
            (self.text, self.line_sources, self.sections),
        )


def _log(log, message):
    if log is None:
        return
    try:
        log(message)
    except Exception:
        pass


class LtxResolverAdapter:
    """
    Адаптер к внешнему инструменту разрешения конфигов.

    Внешний инструмент:
        core/Resolver4.py

    Адаптер не реализует саму логику движка.
    Он только подключает внешний резолвер и нормализует работу с ним.
    """

    def __init__(self, resolver_script=None, cache_service=None):
        if resolver_script is None:
            resolver_script = find_resolver_script()

        if resolver_script is None:
            raise FileNotFoundError("Resolver4.py не найден")

        self.resolver_script = Path(resolver_script)
        self._cache_service = cache_service or CacheService()

        self._mod = load_resolver_module(self.resolver_script)
        self._semantic_cls = None

        cls = getattr(self._mod, "LtxResolver", None)
        if cls is None:
            raise RuntimeError(
                "В %s нет класса LtxResolver" % self.resolver_script
            )

        self._cls = cls

    def _semantic_class(self):
        """Подкласс движка, который записывает происхождение значений."""
        if self._semantic_cls is None:
            from core.semantic.provenance import SemanticProvenanceMixin

            self._semantic_cls = type(
                "_AceSemanticLtxResolver",
                (SemanticProvenanceMixin, self._cls),
                {},
            )
        return self._semantic_cls

    def _make(self, root_path, semantic=False):
        """
        Создаёт экземпляр внешнего резолвера.

        Поддерживаются оба варианта сигнатуры:
            LtxResolver(path, use_cache=False, verbose=False)
            LtxResolver(path, verbose=False)
        """
        cls = self._semantic_class() if semantic else self._cls
        try:
            return cls(
                str(root_path),
                use_cache=False,
                verbose=False,
            )
        except TypeError:
            return cls(
                str(root_path),
                verbose=False,
            )

    def _make_with_overlay(self, root_path, overlay=None, log=None,
                           semantic=False):
        """Создать резолвер и наложить виртуальные файлы проекта."""
        resolver = self._make(root_path, semantic=semantic)

        source_files = getattr(overlay, "source_files", None)
        if source_files is None:
            source_files = overlay
        if not source_files:
            return resolver

        import os

        from core.tools.fs import pattern_match

        files = {}
        new_ltx = []
        for path, text in source_files.items():
            current = path_key(path)
            files[current] = str(text or "")
            if Path(path).suffix.lower() == ".ltx":
                try:
                    if not os.path.isfile(str(path)):
                        new_ltx.append(str(path))
                except OSError:
                    new_ltx.append(str(path))

        original_read_lines = resolver._read_lines
        original_load_file = resolver._load_file
        original_file_list = resolver._file_list
        original_load_mods = resolver._load_mod_files
        depth_step = getattr(self._mod, "MOD_DEPTH_STEP", -200)
        loaded_virtual = set()

        def read_lines(path):
            current = path_key(path)
            if current in files:
                return (
                    files[current]
                    .replace("\r\n", "\n")
                    .replace("\r", "\n")
                    .split("\n")
                )
            return original_read_lines(path)

        def load_file(fn, inc_path, name, current_file_name, depth):
            current = path_key(fn)
            if current in files:
                if current in loaded_virtual:
                    return
                loaded_virtual.add(current)
                previous = current_file_name[0]
                current_file_name[0] = name
                resolver._ltx_load(
                    fn,
                    inc_path,
                    False,
                    current_file_name,
                    depth,
                )
                current_file_name[0] = previous
                return
            return original_load_file(
                fn,
                inc_path,
                name,
                current_file_name,
                depth,
            )

        def file_list(folder, mask):
            result = list(original_file_list(folder, mask))
            folder_norm = path_key(folder)
            for path in files:
                if os.path.dirname(path) != folder_norm:
                    continue
                name = os.path.basename(path)
                if pattern_match(name, mask):
                    result.append(name.lower())
            return sorted(set(result), key=lambda value: value.lower())

        root_norm = path_key(root_path)

        def load_mods(current_file_name, folder):
            original_load_mods(current_file_name, folder)

            # Новые LTX-файлы проекта не существуют на диске и потому не
            # попадают в обычный обход. Подключаем их как дополнительные
            # DLTX-патчи текущего корня.
            depth = depth_step
            for path in sorted(new_ltx, key=path_key):
                current = path_key(path)
                name = os.path.basename(path)
                if current == root_norm:
                    _log(
                        log,
                        "DLTX overlay: %s — Пропущено "
                        "(это корневой файл)" % name,
                    )
                    continue
                if current in loaded_virtual:
                    _log(
                        log,
                        "DLTX overlay: %s — Пропущено "
                        "(уже загружен штатно)" % name,
                    )
                    continue
                resolver._load_file(
                    path,
                    os.path.dirname(path),
                    os.path.basename(path),
                    current_file_name,
                    depth,
                )
                _log(
                    log,
                    "DLTX overlay: %s — Выполнено" % name,
                )
                depth += depth_step

        resolver._read_lines = read_lines
        resolver._load_file = load_file
        resolver._file_list = file_list
        resolver._load_mod_files = load_mods
        return resolver

    def _resolved_changes(self, original_text, current_text,
                          line_sources=()):
        original_digest = hashlib.sha1(
            str(original_text or "").encode("utf-8", "replace")
        ).hexdigest()
        current_digest = hashlib.sha1(
            str(current_text or "").encode("utf-8", "replace")
        ).hexdigest()
        key = (
            RESOLVED_CHANGES_CACHE_VERSION,
            original_digest,
            current_digest,
        )

        def compute():
            analysis = analyze_multiline_edit(
                original_text,
                current_text,
                line_sources=line_sources,
            )
            return (analysis.changes, analysis.issues)

        return self._cache_service.get_or_compute(
            RESOLVED_CHANGES_NAMESPACE,
            key,
            compute,
            snapshot_id="%s:%s" % (original_digest, current_digest),
        )

    def _apply_resolved_overrides(self, resolver, overrides, log=None):
        if not overrides:
            return

        item_cls = getattr(self._mod, "Item", None)
        sect_cls = getattr(self._mod, "Sect", None)
        if item_cls is None or sect_cls is None:
            return

        by_name = {
            str(name).lower(): sect
            for name, sect in (getattr(resolver, "data", ()) or ())
        }

        def ensure_section(name):
            section = by_name.get(name)
            if section is None:
                section = sect_cls(name)
                by_name[name] = section
            return section

        for root_path, value in sorted(
            overrides.items(),
            key=lambda item: str(item[0]).lower(),
        ):
            original_text, current_text = value[0], value[1]
            line_sources = value[2] if len(value) > 2 else ()
            if original_text == current_text:
                continue

            # Защита от повреждённого/дублированного resolved-черновика:
            # иначе diff на 80 МБ против 40 МБ фактически вешает резолв.
            if len(current_text) > len(original_text) * 1.5 + 1_000_000:
                _log(
                    log,
                    "Resolved overlay: %s — пропущено "
                    "(текст подозрительно больше оригинала: %d > %d)"
                    % (
                        Path(root_path).name,
                        len(current_text),
                        len(original_text),
                    ),
                )
                continue

            changes, issues = self._resolved_changes(
                original_text,
                current_text,
                line_sources,
            )
            if any(issue.severity == "error" for issue in issues):
                _log(
                    log,
                    "Resolved overlay: %s — Пропущено (ошибки правки)"
                    % Path(root_path).name,
                )
                continue

            applied = 0
            for change in changes:
                kind = change.kind
                section = str(change.section or "").lower()
                key = change.key

                if kind == "delete_section":
                    by_name.pop(section, None)
                    applied += 1
                    continue

                if kind == "add_section":
                    snapshot = change.section_snapshot
                    if snapshot is None:
                        continue
                    target = ensure_section(section)
                    target.data = [
                        item_cls(key_name, key_value, str(root_path), 0, 0)
                        for key_name, key_value in snapshot.values
                    ]
                    applied += 1
                    continue

                if kind in ("add_parent", "remove_parent"):
                    continue

                if not key:
                    continue

                target = ensure_section(section)

                if kind == "delete_key":
                    target.data = [
                        item for item in target.data
                        if item.first != key
                    ]
                    applied += 1
                    continue

                if kind in (
                    "set_key",
                    "add_key",
                    "list_append",
                    "list_remove",
                ):
                    new_value = change.new_value
                    existing = None
                    for item in target.data:
                        if item.first == key:
                            existing = item
                            break
                    if existing is None:
                        target.data.append(
                            item_cls(
                                key,
                                new_value,
                                str(root_path),
                                0,
                                0,
                            )
                        )
                    else:
                        existing.second = new_value
                        existing.filename = str(root_path)
                    applied += 1

            _log(
                log,
                "Resolved overlay: %s — Выполнено (изменений: %d)"
                % (Path(root_path).name, applied),
            )

        resolver.data = sorted(
            by_name.items(),
            key=lambda entry: str(entry[0]).lower(),
        )

    def pass_only(self, root_path, overlay=None, log=None) -> int:
        """
        Делает проход резолвером и возвращает количество секций.
        """
        r = self._make_with_overlay(root_path, overlay, log=log)
        r.load()
        self._apply_resolved_overrides(
            r,
            getattr(overlay, "resolved_edits", None),
            log=log,
        )

        return len(getattr(r, "data", []))

    def assemble_text(self, root_path, source_map=None, overlay=None,
                      log=None) -> str:
        """
        Собирает итоговый текст через внешний резолвер.
        """
        r = self._make_with_overlay(root_path, overlay, log=log)
        r.load()
        self._apply_resolved_overrides(
            r,
            getattr(overlay, "resolved_edits", None),
            log=log,
        )

        sm = source_map or {}

        lines = [
            "; Assembled root: %s" % root_path,
            "; Resolver module: %s" % self.resolver_script,
            "",
        ]

        for sec_name, sect in r.data:
            sec_src = ""

            for it in sect.data:
                if getattr(it, "filename", ""):
                    sec_src = pretty_source(it.filename, sm)
                    break

            if sec_src:
                lines.append("[%s] ; <= %s" % (sec_name, sec_src))
            else:
                lines.append("[%s]" % sec_name)

            for it in sect.data:
                key = str(getattr(it, "first", "") or "")
                val = getattr(it, "second", "")

                if val is None:
                    val_s = ""
                elif hasattr(val, "name") and type(val).__name__ == "DLTXToken":
                    val_s = "<%s>" % val.name
                else:
                    val_s = str(val)

                src = pretty_source(getattr(it, "filename", ""), sm)

                if "\n" in val_s or "\r" in val_s:
                    lines.append("%s = %s" % (key, val_s))
                    lines.append("; <= %s" % src)
                elif val_s == "":
                    lines.append("%s = ; <= %s" % (key, src))
                else:
                    lines.append("%s = %s ; <= %s" % (key, val_s, src))

            lines.append("")

        return "\n".join(lines)

    def _render_resolved(self, root_path, resolver, source_map=None,
                         abs_map=None):
        """Текст и построчные источники как проекция итоговых секций."""
        from core.semantic.provenance import render_sections

        return render_sections(
            root_path,
            str(self.resolver_script),
            ((name, sect.data) for name, sect in resolver.data),
            source_map=source_map,
            abs_map=abs_map,
        )

    def _can_semantic(self):
        """Поддерживает ли загруженный резолвер инструментирование.

        Для настоящего ``Resolver4`` — да. Для минимальных тестовых
        резолверов остаётся прежний путь без модели.
        """
        return all(
            hasattr(self._cls, name)
            for name in ("_sort_and_filter_section", "_evaluate_section")
        )

    def _build_resolved_sections(self, resolver, root_path, source_map,
                                 abs_map, semantic=False):
        """Структура секций: значения, упорядоченные родители, происхождение."""
        from core.semantic.models import RootRef
        from core.semantic.provenance import ProvenanceStore

        sections = []
        effective_keys = {}
        parent_map = {}
        snapshots = []
        store = None
        if semantic:
            store = ProvenanceStore(
                resolver,
                RootRef(path=Path(root_path), snapshot_id=""),
                source_map=source_map,
                abs_map=abs_map,
            )
        for name, sect in resolver.data:
            items = tuple(getattr(sect, "data", ()) or ())
            keys = set()
            for item in items:
                key = getattr(item, "first", None)
                if key:
                    keys.add(str(key).lower())
            effective_keys[name] = keys
            snapshot = store.build_section(name) if store is not None else None
            snapshots.append((name, sect, snapshot))
            if snapshot is not None:
                parents = tuple(str(parent) for parent in snapshot.parents)
            else:
                raw_parents = (
                    getattr(resolver, "resolved_parent_data_map", None) or {}
                ).get(name, ())
                parents = tuple(
                    str(parent).lstrip("!").lower()
                    for parent in raw_parents
                    if parent
                )
            parent_map[name] = parents

        for name, sect, snapshot in snapshots:
            parents = parent_map.get(name, ())
            values = []
            if snapshot is not None:
                for prop in snapshot.properties:
                    key = str(prop.key)
                    winner = prop.winner
                    chain = tuple(
                        dict.fromkeys(
                            str(src.section)
                            for src in (prop.chain or ())
                            if str(getattr(src, "section", "") or "")
                        )
                    )
                    source_section = str(
                        getattr(winner, "section", "") or ""
                    )
                    if not source_section:
                        source_section = chain[-1] if chain else name
                    parent = ""
                    for candidate in reversed(parents):
                        if key.lower() in effective_keys.get(candidate, ()):
                            parent = candidate
                            break
                    raw_value = prop.value
                    value = "" if raw_value is None else str(raw_value)
                    values.append(
                        ResolvedSectionValue(
                            key=key,
                            value=value,
                            source_section=source_section,
                            parent=parent,
                            chain=chain,
                        )
                    )
            else:
                for item in tuple(getattr(sect, "data", ()) or ()):
                    key = getattr(item, "first", None)
                    if not key:
                        continue
                    raw_value = getattr(item, "second", None)
                    value = "" if raw_value is None else str(raw_value)
                    parent = ""
                    for candidate in reversed(parents):
                        if str(key).lower() in effective_keys.get(candidate, ()):
                            parent = candidate
                            break
                    values.append(
                        ResolvedSectionValue(
                            key=str(key),
                            value=value,
                            source_section=name,
                            parent=parent,
                            chain=(name,),
                        )
                    )
            sections.append(
                ResolvedSection(
                    name=str(name),
                    parents=parents,
                    values=tuple(values),
                )
            )
        return tuple(sections)

    def assemble_resolved(self, root_path, source_map=None, abs_map=None,
                          overlay=None, log=None, include_sections=False):
        """Чистый резолв + построчные источники (+ структура при запросе)."""
        semantic = bool(include_sections) and self._can_semantic()
        r = self._make_with_overlay(
            root_path,
            overlay,
            log=log,
            semantic=semantic,
        )
        r.load()
        self._apply_resolved_overrides(
            r,
            getattr(overlay, "resolved_edits", None),
            log=log,
        )
        text, line_sources = self._render_resolved(
            root_path,
            r,
            source_map=source_map,
            abs_map=abs_map,
        )
        sections = ()
        if include_sections:
            sections = self._build_resolved_sections(
                r,
                root_path,
                source_map,
                abs_map,
                semantic=semantic,
            )
        return ResolvedAssembly(text, line_sources, sections)

    def assemble_semantic(self, root_path, source_map=None, abs_map=None,
                          overlay=None, log=None, snapshot_id="", text=None):
        """Чистый резолв + семантическая модель происхождения.

        Текст и ``line_sources`` — проекция ``SectionIndex``. Если готовый
        текст уже есть в ``resolve.text``, он переиспользуется, а источники
        всё равно строятся из модели.
        """
        if not self._can_semantic():
            raise RuntimeError(
                "Семантическая модель требует инструментируемый Resolver4"
            )

        from core.semantic.models import (
            SEMANTIC_MODEL_VERSION,
            EngineVersions,
            ResolvedRoot,
            RootRef,
        )
        from core.semantic.provenance import ProvenanceStore, SectionIndex

        r = self._make_with_overlay(
            root_path,
            overlay,
            log=log,
            semantic=True,
        )
        r.load()
        self._apply_resolved_overrides(
            r,
            getattr(overlay, "resolved_edits", None),
            log=log,
        )

        root_ref = RootRef(
            path=Path(root_path),
            snapshot_id=str(snapshot_id or ""),
        )
        store = ProvenanceStore(
            r,
            root_ref,
            source_map=source_map,
            abs_map=abs_map,
        )
        index = SectionIndex(store)
        model_text, line_sources = index.render(
            root_path,
            str(self.resolver_script),
            source_map=source_map,
            abs_map=abs_map,
            include_text=text is None,
        )
        if text is None:
            text = model_text

        engine = EngineVersions(
            resolver=str(self.resolver_script),
            resolver_signature=resolver_signature(self.resolver_script),
            model=SEMANTIC_MODEL_VERSION,
        )
        return ResolvedRoot(
            snapshot_id=root_ref.snapshot_id,
            root=root_ref,
            text=text,
            line_sources=line_sources,
            sections=index,
            diagnostics=store.diagnostics,
            engine=engine,
        )

    def _resolve_with_virtual_files_resolver(
        self,
        root_path,
        patch_files,
    ):
        """Загрузить корень с виртуальными файлами и вернуть Resolver4."""
        import os

        from core.tools.fs import pattern_match

        resolver = self._make(root_path)
        patches = {}
        folder_names = {}
        for path, text in (patch_files or {}).items():
            current = path_key(path)
            patches[current] = str(text or "")
            folder = os.path.dirname(current)
            folder_names.setdefault(folder, set()).add(
                os.path.basename(current).lower()
            )

        original_read_lines = resolver._read_lines
        original_load_file = resolver._load_file
        original_file_list = resolver._file_list

        def read_lines(path):
            current = path_key(path)
            if current in patches:
                return (
                    patches[current]
                    .replace("\r\n", "\n")
                    .replace("\r", "\n")
                    .split("\n")
                )
            return original_read_lines(path)

        def load_file(fn, inc_path, name, current_file_name, depth):
            current = path_key(fn)
            if current in patches:
                previous = current_file_name[0]
                current_file_name[0] = name
                resolver._ltx_load(
                    fn,
                    inc_path,
                    False,
                    current_file_name,
                    depth,
                )
                current_file_name[0] = previous
                return
            return original_load_file(
                fn,
                inc_path,
                name,
                current_file_name,
                depth,
            )

        def file_list(folder, mask):
            result = list(original_file_list(folder, mask))
            current = path_key(folder)
            for name in folder_names.get(current, ()):
                if pattern_match(name, mask) and name not in result:
                    result.append(name)
            return sorted(set(result), key=lambda value: value.lower())

        resolver._read_lines = read_lines
        resolver._load_file = load_file
        resolver._file_list = file_list

        resolver.load()
        return resolver

    def _resolve_with_virtual_patch_resolver(
        self,
        root_path,
        patch_filename: str,
        patch_text: str,
    ):
        """Загрузить корень с одним виртуальным патчем."""
        root_path = Path(root_path)
        return self._resolve_with_virtual_files_resolver(
            root_path,
            {root_path.parent / patch_filename: patch_text},
        )

    def resolve_with_virtual_patch(
        self,
        root_path,
        patch_filename: str,
        patch_text: str,
    ):
        """Разрешить корень с виртуально подмешанным патчем.

        Патч не записывается на диск: экземпляру резолвера подменяются
        чтение файла, список файлов и загрузка include. Это позволяет
        проверять патч тем же ``Resolver4``, который видит игра.

        Returns:
            dict: ``{section: {key: value}}`` для итогового состояния.
        """
        resolver = self._resolve_with_virtual_patch_resolver(
            root_path,
            patch_filename,
            patch_text,
        )
        return self._to_section_dict(resolver)

    def resolve_with_virtual_patch_details(
        self,
        root_path,
        patch_filename: str,
        patch_text: str,
    ):
        """Виртуальный патч + источники, дубли и родители."""
        resolver = self._resolve_with_virtual_patch_resolver(
            root_path,
            patch_filename,
            patch_text,
        )
        return (
            self._to_section_dict(resolver),
            self._to_section_sources(resolver),
            self._to_section_duplicates(resolver),
            self._to_section_parents(resolver),
        )

    def resolve_with_virtual_files_details(self, root_path, patch_files):
        """Несколько виртуальных файлов + источники, дубли и родители."""
        resolver = self._resolve_with_virtual_files_resolver(
            root_path,
            patch_files,
        )
        return (
            self._to_section_dict(resolver),
            self._to_section_sources(resolver),
            self._to_section_duplicates(resolver),
            self._to_section_parents(resolver),
        )

    @staticmethod
    def _to_section_dict(resolver):
        return {
            section_name: {
                item.first: item.second
                for item in section.data
                if getattr(item, "first", None)
            }
            for section_name, section in resolver.data
        }

    @staticmethod
    def _to_section_sources(resolver):
        return {
            section_name: {
                item.first: str(getattr(item, "filename", "") or "")
                for item in section.data
                if getattr(item, "first", None)
            }
            for section_name, section in resolver.data
        }

    @staticmethod
    def _to_section_duplicates(resolver):
        duplicates = {}
        for section_name, section in resolver.data:
            seen = set()
            repeated = []
            for item in section.data:
                key = getattr(item, "first", None)
                if not key:
                    continue
                if key in seen:
                    repeated.append(key)
                seen.add(key)
            if repeated:
                duplicates[section_name] = tuple(repeated)
        return duplicates

    def resolve_sections(self, root_path):
        """Разрешить корень и вернуть итоговые секции без патча."""
        resolver = self._make(root_path)
        resolver.load()
        return self._to_section_dict(resolver)

    def resolve_sections_details(self, root_path):
        """Разрешить корень: секции и цепочки родителей."""
        resolver = self._make(root_path)
        resolver.load()
        return (
            self._to_section_dict(resolver),
            self._to_section_parents(resolver),
        )

    @staticmethod
    def _to_section_parents(resolver):
        return {
            str(name).lower(): tuple(
                str(parent).lstrip("!").lower()
                for parent in parents
                if parent
            )
            for name, parents in (
                getattr(resolver, "resolved_parent_data_map", None) or {}
            ).items()
        }

    def assemble_to_file(self, root_path, out_dir, source_map=None) -> Path:
        """
        Собирает текст и записывает его во временный/служебный файл.
        """
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        rp = Path(root_path)

        out = out_dir / (
            "%s__%s__assembled.ltx"
            % (
                safe_filename_component(rp.parent.name),
                safe_filename_component(rp.stem),
            )
        )

        out.write_text(
            self.assemble_text(rp, source_map),
            encoding="utf-8",
        )

        return out


# Совместимость со старым именем.
Assembler = LtxResolverAdapter
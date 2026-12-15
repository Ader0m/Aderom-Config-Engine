# -*- coding: utf-8 -*-
"""Полнотекстовый поиск по текстовым файлам VFS.

Поиск работает по сырому собранному VFS (game + mods) и учитывает
черновики активного проекта как overlay: существующий файл заменяется
текстом черновика, новый черновик добавляется в обход.

Это не резолв LTX/XML: ищется содержимое файлов, а не итоговый текст
Resolver4. Поэтому найденная строка всегда имеет физический файл и
номер строки, который можно открыть в редакторе.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional

from runtime_guard import heavy_operation

from core.tools.fs import (
    TEXT_FILE_SUFFIXES,
    normalize_path,
    read_text_safe,
    rel_path,
    scan_files,
)
from core.tools.paths import path_key


SNIPPET_LIMIT = 240
PROGRESS_EVERY = 25
DEFAULT_MAX_RESULT_FILES = 500


class TextSearchCancelled(Exception):
    """Поиск остановлен по запросу (кооперативная отмена)."""


@dataclass(frozen=True)
class TextSearchMatch:
    """Один файл, в котором найдена входная строка."""

    path: Path
    relative_path: str
    matches: int
    first_line: int
    snippet: str


@dataclass(frozen=True)
class TextSearchResult:
    """Результат поиска: показанные файлы и агрегаты для статуса."""

    query: str
    files_scanned: int
    matches: tuple
    snapshot_id: str = ""
    overlay_revision: str = ""
    matched_files: int = 0
    matched_total: int = 0
    truncated: bool = False

    @property
    def files_matched(self) -> int:
        return self.matched_files or len(self.matches)

    @property
    def total_matches(self) -> int:
        return self.matched_total or sum(
            item.matches for item in self.matches
        )


def collect_text_search_targets(root_dir, source_files=None, suffixes=None):
    """Собрать файлы VFS и overlay-тексты для пакетного поиска.

    Возвращает кортеж ``(path, relative_path, overlay_text_or_none)``.
    Сам поиск может выполняться в отдельных процессах по этим целям.
    """
    root = normalize_path(root_dir) if root_dir else None
    if root is None:
        return ()
    allowed = {
        str(suffix).lower()
        for suffix in (suffixes or TEXT_FILE_SUFFIXES)
    }
    files_by_key = {
        path_key(path): path
        for path in scan_files(root, allowed)
    }
    overlay_by_key = {}
    if source_files:
        root_key = _root_key(root)
        for raw_path, text in source_files.items():
            try:
                path = normalize_path(raw_path)
            except (TypeError, ValueError, OSError):
                continue
            if path.suffix.lower() not in allowed:
                continue
            key = path_key(path)
            if key in files_by_key:
                overlay_by_key[key] = str(text)
                continue
            if not _is_under(key, root_key):
                continue
            files_by_key[key] = path
            overlay_by_key[key] = str(text)

    return tuple(
        (
            path,
            rel_path(path, root),
            overlay_by_key.get(path_key(path)),
        )
        for path in sorted(
            files_by_key.values(),
            key=lambda item: rel_path(item, root).lower(),
        )
    )


def scan_text_file(
    path,
    relative_path,
    text,
    needle,
    case_sensitive,
    cancel_check=None,
):
    """Проверить один уже прочитанный текст файла."""
    compare_case = bool(case_sensitive)
    needle_cmp = needle if compare_case else needle.casefold()
    return _scan_text(
        Path(path),
        str(text or ""),
        needle_cmp,
        compare_case,
        None,
        cancel_check,
        relative_path=relative_path,
    )


@heavy_operation("search_text_file_job")
def search_text_file_job(payload, cancel_check=None):
    """Проверить один файл поиска (в процессе или в текущем потоке).

    Возвращает ``(match_or_none, scanned_count, error_or_none)``.
    Top-level и picklable, поэтому используется как worker общего
    ``ProcessExecutor`` и как единственная реализация проверки цели.
    """
    path, relative_path, text, query, case_sensitive = payload
    path = Path(path)
    if text is None:
        try:
            text = read_text_safe(path)
        except OSError as exc:
            return (
                None,
                0,
                "не удалось прочитать %s: %s" % (path, exc),
            )
    match = scan_text_file(
        path,
        relative_path,
        text,
        query,
        case_sensitive,
        cancel_check=cancel_check,
    )
    return match, 1, None


@heavy_operation("search_text_files")
def search_text_files(
    root_dir,
    query,
    *,
    suffixes=None,
    source_files: Optional[Mapping] = None,
    case_sensitive: bool = False,
    log: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[int, int, str], None]] = None,
    snapshot_id: str = "",
    overlay_revision: str = "",
    max_files: Optional[int] = DEFAULT_MAX_RESULT_FILES,
    executor: Optional[Callable] = None,
) -> TextSearchResult:
    """Найти литеральную подстроку во всех текстовых файлах VFS.

    Единый канонический движок и агрегация для синхронного и
    процессного поиска: сбор целей, проверка параметров, проверка
    каждого файла через ``search_text_file_job`` и итоговый результат
    строятся только здесь. ``executor`` — необязательный адаптер
    исполнения пачки задач (например, ``ProcessExecutor.map``);
    без него файлы проверяются в текущем потоке с кооперативной
    отменой. ``root_dir`` — каталог сканирования VFS
    (``forest.scan_dir``). ``source_files`` — карта ``{path: text}`` из
    overlay проекта. ``snapshot_id``/``overlay_revision`` привязывают
    результат к снимку. ``max_files`` ограничивает число файлов в
    ``matches``; ``0``/``None`` — без ограничения. Полные счётчики
    сохраняются в результате.
    """
    snapshot_id = str(snapshot_id or "")
    overlay_revision = str(overlay_revision or "")
    needle = str(query or "")
    if not needle:
        return TextSearchResult(
            query="",
            files_scanned=0,
            matches=(),
            snapshot_id=snapshot_id,
            overlay_revision=overlay_revision,
        )

    root = normalize_path(root_dir) if root_dir else None
    if root is None:
        return TextSearchResult(
            query=needle,
            files_scanned=0,
            matches=(),
            snapshot_id=snapshot_id,
            overlay_revision=overlay_revision,
        )

    targets = collect_text_search_targets(root, source_files, suffixes)
    jobs = [
        (
            str(path),
            relative_path,
            overlay_text,
            needle,
            bool(case_sensitive),
        )
        for path, relative_path, overlay_text in targets
    ]
    if executor is None:
        outcomes = _run_jobs_in_process(
            jobs,
            root,
            cancel_check=cancel_check,
            progress=progress,
        )
    else:
        outcomes = executor(
            jobs,
            progress=progress,
            should_stop=cancel_check,
            label="Поиск по VFS",
        )
    return _aggregate_text_search_results(
        needle,
        outcomes,
        snapshot_id=snapshot_id,
        overlay_revision=overlay_revision,
        max_files=max_files,
        log=log,
    )


def _run_jobs_in_process(jobs, root, *, cancel_check=None, progress=None):
    total = len(jobs)
    outcomes = []
    for index, job in enumerate(jobs, 1):
        _raise_if_cancelled(cancel_check)
        outcomes.append(
            search_text_file_job(job, cancel_check=cancel_check)
        )
        _report_progress(
            progress,
            index,
            total,
            Path(job[0]),
            root,
        )
    return outcomes


def _aggregate_text_search_results(
    query,
    outcomes,
    *,
    snapshot_id,
    overlay_revision,
    max_files,
    log,
):
    limit = int(max_files or 0)
    if limit < 0:
        limit = 0
    found = []
    matched_files = 0
    matched_total = 0
    scanned = 0
    for match, scanned_count, error in outcomes:
        scanned += int(scanned_count or 0)
        if error and log is not None:
            log("поиск по VFS: %s" % error)
        if match is None:
            continue
        matched_files += 1
        matched_total += match.matches
        if not limit or len(found) < limit:
            found.append(match)

    result = TextSearchResult(
        query=query,
        files_scanned=scanned,
        matches=tuple(found),
        snapshot_id=snapshot_id,
        overlay_revision=overlay_revision,
        matched_files=matched_files,
        matched_total=matched_total,
        truncated=bool(limit and matched_files > len(found)),
    )
    if log is not None:
        log(
            "поиск по VFS: проверено файлов %d, совпадений %d в %d"
            % (scanned, result.total_matches, result.files_matched)
        )
        if result.truncated:
            log(
                "поиск по VFS: показано файлов %d из %d"
                % (len(result.matches), result.files_matched)
            )
    return result


def _scan_text(
    path: Path,
    text: str,
    needle_cmp: str,
    case_sensitive: bool,
    root: Path,
    cancel_check,
    relative_path=None,
) -> Optional[TextSearchMatch]:
    count = 0
    first_line = 0
    snippet = ""
    for line_number, line in enumerate(text.splitlines(), 1):
        _raise_if_cancelled(cancel_check)
        haystack = line if case_sensitive else line.casefold()
        line_matches = haystack.count(needle_cmp)
        if not line_matches:
            continue
        if not count:
            first_line = line_number
            snippet = _snippet(line, needle_cmp, case_sensitive)
        count += line_matches

    if not count:
        return None
    return TextSearchMatch(
        path=path,
        relative_path=(
            relative_path
            if relative_path is not None
            else rel_path(path, root)
        ),
        matches=count,
        first_line=first_line,
        snippet=snippet,
    )


def _snippet(line, needle_cmp, case_sensitive):
    text = str(line or "").strip()
    if len(text) <= SNIPPET_LIMIT:
        return text

    haystack = text if case_sensitive else text.casefold()
    index = haystack.find(needle_cmp)
    if index < 0:
        index = 0
    start = max(0, index - SNIPPET_LIMIT // 3)
    end = min(len(text), start + SNIPPET_LIMIT)
    start = max(0, end - SNIPPET_LIMIT)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return prefix + text[start:end] + suffix


def _raise_if_cancelled(cancel_check):
    if cancel_check is not None and cancel_check():
        raise TextSearchCancelled("Поиск по VFS отменён")


def _report_progress(progress, done, total, path, root):
    if progress is None:
        return
    if done != total and done % PROGRESS_EVERY:
        return
    progress(done, total, "поиск: %s" % rel_path(path, root))


def _root_key(root) -> str:
    key = path_key(root)
    return key if key.endswith(os.sep) else key + os.sep


def _is_under(key: str, root_key: str) -> bool:
    return key == root_key.rstrip(os.sep) or key.startswith(root_key)


__all__ = [
    "TextSearchCancelled",
    "TextSearchMatch",
    "TextSearchResult",
    "collect_text_search_targets",
    "scan_text_file",
    "search_text_file_job",
    "search_text_files",
]

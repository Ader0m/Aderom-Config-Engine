# -*- coding: utf-8 -*-
"""Загрузка иконок предметов из DDS-атласов.

Тяжёлая часть — декодирование DXT/несжатых DDS — выполняется в
процессном пуле через ``ctx.tasks.process_map``; результаты складываются
в namespace-кэш ``ctx.cache``:

- память — LRU регионов ``TextureRegion``;
- диск — gzip+pickle-пакет на снимок DDS-набора.

Горячий путь (память) не трогает диск. Отпечатки файлов, версии и
зависимости считает платформа; модуль передаёт только логические ключи
и ``CacheDeps``.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sdk.contracts.heavy import heavy_operation
from sdk.features.cache import CacheDeps
from sdk.features.textures import TextureRegion
from sdk.kernel import TaskCancelled


logger = logging.getLogger(__name__)

# Меняется при изменении правил/формата кэша иконок.
ICON_CACHE_VERSION = 2

ITEM_ICON_REGION_NAMESPACE = "item.icons.region"
ITEM_ICON_BUNDLE_NAMESPACE = "item.icons.bundle"

_MEMORY_ENTRIES = 4096
_MEMORY_BYTES = 128 * 1024 * 1024
_MAX_DEFAULT_WORKERS = 8


def _worker_decode_icon(
    decode_region,
    section,
    path,
    x,
    y,
    width,
    height,
    key,
):
    """Декодировать один регион в дочернем процессе."""
    try:
        region_width, region_height, rgba = decode_region(
            Path(path),
            int(x),
            int(y),
            int(width),
            int(height),
        )
        return (
            section,
            key,
            int(region_width),
            int(region_height),
            bytes(rgba),
            None,
        )
    except Exception as exc:
        return section, key, 0, 0, b"", str(exc)


def _region_size(region):
    return int(getattr(region, "width", 0)) * int(
        getattr(region, "height", 0)
    ) * 4


class ItemIconService:
    """Декодирует иконки предметов с кэшем и пулом процессов."""

    def __init__(self, ctx, workers=None):
        self._workers = workers
        self._cache = ctx.cache
        self._textures = ctx.textures
        self._tasks = ctx.tasks
        self._paths = ctx.paths
        self._cache.configure_namespace(
            ITEM_ICON_REGION_NAMESPACE,
            storage="memory",
            max_entries=_MEMORY_ENTRIES,
            max_bytes=_MEMORY_BYTES,
            size_fn=_region_size,
        )
        self._cache.configure_namespace(
            ITEM_ICON_BUNDLE_NAMESPACE,
            storage="disk",
            max_entries=2,
            max_disk_bytes=256_000_000,
        )

    # -------------------------------------------------- ключи и токены

    def _path_key(self, path) -> str:
        return str(self._paths.key(path))

    def _path_tokens(self, paths):
        tokens = {}
        for raw in paths or ():
            path = Path(raw)
            pkey = self._path_key(path)
            if pkey in tokens:
                continue
            tokens[pkey] = self._cache.fingerprint(
                version=str(ICON_CACHE_VERSION),
                key=("icon_source", pkey),
                deps=CacheDeps(paths=(path,)),
            )
        return tokens

    def _bundle_token(self, unique_paths):
        ordered = tuple(
            sorted(
                (Path(path) for path in unique_paths),
                key=lambda value: self._path_key(value),
            )
        )
        return self._cache.fingerprint(
            version=str(ICON_CACHE_VERSION),
            key=("icon_bundle",),
            deps=CacheDeps(paths=ordered),
        )

    @staticmethod
    def _region_key(path_key, x, y, width, height):
        return (
            "region",
            path_key,
            int(x),
            int(y),
            int(width),
            int(height),
        )

    # -------------------------------------------------- одиночная иконка
    @heavy_operation("ItemIconService.read_region")
    def read_region(self, path, x, y, width, height):
        """Кэшированный регион иконки; декодирует ``ctx.textures``.

        Единый путь: namespace-кэш иконок по отпечатку источника, при
        промахе — делегирование ``ctx.textures.read_region``. Собственного
        DDS-декодера у модуля нет.
        """
        path = Path(path)
        pkey = self._path_key(path)
        tokens = self._path_tokens((path,))
        token = tokens[pkey]
        return self._cache.get_or_compute(
            ITEM_ICON_REGION_NAMESPACE,
            self._region_key(pkey, x, y, width, height),
            lambda: self._textures.read_region(
                path,
                int(x),
                int(y),
                int(width),
                int(height),
            ),
            version=token,
        )

    # -------------------------------------------------- пакетная загрузка
    @heavy_operation("ItemIconService.load")
    def load(self, catalog_key, requests, log=None, progress=None):
        """Загрузить иконки для списка ``(section, path, x, y, w, h)``.

        Возвращает кортеж ``(section, TextureRegion)`` в порядке запросов.
        Ошибки отдельных иконок не прерывают загрузку: для них модуль
        покажет заглушку. ``progress(done, total, message)`` — необязательный
        структурированный прогресс.
        """
        requests = list(requests or ())
        if not requests:
            return ()

        result = {}
        missing = []
        unique_paths = []
        seen_paths = set()

        for section, path, x, y, width, height in requests:
            path = Path(path)
            pkey = self._path_key(path)
            if pkey not in seen_paths:
                seen_paths.add(pkey)
                unique_paths.append(path)
                continue

        tokens = self._path_tokens(unique_paths)
        for section, path, x, y, width, height in requests:
            path = Path(path)
            pkey = self._path_key(path)
            token = tokens[pkey]
            key = self._region_key(pkey, x, y, width, height)
            cached = self._cache.get(
                ITEM_ICON_REGION_NAMESPACE,
                key,
                version=token,
            )
            if cached is not None:
                result[section] = cached
            else:
                missing.append((
                    section,
                    str(path),
                    int(x),
                    int(y),
                    int(width),
                    int(height),
                    pkey,
                    key,
                    token,
                ))

        bundle_token = None
        bundle = {}

        if missing:
            bundle_token = self._bundle_token(unique_paths)
            if log and result:
                log("Предметы: иконки из кэша: %d" % len(result))

            computed_here = False

            def compute_bundle():
                nonlocal computed_here
                computed_here = True
                decoded = self._decode_missing(
                    missing,
                    tokens,
                    log,
                    progress,
                )
                if not decoded:
                    return None
                return {
                    key: region
                    for _section, key, region in decoded
                }

            loaded = self._cache.get_or_compute(
                ITEM_ICON_BUNDLE_NAMESPACE,
                ("bundle",),
                compute_bundle,
                version=bundle_token,
            )
            bundle = loaded if isinstance(loaded, dict) else {}

            still_missing = []
            for job in missing:
                section, _path, _x, _y, _w, _h, _pkey, key, token = job
                region = bundle.get(key)
                if region is None:
                    still_missing.append(job)
                    continue
                self._cache.set(
                    ITEM_ICON_REGION_NAMESPACE,
                    key,
                    region,
                    version=token,
                )
                result[section] = region

            # Bundle — ускоритель, а не полный набор: если в нём нет
            # запрошенных регионов (старый частичный bundle или новый
            # предмет на том же атласе), догружаем их.
            if still_missing and not computed_here:
                decoded = self._decode_missing(
                    still_missing,
                    tokens,
                    log,
                    progress,
                )
                for section, key, region in decoded:
                    bundle[key] = region
                    token = next(
                        job[8] for job in still_missing
                        if job[7] == key
                    )
                    self._cache.set(
                        ITEM_ICON_REGION_NAMESPACE,
                        key,
                        region,
                        version=token,
                    )
                    result[section] = region
                if decoded:
                    self._cache.set(
                        ITEM_ICON_BUNDLE_NAMESPACE,
                        ("bundle",),
                        bundle,
                        version=bundle_token,
                    )

        return tuple(
            (section, result[section])
            for section, _path, _x, _y, _w, _h in requests
            if section in result
        )

    def _worker_count(self):
        if self._workers:
            return int(self._workers)
        if self._tasks is not None:
            return int(self._tasks.process_workers())
        return 1

    def _decode_missing(self, jobs, tokens, log, progress=None):
        if log:
            workers = self._worker_count()
            if self._tasks is None or not self._tasks.can_spawn_processes():
                workers = 1
            log(
                "Предметы: декодирование иконок %d (процессов: %d)…"
                % (len(jobs), workers)
            )
        decoded, errors = self._decode(jobs, tokens, log, progress)
        if errors and log:
            log(
                "Предметы: не удалось декодировать иконок: %d"
                % errors
            )
        return decoded

    # -------------------------------------------------- декодирование
    def _decode(self, jobs, tokens, log, progress=None):
        total = len(jobs)
        workers = self._worker_count()

        if (
            self._tasks is not None
            and workers > 1
            and total >= 4
            and self._tasks.can_spawn_processes()
        ):
            decode_region = self._textures.decode_region_worker()
            process_jobs = [
                (
                    decode_region,
                    section,
                    path,
                    x,
                    y,
                    width,
                    height,
                    key,
                )
                for (
                    section,
                    path,
                    x,
                    y,
                    width,
                    height,
                    _pkey,
                    key,
                    _token,
                ) in jobs
            ]
            try:
                results = self._tasks.process_map(
                    _worker_decode_icon,
                    process_jobs,
                    chunksize=8,
                    progress=lambda done, count, message: (
                        self._log_progress(log, progress, done, count)
                    ),
                )
                # Ошибка конкретной иконки (нет файла/битый DDS) — это
                # штатный результат worker'а, а не поломка пула. Повторять
                # такие задания в основном процессе незачем.
                return self._decode_results(results)
            except TaskCancelled:
                raise
            except Exception as exc:
                if log:
                    log(
                        "Предметы: пул процессов недоступен (%s), "
                        "декодирую последовательно" % exc
                    )

        return self._decode_sequential(jobs, tokens, log, progress)

    @staticmethod
    def _decode_results(results):
        decoded = []
        errors = 0
        for result in results:
            section, key, width, height, rgba, error = result
            if error is None and width > 0 and height > 0:
                decoded.append((
                    section,
                    key,
                    _make_region(width, height, rgba),
                ))
            else:
                errors += 1
                logger.debug("Иконка %s: %s", section, error)
        return decoded, errors

    def _decode_sequential(self, jobs, tokens, log, progress=None):
        decoded = []
        errors = 0
        total = len(jobs)

        for index, job in enumerate(jobs, 1):
            (
                section,
                path,
                x,
                y,
                width,
                height,
                _pkey,
                key,
                _token,
            ) = job
            try:
                region = self._textures.read_region(
                    Path(path),
                    int(x),
                    int(y),
                    int(width),
                    int(height),
                )
                result = (
                    section,
                    key,
                    int(region.width),
                    int(region.height),
                    bytes(region.rgba),
                    None,
                )
            except Exception as exc:
                result = (section, key, 0, 0, b"", str(exc))
            section, key, region_w, region_h, rgba, error = result
            if error is None and region_w > 0 and region_h > 0:
                decoded.append((
                    section,
                    key,
                    _make_region(region_w, region_h, rgba),
                ))
            else:
                errors += 1
                logger.debug("Иконка %s: %s", section, error)

            self._log_progress(log, progress, index, total)

        return decoded, errors

    @staticmethod
    def _log_progress(log, progress, done, total):
        if not total:
            return
        step = max(1, total // 50)
        if done % step != 0 and done != total:
            return
        if callable(progress):
            progress(done, total, "Иконки предметов")
        elif log:
            log("Предметы: иконки %d/%d" % (done, total))

    def clear_memory(self):
        self._cache.clear_namespace(ITEM_ICON_REGION_NAMESPACE)


def _make_region(width, height, rgba):
    return TextureRegion(width=int(width), height=int(height), rgba=rgba)

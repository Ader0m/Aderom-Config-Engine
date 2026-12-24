# -*- coding: utf-8 -*-
"""Тесты пакетной загрузки иконок и кэша регионов."""

import struct
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.support import SRC  # noqa: F401
from tests.item_domain_support import make_domain_ctx

from modules.item_browser.domain import ItemDomainService
from modules.item_browser.domain.icons import (
    ITEM_ICON_BUNDLE_NAMESPACE,
    ITEM_ICON_REGION_NAMESPACE,
    ItemIconService,
)
from app.processes import ProcessExecutor
from core.api.parallel import can_spawn_processes
from core.cache.service import CacheService


def _dds_rgba(width, height, pixels):
    header = bytearray(128)
    header[0:4] = b"DDS "
    struct.pack_into("<7I", header, 4, 124, 0, height, width, width * 4, 0, 1)
    struct.pack_into(
        "<8I",
        header,
        76,
        32,
        0x41,
        0,
        32,
        0x000000FF,
        0x0000FF00,
        0x00FF0000,
        0xFF000000,
    )
    return bytes(header) + bytes(pixels)


class ItemIconTest(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.dds = self.root / "icons.dds"

        # 2×2: красный, зелёный / синий, белый.
        pixels = [
            255, 0, 0, 255,
            0, 255, 0, 255,
            0, 0, 255, 255,
            255, 255, 255, 255,
        ]
        self.dds.write_bytes(_dds_rgba(2, 2, pixels))

    def _service(self, cache_service=None, cache_root=None, workers=None,
                 process_executor=None, tasks=None, **kwargs):
        cache = cache_service or CacheService()
        root = Path(cache_root) if cache_root is not None else self.root
        ctx = make_domain_ctx(
            root,
            cache_service=cache,
            process_executor=process_executor,
            tasks=tasks,
        )
        return ItemIconService(ctx, workers=workers)

    def test_loads_regions_in_request_order(self):
        service = self._service(workers=1)
        requests = [
            ("first", self.dds, 0, 0, 1, 1),
            ("second", self.dds, 1, 0, 1, 1),
        ]

        result = service.load("catalog", requests)

        self.assertEqual([section for section, _ in result], ["first", "second"])
        self.assertEqual(result[0][1].rgba, b"\xff\0\0\xff")
        self.assertEqual(result[1][1].rgba, b"\0\xff\0\xff")

    def test_loads_icons_in_process_executor(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        executor = ProcessExecutor(workers=2)
        self.addCleanup(executor.shutdown)
        service = self._service(process_executor=executor)
        requests = [
            ("first", self.dds, 0, 0, 1, 1),
            ("second", self.dds, 1, 0, 1, 1),
            ("third", self.dds, 0, 1, 1, 1),
            ("fourth", self.dds, 1, 1, 1, 1),
        ]

        result = service.load("catalog", requests)

        self.assertEqual(
            [section for section, _ in result],
            ["first", "second", "third", "fourth"],
        )
        self.assertEqual(result[3][1].rgba, b"\xff\xff\xff\xff")

    def test_pool_per_icon_errors_do_not_retry_sequentially(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        executor = ProcessExecutor(workers=2)
        self.addCleanup(executor.shutdown)
        bad = self.root / "bad.dds"
        bad.write_bytes(b"broken")
        service = self._service(process_executor=executor)

        def fail_sequential(*_args, **_kwargs):
            raise AssertionError("неудачные иконки не должны повторяться")

        service._decode_sequential = fail_sequential
        requests = [
            ("first", bad, 0, 0, 1, 1),
            ("second", bad, 1, 0, 1, 1),
            ("third", bad, 0, 1, 1, 1),
            ("fourth", bad, 1, 1, 1, 1),
        ]

        self.assertEqual(service.load("catalog", requests), ())

    def test_process_jobs_are_pickle_safe_data_for_real_spawn(self):
        import pickle

        class _SpawnEmulatingTasks:
            def __init__(self):
                self.jobs = []

            def can_spawn_processes(self):
                return True

            def process_workers(self):
                return 2

            def process_map(self, fn, args, *, chunksize=1, progress=None):
                self.jobs = [tuple(item) for item in args]
                worker, restored = pickle.loads(
                    pickle.dumps((fn, self.jobs))
                )
                results = []
                total = len(restored)
                for index, item in enumerate(restored, 1):
                    results.append(worker(*item))
                    if callable(progress):
                        progress(index, total, "spawn-test")
                return tuple(results)

        def assert_data(test, value):
            if isinstance(
                value,
                (str, int, float, bool, bytes, type(None), Path),
            ):
                return
            if isinstance(value, (tuple, list, frozenset)):
                for item in value:
                    assert_data(test, item)
                return
            if isinstance(value, types.FunctionType):
                test.assertNotIn("<locals>", value.__qualname__)
                test.assertIsNone(getattr(value, "__self__", None))
                return
            test.fail(
                "аргумент worker'а — не data/top-level callable: %r"
                % (value,)
            )

        tasks = _SpawnEmulatingTasks()
        service = self._service(workers=2, tasks=tasks)
        requests = [
            ("first", self.dds, 0, 0, 1, 1),
            ("second", self.dds, 1, 0, 1, 1),
            ("third", self.dds, 0, 1, 1, 1),
            ("fourth", self.dds, 1, 1, 1, 1),
        ]

        result = service.load("catalog", requests)

        self.assertEqual(
            [section for section, _ in result],
            ["first", "second", "third", "fourth"],
        )
        self.assertEqual(result[3][1].rgba, b"\xff\xff\xff\xff")
        self.assertTrue(tasks.jobs)
        for job in tasks.jobs:
            for arg in job:
                assert_data(self, arg)
            self.assertEqual(
                job[0].__module__,
                "core.api.graphics",
            )
            self.assertEqual(
                job[0].__name__,
                "decode_region_worker",
            )

    def test_reports_structured_progress(self):
        service = self._service(workers=1)
        requests = [
            ("first", self.dds, 0, 0, 1, 1),
            ("second", self.dds, 1, 0, 1, 1),
        ]
        calls = []

        service.load(
            "catalog",
            requests,
            progress=lambda done, total, message: calls.append(
                (done, total, message)
            ),
        )

        self.assertEqual(calls[-1], (2, 2, "Иконки предметов"))
        self.assertTrue(all(total == 2 for _done, total, _msg in calls))

    def test_memory_cache_avoids_second_decode(self):
        cache = CacheService()
        service = self._service(cache_service=cache, workers=1)
        requests = [("first", self.dds, 0, 0, 1, 1)]

        first = service.load("catalog", requests)

        def fail_decode(*_args, **_kwargs):
            raise AssertionError("регион должен читаться из кэша")

        service._decode_missing = fail_decode
        second = service.load("catalog", requests)

        self.assertEqual(first, second)
        self.assertEqual(second[0][1].rgba, b"\xff\0\0\xff")

    def test_disk_bundle_is_reused_by_new_service(self):
        cache_root = self.root / "cache-v2"
        requests = [
            ("first", self.dds, 0, 0, 1, 1),
            ("second", self.dds, 1, 0, 1, 1),
        ]

        first = self._service(cache_root=cache_root, workers=1)
        first.load("catalog", requests)

        second = self._service(cache_root=cache_root, workers=1)
        result = second.load("catalog", requests)

        self.assertEqual(len(result), 2)
        backends = second._cache._service.stats()["backends"]
        self.assertGreaterEqual(
            backends[ITEM_ICON_BUNDLE_NAMESPACE]["disk_hits"],
            1,
        )

    def test_region_cache_uses_injected_cache_service(self):
        cache = CacheService()
        service = self._service(cache_service=cache, workers=1)

        first = service.read_region(self.dds, 0, 0, 1, 1)
        second = service.read_region(self.dds, 0, 0, 1, 1)

        self.assertEqual(first.rgba, second.rgba)
        stats = cache.stats()["namespaces"][ITEM_ICON_REGION_NAMESPACE]
        self.assertEqual(stats["computes"], 1)
        self.assertEqual(stats["hits"], 1)

    def test_domain_read_texture_region_is_cached_icon_policy(self):
        cache = CacheService()
        ctx = make_domain_ctx(self.root, cache_service=cache)
        domain = ItemDomainService(ctx)

        first = domain.read_texture_region(self.dds, 0, 0, 1, 1)
        second = domain.read_texture_region(self.dds, 0, 0, 1, 1)

        self.assertEqual(first.rgba, b"\xff\0\0\xff")
        self.assertEqual(second, first)
        stats = cache.stats()["namespaces"][ITEM_ICON_REGION_NAMESPACE]
        self.assertEqual(stats["computes"], 1)
        self.assertEqual(stats["hits"], 1)

    def test_bundle_cache_is_single_flight_and_counted(self):
        cache = CacheService()
        service = self._service(cache_service=cache, workers=1)
        requests = [
            ("first", self.dds, 0, 0, 1, 1),
            ("second", self.dds, 1, 0, 1, 1),
        ]

        service.load("catalog", requests)
        service.clear_memory()
        service.load("catalog", requests)

        stats = cache.stats()["namespaces"][ITEM_ICON_BUNDLE_NAMESPACE]
        self.assertEqual(stats["computes"], 1)
        self.assertGreaterEqual(stats["hits"], 1)

    def test_bundle_hit_loads_regions_added_to_request(self):
        cache = CacheService()
        service = self._service(cache_service=cache, workers=1)
        first = [
            ("first", self.dds, 0, 0, 1, 1),
        ]
        both = [
            ("first", self.dds, 0, 0, 1, 1),
            ("second", self.dds, 1, 0, 1, 1),
        ]

        self.assertEqual(
            [section for section, _ in service.load("catalog", first)],
            ["first"],
        )
        result = service.load("catalog", both)

        self.assertEqual(
            [section for section, _ in result],
            ["first", "second"],
        )
        self.assertEqual(result[1][1].rgba, b"\0\xff\0\xff")

    def test_region_cache_invalidates_when_dds_changes(self):
        import time

        cache = CacheService()
        service = self._service(cache_service=cache, workers=1)
        first = service.read_region(self.dds, 0, 0, 1, 1)
        self.assertEqual(first.rgba, b"\xff\0\0\xff")

        time.sleep(0.02)
        self.dds.write_bytes(
            _dds_rgba(
                2,
                2,
                [
                    0, 255, 0, 255,
                    0, 255, 0, 255,
                    0, 255, 0, 255,
                    0, 255, 0, 255,
                ],
            )
        )
        second = service.read_region(self.dds, 0, 0, 1, 1)

        self.assertEqual(second.rgba, b"\0\xff\0\xff")
        stats = cache.stats()["namespaces"][ITEM_ICON_REGION_NAMESPACE]
        self.assertGreaterEqual(stats["computes"], 2)

    def test_non_dict_bundle_is_ignored(self):
        cache = CacheService()
        service = self._service(cache_service=cache, workers=1)
        requests = [("first", self.dds, 0, 0, 1, 1)]
        bundle_token = service._bundle_token([self.dds])
        service._cache.set(
            ITEM_ICON_BUNDLE_NAMESPACE,
            ("bundle",),
            "broken",
            version=bundle_token,
        )

        result = service.load("catalog", requests)

        self.assertEqual(
            [section for section, _ in result],
            ["first"],
        )


if __name__ == "__main__":
    unittest.main()

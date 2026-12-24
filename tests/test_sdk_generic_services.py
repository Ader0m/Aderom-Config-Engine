# -*- coding: utf-8 -*-
"""Общие SDK-сервисы Stage 1: кэш, VFS/ассеты, локализация, текстуры, процессы."""

from __future__ import annotations

import struct
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from tests.support import SRC  # noqa: F401

from app.processes import ProcessCancelled, ProcessExecutor
from core.api.localization import (
    LOCALIZATION_VERSION,
    LocalizationService,
    edit_localization_text as core_edit_localization_text,
)
from core.api import localization as localization_ops
from core.api.vfs import (
    path_is_file as core_path_is_file,
    resolve_asset_path as core_resolve_asset_path,
    safe_filename_component as core_safe_filename_component,
)
from core.api import graphics as core_graphics
from core.cache.service import CacheService
from core.catalogs.localization import LocalizationIndex
from core.catalogs.localization import (
    LocalizationSet as CoreLocalizationSet,
)
from core.localization import clean_key as core_clean_key
from core.services.tree import TreeServices
from sdk import ModuleBase  # noqa: F401
from sdk.contracts import ProjectOverlay
from sdk.contracts.forest import ForestRef
from sdk.features.assets import AssetsApi, ForestFile
from sdk.features.cache import CacheApi, CacheDeps
from sdk.features.localization import (
    LocalizationApi,
    LocalizationSet,
    LocalizationTable,
)
from sdk.features.textures import (
    TextureApi,
    TextureError,
    TextureInfo,
    TextureRegion,
)
from sdk.kernel import (
    ModuleManifest,
    TaskApi,
    TaskCancelled,
)
from sdk.kernel.levels import ApiLevel, api_level
from ui.bus import CommandBus, EventBus
from ui.platform.sdk_bridge import (
    AssetsApiAdapter,
    CacheApiAdapter,
    LocalizationApiAdapter,
    TaskApiAdapter,
    TextureApiAdapter,
    build_module_context,
)
from ui.platform.tasks import TaskService


def _sum_pair(left, right):
    return left + right


class _Ui:
    def __init__(self):
        self.logs = []

    def log(self, message):
        self.logs.append(message)


class _NullTasks:
    def run(self, *args, **kwargs):
        return None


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


class CacheApiAdapterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache_root = self.root / "cache-v2"
        self.service = CacheService(cache_dir=self.root / "resolved")
        self.adapter = CacheApiAdapter(
            self.service,
            cache_root=self.cache_root,
        )

    def test_memory_namespace_snapshot_isolation_and_clear(self):
        namespace = "test.memory"
        self.assertTrue(
            self.adapter.configure_namespace(
                namespace,
                storage="memory",
                max_entries=2,
            )
        )
        self.assertFalse(
            self.adapter.configure_namespace(
                namespace,
                storage="memory",
                max_entries=2,
            )
        )

        self.adapter.set(namespace, "key", "value", version="v1")
        self.assertEqual(
            self.adapter.get(namespace, "key", version="v1"),
            "value",
        )
        self.assertIsNone(
            self.adapter.get(namespace, "key", version="v2")
        )
        self.assertIsNone(
            self.adapter.get(namespace, "other", version="v1")
        )

        self.adapter.clear_namespace(namespace)
        self.assertIsNone(
            self.adapter.get(namespace, "key", version="v1")
        )

    def test_get_or_compute_is_single_flight(self):
        namespace = "test.flight"
        adapter = self.adapter
        started = threading.Event()
        release = threading.Event()
        calls = []
        results = []
        errors = []

        def compute():
            calls.append(1)
            started.set()
            release.wait(2.0)
            return "computed"

        def first():
            try:
                results.append(
                    adapter.get_or_compute(
                        namespace,
                        "k",
                        compute,
                        version="v1",
                    )
                )
            except Exception as exc:  # pragma: no cover - diagnostic
                errors.append(exc)

        def second():
            try:
                results.append(
                    adapter.get_or_compute(
                        namespace,
                        "k",
                        compute,
                        version="v1",
                    )
                )
            except Exception as exc:  # pragma: no cover - diagnostic
                errors.append(exc)

        first_thread = threading.Thread(target=first)
        second_thread = threading.Thread(target=second)
        first_thread.start()
        self.assertTrue(started.wait(2.0))
        second_thread.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            waits = self.service.stats()["namespaces"].get(
                namespace, {}
            ).get("waits", 0)
            if waits >= 1:
                break
            time.sleep(0.005)
        release.set()
        first_thread.join(2.0)
        second_thread.join(2.0)

        self.assertEqual(errors, [])
        self.assertEqual(calls, [1])
        self.assertEqual(results, ["computed", "computed"])
        self.assertEqual(
            self.service.stats()["namespaces"][namespace]["computes"],
            1,
        )

    def test_disk_bundle_persists_across_cache_service(self):
        namespace = "test.disk"
        self.assertTrue(
            self.adapter.configure_namespace(
                namespace,
                storage="disk",
                max_entries=2,
                max_disk_bytes=10_000_000,
            )
        )
        self.adapter.set(
            namespace,
            ("bundle", "k"),
            {"item": 1},
            version="v1",
        )
        namespace_dir = self.cache_root / namespace
        self.assertTrue(list(namespace_dir.glob("*.pkl.gz")))

        second = CacheService(cache_dir=self.root / "resolved")
        adapter = CacheApiAdapter(second, cache_root=self.cache_root)
        self.assertTrue(
            adapter.configure_namespace(
                namespace,
                storage="disk",
                max_entries=2,
            )
        )
        self.assertEqual(
            adapter.get(namespace, ("bundle", "k"), version="v1"),
            {"item": 1},
        )

    def test_fingerprint_is_computed_by_platform_from_declared_deps(self):
        file_path = self.root / "file.ltx"
        child_path = self.root / "child.ltx"
        file_path.write_text("[root]\nx = 1\n", encoding="utf-8")
        child_path.write_text("[child]\ny = 1\n", encoding="utf-8")
        forest = SimpleNamespace(
            scan_dir=self.root,
            files=[file_path],
            display_children={file_path: [child_path]},
        )
        overlay = ProjectOverlay(
            source_files={file_path: "[root]\nx = 2\n"}
        )

        def fingerprint(**overrides):
            params = {
                "version": "catalog-1",
                "key": ("item_catalog",),
                "deps": CacheDeps(
                    paths=(file_path,),
                    values=("loc-sig",),
                    forest=ForestRef(forest),
                    subtree_root=file_path,
                    overlay=overlay,
                ),
            }
            params.update(overrides)
            return self.adapter.fingerprint(**params)

        base = fingerprint()
        self.assertTrue(base)
        self.assertEqual(base, fingerprint())
        self.assertEqual(
            base,
            self.service.fingerprint(
                version="catalog-1",
                key=("item_catalog",),
                paths=(file_path,),
                values=("loc-sig",),
                forest=forest,
                subtree_root=file_path,
                overlay=overlay,
            ),
        )
        self.assertNotEqual(base, fingerprint(version="catalog-2"))
        self.assertNotEqual(base, fingerprint(key=("other",)))
        self.assertNotEqual(
            base,
            fingerprint(
                deps=CacheDeps(
                    paths=(file_path,),
                    values=("other-loc",),
                    forest=ForestRef(forest),
                    subtree_root=file_path,
                    overlay=overlay,
                )
            ),
        )

        file_path.write_text("[root]\nx = 12345\n", encoding="utf-8")
        file_changed = fingerprint()
        self.assertNotEqual(base, file_changed)

        child_path.write_text("[child]\ny = 12345\n", encoding="utf-8")
        self.assertNotEqual(file_changed, fingerprint())

        changed_overlay = ProjectOverlay(
            source_files={file_path: "[root]\nx = 3\n"}
        )
        self.assertNotEqual(
            fingerprint(),
            fingerprint(
                deps=CacheDeps(
                    paths=(file_path,),
                    values=("loc-sig",),
                    forest=ForestRef(forest),
                    subtree_root=file_path,
                    overlay=changed_overlay,
                )
            ),
        )

    def test_dependency_change_invalidates_get_or_compute(self):
        namespace = "test.icons"
        self.adapter.configure_namespace(namespace, storage="memory")
        dds = self.root / "atlas.dds"
        dds.write_bytes(b"DDS-1")
        deps = CacheDeps(paths=(dds,))
        calls = []

        def compute():
            calls.append(1)
            return "region"

        first = self.adapter.get_or_compute(
            namespace,
            ("region", 0, 0, 1, 1),
            compute,
            version="icons-2",
            deps=deps,
        )
        second = self.adapter.get_or_compute(
            namespace,
            ("region", 0, 0, 1, 1),
            compute,
            version="icons-2",
            deps=deps,
        )
        self.assertEqual((first, second), ("region", "region"))
        self.assertEqual(calls, [1])

        dds.write_bytes(b"DDS-2-different-size")
        third = self.adapter.get_or_compute(
            namespace,
            ("region", 0, 0, 1, 1),
            compute,
            version="icons-2",
            deps=deps,
        )
        self.assertEqual(third, "region")
        self.assertEqual(calls, [1, 1])

    def test_raw_signature_helpers_are_not_public(self):
        for name in (
            "file_stamp",
            "file_subtree_signature",
            "project_overlay_signature",
        ):
            self.assertFalse(hasattr(self.adapter, name), name)
            self.assertFalse(hasattr(CacheApi, name), name)

    def test_disk_namespace_requires_platform_root(self):
        adapter = CacheApiAdapter(CacheService())
        with self.assertRaises(RuntimeError):
            adapter.configure_namespace("test.disk", storage="disk")


class AssetsApiAdapterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.configs = self.root / "configs"
        self.configs.mkdir()
        self.adapter = AssetsApiAdapter(TreeServices(None, None))

    def test_resolve_asset_path_delegates_to_core(self):
        texture = self.configs / "textures" / "ui" / "icon.dds"
        texture.parent.mkdir(parents=True)
        texture.write_bytes(b"DDSDATA")

        resolved = self.adapter.resolve_asset_path(
            self.configs,
            "texture",
            "ui\\icon",
        )
        self.assertEqual(
            resolved,
            core_resolve_asset_path(self.configs, "texture", "ui\\icon"),
        )

    def test_file_exists_delegates_to_platform_and_matches_core(self):
        present = self.configs / "items.ltx"
        present.write_text("", encoding="utf-8")
        directory = self.configs / "items"
        directory.mkdir()
        missing = self.configs / "missing.ltx"

        self.assertTrue(self.adapter.file_exists(present))
        self.assertFalse(self.adapter.file_exists(directory))
        self.assertFalse(self.adapter.file_exists(missing))
        for path in (present, directory, missing):
            self.assertEqual(
                self.adapter.file_exists(path),
                core_path_is_file(path),
                path,
            )

    def test_effective_reads_are_not_exposed_by_assets_api(self):
        for name in ("read_text", "read_bytes"):
            self.assertFalse(hasattr(AssetsApi, name), name)
            self.assertFalse(hasattr(self.adapter, name), name)

    def test_safe_filename_component_matches_core(self):
        for value, fallback in (
            ("Мой проект!", "project"),
            ("wpn.ak74~ace-x", "project"),
            (" ... ", "project"),
        ):
            self.assertEqual(
                self.adapter.safe_filename_component(value, fallback),
                core_safe_filename_component(value, fallback),
            )

    def test_forest_files_matches_files_with_relative_path_and_fallback(self):
        first = self.configs / "items.ltx"
        second = self.configs / "items" / "item.ltx"
        xml_file = self.configs / "text" / "rus" / "st.xml"
        second.parent.mkdir(parents=True)
        xml_file.parent.mkdir(parents=True)
        for path in (first, second, xml_file):
            path.write_text("", encoding="utf-8")
        forest = ForestRef(
            SimpleNamespace(
                files=[first, second],
                xml_files=[xml_file],
                rel_paths={first: "items.ltx"},
                scan_dir=self.configs,
            )
        )

        result = self.adapter.forest_files(forest)

        self.assertTrue(all(isinstance(item, ForestFile) for item in result))
        self.assertEqual(
            result,
            (
                ForestFile(first, "items.ltx"),
                ForestFile(second, str(Path("items") / "item.ltx")),
            ),
        )


class LocalizationApiAdapterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.configs = self.root / "configs"
        eng = self.configs / "text" / "eng" / "en.xml"
        rus = self.configs / "text" / "rus" / "ru.xml"
        eng.parent.mkdir(parents=True)
        rus.parent.mkdir(parents=True)
        self.eng_xml = (
            '<string_table>\n'
            '  <string id="st_name"><text>Name</text></string>\n'
            '  <string id="st_desc"><text>Description</text></string>\n'
            "</string_table>\n"
        )
        self.rus_xml = (
            '<string_table>\n'
            '  <string id="st_name"><text>Имя</text></string>\n'
            "</string_table>\n"
        )
        eng.write_text(self.eng_xml, encoding="windows-1251")
        rus.write_text(self.rus_xml, encoding="windows-1251")
        cache = CacheService()
        self.service = LocalizationService(
            cache_service=cache,
        )
        self.index = LocalizationIndex(cache_service=cache)
        self.adapter = LocalizationApiAdapter(
            self.service,
            self.index,
            ops=localization_ops,
        )

    def test_load_signature_and_index(self):
        table = self.adapter.load(config_dir=self.configs)
        self.assertIsInstance(table, LocalizationTable)
        self.assertEqual(table.language, "rus")
        lookup = self.adapter.lookup(table)
        self.assertEqual(lookup.translate("st_name"), "Имя")
        self.assertEqual(lookup.translate("st_desc"), "Description")
        self.assertEqual(lookup.translate(' "st_name" '), "Имя")
        entry = lookup.entry("st_desc")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.key, "st_desc")
        self.assertEqual(entry.text, "Description")
        self.assertEqual(self.adapter.version(), LOCALIZATION_VERSION)
        self.assertTrue(self.adapter.signature(config_dir=self.configs))

        index = self.adapter.build_index(table)
        self.assertIsInstance(index, LocalizationSet)
        self.assertIn("st_name", index.keys)
        self.assertEqual(
            self.adapter.index_text(index, "st_name"),
            "Имя",
        )
        self.assertEqual(
            self.adapter.index_prefix(index, "st_"),
            ("st_desc", "st_name"),
        )

    def test_overlay_changes_table_and_signature(self):
        base_signature = self.adapter.signature(config_dir=self.configs)
        overlay = ProjectOverlay(
            source_files={
                self.configs / "text" / "rus" / "ru.xml": (
                    '<string_table>\n'
                    '  <string id="st_name"><text>Новое</text></string>\n'
                    "</string_table>\n"
                )
            }
        )
        table = self.adapter.load(
            config_dir=self.configs,
            overlay=overlay,
        )
        self.assertEqual(
            self.adapter.lookup(table).translate("st_name"),
            "Новое",
        )
        self.assertNotEqual(
            self.adapter.signature(
                config_dir=self.configs,
                overlay=overlay,
            ),
            base_signature,
        )

    def test_edit_append_ids_helpers(self):
        edited = self.adapter.edit_localization_text(
            self.rus_xml,
            "st_name",
            "Новое имя",
        )
        self.assertEqual(
            edited,
            core_edit_localization_text(
                self.rus_xml,
                "st_name",
                "Новое имя",
            ),
        )
        appended = self.adapter.append_localization_strings(
            "<string_table>\n</string_table>\n",
            (("st_a", "A"), ("st_b", "B")),
        )
        self.assertEqual(
            self.adapter.localization_string_ids(appended),
            ("st_a", "st_b"),
        )
        created = self.adapter.append_localization_strings(
            "",
            (("st_x", "X"),),
            create_document=True,
            multiline=True,
        )
        self.assertIn('id="st_x"', created)

    def test_clean_key_parity_with_core(self):
        for value in (" " + '"st_name"' + " ", "'x'", "st_name", ""):
            table = LocalizationTable(language="", strings={"st_name": "N"})
            self.assertEqual(
                self.adapter.lookup(table).translate(value),
                "N"
                if core_clean_key(value) == "st_name"
                else (core_clean_key(value) or ""),
            )

    def test_index_prefix_parity_with_core(self):
        keys = ("other", "st_Zeta", "st_alpha", "st_beta")
        lower_keys = ("other", "st_alpha", "st_beta", "st_zeta")
        by_lower = {
            "other": "other",
            "st_alpha": "st_alpha",
            "st_beta": "st_beta",
            "st_zeta": "st_Zeta",
        }
        strings = {key: key.upper() for key in keys}
        raw = CoreLocalizationSet(
            keys=keys,
            lower_keys=lower_keys,
            by_lower=by_lower,
            strings=strings,
            entries={},
        )
        wrapped = LocalizationSet(
            keys=keys,
            lower_keys=lower_keys,
            by_lower=by_lower,
            strings=strings,
            entries={},
        )

        for prefix in ("st_", "ST_", "st_z", "other", ""):
            for limit in (1, 2, 10):
                self.assertEqual(
                    self.adapter.index_prefix(wrapped, prefix, limit),
                    raw.prefix(prefix, limit),
                    (prefix, limit),
                )
        self.assertEqual(
            self.adapter.index_text(wrapped, "st_beta"),
            raw.text("st_beta"),
        )
        self.assertEqual(
            self.adapter.index_entry(wrapped, "st_beta"),
            raw.entry("st_beta"),
        )
        self.assertEqual(len(wrapped.keys), len(raw))

    def test_dto_pickle_roundtrip(self):
        import pickle

        table = self.adapter.load(config_dir=self.configs)
        index = self.adapter.build_index(table)

        restored_table = pickle.loads(pickle.dumps(table))
        restored_index = pickle.loads(pickle.dumps(index))
        restored_lookup = pickle.loads(pickle.dumps(self.adapter.lookup(table)))

        self.assertIsInstance(restored_table, LocalizationTable)
        self.assertEqual(
            self.adapter.lookup(restored_table).translate("st_name"),
            "Имя",
        )
        self.assertEqual(
            self.adapter.lookup(restored_table).entry("st_desc").text,
            "Description",
        )
        self.assertEqual(
            self.adapter.index_prefix(restored_index, "st_"),
            ("st_desc", "st_name"),
        )
        self.assertEqual(restored_lookup.translate("st_name"), "Имя")
        self.assertEqual(
            self.adapter.lookup(table).has("st_name"),
            True,
        )
        self.assertEqual(
            self.adapter.lookup(table).has("missing"),
            False,
        )

    def test_sdk_localization_dtos_are_data_only(self):
        from sdk.features import items
        from sdk.features.localization import models

        for name in (
            "translate",
            "has",
            "entry",
            "text",
            "prefix",
        ):
            self.assertFalse(hasattr(LocalizationTable, name), name)
            self.assertFalse(hasattr(LocalizationSet, name), name)
        self.assertNotIn("_clean_key", vars(models))
        self.assertNotIn("bisect", vars(models))
        self.assertFalse(hasattr(items, "LocalizationString"))
        for name in (
            "version",
            "edit_localization_text",
            "append_localization_strings",
            "localization_string_ids",
        ):
            self.assertFalse(hasattr(LocalizationService, name), name)


class TextureApiAdapterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dds = self.root / "atlas.dds"
        self.dds.write_bytes(
            _dds_rgba(
                2,
                2,
                [
                    255, 0, 0, 255,
                    0, 255, 0, 255,
                    0, 0, 255, 255,
                    255, 255, 255, 255,
                ],
            )
        )
        self.adapter = TextureApiAdapter(core_graphics)

    def test_read_region_and_info(self):
        region = self.adapter.read_region(self.dds, 1, 0, 1, 1)
        self.assertIsInstance(region, TextureRegion)
        self.assertEqual((region.width, region.height), (1, 1))
        self.assertEqual(region.rgba, b"\0\xff\0\xff")
        info = self.adapter.read_info(self.dds)
        self.assertIsInstance(info, TextureInfo)
        self.assertEqual((info.width, info.height), (2, 2))
        self.assertEqual(info.format, "RGB32")

    def test_decode_region_worker_is_picklable_top_level_callable(self):
        import pickle

        worker = self.adapter.decode_region_worker()
        self.assertEqual(worker.__module__, "core.api.graphics")
        self.assertEqual(worker.__name__, "decode_region_worker")
        restored = pickle.loads(pickle.dumps(worker))
        width, height, rgba = restored(self.dds, 1, 0, 1, 1)
        self.assertEqual((width, height), (1, 1))
        self.assertEqual(rgba, b"\0\xff\0\xff")

    def test_bad_texture_raises_sdk_error(self):
        bad = self.root / "bad.dds"
        bad.write_bytes(b"broken")
        with self.assertRaises(TextureError):
            self.adapter.read_region(bad, 0, 0, 1, 1)
        with self.assertRaises(TextureError):
            self.adapter.read_info(bad)

    def test_texture_region_owned_by_generic_module(self):
        import sdk.features.items as items

        self.assertFalse(hasattr(items, "TextureRegion"))


class TaskProcessExtensionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.qt_support import qapp

        cls.app = qapp()

    def _wait_until(self, predicate, timeout=5000):
        from PyQt5.QtCore import QEventLoop, QTimer

        loop = QEventLoop()
        timer = QTimer()
        timer.setInterval(10)

        def check():
            if predicate():
                loop.quit()

        timer.timeout.connect(check)
        timer.start()
        QTimer.singleShot(timeout, loop.quit)
        loop.exec_()
        timer.stop()
        return predicate()

    def test_can_spawn_and_worker_count(self):
        executor = ProcessExecutor(workers=2)
        self.addCleanup(executor.shutdown)
        adapter = TaskApiAdapter(object(), process_executor=executor)
        from core.api.parallel import can_spawn_processes

        self.assertEqual(
            adapter.can_spawn_processes(),
            bool(can_spawn_processes()),
        )
        self.assertEqual(adapter.process_workers(), 2)

    def test_process_map_in_task_reports_progress_and_returns_results(self):
        service = TaskService(max_workers=1)
        executor = ProcessExecutor(workers=1)
        self.addCleanup(executor.shutdown)
        self.addCleanup(service.shutdown, 1000)
        adapter = TaskApiAdapter(service, process_executor=executor)
        adapter.bind_owner("demo")
        progress = []
        done = []
        callback_threads = []

        def work(_log):
            return adapter.process_map(
                _sum_pair,
                [(1, 2), (3, 4)],
                chunksize=1,
                progress=lambda d, t, m: progress.append((d, t, m)),
            )

        handle = adapter.run(
            work,
            on_done=lambda result, error: (
                callback_threads.append(threading.current_thread()),
                done.append((result, error)),
            ),
            operation_key="demo.map",
            title="Map",
        )
        self.assertTrue(self._wait_until(lambda: done))
        self.assertEqual(done, [((3, 7), None)])
        self.assertTrue(
            all(thread is threading.main_thread() for thread in callback_threads)
        )
        self.assertEqual(handle.owner, "demo")
        self.assertEqual(progress[-1][0:2], (2, 2))
        self.assertIn("Map", progress[-1][2])

    def test_process_map_cancel_is_sdk_task_cancelled(self):
        class _CancelExecutor:
            def workers(self):
                return 1

            def can_spawn_processes(self):
                return False

            def map(self, worker, jobs, **kwargs):
                raise ProcessCancelled("Операция отменена")

        service = TaskService(max_workers=1)
        self.addCleanup(service.shutdown, 1000)
        adapter = TaskApiAdapter(service, process_executor=_CancelExecutor())
        adapter.bind_owner("demo")
        with self.assertRaises(TaskCancelled):
            adapter.process_map(_sum_pair, [(1, 2)])

    def test_task_api_exposes_process_extensions(self):
        self.assertTrue(hasattr(TaskApi, "can_spawn_processes"))
        self.assertTrue(hasattr(TaskApi, "process_workers"))
        self.assertTrue(hasattr(TaskApi, "process_map"))
        self.assertTrue(issubclass(TaskCancelled, RuntimeError))


class GenericServicesContextTest(unittest.TestCase):
    def test_build_module_context_exposes_generic_services(self):
        cache = CacheService()
        localization = LocalizationService(cache_service=cache)
        index = LocalizationIndex(cache_service=cache)
        services = SimpleNamespace(
            cache_service=cache,
            tree=TreeServices(None, None),
            data=SimpleNamespace(
                localization=localization,
                localization_index=index,
            ),
            graphics=core_graphics,
        )
        context = build_module_context(
            ModuleManifest(id="test", name="Test"),
            sdk_version="0.29.0",
            events=EventBus(),
            commands=CommandBus(),
            ui=_Ui(),
            tasks=_NullTasks(),
            services=services,
            paths=None,
            cache_root=Path("cache-root"),
            localization_ops=localization_ops,
        )

        self.assertIsInstance(context.cache, CacheApiAdapter)
        self.assertIsInstance(context.assets, AssetsApiAdapter)
        self.assertIsInstance(context.localization, LocalizationApiAdapter)
        self.assertIsInstance(context.textures, TextureApiAdapter)
        self.assertIs(context.cache._service, cache)
        self.assertIs(context.assets._provider, services.tree)
        self.assertIs(context.localization._service, localization)
        self.assertIs(context.localization._index, index)
        self.assertIs(context.localization._ops, localization_ops)
        self.assertIs(context.textures._provider, services.graphics)
        for protocol in (
            CacheApi,
            AssetsApi,
            LocalizationApi,
            TextureApi,
        ):
            self.assertIs(api_level(protocol.__name__), ApiLevel.EXPERIMENTAL)


if __name__ == "__main__":
    unittest.main()

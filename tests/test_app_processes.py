# -*- coding: utf-8 -*-
"""Тесты процессного исполнителя приложения."""

import sys
import tempfile
import threading
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401

from app.documents import (
    prepare_impact_batch_target_job,
    prepare_line_edit_target_job,
    sections_from_sdk,
)
from app.patching.preview import (
    ProjectPreviewBuilder,
    _analyze_multiline_job,
)
from app.processes import ProcessCancelled, ProcessExecutor
from app.projects.assets import ProjectAssetRegistry
from app.projects.readers import ProjectFileReaderRegistry
from core.api.documents import parse_ltx_document
from core.api.graph_jobs import build_section_graph_job
from core.api.parallel import ProcessBudget, can_spawn_processes
from core.api.patch_jobs import plan_ltx_patch_job, plan_xml_patch_job
from core.api.patches import PatchOptions
from core.tree.graph import GraphBuildCancelled
from sdk.features.documents import ResolvedSection, ResolvedSectionValue


class _PatchForest:
    def __init__(self, scan_dir, root, source):
        self.scan_dir = str(scan_dir)
        self.files = [Path(root), Path(source)]
        self.include_parents = {Path(source): {Path(root)}}


class _XmlForest:
    def __init__(self, scan_dir, source):
        self.scan_dir = str(scan_dir)
        self.files = []
        self.xml_files = [Path(source)]
        self.rel_paths = {Path(source): "ui/test.xml"}
        self.include_parents = {}


class _GraphForest:
    def __init__(self, scan_dir, source):
        self.scan_dir = str(scan_dir)
        self.files = [Path(source)]
        self.xml_files = []
        self.rel_paths = {Path(source): "a.ltx"}
        self.include_parents = {}
        self.display_children = {}


def _double(value):
    return value * 2


def _fail(_value):
    raise RuntimeError("boom")


class ProcessBudgetTest(unittest.TestCase):
    def test_acquire_never_exceeds_total(self):
        budget = ProcessBudget(3)

        self.assertEqual(budget.acquire(2), 2)
        self.assertEqual(budget.acquire(2), 1)
        self.assertEqual(budget.used, 3)

        budget.release(2)
        self.assertEqual(budget.acquire(3), 2)
        self.assertEqual(budget.used, 3)

    def test_stop_event_interrupts_wait(self):
        budget = ProcessBudget(1)
        self.assertEqual(budget.acquire(1), 1)
        stop = threading.Event()
        stop.set()

        self.assertEqual(budget.acquire(1, stop), 0)

    def test_set_total_applies_to_next_acquire(self):
        budget = ProcessBudget(4)
        self.assertEqual(budget.acquire(4), 4)
        budget.set_total(2)
        self.assertEqual(budget.total, 2)
        budget.release(4)
        self.assertEqual(budget.acquire(4), 2)


class ProcessExecutorTest(unittest.TestCase):
    def test_frozen_entrypoint_is_allowed_after_freeze_support(self):
        old = getattr(sys, "frozen", False)
        sys.frozen = True
        try:
            self.assertTrue(can_spawn_processes())
        finally:
            if old:
                sys.frozen = old
            else:
                del sys.frozen

    def test_sequential_map_reports_progress(self):
        executor = ProcessExecutor(workers=1)
        calls = []

        result = executor.map(
            _double,
            [1, 2, 3],
            progress=lambda done, total, message: calls.append(
                (done, total, message)
            ),
            label="demo",
        )

        self.assertEqual(result, [2, 4, 6])
        self.assertEqual(calls[0], (0, 3, "demo"))
        self.assertEqual(calls[-1], (3, 3, "demo"))

    def test_cancel_before_first_job(self):
        executor = ProcessExecutor(workers=1)

        with self.assertRaises(ProcessCancelled):
            executor.map(
                _double,
                [1, 2, 3],
                should_stop=lambda: True,
            )

    def test_process_map_uses_worker(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        executor = ProcessExecutor(workers=2)
        self.addCleanup(executor.shutdown)

        result = executor.map(
            _double,
            [1, 2, 3, 4],
            chunksize=1,
        )

        self.assertEqual(sorted(result), [2, 4, 6, 8])

    def test_process_pool_results_do_not_use_connection_recv(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        from multiprocessing.connection import Connection

        executor = ProcessExecutor(workers=2)
        self.addCleanup(executor.shutdown)
        original_recv = Connection.recv

        def fail_recv(_connection):
            raise AssertionError(
                "чтение результата пула должно идти через SimpleQueue.get"
            )

        Connection.recv = fail_recv
        try:
            result = executor.map(
                _double,
                [1, 2, 3, 4],
                chunksize=1,
            )
        finally:
            Connection.recv = original_recv

        self.assertEqual(sorted(result), [2, 4, 6, 8])
        pool = executor._pool
        self.assertIsNotNone(pool)
        self.assertEqual(pool._quick_get, pool._outqueue.get)

    def test_process_map_releases_shared_budget(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        budget = ProcessBudget(1)
        executor = ProcessExecutor(workers=2, budget=budget)
        self.addCleanup(executor.shutdown)

        result = executor.map(
            _double,
            [1, 2, 3],
            chunksize=1,
        )

        self.assertEqual(sorted(result), [2, 4, 6])
        self.assertEqual(budget.used, 0)

    def test_worker_error_is_propagated(self):
        executor = ProcessExecutor(workers=1)
        with self.assertRaises(RuntimeError):
            executor.map(_fail, [1])

    def test_prepare_impact_batch_target_job_roundtrips_provenance(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        text = "[section]\nkey = 1\n" + ("\n" * 400_000)
        sections = sections_from_sdk(
            (
                ResolvedSection(
                    "section",
                    (),
                    (
                        ResolvedSectionValue(
                            "key",
                            "1",
                            "section",
                            "",
                            ("section",),
                        ),
                    ),
                ),
            )
        )
        executor = ProcessExecutor(workers=2)
        self.addCleanup(executor.shutdown)

        result = executor.map(
            prepare_impact_batch_target_job,
            [(
                text,
                sections,
                (("section", "key", "set", "2"),),
                "preserve_children",
                None,
            )],
            chunksize=1,
        )[0]

        self.assertEqual(result.mode, "preserve_children")
        self.assertIn("key = 2", result.new_text)
        self.assertIn("key", {str(entry.key) for entry in result.edits})

    def test_line_target_job_does_not_transfer_source_map(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        text = "[section]\nkey = 1\n" + ("\n" * 400_000)
        executor = ProcessExecutor(workers=2)
        self.addCleanup(executor.shutdown)

        result = executor.map(
            prepare_line_edit_target_job,
            [(text, "replace", 2, "key = 2", "section")],
            chunksize=1,
        )[0]

        self.assertEqual(result.action, "replace")
        self.assertEqual(result.line_number, 2)
        self.assertIn("key = 2", result.new_text)
        self.assertEqual(result.section, "section")
        self.assertFalse(hasattr(result, "new_sources"))
        self.assertFalse(hasattr(result, "parsed"))

    def test_resolved_analysis_roundtrips_from_process(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        original = "[section]\nkey = 1\n" + ("\n" * 400_000)
        current = "[section]\nkey = 2\n" + ("\n" * 400_000)
        executor = ProcessExecutor(workers=2)
        self.addCleanup(executor.shutdown)

        index, analysis = executor.map(
            _analyze_multiline_job,
            [(7, original, current, ())],
            chunksize=1,
        )[0]

        self.assertEqual(index, 7)
        self.assertTrue(analysis.changes)
        self.assertFalse(analysis.has_errors)

    def test_ltx_plan_roundtrips_from_process(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        with tempfile.TemporaryDirectory() as directory:
            cfg = Path(directory) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[a]\nx = 1\n", encoding="cp1251")
            forest = _PatchForest(cfg, root, source)
            options = PatchOptions(
                patch_mod="Test",
                suffix="test",
                snapshot_id="SNAP",
            )
            executor = ProcessExecutor(workers=2)
            self.addCleanup(executor.shutdown)

            result = executor.map(
                plan_ltx_patch_job,
                [(
                    source,
                    "[a]\nx = 1\n",
                    "[a]\nx = 2\n",
                    "on_file",
                    (),
                    forest,
                    options,
                    False,
                    None,
                    False,
                    cfg,
                )],
                chunksize=1,
            )[0]

            self.assertFalse(result.plan.has_errors)
            self.assertEqual(result.plan.target.root_path, root)
            self.assertIsNotNone(result.generated)

    def test_small_override_plan_uses_process_executor(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        with tempfile.TemporaryDirectory() as directory:
            cfg = Path(directory) / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[a]\nx = 1\n", encoding="cp1251")
            forest = _PatchForest(cfg, root, source)
            executor = ProcessExecutor(workers=2)
            self.addCleanup(executor.shutdown)
            builder = ProjectPreviewBuilder(
                ProjectAssetRegistry(),
                ProjectFileReaderRegistry(),
                process_executor=executor,
            )

            result = builder._plan_ltx(
                None,
                source,
                "[a]\nx = 1\n",
                "[a]\nx = 2\n",
                mode="override",
                forest=forest,
                options=PatchOptions(
                    patch_mod="Test",
                    suffix="test",
                    snapshot_id="SNAP",
                ),
                verify_resolver=False,
            )

            self.assertIsNotNone(result.plan)
            self.assertEqual(result.plan.format, "ltx_override")

    def test_xml_plan_roundtrips_from_process(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        with tempfile.TemporaryDirectory() as directory:
            cfg = Path(directory) / "configs"
            source = cfg / "ui" / "test.xml"
            source.parent.mkdir(parents=True)
            before = "<root>\n<item id=\"a\">old</item>\n</root>\n"
            after = "<root>\n<item id=\"a\">new</item>\n</root>\n"
            source.write_text(before, encoding="cp1251")
            forest = _XmlForest(cfg, source)
            executor = ProcessExecutor(workers=2)
            self.addCleanup(executor.shutdown)

            result = executor.map(
                plan_xml_patch_job,
                [(
                    source,
                    before,
                    after,
                    "full_copy",
                    (),
                    forest,
                    PatchOptions(
                        project_tag="proj",
                        snapshot_id="SNAP",
                    ),
                    "root",
                    None,
                    cfg,
                )],
                chunksize=1,
            )[0]

            self.assertIsNotNone(result.plan)
            self.assertTrue(result.plan.is_xml)

    def test_section_graph_roundtrips_from_process(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        with tempfile.TemporaryDirectory() as directory:
            cfg = Path(directory) / "configs"
            cfg.mkdir(parents=True)
            source = cfg / "a.ltx"
            source.write_text("[test]\nkey = other\n", encoding="cp1251")
            forest = _GraphForest(cfg, source)
            executor = ProcessExecutor(workers=2)
            self.addCleanup(executor.shutdown)

            graph = executor.map(
                build_section_graph_job,
                [(
                    forest,
                    "test",
                    True,
                    None,
                    cfg,
                )],
                chunksize=1,
            )[0]

            self.assertEqual(graph.section_name, "test")
            self.assertIsNotNone(graph.root)

    def test_section_graph_process_honours_cancel_event(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        with tempfile.TemporaryDirectory() as directory:
            cfg = Path(directory) / "configs"
            cfg.mkdir(parents=True)
            source = cfg / "a.ltx"
            source.write_text("[test]\nkey = other\n", encoding="cp1251")
            forest = _GraphForest(cfg, source)
            executor = ProcessExecutor(workers=2)
            self.addCleanup(executor.shutdown)
            cancel_path = cfg / "cancel.flag"
            cancel_path.touch()

            with self.assertRaises(GraphBuildCancelled):
                executor.map(
                    build_section_graph_job,
                    [(
                        forest,
                        "test",
                        True,
                        None,
                        cfg,
                        str(cancel_path),
                    )],
                    chunksize=1,
                )

    def test_preview_plan_uses_process_executor(self):
        if not can_spawn_processes():
            self.skipTest("spawn недоступен в этом окружении")
        with tempfile.TemporaryDirectory() as directory:
            cfg = Path(directory) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[a]\nx = 1\n", encoding="cp1251")
            forest = _PatchForest(cfg, root, source)
            executor = ProcessExecutor(workers=2)
            self.addCleanup(executor.shutdown)
            builder = ProjectPreviewBuilder(
                ProjectAssetRegistry(),
                ProjectFileReaderRegistry(),
                process_executor=executor,
            )
            before = "[a]\nx = 1\n" + ("\n" * 400_000)
            after = "[a]\nx = 2\n" + ("\n" * 400_000)

            result = builder._plan_ltx(
                None,
                source,
                before,
                after,
                mode="on_file",
                forest=forest,
                options=PatchOptions(
                    patch_mod="Test",
                    suffix="test",
                    snapshot_id="SNAP",
                ),
                verify_resolver=False,
            )

            self.assertFalse(result.plan.has_errors)
            self.assertEqual(result.plan.target.root_path, root)

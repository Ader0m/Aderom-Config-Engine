# -*- coding: utf-8 -*-
"""Единая атомарная запись JSON: temp-имя, очистка, replace, гонки."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.support import SRC  # noqa: F401

from app.json_io import write_json_atomic


class JsonAtomicWriteTest(unittest.TestCase):
    def test_temp_name_contains_pid_and_tid_and_replace_is_used(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "data.json"
            calls = []
            real_replace = os.replace

            def spy_replace(source, destination):
                calls.append((Path(source), Path(destination)))
                real_replace(source, destination)

            with mock.patch(
                "app.json_io.os.replace",
                side_effect=spy_replace,
            ):
                write_json_atomic(target, {"ok": True})

            self.assertEqual(len(calls), 1)
            source, destination = calls[0]
            self.assertEqual(destination, target)
            self.assertEqual(
                source.name,
                "data.json.tmp.%d.%d"
                % (os.getpid(), threading.get_ident()),
            )
            self.assertEqual(
                json.loads(target.read_text(encoding="utf-8")),
                {"ok": True},
            )
            self.assertEqual(list(target.parent.glob("*.tmp.*")), [])

    def test_pretty_indent_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "data.json"
            write_json_atomic(target, {"a": 1, "b": 2}, indent=2)
            self.assertEqual(
                target.read_text(encoding="utf-8"),
                json.dumps(
                    {"a": 1, "b": 2},
                    ensure_ascii=False,
                    indent=2,
                ),
            )

    def test_serialization_error_removes_temp_and_keeps_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "data.json"
            write_json_atomic(target, {"old": True})
            before = target.read_bytes()

            with self.assertRaises(TypeError):
                write_json_atomic(target, {"bad": object()})

            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(list(target.parent.glob("*.tmp.*")), [])

    def test_replace_error_removes_temp_and_keeps_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "data.json"
            write_json_atomic(target, {"old": True})
            before = target.read_bytes()
            seen_temp = []

            def fail_replace(source, destination):
                seen_temp.append(Path(source))
                self.assertTrue(Path(source).is_file())
                raise OSError("replace failed")

            with mock.patch(
                "app.json_io.os.replace",
                side_effect=fail_replace,
            ):
                with self.assertRaises(OSError):
                    write_json_atomic(target, {"new": True})

            self.assertEqual(len(seen_temp), 1)
            self.assertTrue(
                seen_temp[0].name.startswith("data.json.tmp.")
            )
            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(list(target.parent.glob("*.tmp.*")), [])

    def test_target_is_replaced_only_after_complete_temp_write(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "data.json"
            write_json_atomic(target, {"old": True})
            observed = []
            real_replace = os.replace

            def spy_replace(source, destination):
                observed.append(
                    json.loads(target.read_text(encoding="utf-8"))
                )
                real_replace(source, destination)

            with mock.patch(
                "app.json_io.os.replace",
                side_effect=spy_replace,
            ):
                write_json_atomic(target, {"new": True})

            self.assertEqual(observed, [{"old": True}])
            self.assertEqual(
                json.loads(target.read_text(encoding="utf-8")),
                {"new": True},
            )

    def test_concurrent_writers_use_unique_temp_files_and_leave_valid_json(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "data.json"
            workers = 8
            barrier = threading.Barrier(workers)
            sources = []
            errors = []
            lock = threading.Lock()
            real_replace = os.replace

            def spy_replace(source, destination):
                with lock:
                    sources.append(Path(source))
                real_replace(source, destination)

            succeeded = []

            def worker(index):
                try:
                    barrier.wait(timeout=5)
                    write_json_atomic(target, {"worker": index})
                    succeeded.append(index)
                except PermissionError as exc:
                    # Windows может вернуть sharing violation при
                    # одновременном os.replace в один и тот же файл.
                    errors.append(exc)
                except Exception as exc:
                    errors.append(exc)

            with mock.patch(
                "app.json_io.os.replace",
                side_effect=spy_replace,
            ):
                threads = [
                    threading.Thread(target=worker, args=(index,))
                    for index in range(workers)
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=10)

            self.assertTrue(succeeded)
            self.assertTrue(
                all(isinstance(exc, PermissionError) for exc in errors),
                errors,
            )
            self.assertEqual(len(sources), workers)
            self.assertEqual(len({path.name for path in sources}), workers)
            prefix = "data.json.tmp.%d." % os.getpid()
            for path in sources:
                self.assertTrue(path.name.startswith(prefix), path.name)
            data = json.loads(target.read_text(encoding="utf-8"))
            self.assertIn(
                data,
                [{"worker": index} for index in succeeded],
            )
            self.assertEqual(list(target.parent.glob("*.tmp.*")), [])


if __name__ == "__main__":
    unittest.main()

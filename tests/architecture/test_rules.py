# -*- coding: utf-8 -*-
"""Architecture rules: baseline ratchet, registry meta and fixture checks."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.arch import format_failure_details
from tools.arch_rules import (
    CHECKS,
    ROOT,
    Rule,
    Violation,
    baseline_increases,
    check_api_fallback,
    check_preview_dto,
    check_task_metadata,
    check_window_registry,
    load_baseline,
    load_rules,
)


def _rule(rule_id, check, params):
    return Rule(
        id=rule_id,
        severity="blocker",
        statement=rule_id,
        layers=(),
        check=check,
        params=params,
        doc="docs/README.md",
    )


class ArchitectureBaselineTest(unittest.TestCase):
    def test_rules_match_baseline(self):
        """Ratchet проверяется отдельным процессом.

        Полный обход ``src`` создаёт много AST-объектов. В одном процессе
        с Qt-тестами это исторически приводит к порче heap в PyQt5 на
        Windows; CLI-проверка должна жить в своём процессе.
        """
        result = subprocess.run(
            [sys.executable, "-m", "tools.arch", "check"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(
            result.returncode,
            0,
            (result.stdout or "") + (result.stderr or ""),
        )

    def test_baseline_has_no_unknown_rules(self):
        known = {rule.id for rule in load_rules()}
        baseline = load_baseline()
        self.assertEqual(sorted(set(baseline) - known), [])


class ArchitectureRegistryTest(unittest.TestCase):
    def test_rule_ids_are_unique(self):
        ids = [rule.id for rule in load_rules()]
        self.assertEqual(len(ids), len(set(ids)))

    def test_baseline_ratchet_blocks_growth(self):
        before = {"API-001": {"src/ui/a.py": 1}}
        after = {"API-001": {"src/ui/a.py": 2}}
        self.assertEqual(
            baseline_increases(before, after),
            ["API-001 src/ui/a.py: 1 -> 2"],
        )
        self.assertEqual(
            baseline_increases(
                {"API-001": {"src/ui/a.py": 1}},
                {"API-001": {"src/ui/a.py": 0}},
            ),
            [],
        )

    def test_every_rule_has_check_and_doc(self):
        for rule in load_rules():
            with self.subTest(rule=rule.id):
                self.assertIn(rule.check, CHECKS)
                self.assertTrue(rule.doc)
                doc_path = rule.doc.split("#", 1)[0]
                self.assertTrue((ROOT / doc_path).is_file(), doc_path)

    def test_blocker_rules_are_in_agents_contract(self):
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        missing = [
            rule.id
            for rule in load_rules()
            if rule.severity == "blocker" and rule.id not in text
        ]
        self.assertEqual(missing, [])

    def test_windows_registry_is_valid_json(self):
        path = ROOT / "docs" / "architecture" / "windows.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        seen = set()
        for entry in data["windows"]:
            key = (entry["module"], entry["class"])
            self.assertNotIn(key, seen)
            seen.add(key)
            self.assertTrue(entry["owner"])
            self.assertTrue(entry["kind"])


class ArchitectureFailureOutputTest(unittest.TestCase):
    def test_failure_details_include_rule_file_line_and_message(self):
        rule = _rule("IO-001", "raw_io", {})
        violations = [
            Violation(
                "IO-001",
                "src/app/bad.py",
                12,
                "прямая запись файла: Path.write_text",
            )
        ]
        lines = format_failure_details(
            rule,
            violations,
            {"src/app/bad.py": 1},
            {},
        )
        self.assertEqual(
            lines,
            [
                "IO-001 src/app/bad.py:12 "
                "прямая запись файла: Path.write_text"
            ],
        )


class ArchitectureFixtureTest(unittest.TestCase):
    """Guard не должен молча стать no-op после рефакторинга."""

    def test_api_fallback_fixture_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "src" / "ui" / "main_window.py"
            path.parent.mkdir(parents=True)
            path.write_text(
                "getter = getattr(self.api, 'project_changed_paths', None)\n"
                "paths = getter() if callable(getter) else ()\n",
                encoding="utf-8",
            )
            rule = _rule(
                "API-001",
                "api_fallback",
                {
                    "scopes": [
                        {
                            "path": "src/ui/main_window.py",
                            "targets": ["self.api"],
                        }
                    ]
                },
            )
            self.assertEqual(len(check_api_fallback(rule, root)), 1)

    def test_preview_dto_fixture_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "src" / "ui" / "bad.py"
            path.parent.mkdir(parents=True)
            path.write_text("value = item.plan.target\n", encoding="utf-8")
            rule = _rule(
                "DTO-001",
                "preview_dto",
                {"scope": "src/ui", "attrs": ["plan", "generated", "roundtrip"]},
            )
            self.assertEqual(len(check_preview_dto(rule, root)), 1)

    def test_task_metadata_fixture_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "src" / "bad.py"
            path.parent.mkdir(parents=True)
            path.write_text(
                "tasks.run(fn, operation_key='k', title='t')\n",
                encoding="utf-8",
            )
            rule = _rule(
                "TASK-001",
                "task_metadata",
                {
                    "scope": "src",
                    "required": ["operation_key", "title", "owner"],
                },
            )
            self.assertEqual(len(check_task_metadata(rule, root)), 1)

    def test_ctx_tasks_owner_is_implicit(self):
        """SDK-адаптер ctx.tasks подставляет owner модуля."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "src" / "ok.py"
            path.parent.mkdir(parents=True)
            path.write_text(
                "self.ctx.tasks.run("
                "fn, operation_key='k', title='t')\n",
                encoding="utf-8",
            )
            rule = _rule(
                "TASK-001",
                "task_metadata",
                {
                    "scope": "src",
                    "required": ["operation_key", "title", "owner"],
                },
            )
            self.assertEqual(check_task_metadata(rule, root), [])

    def test_ctx_tasks_alias_owner_is_implicit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "src" / "ok.py"
            path.parent.mkdir(parents=True)
            path.write_text(
                "tasks = getattr(self.ctx, 'tasks', None)\n"
                "tasks.run(fn, operation_key='k', title='t')\n",
                encoding="utf-8",
            )
            rule = _rule(
                "TASK-001",
                "task_metadata",
                {
                    "scope": "src",
                    "required": ["operation_key", "title", "owner"],
                },
            )
            self.assertEqual(check_task_metadata(rule, root), [])

    def test_window_registry_fixture_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "src" / "ui" / "bad.py"
            path.parent.mkdir(parents=True)
            path.write_text(
                "class BadWindow(QMainWindow):\n    pass\n",
                encoding="utf-8",
            )
            registry = root / "windows.json"
            registry.write_text('{"windows": []}', encoding="utf-8")
            rule = _rule(
                "WIN-001",
                "window_registry",
                {"scope": "src/ui", "registry": "windows.json"},
            )
            self.assertEqual(len(check_window_registry(rule, root)), 1)


if __name__ == "__main__":
    unittest.main()

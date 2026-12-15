# -*- coding: utf-8 -*-
"""Fixture-тесты новых архитектурных guardrail-проверок."""

import json
import tempfile
import textwrap
import unittest
from pathlib import Path

from sdk.ui.windows import WindowSpec
from ui.bus import CommandBus, EventBus
from ui.platform.sdk_bridge.commands import CommandApiAdapter
from ui.platform.sdk_bridge.events import EventApiAdapter
from ui.platform.sdk_bridge.ui import UiApiAdapter
from tools.arch_rules import (
    Rule,
    check_canonical_entry,
    check_local_infra,
    check_module_contract,
    check_parser_bypass,
    check_path_identity,
    check_public_api,
    check_raw_io,
    check_task_runtime,
    check_ui_bypass,
    load_layer_matrix,
    validate_registry,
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


def _write(root, relative, text):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


class GuardrailFixtureTest(unittest.TestCase):
    def test_raw_io_detects_direct_write_and_open_for_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "src/app/bad.py",
                """
                from pathlib import Path

                Path("x.txt").write_text("x")
                open("y.txt", "w")
                """,
            )
            rule = _rule("IO-001", "raw_io", {"scopes": ["src/app"]})
            violations = check_raw_io(rule, root)
            self.assertEqual(len(violations), 2)

    def test_local_infra_detects_inflight_and_lru_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "src/app/bad.py",
                """
                from functools import lru_cache

                self._inflight = {}

                @lru_cache()
                def cached():
                    return 1
                """,
            )
            rule = _rule(
                "INFRA-001",
                "local_infra",
                {"scopes": ["src/app"], "names": ["_inflight"]},
            )
            violations = check_local_infra(rule, root)
            self.assertEqual(len(violations), 2)

    def test_task_runtime_detects_sleep_qthread_and_pool(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "src/ui/bad.py",
                """
                import time
                from multiprocessing import Pool
                from PyQt5.QtCore import QThread

                def work():
                    time.sleep(1)

                class OwnThread(QThread):
                    pass

                Pool()
                """,
            )
            rule = _rule("TASK-003", "task_runtime", {"scopes": ["src/ui"]})
            violations = check_task_runtime(rule, root)
            self.assertEqual(len(violations), 3)

    def test_path_identity_detects_normcase_and_lower_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "src/app/bad.py",
                """
                import os
                from pathlib import Path

                key = os.path.normcase("x")
                table = {str(Path("y")).lower(): 1}
                """,
            )
            rule = _rule("PATH-001", "path_identity", {"scopes": ["src/app"]})
            violations = check_path_identity(rule, root)
            self.assertEqual(len(violations), 2)

    def test_ui_bypass_detects_direct_presenter_and_writer_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "src/ui/controllers/bad.py",
                """
                def bad(view, editor):
                    view.set_content("x")
                    editor.show_text("x")
                """,
            )
            rule = _rule(
                "UI-002",
                "ui_bypass",
                {
                    "scopes": ["src/ui/controllers"],
                    "methods": ["set_content", "show_text"],
                },
            )
            violations = check_ui_bypass(rule, root)
            self.assertEqual(len(violations), 2)

    def test_ui_bypass_detects_module_raw_presenter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "src/modules/demo/module.py",
                """
                def bad(ctx):
                    ctx.ui.show_raw_text("x", "label")
                """,
            )
            rule = _rule(
                "UI-002",
                "ui_bypass",
                {
                    "scopes": ["src/modules"],
                    "methods": ["set_content"],
                    "module_methods": ["show_raw_text"],
                },
            )
            violations = check_ui_bypass(rule, root)
            self.assertEqual(len(violations), 1)

    def test_canonical_entry_detects_duplicate_and_local_literal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "src/modules/demo/module.py",
                """
                def make_tab_id(kind, key):
                    return "base.resolved:" + str(key)
                """,
            )
            rule = _rule(
                "OPEN-001",
                "canonical_entry",
                {
                    "names": ["make_tab_id"],
                    "allowed_definitions": [],
                    "literal_prefixes": ["base.resolved:"],
                    "literal_scopes": ["src/modules"],
                },
            )
            violations = check_canonical_entry(rule, root)
            self.assertEqual(len(violations), 2)

    def test_parser_bypass_detects_local_regex_and_parser(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "src/app/bad.py",
                """
                _SECTION_RE = None

                def parse_key_line(line):
                    return None
                """,
            )
            rule = _rule(
                "PARSER-001",
                "parser_bypass",
                {
                    "scopes": ["src/app"],
                    "forbidden_defs": ["parse_key_line"],
                    "forbidden_names": ["_SECTION_RE"],
                },
            )
            violations = check_parser_bypass(rule, root)
            self.assertEqual(len(violations), 2)

    def test_module_contract_detects_bad_manifest_and_ctx_field(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "src/sdk/kernel/context.py",
                """
                class ModuleContext:
                    def __init__(self):
                        self.ui = None
                """,
            )
            _write(
                root,
                "src/modules/demo/module.json",
                json.dumps(
                    {
                        "manifest_version": 1,
                        "id": "other",
                        "name": "Demo",
                        "entrypoint": "module:MODULE",
                        "sdk": {"min": "0.25.0"},
                        "trust": "trusted",
                        "enabled_by_default": True,
                    },
                    ensure_ascii=False,
                ),
            )
            _write(
                root,
                "src/modules/demo/module.py",
                """
                class Demo:
                    manifest = {}

                    def run(self, ctx):
                        return ctx.unknown_field
                """,
            )
            rule = _rule("MOD-002", "module_contract", {})
            violations = check_module_contract(rule, root)
            messages = [item.message for item in violations]
            self.assertTrue(any("id не совпадает" in item for item in messages))
            self.assertTrue(any("class-manifest" in item for item in messages))
            self.assertTrue(any("неизвестное поле ctx" in item for item in messages))

    def test_public_api_detects_extra_name_and_removed_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(
                root,
                "src/sdk/kernel/version.py",
                'SDK_VERSION = "0.25.0"\n',
            )
            _write(
                root,
                "src/sdk/__init__.py",
                '__all__ = ["Unexpected"]\n',
            )
            _write(root, "src/core/__init__.py", "__all__ = []\n")
            _write(root, "src/app/bad.py", "legacy_name = 1\n")
            (root / "src" / "modules").mkdir(parents=True)
            _write(
                root,
                "docs/architecture/public-api.json",
                json.dumps(
                    {
                        "version": 1,
                        "sdk_version": "0.25.0",
                        "sdk_all": [],
                        "core_all": [],
                        "removed_names": ["legacy_name"],
                        "classes": {},
                    }
                ),
            )
            rule = _rule(
                "API-003",
                "public_api",
                {"registry": "docs/architecture/public-api.json"},
            )
            violations = check_public_api(rule, root)
            messages = [item.message for item in violations]
            self.assertTrue(any("sdk_all" in item for item in messages))
            self.assertTrue(any("воскрешение" in item for item in messages))


class RegistryGuardrailTest(unittest.TestCase):
    def test_registry_validation_reports_unknown_check_and_doc(self):
        rules = [
            Rule(
                id="BAD-001",
                severity="blocker",
                statement="bad",
                layers=(),
                check="unknown_check",
                params={},
                doc="missing.md",
            )
        ]
        errors = validate_registry(rules)
        self.assertTrue(any("неизвестная проверка" in item for item in errors))
        self.assertTrue(any("документ правила не найден" in item for item in errors))
        self.assertTrue(any("проверки без правила" in item for item in errors))

    def test_layer_matrix_is_loaded_from_rules_registry(self):
        matrix = load_layer_matrix()
        self.assertIn("modules", matrix)
        self.assertIn("third-party", matrix["modules"]["allowed"])
        self.assertIn("core", matrix["ui"]["forbidden"])


class RuntimeModuleNamespaceTest(unittest.TestCase):
    def test_event_publish_rejects_foreign_namespace(self):
        events = EventApiAdapter(EventBus())
        events.bind_owner("demo")
        with self.assertRaises(ValueError):
            events.publish("other.event", None)

    def test_command_register_rejects_foreign_namespace(self):
        commands = CommandApiAdapter(CommandBus())
        commands.bind_owner("demo")
        with self.assertRaises(ValueError):
            commands.register("other.run", lambda: None)

    def test_window_open_rejects_foreign_namespace(self):
        class Platform:
            def open_window(self, spec, widget, owner=None):
                return True

        ui = UiApiAdapter(Platform())
        ui.bind_owner("demo")
        with self.assertRaises(ValueError):
            ui.open_window(
                WindowSpec(key="other.window", title="Other"),
                object(),
            )


if __name__ == "__main__":
    unittest.main()

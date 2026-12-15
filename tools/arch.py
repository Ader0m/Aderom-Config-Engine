# -*- coding: utf-8 -*-
"""CLI архитектурных правил ACE.

Команды::

    python -m tools.arch plan src/ui/patch_preview.py
    python -m tools.arch check
    python -m tools.arch baseline --write
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.arch_rules import (  # noqa: E402
    BASELINE_PATH,
    ROOT,
    Rule,
    check_rule,
    count_by_file,
    format_counts_diff,
    load_baseline,
    load_layer_matrix,
    load_rules,
    validate_registry,
    write_baseline,
)


def layer_for(path_text: str) -> str:
    path = Path(path_text)
    try:
        relative = path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        relative = path_text.replace("\\", "/")
    if relative == "src/main.py":
        return "composition"
    if relative.startswith("src/core/"):
        return "core"
    if relative.startswith("src/sdk/"):
        return "sdk"
    if relative.startswith("src/app/"):
        return "app"
    if relative.startswith("src/ui/platform/"):
        return "platform"
    if relative.startswith("src/ui/"):
        return "ui"
    if relative.startswith("src/modules/"):
        return "modules"
    return "unknown"


def applicable_rules(rules, layer: str):
    for rule in rules:
        if not rule.layers or layer in rule.layers:
            yield rule


def command_plan(args) -> int:
    rules = load_rules()
    errors = validate_registry(rules)
    if errors:
        print("REGISTRY FAILED")
        for error in errors:
            print("  " + error)
        return 1
    matrix = load_layer_matrix()
    layers = {}
    for path in args.paths:
        layers.setdefault(layer_for(path), []).append(path)
    for layer, paths in layers.items():
        print("Слой: %s" % layer)
        for path in paths:
            print("  %s" % path)
        info = matrix.get(layer, {})
        print("Можно импортировать: %s" % info.get("allowed", "?"))
        print("Запрещено: %s" % info.get("forbidden", "?"))
        print("Правила:")
        for rule in applicable_rules(rules, layer):
            print("  %-8s %s" % (rule.id, rule.statement))
            print("           %s" % rule.doc)
        print()
    print("Перед завершением: python -m tools.verify")
    return 0


def format_failure_details(rule, violations, actual, expected):
    """Подробный вывод нового нарушения: ID, файл, строка, сообщение."""
    lines = []
    for violation in violations:
        if actual.get(violation.path, 0) != expected.get(violation.path, 0):
            lines.append("%s %s" % (rule.id, violation.as_text()))
    return lines


def command_check(args) -> int:
    rules = load_rules()
    registry_errors = validate_registry(rules)
    if registry_errors:
        print("REGISTRY FAILED: %d ошибок" % len(registry_errors))
        for error in registry_errors:
            print("  " + error)
        return 1
    baseline = load_baseline()
    selected = set(args.rule or ())
    failures = []
    total_legacy = 0
    checked = 0
    for rule in rules:
        if selected and rule.id not in selected:
            continue
        checked += 1
        violations = check_rule(rule)
        actual = count_by_file(violations)
        expected = baseline.get(rule.id, {})
        total_legacy += sum(actual.values())
        if actual != expected:
            failures.append((rule, violations, actual, expected))
            continue
        if args.verbose and actual:
            print("%-8s %s: legacy %d" % (rule.id, rule.statement, sum(actual.values())))
            for violation in violations:
                print("  " + violation.as_text())
    for rule, violations, actual, expected in failures:
        print(format_counts_diff(rule, actual, expected))
        for line in format_failure_details(rule, violations, actual, expected):
            print("  " + line)
        print("  правило: %s" % rule.statement)
        print("  документ: %s" % rule.doc)
        print()
    if failures:
        print(
            "ARCH FAILED: %d правил с новыми/неснятыми нарушениями"
            % len(failures)
        )
        return 1
    print(
        "ARCH OK: %d правил, legacy-нарушений %d (baseline %s)"
        % (checked, total_legacy, "exact")
    )
    return 0


def command_baseline(args) -> int:
    if not args.write:
        rules = load_rules()
        counts = {}
        for rule in rules:
            by_file = count_by_file(check_rule(rule))
            if by_file:
                counts[rule.id] = by_file
        print(
            json.dumps(
                {"version": 1, "counts": counts},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    try:
        write_baseline(allow_increase=args.allow_increase)
    except ValueError as exc:
        print("BASELINE REFUSED")
        print(exc)
        return 1
    data = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    counts = data.get("counts", {})
    total = sum(sum(files.values()) for files in counts.values())
    print(
        "Baseline записан: %d правил, %d legacy-нарушений"
        % (len(counts), total)
    )
    print("Проверьте diff: baseline должен уменьшаться, не расти.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.arch",
        description="Исполняемые архитектурные правила ACE.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="правила для указанных файлов")
    plan.add_argument("paths", nargs="+")
    plan.set_defaults(func=command_plan)

    check = sub.add_parser("check", help="проверить baseline")
    check.add_argument("--rule", action="append", default=[])
    check.add_argument("--verbose", action="store_true")
    check.set_defaults(func=command_check)

    baseline = sub.add_parser("baseline", help="показать/записать baseline")
    baseline.add_argument("--write", action="store_true")
    baseline.add_argument(
        "--allow-increase",
        action="store_true",
        help="разрешить рост baseline (только осознанное решение оператора)",
    )
    baseline.set_defaults(func=command_baseline)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""Исполняемые архитектурные правила ACE.

Реестр правил — ``docs/architecture/rules.json``. Здесь только проверки:
каждая функция возвращает список ``Violation`` и не меняет файлы.

Запуск::

    python -m tools.arch check
    python -m tools.arch plan src/ui/foo.py
    python -m tools.arch baseline --write

Правило без проверки или проверка без правила — ошибка реестра.
"""

from __future__ import annotations

import ast
import json
import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, Sequence, Tuple
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
RULES_PATH = ROOT / "docs" / "architecture" / "rules.json"
BASELINE_PATH = ROOT / "docs" / "architecture" / "legacy-baseline.json"
WINDOWS_PATH = ROOT / "docs" / "architecture" / "windows.json"


@dataclass(frozen=True)
class Rule:
    """Одно правило реестра."""

    id: str
    severity: str
    statement: str
    layers: Tuple[str, ...]
    check: str
    params: dict
    doc: str


@dataclass(frozen=True)
class Violation:
    """Нарушение правила в конкретном месте."""

    rule_id: str
    path: str
    line: int
    message: str

    def as_text(self) -> str:
        return "%s:%d %s" % (self.path, self.line, self.message)


# ---------------------------------------------------------------------------
# Разбор исходников


def iter_py(root: Path) -> Iterator[Path]:
    base = Path(root)
    if base.is_file():
        if base.suffix == ".py":
            yield base
        return
    if not base.exists():
        return
    for path in base.rglob("*.py"):
        if "__pycache__" not in path.parts:
            yield path


def parse(path: Path) -> ast.AST:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        return ast.parse(path.read_text(encoding="utf-8-sig"))


def rel(path: Path, root: Path = ROOT) -> str:
    return Path(path).relative_to(root).as_posix()


def package_parts(path: Path, src_root: Path) -> List[str]:
    rel_path = Path(path).relative_to(src_root).with_suffix("")
    parts = list(rel_path.parts)
    if parts and parts[-1] == "__init__":
        return parts[:-1]
    return parts[:-1]


def resolve_relative(
    parts: Sequence[str],
    level: int,
    module: str | None,
) -> List[str]:
    if level <= 0:
        return list((module or "").split(".")) if module else []
    keep = len(parts) - (level - 1)
    if keep < 0:
        keep = 0
    resolved = list(parts[:keep])
    if module:
        resolved.extend(module.split("."))
    return resolved


def import_sites(path: Path, src_root: Path) -> Iterator[Tuple[int, str]]:
    """Все импорты файла как полные имена, включая относительные."""
    tree = parse(path)
    parts = package_parts(path, src_root)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = resolve_relative(parts, node.level, node.module)
                if base:
                    yield node.lineno, ".".join(base)
                if node.module is None:
                    for alias in node.names:
                        yield node.lineno, ".".join(base + [alias.name])
                else:
                    for alias in node.names:
                        yield node.lineno, ".".join(base + [alias.name])
            elif node.module:
                yield node.lineno, node.module
                for alias in node.names:
                    yield node.lineno, node.module + "." + alias.name
        elif isinstance(node, ast.Call):
            func = node.func
            is_dynamic = (
                isinstance(func, ast.Name) and func.id == "__import__"
            ) or (
                isinstance(func, ast.Attribute)
                and func.attr == "import_module"
            )
            if not is_dynamic or not node.args:
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                yield node.lineno, arg.value


def call_name(func: ast.AST) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def attribute_chain_root(node: ast.AST) -> str:
    current = node
    while isinstance(current, ast.Attribute):
        current = current.value
    if isinstance(current, ast.Name):
        return current.id
    return ""


def _target_matches(target: str, patterns: Sequence[str]) -> bool:
    for pattern in patterns:
        if pattern.endswith(".*"):
            base = pattern[:-2]
            if target == base or target.startswith(base + "."):
                return True
        elif target == pattern or target.startswith(pattern + "."):
            return True
    return False


# ---------------------------------------------------------------------------
# Проверки импортов


def check_imports_forbidden(rule: Rule, root: Path = ROOT) -> List[Violation]:
    package = rule.params["package"]
    forbidden = set(rule.params.get("forbidden", ()))
    allowlist = set(rule.params.get("allowlist", ()))
    src_root = root / "src"
    violations: List[Violation] = []
    for path in iter_py(src_root / package):
        path_rel = rel(path, root)
        if path_rel in allowlist:
            continue
        for line, name in import_sites(path, src_root):
            if name.split(".")[0] in forbidden:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        line,
                        "запрещённый импорт %s" % name,
                    )
                )
    return violations


def check_ui_platform_imports(
    rule: Rule, root: Path = ROOT
) -> List[Violation]:
    src_root = root / "src"
    violations: List[Violation] = []
    for path in iter_py(src_root / "ui" / "platform"):
        path_rel = rel(path, root)
        for line, name in import_sites(path, src_root):
            if name == "ui":
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        line,
                        "platform импортирует ui",
                    )
                )
                continue
            if not name.startswith("ui."):
                continue
            if name == "ui.platform" or name.startswith("ui.platform."):
                continue
            violations.append(
                Violation(
                    rule.id,
                    path_rel,
                    line,
                    "platform импортирует %s" % name,
                )
            )
    return violations


def check_modules_imports(rule: Rule, root: Path = ROOT) -> List[Violation]:
    src_root = root / "src"
    modules_root = src_root / "modules"
    forbidden = {"core", "app", "platform", "ui"}
    violations: List[Violation] = []
    for path in iter_py(modules_root):
        path_rel = rel(path, root)
        own = Path(path).relative_to(modules_root).parts[0]
        for line, name in import_sites(path, src_root):
            first = name.split(".")[0]
            if first in forbidden:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        line,
                        "модуль импортирует внутренний слой: %s" % name,
                    )
                )
                continue
            if name == "modules":
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        line,
                        "модуль импортирует пакет modules",
                    )
                )
                continue
            if name.startswith("modules."):
                parts = name.split(".")
                if len(parts) < 2 or parts[1] != own:
                    violations.append(
                        Violation(
                            rule.id,
                            path_rel,
                            line,
                            "модуль импортирует чужой пакет: %s" % name,
                        )
                    )
    return violations


def check_modules_package_isolation(
    rule: Rule, root: Path = ROOT
) -> List[Violation]:
    src_root = root / "src"
    allowlist = set(rule.params.get("allowlist", ()))
    violations: List[Violation] = []
    for path in iter_py(src_root):
        path_rel = rel(path, root)
        if path_rel.startswith("src/modules/"):
            continue
        if path_rel in allowlist:
            continue
        for line, name in import_sites(path, src_root):
            if name == "modules" or name.startswith("modules."):
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        line,
                        "импорт пакета modules вне ModuleLoader: %s" % name,
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Контракты и fallback'и


def check_api_fallback(rule: Rule, root: Path = ROOT) -> List[Violation]:
    scopes = rule.params.get("scopes", ())
    violations: List[Violation] = []
    for scope in scopes:
        base = root / scope["path"]
        targets = tuple(scope.get("targets", ()))
        for path in iter_py(base):
            path_rel = rel(path, root)
            for node in ast.walk(parse(path)):
                if not isinstance(node, ast.Call):
                    continue
                if not isinstance(node.func, ast.Name):
                    continue
                if node.func.id not in ("getattr", "hasattr"):
                    continue
                if len(node.args) < 2:
                    continue
                target = ast.unparse(node.args[0])
                if not _target_matches(target, targets):
                    continue
                name_node = node.args[1]
                name = (
                    name_node.value
                    if isinstance(name_node, ast.Constant)
                    and isinstance(name_node.value, str)
                    else ast.unparse(name_node)
                )
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "%s(%s, %r) — контракт ищется по имени"
                        % (node.func.id, target, name),
                    )
                )
    return violations


def check_callable_fallback(rule: Rule, root: Path = ROOT) -> List[Violation]:
    scope = rule.params["scope"]
    violations: List[Violation] = []
    for path in iter_py(root / scope):
        path_rel = rel(path, root)
        tree = parse(path)
        ctx_names = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            if len(node.targets) != 1:
                continue
            target = node.targets[0]
            if not isinstance(target, ast.Name):
                continue
            value = ast.unparse(node.value)
            if value.startswith("self.ctx.") or value.startswith("ctx."):
                ctx_names.add(target.id)
        if not ctx_names:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not isinstance(node.func, ast.Name):
                continue
            if node.func.id != "callable" or not node.args:
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Name) and arg.id in ctx_names:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "callable(%s): необязательный контракт ctx" % arg.id,
                    )
                )
    return violations


def check_preview_dto(rule: Rule, root: Path = ROOT) -> List[Violation]:
    scope = rule.params["scope"]
    attrs = set(rule.params.get("attrs", ()))
    violations: List[Violation] = []
    for path in iter_py(root / scope):
        path_rel = rel(path, root)
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.Attribute) and node.attr in attrs:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "UI читает внутреннее поле предпросмотра: %s"
                        % ast.unparse(node),
                    )
                )
    return violations


def check_ui_line_changes(rule: Rule, root: Path = ROOT) -> List[Violation]:
    scope = rule.params["scope"]
    src_root = root / "src"
    forbidden_modules = tuple(rule.params.get("forbidden_modules", ()))
    forbidden_calls = set(rule.params.get("forbidden_calls", ()))
    violations: List[Violation] = []
    for path in iter_py(root / scope):
        path_rel = rel(path, root)
        for line, name in import_sites(path, src_root):
            if any(
                name == module or name.startswith(module + ".")
                for module in forbidden_modules
            ):
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        line,
                        "UI импортирует доменный diff: %s" % name,
                    )
                )
        for node in ast.walk(parse(path)):
            if not isinstance(node, ast.Call):
                continue
            if call_name(node.func) in forbidden_calls:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "UI запускает diff в UI-потоке: %s"
                        % ast.unparse(node.func),
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Задачи и зависимости


def _ctx_tasks_expr(node: ast.AST) -> bool:
    """``ctx.tasks`` или ``getattr(ctx, "tasks", ...)`` — SDK-адаптер.

    Адаптер сам подставляет owner модуля, поэтому call site не обязан
    передавать ``owner``. Это отличается от сырого ``TaskService``.
    """
    if isinstance(node, ast.Attribute):
        return ast.unparse(node) in ("ctx.tasks", "self.ctx.tasks")
    if isinstance(node, ast.Call):
        func = node.func
        if not isinstance(func, ast.Name) or func.id != "getattr":
            return False
        if len(node.args) < 2:
            return False
        target = ast.unparse(node.args[0])
        name = node.args[1]
        if not isinstance(name, ast.Constant):
            return False
        if target in ("ctx", "self.ctx") and name.value == "tasks":
            return True
        if name.value == "run" and _ctx_tasks_expr(node.args[0]):
            return True
    return False


def check_task_metadata(rule: Rule, root: Path = ROOT) -> List[Violation]:
    scope = rule.params["scope"]
    required = tuple(rule.params.get("required", ()))
    violations: List[Violation] = []
    for path in iter_py(root / scope):
        path_rel = rel(path, root)
        tree = parse(path)
        sdk_task_names = set()
        run_aliases = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            if len(node.targets) != 1:
                continue
            target = node.targets[0]
            if not isinstance(target, ast.Name):
                continue
            value = node.value
            if _ctx_tasks_expr(value):
                sdk_task_names.add(target.id)
                continue
            if not isinstance(value, ast.Call):
                continue
            if not isinstance(value.func, ast.Name):
                continue
            if value.func.id != "getattr" or len(value.args) < 2:
                continue
            name_node = value.args[1]
            if not (
                isinstance(name_node, ast.Constant)
                and name_node.value == "run"
            ):
                continue
            receiver = ast.unparse(value.args[0])
            if "task" not in receiver.lower():
                continue
            run_aliases.add(target.id)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            is_run = False
            if isinstance(node.func, ast.Attribute):
                if node.func.attr != "run":
                    continue
                if _ctx_tasks_expr(node.func.value):
                    continue
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id in sdk_task_names
                ):
                    continue
                receiver = ast.unparse(node.func.value)
                is_run = "task" in receiver.lower()
            elif isinstance(node.func, ast.Name):
                if node.func.id in sdk_task_names:
                    continue
                is_run = node.func.id in run_aliases
            if not is_run:
                continue
            keywords = {keyword.arg for keyword in node.keywords}
            missing = [name for name in required if name not in keywords]
            if missing:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "tasks.run без %s" % ", ".join(missing),
                    )
                )
    return violations


def check_dependency_provider(
    rule: Rule, root: Path = ROOT
) -> List[Violation]:
    scope = rule.params["scope"]
    violations: List[Violation] = []
    for path in iter_py(root / scope):
        path_rel = rel(path, root)
        tree = parse(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            if not node.name.endswith("_dependency_provider"):
                continue
            for sub in ast.walk(node):
                if not isinstance(sub, ast.Return):
                    continue
                value = sub.value
                if not isinstance(value, ast.Lambda):
                    continue
                body = value.body
                if not isinstance(body, ast.BoolOp):
                    continue
                if not isinstance(body.op, ast.Or):
                    continue
                if not any(
                    isinstance(item, ast.Tuple) and not item.elts
                    for item in body.values
                ):
                    continue
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        sub.lineno,
                        "%s превращает None в ()" % node.name,
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Окна


def check_window_registry(rule: Rule, root: Path = ROOT) -> List[Violation]:
    scope = rule.params["scope"]
    registry_path = root / rule.params["registry"]
    data = json.loads(registry_path.read_text(encoding="utf-8"))
    entries = {}
    for entry in data.get("windows", ()):
        key = (str(entry.get("module", "")), str(entry.get("class", "")))
        entries[key] = entry
    violations: List[Violation] = []
    seen = set()
    for path in iter_py(root / scope):
        path_rel = rel(path, root)
        for node in ast.walk(parse(path)):
            if not isinstance(node, ast.ClassDef):
                continue
            bases = {ast.unparse(base).split(".")[-1] for base in node.bases}
            if not bases & {"QMainWindow", "QDialog"}:
                continue
            key = (path_rel, node.name)
            seen.add(key)
            entry = entries.get(key)
            if entry is None:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "окно %s не зарегистрировано в %s"
                        % (node.name, rule.params["registry"]),
                    )
                )
                continue
            for field in ("owner", "kind"):
                if not str(entry.get(field, "")).strip():
                    violations.append(
                        Violation(
                            rule.id,
                            path_rel,
                            node.lineno,
                            "окно %s: в реестре нет %s" % (node.name, field),
                        )
                    )
    for key, entry in sorted(entries.items()):
        if key not in seen:
            violations.append(
                Violation(
                    rule.id,
                    rule.params["registry"],
                    1,
                    "реестр содержит несуществующее окно %s.%s"
                    % (key[0], key[1]),
                )
            )
    return violations


# ---------------------------------------------------------------------------
# Патчи


def check_patch_construction(rule: Rule, root: Path = ROOT) -> List[Violation]:
    scopes = rule.params.get("scope", ())
    forbidden = set(rule.params.get("forbidden", ()))
    violations: List[Violation] = []
    for scope in scopes:
        for path in iter_py(root / scope):
            path_rel = rel(path, root)
            tree = parse(path)
            local_names = set(forbidden)
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                for alias in node.names:
                    if alias.name in forbidden:
                        local_names.add(alias.asname or alias.name)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = call_name(node.func)
                if name in local_names:
                    violations.append(
                        Violation(
                            rule.id,
                            path_rel,
                            node.lineno,
                            "ручная сборка патч-модели: %s" % name,
                        )
                    )
    return violations


def check_commit_bypass(rule: Rule, root: Path = ROOT) -> List[Violation]:
    scopes = rule.params.get("scope", ())
    violations: List[Violation] = []
    for scope in scopes:
        for path in iter_py(root / scope):
            path_rel = rel(path, root)
            for node in ast.walk(parse(path)):
                if not isinstance(node, ast.Call):
                    continue
                if call_name(node.func) == "PatchWriter":
                    violations.append(
                        Violation(
                            rule.id,
                            path_rel,
                            node.lineno,
                            "прямое создание PatchWriter",
                        )
                    )
                for keyword in node.keywords:
                    if keyword.arg != "confirmed":
                        continue
                    if (
                        isinstance(keyword.value, ast.Constant)
                        and keyword.value.value is True
                    ):
                        violations.append(
                            Violation(
                                rule.id,
                                path_rel,
                                node.lineno,
                                "confirmed=True вручную",
                            )
                        )
    return violations


def check_preview_token(rule: Rule, root: Path = ROOT) -> List[Violation]:
    path = root / rule.params["path"]
    function_name = rule.params["function"]
    required = tuple(rule.params.get("required", ()))
    tree = parse(path)
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        if node.name != function_name:
            continue
        has_token = False
        has_stale = False
        has_raise = False
        for sub in ast.walk(node):
            if isinstance(sub, ast.Attribute) and sub.attr == "revision_token":
                has_token = True
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                if sub.func.id == "getattr" and len(sub.args) >= 2:
                    arg = sub.args[1]
                    if (
                        isinstance(arg, ast.Constant)
                        and arg.value == "revision_token"
                    ):
                        has_token = True
            if isinstance(sub, ast.Name) and sub.id == "PreviewStaleError":
                has_stale = True
            if isinstance(sub, ast.Raise):
                has_raise = True
        missing = []
        if "revision_token" in required and not has_token:
            missing.append("revision_token")
        if "PreviewStaleError" in required and not (has_stale and has_raise):
            missing.append("PreviewStaleError")
        if missing:
            return [
                Violation(
                    rule.id,
                    rel(path, root),
                    node.lineno,
                    "%s не проверяет %s" % (function_name, ", ".join(missing)),
                )
            ]
        return []
    return [
        Violation(
            rule.id,
            rel(path, root),
            1,
            "не найдена функция %s" % function_name,
        )
    ]


# ---------------------------------------------------------------------------
# Снимок VFS


def check_search_snapshot(rule: Rule, root: Path = ROOT) -> List[Violation]:
    core_path = root / rule.params["core"]
    wrapper_path = root / rule.params["wrapper"]
    ui_path = root / rule.params["ui"]
    violations: List[Violation] = []

    def function(tree, name):
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return node
        return None

    core_tree = parse(core_path)
    result_class = None
    for node in ast.walk(core_tree):
        if isinstance(node, ast.ClassDef) and node.name == "TextSearchResult":
            result_class = node
            break
    if result_class is None:
        violations.append(
            Violation(rule.id, rel(core_path, root), 1, "нет TextSearchResult")
        )
    else:
        fields = {
            node.target.id
            for node in result_class.body
            if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
        }
        for field in ("snapshot_id", "overlay_revision"):
            if field not in fields:
                violations.append(
                    Violation(
                        rule.id,
                        rel(core_path, root),
                        result_class.lineno,
                        "TextSearchResult без %s" % field,
                    )
                )
    search_fn = function(core_tree, "search_text_files")
    if search_fn is None:
        violations.append(
            Violation(
                rule.id,
                rel(core_path, root),
                1,
                "нет search_text_files",
            )
        )
    else:
        args = {arg.arg for arg in search_fn.args.args + search_fn.args.kwonlyargs}
        for field in ("snapshot_id", "overlay_revision"):
            if field not in args:
                violations.append(
                    Violation(
                        rule.id,
                        rel(core_path, root),
                        search_fn.lineno,
                        "search_text_files без %s" % field,
                    )
                )

    wrapper_tree = parse(wrapper_path)
    wrapper_fn = function(wrapper_tree, "search_text")
    if wrapper_fn is None:
        violations.append(
            Violation(rule.id, rel(wrapper_path, root), 1, "нет search_text")
        )
    else:
        calls = [
            node
            for node in ast.walk(wrapper_fn)
            if isinstance(node, ast.Call)
            and call_name(node.func) == "search_text_files"
        ]
        if not calls:
            violations.append(
                Violation(
                    rule.id,
                    rel(wrapper_path, root),
                    wrapper_fn.lineno,
                    "search_text не вызывает search_text_files",
                )
            )
        else:
            keywords = {keyword.arg for keyword in calls[0].keywords}
            for field in ("snapshot_id", "overlay_revision"):
                if field not in keywords:
                    violations.append(
                        Violation(
                            rule.id,
                            rel(wrapper_path, root),
                            calls[0].lineno,
                            "search_text не передаёт %s" % field,
                        )
                    )

    ui_tree = parse(ui_path)
    ui_calls = [
        node
        for node in ast.walk(ui_tree)
        if isinstance(node, ast.Call) and call_name(node.func) == "search_text"
    ]
    if not ui_calls:
        violations.append(
            Violation(
                rule.id,
                rel(ui_path, root),
                1,
                "UI не вызывает search_text",
            )
        )
    else:
        keywords = {keyword.arg for keyword in ui_calls[0].keywords}
        for field in ("snapshot_id", "overlay_revision"):
            if field not in keywords:
                violations.append(
                    Violation(
                        rule.id,
                        rel(ui_path, root),
                        ui_calls[0].lineno,
                        "UI не передаёт %s" % field,
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Модули


def check_module_domain(rule: Rule, root: Path = ROOT) -> List[Violation]:
    scope = rule.params["scope"]
    names = set(rule.params.get("functions", ()))
    violations: List[Violation] = []
    for path in iter_py(root / scope):
        path_rel = rel(path, root)
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.FunctionDef) and node.name in names:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "доменное правило проекта в модуле: %s" % node.name,
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Документация


def _iter_doc_tokens(text: str) -> Iterator[str]:
    for match in re.finditer(r"`([^`\n]+)`", text):
        yield match.group(1).strip()
    for match in re.finditer(r"\]\(([^)\n]+)\)", text):
        yield match.group(1).strip()


def check_doc_paths(rule: Rule, root: Path = ROOT) -> List[Violation]:
    files = rule.params.get("files", ())
    prefixes = ("docs/", "archive/", "baseline/", "src/", "tests/", "tools/")
    violations: List[Violation] = []
    for name in files:
        path = root / name
        if not path.is_file():
            violations.append(
                Violation(rule.id, name, 1, "нет файла документации")
            )
            continue
        text = path.read_text(encoding="utf-8")
        for token in _iter_doc_tokens(text):
            if token.startswith(("http://", "https://", "#")):
                continue
            if any(char in token for char in ("*", "<", ">", "|", "...")):
                continue
            candidate = unquote(token)
            if candidate.startswith("./"):
                candidate = candidate[2:]
            if candidate.startswith("/"):
                candidate = candidate[1:]
            if not candidate.startswith(prefixes) and candidate not in (
                "AGENTS.md",
            ):
                continue
            # ``tools/arch.py check`` — команда, а не путь. Пути с
            # пробелами (например, документы с русскими названиями)
            # проверяем по расширению.
            if (
                " " in candidate
                and not re.search(r"\.(md|json|py|txt|pdf)$", candidate)
                and not candidate.endswith("/")
            ):
                continue
            target = root / candidate
            if not target.exists():
                violations.append(
                    Violation(
                        rule.id,
                        name,
                        1,
                        "ссылка на несуществующий путь: %s" % candidate,
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Реестр проверок


CHECKS: Dict[str, Callable[[Rule, Path], List[Violation]]] = {
    "imports_forbidden": check_imports_forbidden,
    "ui_platform_imports": check_ui_platform_imports,
    "modules_imports": check_modules_imports,
    "modules_package_isolation": check_modules_package_isolation,
    "api_fallback": check_api_fallback,
    "callable_fallback": check_callable_fallback,
    "preview_dto": check_preview_dto,
    "ui_line_changes": check_ui_line_changes,
    "task_metadata": check_task_metadata,
    "dependency_provider": check_dependency_provider,
    "window_registry": check_window_registry,
    "patch_construction": check_patch_construction,
    "commit_bypass": check_commit_bypass,
    "preview_token": check_preview_token,
    "search_snapshot": check_search_snapshot,
    "module_domain": check_module_domain,
    "doc_paths": check_doc_paths,
}


def load_rules(path: Path = RULES_PATH) -> Tuple[Rule, ...]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rules = []
    for item in data.get("rules", ()):
        rules.append(
            Rule(
                id=str(item["id"]),
                severity=str(item.get("severity", "blocker")),
                statement=str(item.get("statement", "")),
                layers=tuple(item.get("layers", ())),
                check=str(item["check"]),
                params=dict(item.get("params", {})),
                doc=str(item.get("doc", "")),
            )
        )
    return tuple(rules)


def check_rule(rule: Rule, root: Path = ROOT) -> List[Violation]:
    checker = CHECKS.get(rule.check)
    if checker is None:
        raise KeyError("неизвестная проверка правила %s: %s" % (rule.id, rule.check))
    return list(checker(rule, root))


def count_by_file(violations: Iterable[Violation]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for violation in violations:
        counts[violation.path] = counts.get(violation.path, 0) + 1
    return dict(sorted(counts.items()))


def load_baseline(path: Path = BASELINE_PATH) -> Dict[str, Dict[str, int]]:
    if not Path(path).is_file():
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {
        str(rule_id): {
            str(file_path): int(count)
            for file_path, count in counts.items()
        }
        for rule_id, counts in data.get("counts", {}).items()
    }


def format_counts_diff(
    rule: Rule,
    actual: Dict[str, int],
    expected: Dict[str, int],
) -> str:
    lines = ["%s %s" % (rule.id, rule.statement)]
    files = sorted(set(actual) | set(expected))
    for file_path in files:
        before = expected.get(file_path, 0)
        after = actual.get(file_path, 0)
        if before == after:
            continue
        marker = "NEW" if before == 0 else "CHANGED"
        lines.append(
            "  %s %s: baseline %d -> сейчас %d"
            % (marker, file_path, before, after)
        )
    return "\n".join(lines)


def baseline_increases(
    before: Dict[str, Dict[str, int]],
    after: Dict[str, Dict[str, int]],
) -> List[str]:
    """Файлы, где baseline вырос. Ratchet разрешает только снижение."""
    changes = []
    for rule_id in sorted(set(before) | set(after)):
        old_files = before.get(rule_id, {})
        new_files = after.get(rule_id, {})
        for file_path in sorted(set(old_files) | set(new_files)):
            old_count = int(old_files.get(file_path, 0))
            new_count = int(new_files.get(file_path, 0))
            if new_count > old_count:
                changes.append(
                    "%s %s: %d -> %d"
                    % (rule_id, file_path, old_count, new_count)
                )
    return changes


def write_baseline(
    path: Path = BASELINE_PATH,
    allow_increase: bool = False,
) -> None:
    rules = load_rules()
    counts = {}
    for rule in rules:
        by_file = count_by_file(check_rule(rule))
        if by_file:
            counts[rule.id] = by_file
    before = load_baseline(path)
    if before and not allow_increase:
        increases = baseline_increases(before, counts)
        if increases:
            raise ValueError(
                "Baseline не может расти. Новые нарушения:\n  "
                + "\n  ".join(increases)
                + "\nИсправьте код. Для осознанного исключения оператор "
                "должен явно передать --allow-increase."
            )
    payload = {
        "version": 1,
        "description": (
            "Legacy-долг архитектурных правил. Ratchet: число нарушений "
            "может только уменьшаться. Обновляйте baseline только вместе "
            "с осознанным исправлением legacy, не для обхода проверки."
        ),
        "counts": counts,
    }
    Path(path).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


__all__ = [
    "BASELINE_PATH",
    "CHECKS",
    "ROOT",
    "RULES_PATH",
    "Rule",
    "SRC",
    "Violation",
    "baseline_increases",
    "check_rule",
    "count_by_file",
    "format_counts_diff",
    "iter_py",
    "load_baseline",
    "load_rules",
    "write_baseline",
]

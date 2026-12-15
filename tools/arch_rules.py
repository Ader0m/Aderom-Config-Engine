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


def _property_heavy_markers(node: ast.AST) -> List[Tuple[int, str]]:
    markers: List[Tuple[int, str]] = []
    heavy_calls = {
        "open",
        "read_text",
        "read_bytes",
        "read_xml_text",
        "read_text_safe",
        "rglob",
        "glob",
        "iterdir",
        "sha1",
        "sha256",
        "md5",
        "blake2b",
        "blake2s",
        "sleep",
        "wait",
    }
    heavy_attrs = {
        "source_files",
        "resolved_edits",
        "asset_files",
        "new_files",
        "new_assets",
        "line_sources",
        "drafts",
        "resolved_drafts",
        "assets",
    }
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            name = call_name(sub.func)
            if name in heavy_calls or name.startswith("_compute_"):
                markers.append((sub.lineno, "вызов %s" % name))
                continue
            root_name = attribute_chain_root(sub.func)
            if root_name == "hashlib":
                markers.append((sub.lineno, "вызов hashlib"))
        if isinstance(sub, (ast.For, ast.AsyncFor, ast.comprehension)):
            iterable = ast.unparse(sub.iter)
            for attr in heavy_attrs:
                if attr in iterable:
                    markers.append(
                        (sub.lineno, "цикл по %s" % iterable)
                    )
                    break
    return markers


def check_property_heavy(rule: Rule, root: Path = ROOT) -> List[Violation]:
    """Property не должен быть тяжёлым: только O(1)-чтение состояния.

    Полный SHA1/чтение файлов/обход черновиков и line_sources в property
    означают тяжёлую работу в UI-потоке (ADR-61, PERF-001).
    """
    scopes = rule.params.get("scopes", ("src/sdk", "src/app"))
    allowlist = set(rule.params.get("allowlist", ()))
    violations: List[Violation] = []
    for scope in scopes:
        for path in iter_py(root / scope):
            path_rel = rel(path, root)
            for node in ast.walk(parse(path)):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if ("%s:%s" % (path_rel, node.name)) in allowlist:
                    continue
                decorators = {
                    ast.unparse(item) for item in node.decorator_list
                }
                is_property = any(
                    item in ("property", "cached_property")
                    or item.endswith(".property")
                    or item.endswith(".cached_property")
                    for item in decorators
                )
                if not is_property:
                    continue
                for line, message in _property_heavy_markers(node):
                    violations.append(
                        Violation(
                            rule.id,
                            path_rel,
                            line,
                            "%s: %s" % (node.name, message),
                        )
                    )
    return violations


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
# Обходные пути: I/O, инфраструктура, пути, канонические входы


def _scope_files(root: Path, scopes: Sequence[str]) -> Iterator[Tuple[Path, str]]:
    for scope in scopes:
        for path in iter_py(root / scope):
            yield path, rel(path, root)


def _literal_write_mode(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and any(char in node.value for char in "wax+")
    )


def check_raw_io(rule: Rule, root: Path = ROOT) -> List[Violation]:
    """Прямая запись в файлы в обход канонических сервисов."""
    scopes = rule.params.get("scopes", ())
    allowlist = set(rule.params.get("allowlist", ()))
    methods = set(rule.params.get("methods", ("write_text", "write_bytes")))
    chains = set(rule.params.get(
        "chains",
        (
            "os.replace",
            "os.remove",
            "os.rename",
            "shutil.copy2",
            "shutil.copytree",
            "shutil.rmtree",
            "shutil.move",
            "json.dump",
        ),
    ))
    violations: List[Violation] = []
    for path, path_rel in _scope_files(root, scopes):
        if path_rel in allowlist:
            continue
        tree = parse(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            chain = ast.unparse(func)
            message = ""
            if isinstance(func, ast.Attribute) and func.attr in methods:
                message = "прямая запись файла: %s" % chain
            elif chain in chains:
                message = "прямое изменение файловой системы: %s" % chain
            else:
                name = call_name(func)
                if name == "open":
                    modes = []
                    if isinstance(func, ast.Name):
                        if len(node.args) >= 2:
                            modes.append(node.args[1])
                    else:
                        modes.extend(list(node.args)[:2])
                    for keyword in node.keywords:
                        if keyword.arg == "mode":
                            modes.append(keyword.value)
                    if any(_literal_write_mode(mode) for mode in modes):
                        message = "открытие файла на запись: %s" % chain
            if message:
                violations.append(
                    Violation(rule.id, path_rel, node.lineno, message)
                )
    return violations


def _target_names(target: ast.AST) -> List[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, ast.Attribute):
        return [target.attr]
    if isinstance(target, (ast.Tuple, ast.List)):
        names = []
        for item in target.elts:
            names.extend(_target_names(item))
        return names
    return []


def check_local_infra(rule: Rule, root: Path = ROOT) -> List[Violation]:
    """Локальные кэши, single-flight-словари и очереди вне CacheService."""
    scopes = rule.params.get("scopes", ())
    allowlist = set(rule.params.get("allowlist", ()))
    names = set(rule.params.get("names", ()))
    decorators = set(rule.params.get(
        "decorators",
        ("lru_cache", "functools.lru_cache", "cache", "functools.cache"),
    ))
    violations: List[Violation] = []
    for path, path_rel in _scope_files(root, scopes):
        if path_rel in allowlist:
            continue
        tree = parse(path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = (
                    node.targets
                    if isinstance(node, ast.Assign)
                    else [node.target]
                )
                for target in targets:
                    for name in _target_names(target):
                        if name in names:
                            violations.append(
                                Violation(
                                    rule.id,
                                    path_rel,
                                    node.lineno,
                                    "локальный кэш/очередь/single-flight: %s"
                                    % name,
                                )
                            )
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for decorator in node.decorator_list:
                    target = (
                        decorator.func
                        if isinstance(decorator, ast.Call)
                        else decorator
                    )
                    name = ast.unparse(target)
                    if name in decorators:
                        violations.append(
                            Violation(
                                rule.id,
                                path_rel,
                                node.lineno,
                                "локальный lru-кэш вне CacheService: %s"
                                % name,
                            )
                        )
    return violations


def check_task_runtime(rule: Rule, root: Path = ROOT) -> List[Violation]:
    """Нельзя создавать свои потоки/процессы и блокировать UI сном."""
    scopes = rule.params.get("scopes", ())
    forbidden_calls = set(rule.params.get(
        "forbidden_calls",
        (
            "QThread",
            "ThreadPoolExecutor",
            "ProcessPoolExecutor",
            "processEvents",
            "sleep",
        ),
    ))
    violations: List[Violation] = []
    for path, path_rel in _scope_files(root, scopes):
        tree = parse(path)
        mp_aliases = set()
        mp_names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "multiprocessing":
                        mp_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module == "multiprocessing":
                    for alias in node.names:
                        if alias.name in ("Pool", "Process"):
                            mp_names.add(alias.asname or alias.name)
            elif isinstance(node, ast.ClassDef):
                bases = {
                    ast.unparse(base).split(".")[-1]
                    for base in node.bases
                }
                if bases & {"QThread"}:
                    violations.append(
                        Violation(
                            rule.id,
                            path_rel,
                            node.lineno,
                            "класс наследует QThread",
                        )
                    )
            elif isinstance(node, ast.Call):
                name = call_name(node.func)
                chain = ast.unparse(node.func)
                message = ""
                if name in mp_names:
                    message = "собственный процесс/пул: %s" % chain
                elif isinstance(node.func, ast.Attribute):
                    root_name = attribute_chain_root(node.func)
                    if (
                        root_name in mp_aliases
                        and node.func.attr in ("Pool", "Process")
                    ):
                        message = "собственный процесс/пул: %s" % chain
                    elif name in forbidden_calls and (
                        name not in ("sleep", "processEvents")
                        or chain.endswith("." + name)
                    ):
                        message = (
                            "запрещённый вызов вне TaskService: %s" % chain
                        )
                elif name in forbidden_calls:
                    message = "запрещённый вызов вне TaskService: %s" % chain
                if message:
                    violations.append(
                        Violation(rule.id, path_rel, node.lineno, message)
                    )
    return violations


def _is_pathish(expression: str) -> bool:
    return bool(re.search(
        r"\b(?:Path|path|paths|root_path|file_path|target_path|source_path|dir_path)\b",
        expression,
    ))


def _parents(tree: ast.AST) -> Dict[ast.AST, ast.AST]:
    result = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            result[child] = node
    return result


def check_path_identity(rule: Rule, root: Path = ROOT) -> List[Violation]:
    """Нельзя строить ключ идентичности пути вручную."""
    scopes = rule.params.get("scopes", ())
    allowlist = set(rule.params.get("allowlist", ()))
    forbidden_calls = set(rule.params.get(
        "forbidden_calls",
        ("os.path.normcase", "os.path.abspath", "os.path.normpath"),
    ))
    violations: List[Violation] = []
    for path, path_rel in _scope_files(root, scopes):
        if path_rel in allowlist:
            continue
        tree = parse(path)
        parents = _parents(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            chain = ast.unparse(node.func)
            if chain in forbidden_calls:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "нормализация пути вручную: %s" % chain,
                    )
                )
                continue
            if not (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "lower"
            ):
                continue
            expr = ast.unparse(node.func.value)
            if not _is_pathish(expr):
                continue
            parent = parents.get(node)
            in_identity_context = (
                isinstance(parent, ast.Subscript) and parent.slice is node
            ) or (
                isinstance(parent, ast.Dict) and node in parent.keys
            ) or (
                isinstance(parent, ast.keyword)
                and parent.arg == "operation_key"
                and parent.value is node
            )
            if in_identity_context:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "lower() как ключ идентичности пути: %s" % expr,
                    )
                )
    return violations


def check_ui_bypass(rule: Rule, root: Path = ROOT) -> List[Violation]:
    """UI/модули не вызывают прямые презентеры и writers в обход платформы."""
    scopes = rule.params.get("scopes", ())
    methods = set(rule.params.get("methods", ()))
    module_methods = set(rule.params.get("module_methods", ()))
    violations: List[Violation] = []
    for path, path_rel in _scope_files(root, scopes):
        forbidden = set(methods)
        if path_rel.startswith("src/modules/"):
            forbidden.update(module_methods)
        tree = parse(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in forbidden
            ):
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "обход канонического входа: .%s" % node.func.attr,
                    )
                )
    return violations


def check_canonical_entry(rule: Rule, root: Path = ROOT) -> List[Violation]:
    """Нельзя заводить вторые определения канонических входов и tab_id."""
    names = set(rule.params.get("names", ()))
    allowed_definitions = set(rule.params.get("allowed_definitions", ()))
    literal_prefixes = tuple(rule.params.get("literal_prefixes", ()))
    literal_scopes = tuple(rule.params.get("literal_scopes", ()))
    violations: List[Violation] = []
    for path in iter_py(root / "src"):
        path_rel = rel(path, root)
        tree = parse(path)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name not in names:
                continue
            if path_rel not in allowed_definitions:
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "второе определение канонического входа: %s"
                        % node.name,
                    )
                )
    for path, path_rel in _scope_files(root, literal_scopes):
        tree = parse(path)
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
            ):
                continue
            if any(node.value.startswith(prefix) for prefix in literal_prefixes):
                violations.append(
                    Violation(
                        rule.id,
                        path_rel,
                        node.lineno,
                        "локальная сборка tab_id: %r" % node.value,
                    )
                )
    return violations


def check_parser_bypass(rule: Rule, root: Path = ROOT) -> List[Violation]:
    """Нельзя заводить собственные LTX/DLTX-парсеры в app/ui/modules."""
    scopes = rule.params.get("scopes", ())
    allowlist = set(rule.params.get("allowlist", ()))
    forbidden_defs = set(rule.params.get("forbidden_defs", ()))
    forbidden_names = set(rule.params.get("forbidden_names", ()))
    violations: List[Violation] = []
    for path, path_rel in _scope_files(root, scopes):
        if path_rel in allowlist:
            continue
        tree = parse(path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in forbidden_defs:
                    violations.append(
                        Violation(
                            rule.id,
                            path_rel,
                            node.lineno,
                            "собственный парсер: %s" % node.name,
                        )
                    )
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = (
                    node.targets
                    if isinstance(node, ast.Assign)
                    else [node.target]
                )
                for target in targets:
                    for name in _target_names(target):
                        if name in forbidden_names:
                            violations.append(
                                Violation(
                                    rule.id,
                                    path_rel,
                                    node.lineno,
                                    "собственный regex-парсер: %s" % name,
                                )
                            )
    return violations


# ---------------------------------------------------------------------------
# Публичный API и версии


def _literal_string_constant(tree: ast.AST, name: str):
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    if (
                        isinstance(node.value, ast.Constant)
                        and isinstance(node.value.value, str)
                    ):
                        return node.value.value
    return None


def _literal_name_list(tree: ast.AST, name: str):
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    if isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
                        result = []
                        for item in node.value.elts:
                            if (
                                isinstance(item, ast.Constant)
                                and isinstance(item.value, str)
                            ):
                                result.append(item.value)
                        return sorted(result)
    return None


def _class_methods(tree: ast.AST, class_name: str):
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef) or node.name != class_name:
            continue
        methods = {}
        for item in node.body:
            if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if item.name.startswith("_"):
                continue
            methods[item.name] = ast.unparse(item.args)
        return methods
    return None


def check_public_api(rule: Rule, root: Path = ROOT) -> List[Violation]:
    """Публичный API и версии SDK модулей зафиксированы в реестре."""
    registry_rel = rule.params.get(
        "registry",
        "docs/architecture/public-api.json",
    )
    registry_path = root / registry_rel
    violations: List[Violation] = []
    if not registry_path.is_file():
        return [Violation(rule.id, registry_rel, 1, "нет реестра публичного API")]
    data = json.loads(registry_path.read_text(encoding="utf-8"))
    version_tree = parse(root / "src/sdk/kernel/version.py")
    version = _literal_string_constant(version_tree, "SDK_VERSION")
    if version != data.get("sdk_version"):
        violations.append(
            Violation(
                rule.id,
                "src/sdk/kernel/version.py",
                1,
                "SDK_VERSION %r не совпадает с реестром %r"
                % (version, data.get("sdk_version")),
            )
        )
    for rel_path, key in (
        ("src/sdk/__init__.py", "sdk_all"),
        ("src/core/__init__.py", "core_all"),
    ):
        actual = _literal_name_list(parse(root / rel_path), "__all__")
        expected = sorted(data.get(key, ()))
        if actual != expected:
            violations.append(
                Violation(
                    rule.id,
                    rel_path,
                    1,
                    "%s изменился без обновления реестра" % key,
                )
            )
    for target, expected_methods in data.get("classes", {}).items():
        rel_path, _, class_name = target.partition(":")
        tree = parse(root / rel_path)
        actual_methods = _class_methods(tree, class_name)
        if actual_methods is None:
            violations.append(
                Violation(rule.id, rel_path, 1, "нет класса %s" % class_name)
            )
            continue
        if actual_methods != expected_methods:
            extra = sorted(set(actual_methods) - set(expected_methods))
            missing = sorted(set(expected_methods) - set(actual_methods))
            changed = sorted(
                name
                for name in set(actual_methods) & set(expected_methods)
                if actual_methods[name] != expected_methods[name]
            )
            detail = []
            if extra:
                detail.append("новые: " + ", ".join(extra))
            if missing:
                detail.append("удалены: " + ", ".join(missing))
            if changed:
                detail.append("изменены сигнатуры: " + ", ".join(changed))
            violations.append(
                Violation(
                    rule.id,
                    rel_path,
                    1,
                    "публичный контракт %s изменился (%s) без реестра"
                    % (class_name, "; ".join(detail)),
                )
            )
    removed_names = set(data.get("removed_names", ()))
    if removed_names:
        for path in iter_py(root / "src"):
            path_rel = rel(path, root)
            tree = parse(path)
            for node in ast.walk(tree):
                name = None
                if isinstance(
                    node,
                    (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
                ):
                    name = node.name
                elif isinstance(node, ast.Name):
                    name = node.id
                if name in removed_names:
                    violations.append(
                        Violation(
                            rule.id,
                            path_rel,
                            getattr(node, "lineno", 1),
                            "воскрешение удалённого публичного имени: %s"
                            % name,
                        )
                    )
    expected_sdk_min = data.get("sdk_version")
    for module_dir in sorted((root / "src/modules").iterdir()):
        if not module_dir.is_dir() or not (module_dir / "module.json").is_file():
            continue
        manifest_rel = rel(module_dir / "module.json", root)
        try:
            manifest = json.loads(
                (module_dir / "module.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            continue
        sdk_min = str((manifest.get("sdk") or {}).get("min", ""))
        if expected_sdk_min and sdk_min != expected_sdk_min:
            violations.append(
                Violation(
                    rule.id,
                    manifest_rel,
                    1,
                    "sdk.min %r не совпадает с текущим SDK %r"
                    % (sdk_min, expected_sdk_min),
                )
            )
        readme = module_dir / "README.md"
        if readme.is_file():
            match = re.search(
                r"`sdk\.min`\s*:\s*`([^`]+)`",
                readme.read_text(encoding="utf-8"),
            )
            if match and match.group(1) != sdk_min:
                violations.append(
                    Violation(
                        rule.id,
                        rel(readme, root),
                        1,
                        "README указывает sdk.min %r, манифест — %r"
                        % (match.group(1), sdk_min),
                    )
                )
    return violations


# ---------------------------------------------------------------------------
# Контракт модулей


def _module_context_fields(root: Path) -> set:
    path = root / "src/sdk/kernel/context.py"
    if not path.is_file():
        return set()
    tree = parse(path)
    fields = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef) or node.name != "ModuleContext":
            continue
        for item in ast.walk(node):
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not item.name.startswith("_"):
                    fields.add(item.name)
            elif isinstance(item, ast.Assign):
                for target in item.targets:
                    if (
                        isinstance(target, ast.Attribute)
                        and ast.unparse(target.value) == "self"
                    ):
                        fields.add(target.attr)
            elif isinstance(item, ast.AnnAssign):
                if (
                    isinstance(item.target, ast.Attribute)
                    and ast.unparse(item.target.value) == "self"
                ):
                    fields.add(item.target.attr)
    return fields


def check_module_contract(rule: Rule, root: Path = ROOT) -> List[Violation]:
    """Манифесты, отсутствие class-manifest и известные поля ctx."""
    violations: List[Violation] = []
    modules_root = root / "src/modules"
    ctx_fields = _module_context_fields(root)
    if not modules_root.is_dir():
        return violations
    for module_dir in sorted(modules_root.iterdir()):
        if not module_dir.is_dir() or module_dir.name.startswith("__"):
            continue
        module_id = module_dir.name
        manifest_path = module_dir / "module.json"
        manifest_rel = rel(manifest_path, root)
        if not manifest_path.is_file():
            violations.append(
                Violation(rule.id, manifest_rel, 1, "нет module.json")
            )
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            violations.append(
                Violation(
                    rule.id,
                    manifest_rel,
                    1,
                    "некорректный module.json: %s" % exc,
                )
            )
            continue
        required = (
            "id",
            "name",
            "version",
            "entrypoint",
            "sdk",
            "trust",
            "enabled_by_default",
        )
        for field in required:
            if field not in manifest:
                violations.append(
                    Violation(rule.id, manifest_rel, 1, "нет поля %s" % field)
                )
        if manifest.get("manifest_version") != 1:
            violations.append(
                Violation(
                    rule.id,
                    manifest_rel,
                    1,
                    "manifest_version должен быть 1",
                )
            )
        if manifest.get("id") != module_id:
            violations.append(
                Violation(
                    rule.id,
                    manifest_rel,
                    1,
                    "id не совпадает с каталогом",
                )
            )
        entrypoint = str(manifest.get("entrypoint", ""))
        if entrypoint == "module:MODULE" and not (
            module_dir / "module.py"
        ).is_file():
            violations.append(
                Violation(
                    rule.id,
                    manifest_rel,
                    1,
                    "нет module.py для entrypoint",
                )
            )
        if not isinstance(manifest.get("enabled_by_default"), bool):
            violations.append(
                Violation(
                    rule.id,
                    manifest_rel,
                    1,
                    "enabled_by_default должен быть bool",
                )
            )
        sdk = manifest.get("sdk")
        if not isinstance(sdk, dict) or not sdk.get("min"):
            violations.append(
                Violation(rule.id, manifest_rel, 1, "не задан sdk.min")
            )
        for item in manifest.get("requires", ()) or ():
            if not isinstance(item, dict) or not item.get("id"):
                violations.append(
                    Violation(
                        rule.id,
                        manifest_rel,
                        1,
                        "requires должен быть объектом с id",
                    )
                )
        for field in ("needs", "optional_needs"):
            for item in manifest.get(field, ()) or ():
                if not isinstance(item, dict) or not item.get("name"):
                    violations.append(
                        Violation(
                            rule.id,
                            manifest_rel,
                            1,
                            "%s должен быть объектом с name" % field,
                        )
                    )
        for item in manifest.get("provides", ()) or ():
            if (
                not isinstance(item, dict)
                or not item.get("name")
                or not item.get("version")
            ):
                violations.append(
                    Violation(
                        rule.id,
                        manifest_rel,
                        1,
                        "provides должен быть объектом с name/version",
                    )
                )
        for path in iter_py(module_dir):
            path_rel = rel(path, root)
            tree = parse(path)
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    for item in node.body:
                        if isinstance(item, ast.Assign):
                            for target in item.targets:
                                if (
                                    isinstance(target, ast.Name)
                                    and target.id == "manifest"
                                ):
                                    violations.append(
                                        Violation(
                                            rule.id,
                                            path_rel,
                                            item.lineno,
                                            "class-manifest запрещён",
                                        )
                                    )
                if isinstance(node, ast.Attribute):
                    receiver = ast.unparse(node.value)
                    if (
                        receiver in ("ctx", "self.ctx")
                        and ctx_fields
                        and node.attr not in ctx_fields
                    ):
                        violations.append(
                            Violation(
                                rule.id,
                                path_rel,
                                node.lineno,
                                "неизвестное поле ctx.%s" % node.attr,
                            )
                        )
                if isinstance(node, ast.Call):
                    chain = ast.unparse(node.func)
                    if chain.endswith(".commands.register") or chain == "commands.register":
                        if (
                            node.args
                            and isinstance(node.args[0], ast.Constant)
                            and isinstance(node.args[0].value, str)
                            and not node.args[0].value.startswith(module_id + ".")
                        ):
                            violations.append(
                                Violation(
                                    rule.id,
                                    path_rel,
                                    node.lineno,
                                    "команда вне namespace %s: %s"
                                    % (module_id, node.args[0].value),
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
    "property_heavy": check_property_heavy,
    "module_domain": check_module_domain,
    "doc_paths": check_doc_paths,
    "raw_io": check_raw_io,
    "local_infra": check_local_infra,
    "task_runtime": check_task_runtime,
    "path_identity": check_path_identity,
    "ui_bypass": check_ui_bypass,
    "canonical_entry": check_canonical_entry,
    "parser_bypass": check_parser_bypass,
    "public_api": check_public_api,
    "module_contract": check_module_contract,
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


def load_layer_matrix(path: Path = RULES_PATH) -> Dict[str, Dict[str, str]]:
    """Матрица импортов для ``tools.arch plan`` из того же реестра."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    raw = data.get("layer_matrix", {})
    return {
        str(layer): {
            "allowed": str(item.get("allowed", "")),
            "forbidden": str(item.get("forbidden", "")),
        }
        for layer, item in raw.items()
    }


def validate_registry(
    rules: Sequence[Rule],
    root: Path = ROOT,
    baseline_path: Path = BASELINE_PATH,
) -> List[str]:
    """Мета-проверка реестра правил: ID, checker, документ, AGENTS."""
    errors: List[str] = []
    ids = [rule.id for rule in rules]
    if len(ids) != len(set(ids)):
        errors.append("дублируются ID правил: %s" % ", ".join(
            sorted(rule_id for rule_id in set(ids) if ids.count(rule_id) > 1)
        ))
    agents_path = root / "AGENTS.md"
    agents_text = (
        agents_path.read_text(encoding="utf-8")
        if agents_path.is_file()
        else ""
    )
    for rule in rules:
        if rule.check not in CHECKS:
            errors.append(
                "%s: неизвестная проверка %s" % (rule.id, rule.check)
            )
        if not rule.doc:
            errors.append("%s: не указан документ правила" % rule.id)
        else:
            doc_path = rule.doc.split("#", 1)[0]
            if not (root / doc_path).is_file():
                errors.append(
                    "%s: документ правила не найден: %s"
                    % (rule.id, doc_path)
                )
        if rule.severity == "blocker" and rule.id not in agents_text:
            errors.append(
                "%s: blocker-правило не упомянуто в AGENTS.md"
                % rule.id
            )
    used_checks = {rule.check for rule in rules}
    unused_checks = sorted(set(CHECKS) - used_checks)
    if unused_checks:
        errors.append(
            "проверки без правила в rules.json: %s"
            % ", ".join(unused_checks)
        )
    if baseline_path.is_file():
        baseline = load_baseline(baseline_path)
        unknown = sorted(set(baseline) - set(ids))
        if unknown:
            errors.append(
                "baseline содержит неизвестные правила: %s"
                % ", ".join(unknown)
            )
    return errors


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
    "load_layer_matrix",
    "load_rules",
    "validate_registry",
    "write_baseline",
]

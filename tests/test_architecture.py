# -*- coding: utf-8 -*-
"""Проверка границ слоёв по импортам.

Правила матрицы импортов — docs/Целевая архитектура приложения.md, §2.3.
Текущие legacy-исключения зафиксированы в tests/architecture_allowlist.py
и разделе «Legacy» docs/README.md. Новые исключения добавляет только
оператор.
"""

import ast
import re
import tempfile
import threading
import unittest
import warnings
from pathlib import Path

from tests.architecture_allowlist import (
    APP_SDK_IMPORT_ALLOWLIST,
    CORE_PUBLIC_NAMES,
    MODULES_PACKAGE_IMPORTERS,
    QT_WIDGETS_COMPOSITION_ROOTS,
    SDK_PUBLIC_NAMES,
    UI_CORE_IMPORT_ALLOWLIST,
)
from tests.support import SRC

ROOT = Path(SRC)

KNOWN_FILES = {
    "app": ROOT / "app" / "projects" / "service.py",
    "core": ROOT / "core" / "composition.py",
    "ui": ROOT / "ui" / "module_loader.py",
    "sdk": ROOT / "sdk" / "kernel" / "context.py",
    "modules": ROOT / "modules" / "base" / "section_graph.py",
}


def _parse(path):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        return ast.parse(path.read_text(encoding="utf-8-sig"))


def _package_parts(path, root=ROOT):
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    else:
        parts = parts[:-1]
    return parts


def _resolve_relative(package_parts, level, module):
    """Возвращает абсолютные части модуля для ``from ..x import y``."""
    if level <= 0:
        return list((module or "").split(".")) if module else []

    keep = len(package_parts) - (level - 1)
    if keep < 0:
        keep = 0
    parts = list(package_parts[:keep])
    if module:
        parts.extend(module.split("."))
    return parts


def _import_names(path, root=ROOT):
    """Возвращает полные имена всех импортов, включая относительные."""
    tree = _parse(path)
    package_parts = _package_parts(path, root)
    names = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)

        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = _resolve_relative(
                    package_parts,
                    node.level,
                    node.module,
                )
                if base:
                    names.add(".".join(base))
                # ``from . import core`` импортирует подмодули пакета,
                # а не обязательно внешний core. Проверяем оба варианта.
                if node.module is None:
                    for alias in node.names:
                        names.add(".".join(base + [alias.name]))
                else:
                    for alias in node.names:
                        names.add(".".join(base + [alias.name]))
            elif node.module:
                names.add(node.module)
                for alias in node.names:
                    names.add(node.module + "." + alias.name)

        elif isinstance(node, ast.Call):
            func = node.func
            is_dunder_import = (
                isinstance(func, ast.Name) and func.id == "__import__"
            )
            is_import_module = (
                isinstance(func, ast.Attribute)
                and func.attr == "import_module"
            )
            if not (is_dunder_import or is_import_module):
                continue
            if not node.args:
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                names.add(arg.value)

    return {name for name in names if name}


def _imports(path, root=ROOT):
    """Возвращает корневые имена всех импортов, включая относительные."""
    return {
        name.split(".")[0]
        for name in _import_names(path, root)
    }


def _module_targets(path, root=ROOT):
    """Возвращает только целевые модули импорта, без импортируемых имён."""
    tree = _parse(path)
    package_parts = _package_parts(path, root)
    targets = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.add(alias.name)

        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = _resolve_relative(
                    package_parts,
                    node.level,
                    node.module,
                )
                if base:
                    targets.add(".".join(base))
            elif node.module:
                targets.add(node.module)

        elif isinstance(node, ast.Call):
            func = node.func
            is_dunder_import = (
                isinstance(func, ast.Name) and func.id == "__import__"
            )
            is_import_module = (
                isinstance(func, ast.Attribute)
                and func.attr == "import_module"
            )
            if not (is_dunder_import or is_import_module):
                continue
            if not node.args:
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                targets.add(arg.value)

    return targets


def _files(package):
    package_root = ROOT / package
    if not package_root.is_dir():
        return []
    return [
        path
        for path in package_root.rglob("*.py")
        if "__pycache__" not in path.parts
    ]


def _all_src_files():
    return [
        path
        for path in ROOT.rglob("*.py")
        if "__pycache__" not in path.parts
    ]


def _rel(path):
    return path.relative_to(ROOT).as_posix()


def _call_name(func):
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


class ThemeHardColorTest(unittest.TestCase):
    THEME = ROOT / "ui" / "platform" / "theme.py"
    _HEX = re.compile(r"#[0-9A-Fa-f]{3,8}\b")
    _PALETTE_ROLE = re.compile(
        r"palette\((?:mid|window|bright-text|text|base|alternate-base)\)"
    )

    def test_theme_module_lives_in_platform(self):
        self.assertTrue(self.THEME.is_file())
        self.assertFalse((ROOT / "ui" / "theme.py").exists())
    _NAMED = (
        "white|black|red|green|blue|gray|grey|yellow|cyan|magenta"
    )
    _NAMED_CSS = re.compile(
        r"(?:color|background(?:-color)?)\s*:\s*(?:%s)\b" % _NAMED,
        re.IGNORECASE,
    )
    _QCOLOR_NAMED = re.compile(
        r"QColor\s*\(\s*['\"](?:%s)['\"]" % _NAMED,
        re.IGNORECASE,
    )
    _QT_NAMED = re.compile(r"Qt\.(?:%s)\b" % _NAMED, re.IGNORECASE)
    _RGB = re.compile(r"\brgba?\s*\(", re.IGNORECASE)

    def _matches(self, line):
        return bool(
            self._HEX.search(line)
            or self._NAMED_CSS.search(line)
            or self._QCOLOR_NAMED.search(line)
            or self._QT_NAMED.search(line)
            or self._RGB.search(line)
        )

    def test_recognizes_named_and_short_colors(self):
        for sample in (
            "color: white;",
            "background-color: black;",
            'QColor("red")',
            "Qt.blue",
            "#FFF",
            "#FFFFFFFF",
            "rgba(1, 2, 3, 0.5)",
        ):
            with self.subTest(sample=sample):
                self.assertTrue(self._matches(sample))
        self.assertFalse(self._matches("color: palette(mid);"))
        self.assertFalse(self._matches("background: transparent;"))

    def test_ui_and_modules_have_no_hard_colors(self):
        roots = (ROOT / "ui", ROOT / "modules")
        offenders = []
        for root in roots:
            for path in root.rglob("*.py"):
                if path == self.THEME:
                    continue
                for number, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(),
                    start=1,
                ):
                    if self._matches(line):
                        offenders.append(
                            "%s:%d: %s"
                            % (
                                path.relative_to(ROOT),
                                number,
                                line.strip(),
                            )
                        )
        self.assertEqual(
            offenders,
            [],
            "Жёсткие цвета вне ui/platform/theme.py:\n" + "\n".join(offenders),
        )

    def test_palette_qss_roles_are_not_used_as_theme_source(self):
        roots = (ROOT / "ui", ROOT / "modules")
        offenders = []
        for root in roots:
            for path in root.rglob("*.py"):
                if path == self.THEME:
                    continue
                for number, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(),
                    start=1,
                ):
                    if self._PALETTE_ROLE.search(line):
                        offenders.append(
                            "%s:%d: %s"
                            % (
                                path.relative_to(ROOT),
                                number,
                                line.strip(),
                            )
                        )
        self.assertEqual(
            offenders,
            [],
            "QSS-роли palette(...) вне ui/platform/theme.py:\n"
            + "\n".join(offenders),
        )


class ArchitectureBoundaryTest(unittest.TestCase):
    def test_packages_are_discovered(self):
        for package, known in KNOWN_FILES.items():
            with self.subTest(package=package):
                files = _files(package)
                self.assertTrue(files, "не найдены .py файлы в %s" % package)
                self.assertIn(known, files, "не найден ожидаемый файл %s" % known)

    def test_composition_root_does_not_wire_item_service_into_platform(self):
        tree = _parse(ROOT / "main.py")
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "PlatformApi"
        ]
        self.assertTrue(calls, "PlatformApi не создаётся в main.py")
        keywords = {keyword.arg for keyword in calls[0].keywords}
        self.assertNotIn("items", keywords)
        self.assertIn("snapshot_service", keywords)
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("ItemFeatureService", source)
        self.assertNotIn("app.features.items", source)

    def test_modules_do_not_import_core_app_platform_or_ui(self):
        for path in _files("modules"):
            roots = _imports(path)
            for forbidden in ("core", "app", "platform", "ui", "runtime_guard"):
                self.assertNotIn(forbidden, roots, str(path))

    def test_item_browser_imports_only_sdk_pyqt_stdlib_and_own_package(self):
        import sys

        allowed_stdlib = set(sys.stdlib_module_names)
        module_root = ROOT / "modules" / "item_browser"
        for path in sorted(module_root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            for target in _module_targets(path):
                root_name = target.split(".")[0]
                if root_name in ("sdk", "PyQt5"):
                    continue
                if root_name in allowed_stdlib:
                    continue
                if target == "modules.item_browser" or target.startswith(
                    "modules.item_browser."
                ):
                    continue
                self.fail(
                    "item_browser импортирует запрещённый модуль: %s -> %s"
                    % (_rel(path), target)
                )

    def test_item_browser_has_no_cache_signature_or_hash_helpers(self):
        forbidden = (
            "hashlib",
            "file_stamp",
            "file_subtree_signature",
            "project_overlay_signature",
            "ObjectCache",
            "register_backend",
            "CacheService",
            "sha1",
        )
        for path in sorted(
            (ROOT / "modules" / "item_browser").rglob("*.py")
        ):
            if "__pycache__" in path.parts:
                continue
            source = path.read_text(encoding="utf-8-sig")
            for token in forbidden:
                self.assertNotIn(
                    token,
                    source,
                    "%s: %s" % (_rel(path), token),
                )
            self.assertNotIn(".read_text(", source, _rel(path))
            self.assertNotIn(".read_bytes(", source, _rel(path))

    def test_item_browser_has_no_direct_filesystem_probes(self):
        forbidden_attrs = {
            "is_file",
            "is_dir",
            "is_symlink",
            "exists",
            "open",
            "read_text",
            "read_bytes",
            "write_text",
            "write_bytes",
            "stat",
            "lstat",
            "iterdir",
            "glob",
            "rglob",
            "mkdir",
            "unlink",
            "rename",
            "touch",
            "resolve",
        }
        offenders = []
        for path in sorted(
            (ROOT / "modules" / "item_browser").rglob("*.py")
        ):
            if "__pycache__" in path.parts:
                continue
            tree = _parse(path)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr in forbidden_attrs
                ):
                    offenders.append(
                        "%s:%d %s"
                        % (_rel(path), node.lineno, ast.unparse(func))
                    )
                elif (
                    isinstance(func, ast.Name)
                    and func.id == "open"
                ):
                    offenders.append(
                        "%s:%d %s"
                        % (_rel(path), node.lineno, ast.unparse(func))
                    )
        self.assertEqual(
            offenders,
            [],
            "прямые пробы/I/O файловой системы в item_browser:\n"
            + "\n".join(offenders),
        )

    def test_modules_do_not_import_other_modules(self):
        for path in _files("modules"):
            own = path.relative_to(ROOT / "modules").parts[0]
            for name in _import_names(path):
                parts = name.split(".")
                if len(parts) > 1 and parts[0] == "modules":
                    self.assertEqual(
                        parts[1],
                        own,
                        "модуль %s импортирует чужой пакет: %s"
                        % (path, name),
                    )

    def test_sdk_does_not_import_internal_layers(self):
        for path in _files("sdk"):
            roots = _imports(path)
            for forbidden in ("core", "app", "platform", "ui", "modules"):
                self.assertNotIn(forbidden, roots, str(path))

    def test_project_models_do_not_own_patch_models(self):
        path = ROOT / "app" / "projects" / "models.py"
        targets = _module_targets(path)
        self.assertNotIn("core.api.patches", targets)
        self.assertNotIn("core.patching", {
            target.split(".")[0] + "." + target.split(".")[1]
            if target.startswith("core.")
            else target
            for target in targets
        })
        names = {
            node.name
            for node in ast.walk(_parse(path))
            if isinstance(node, ast.ClassDef)
        }
        self.assertFalse(
            names & {"AssetChange", "PreviewItem", "ProjectPatchPreview"}
        )

    def test_app_does_not_import_ui_platform_or_modules(self):
        for path in _files("app"):
            roots = _imports(path)
            for forbidden in ("ui", "platform", "modules"):
                self.assertNotIn(forbidden, roots, str(path))

    def test_app_ui_core_have_no_item_domain_or_hooks(self):
        forbidden = (
            "ItemCardRequest",
            "ITEM_CARD_REQUESTED",
            "ItemCatalogApiAdapter",
            "ItemFeatureService",
            "ctx.items",
            "ui.item_card_at_cursor",
            "ITEM_SECTION_MIME",
        )
        for package in ("app", "ui", "core"):
            for path in _files(package):
                visit = path.read_text(encoding="utf-8-sig")
                for token in forbidden:
                    self.assertNotIn(
                        token,
                        visit,
                        "%s: %s" % (_rel(path), token),
                    )
        self.assertFalse((ROOT / "app" / "features" / "items").exists())
        self.assertFalse(
            (ROOT / "ui" / "platform" / "sdk_bridge" / "items.py").exists()
        )
        editor = (ROOT / "ui" / "editor.py").read_text(
            encoding="utf-8-sig"
        )
        self.assertNotIn("Открыть карточку предмета", editor)
        self.assertNotIn("Ctrl+Shift+I", editor)
        self.assertIn("Открыть карточку секции", editor)

    def test_app_has_no_qt(self):
        for path in _files("app"):
            roots = _imports(path)
            self.assertNotIn("PyQt5", roots, str(path))

    def test_app_imports_sdk_only_from_allowlist(self):
        for path in _files("app"):
            for target in _module_targets(path):
                if target != "sdk" and not target.startswith("sdk."):
                    continue
                self.assertIn(
                    target,
                    APP_SDK_IMPORT_ALLOWLIST,
                    "app импортирует sdk вне allowlist: %s -> %s"
                    % (_rel(path), target),
                )

    def test_core_and_sdk_have_no_qt(self):
        for layer in ("core", "sdk"):
            for path in _files(layer):
                roots = _imports(path)
                self.assertNotIn(
                    "PyQt5",
                    roots,
                    "Qt в слое %s: %s" % (layer, path),
                )

    def test_core_does_not_import_other_layers(self):
        for path in _files("core"):
            roots = _imports(path)
            for forbidden in ("sdk", "app", "platform", "ui", "modules"):
                self.assertNotIn(forbidden, roots, str(path))

    def test_platform_hint_service_does_not_import_ui_hints(self):
        path = ROOT / "ui" / "platform" / "hints" / "service.py"
        offenders = [
            name
            for name in _import_names(path)
            if name.startswith("ui.hints")
        ]
        self.assertEqual(offenders, [])

    def test_ui_core_imports_are_allowlisted(self):
        found = set()
        for path in _files("ui"):
            if "core" not in _imports(path):
                continue
            rel = _rel(path)
            found.add(rel)
            self.assertIn(
                rel,
                UI_CORE_IMPORT_ALLOWLIST,
                "ui импортирует core вне legacy-исключения: %s" % rel,
            )

        # Allowlist не должен содержать мёртвых исключений.
        for rel in UI_CORE_IMPORT_ALLOWLIST:
            path = ROOT / rel
            self.assertTrue(path.is_file(), rel)
            self.assertIn("core", _imports(path), rel)

    def test_ui_does_not_import_modules(self):
        for path in _files("ui"):
            if _rel(path) in MODULES_PACKAGE_IMPORTERS:
                continue
            roots = _imports(path)
            self.assertNotIn("modules", roots, str(path))

    def test_modules_package_is_imported_only_by_loader(self):
        for path in _all_src_files():
            rel = _rel(path)
            if rel.startswith("modules/"):
                continue
            if rel in MODULES_PACKAGE_IMPORTERS:
                continue
            for name in _import_names(path):
                if name == "modules" or name.startswith("modules."):
                    self.fail(
                        "импорт пакета modules вне ModuleLoader: %s -> %s"
                        % (rel, name)
                    )

        for rel in MODULES_PACKAGE_IMPORTERS:
            path = ROOT / rel
            self.assertTrue(path.is_file(), rel)
            self.assertIn("modules", _imports(path), rel)

    def test_qt_widgets_are_limited_to_ui_and_modules(self):
        for path in _all_src_files():
            rel = _rel(path)
            if (
                rel.startswith("ui/")
                or rel.startswith("modules/")
                or rel in QT_WIDGETS_COMPOSITION_ROOTS
            ):
                continue
            for name in _import_names(path):
                if name == "PyQt5.QtWidgets" or name.startswith(
                    "PyQt5.QtWidgets."
                ):
                    self.fail(
                        "PyQt5.QtWidgets вне ui/modules: %s -> %s"
                        % (rel, name)
                    )

    def test_public_api_allowlist(self):
        import core
        import sdk

        self.assertEqual(set(sdk.__all__), set(SDK_PUBLIC_NAMES))
        self.assertEqual(set(core.__all__), set(CORE_PUBLIC_NAMES))
        self.assertEqual(len(sdk.__all__), len(set(sdk.__all__)))
        self.assertEqual(len(core.__all__), len(set(core.__all__)))

    def test_sdk_root_has_no_domain_items(self):
        import sdk

        for name in (
            "AssetDraftInfo",
            "FileView",
            "ItemCardRequest",
            "ItemCatalog",
            "ItemEntry",
            "ItemField",
            "ItemIcon",
            "ItemSection",
            "ItemSectionData",
            "LocalizationString",
            "PatchTargetInfo",
            "ProjectAssetType",
            "ProjectSetting",
            "ProjectSettingChoice",
            "ResolvedDocumentChange",
            "ResolvedDraftInfo",
            "ResolvedLineEdit",
            "SavedDraft",
            "TextureRegion",
            "XmlResolveResult",
        ):
            self.assertNotIn(name, sdk.__all__, name)
            self.assertFalse(hasattr(sdk, name), name)

    def test_old_sdk_modules_are_removed(self):
        for rel in (
            "sdk/adapters.py",
            "sdk/api.py",
            "sdk/constants.py",
            "sdk/contracts.py",
            "sdk/dragdrop.py",
            "sdk/engine_text.py",
            "sdk/events.py",
            "sdk/forest.py",
            "sdk/hints.py",
            "sdk/paths.py",
            "sdk/registrations.py",
            "sdk/version.py",
        ):
            self.assertFalse((ROOT / rel).exists(), rel)

    def test_sdk_bridge_does_not_lookup_methods_by_name(self):
        bridge = ROOT / "ui" / "platform" / "sdk_bridge"
        for path in bridge.glob("*.py"):
            tree = _parse(path)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if not (
                    isinstance(node.func, ast.Name)
                    and node.func.id == "getattr"
                ):
                    continue
                if len(node.args) < 2:
                    continue
                name = node.args[1]
                if not isinstance(name, ast.Constant):
                    continue
                if not isinstance(name.value, str):
                    continue
                target = ast.unparse(node.args[0])
                if target in ("self._platform", "self._service"):
                    self.fail(
                        "bridge ищет метод по имени: %s -> %s"
                        % (_rel(path), name.value)
                    )

    def test_modules_do_not_lookup_unknown_sdk_methods_by_name(self):
        """Модуль не должен брать у ctx.ui/ctx.documents чужие методы."""
        from sdk.features.documents.api import DocumentApi
        from sdk.ui.api import UiApi

        def members(protocol):
            return {
                name
                for name in dir(protocol)
                if not name.startswith("_")
                and callable(getattr(protocol, name))
            }

        allowed = {
            "ui": members(UiApi),
            "documents": members(DocumentApi),
        }
        accessor = re.compile(r"^(?:self\.)?ctx\.(ui|documents)$")
        offenders = []
        for path in _files("modules"):
            for node in ast.walk(_parse(path)):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "getattr"
                ):
                    continue
                if len(node.args) < 2:
                    continue
                method = node.args[1]
                if not isinstance(method, ast.Constant):
                    continue
                if not isinstance(method.value, str):
                    continue
                match = accessor.match(ast.unparse(node.args[0]))
                if match is None:
                    continue
                api = match.group(1)
                if method.value not in allowed[api]:
                    offenders.append(
                        "%s:%d ctx.%s.%s"
                        % (_rel(path), node.lineno, api, method.value)
                    )
        self.assertEqual(offenders, [])

    def test_core_has_no_item_domain(self):
        self.assertFalse((ROOT / "core" / "items").exists())
        for path in _files("core"):
            for name in _import_names(path):
                self.assertNotEqual(name, "core.items", _rel(path))

    def test_app_imports_core_only_through_ports(self):
        for path in _files("app"):
            for name in _import_names(path):
                if name == "core":
                    self.fail(
                        "app импортирует core напрямую: %s" % _rel(path)
                    )
                if name.startswith("core.") and not name.startswith("core.api"):
                    self.fail(
                        "app импортирует внутренности core: %s -> %s"
                        % (_rel(path), name)
                    )

    def test_core_composition_is_not_public_layer_api(self):
        self.assertFalse((ROOT / "core" / "api" / "services.py").exists())
        from core.composition import CoreComposition

        public_methods = [
            name
            for name, value in vars(CoreComposition).items()
            if not name.startswith("_") and callable(value)
        ]
        self.assertEqual(public_methods, [])
        for package in ("app", "ui", "modules", "sdk"):
            for path in _files(package):
                targets = _module_targets(path)
                self.assertNotIn("core.composition", targets, str(path))
                self.assertNotIn("core.api.services", targets, str(path))

    def test_sdk_loader_lives_outside_sdk(self):
        self.assertFalse((ROOT / "sdk" / "loader.py").exists())
        self.assertTrue((ROOT / "ui" / "module_loader.py").exists())

    def test_hint_contracts_are_qt_free(self):
        path = ROOT / "sdk" / "ui" / "hints.py"
        self.assertTrue(path.exists())
        roots = _imports(path)
        self.assertNotIn("PyQt5", roots)
        self.assertNotIn("core", roots)
        self.assertNotIn("ui", roots)
        self.assertNotIn("modules", roots)

    def test_ltx_syntax_is_pure_core(self):
        path = ROOT / "core" / "patching" / "ltx" / "syntax.py"
        self.assertTrue(path.exists())
        roots = _imports(path)
        self.assertNotIn("PyQt5", roots)
        self.assertNotIn("ui", roots)
        self.assertNotIn("sdk", roots)
        self.assertNotIn("modules", roots)

    def test_relative_import_resolution_catches_escape(self):
        # Проверяем сам алгоритм на искусственном пути: из
        # modules/base/x.py уровень 3 выходит в корень src.
        package_parts = ["modules", "base"]
        self.assertEqual(
            _resolve_relative(package_parts, 3, "core"),
            ["core"],
        )
        self.assertEqual(
            _resolve_relative(package_parts, 2, "core"),
            ["modules", "core"],
        )

    def test_import_matrix_detects_artificial_violation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "src"
            path = root / "modules" / "base" / "broken.py"
            path.parent.mkdir(parents=True)
            path.write_text("from core import demo\n", encoding="utf-8")

            self.assertIn("core", _imports(path, root=root))

            clean = root / "modules" / "base" / "clean.py"
            clean.write_text("from . import helper\n", encoding="utf-8")
            self.assertNotIn("core", _imports(clean, root=root))

    def test_dispatch_is_rejected_from_background_thread(self):
        from tests.qt_support import qapp
        from ui.bus import EventBus

        app = qapp()
        self.assertIsNotNone(app)
        bus = EventBus()
        calls = []
        bus.subscribe(
            "action",
            lambda payload: calls.append(payload) or True,
        )

        result = {}

        def run():
            result["value"] = bus.dispatch("action", 1)

        thread = threading.Thread(target=run)
        thread.start()
        thread.join(5)

        self.assertFalse(thread.is_alive())
        self.assertFalse(result.get("value"))
        self.assertEqual(calls, [])


class PlatformBoundaryTest(unittest.TestCase):
    """Платформа не знает команды конкретного модуля и его виджеты."""

    def test_platform_does_not_import_ui(self):
        """``ui/platform`` — платформа, а не UI: импорт ``ui.*`` запрещён."""
        offenders = []
        for path in _files("ui/platform"):
            for name in _import_names(path):
                if name == "ui":
                    offenders.append("%s -> %s" % (_rel(path), name))
                    continue
                if not name.startswith("ui."):
                    continue
                if name == "ui.platform" or name.startswith(
                    "ui.platform."
                ):
                    continue
                offenders.append("%s -> %s" % (_rel(path), name))
        self.assertEqual(offenders, [])

    def test_platform_does_not_import_qt_widgets(self):
        offenders = []
        for path in _files("ui/platform"):
            for name in _import_names(path):
                if name == "PyQt5.QtWidgets" or name.startswith(
                    "PyQt5.QtWidgets."
                ):
                    offenders.append("%s -> %s" % (_rel(path), name))
        self.assertEqual(offenders, [])

    def test_platform_does_not_reference_base_namespace(self):
        offenders = []
        for path in _files("ui/platform"):
            for node in ast.walk(_parse(path)):
                if not isinstance(node, ast.Constant):
                    continue
                if not isinstance(node.value, str):
                    continue
                if node.value.startswith("base."):
                    offenders.append("%s:%d" % (_rel(path), node.lineno))
        self.assertEqual(offenders, [])

    def test_sdk_bridge_does_not_access_window_file_tree(self):
        offenders = []
        bridge = ROOT / "ui" / "platform" / "sdk_bridge"
        for path in bridge.glob("*.py"):
            for node in ast.walk(_parse(path)):
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr == "file_tree"
                ):
                    offenders.append("%s:%d" % (_rel(path), node.lineno))
        self.assertEqual(offenders, [])


class TaskNamingBoundaryTest(unittest.TestCase):
    """Фоновые задачи платформы и модулей должны иметь имя и ключ."""

    def test_background_tasks_have_operation_key_and_title(self):
        offenders = []
        for path in _all_src_files():
            tree = _parse(path)
            run_aliases = set()
            for node in ast.walk(tree):
                if not isinstance(node, ast.Assign):
                    continue
                call = node.value
                if not (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Name)
                    and call.func.id == "getattr"
                ):
                    continue
                if len(call.args) < 2:
                    continue
                receiver = ast.unparse(call.args[0])
                name = call.args[1]
                if not (
                    isinstance(name, ast.Constant)
                    and name.value == "run"
                    and "tasks" in receiver
                ):
                    continue
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        run_aliases.add(target.id)

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                is_task_run = False
                if isinstance(node.func, ast.Attribute):
                    if node.func.attr != "run":
                        continue
                    receiver = ast.unparse(node.func.value)
                    is_task_run = (
                        receiver == "tasks"
                        or receiver.endswith(".tasks")
                        or receiver.endswith("._tasks")
                    )
                elif isinstance(node.func, ast.Name):
                    is_task_run = node.func.id in run_aliases
                if not is_task_run:
                    continue
                keywords = {keyword.arg for keyword in node.keywords}
                if (
                    "operation_key" not in keywords
                    or "title" not in keywords
                ):
                    offenders.append(
                        "%s:%d %s"
                        % (_rel(path), node.lineno, ast.unparse(node.func))
                    )
        self.assertEqual(offenders, [])


class AppPatchConstructionBoundaryTest(unittest.TestCase):
    """CR-5: app не собирает патч-модели вручную.

    Планы, патчи и проверки создают core-движки. Статический guard
    ловит возврат ручной сборки, в том числе через import-as и
    обращение к атрибуту модуля.
    """

    FORBIDDEN = frozenset({
        "GeneratedPatch",
        "PatchFile",
        "PatchPlan",
        "PatchResult",
        "PatchTarget",
        "VerificationCheck",
        "VerificationResult",
    })

    @classmethod
    def _offenders(cls, path):
        tree = _parse(path)
        local_names = set(cls.FORBIDDEN)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in cls.FORBIDDEN:
                        local_names.add(alias.asname or alias.name)

        found = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _call_name(node.func)
            if name in local_names:
                found.append((node.lineno, name))
        return found

    def test_app_does_not_build_patch_models(self):
        offenders = []
        for path in _files("app"):
            for line, name in self._offenders(path):
                offenders.append(
                    "%s:%d %s" % (_rel(path), line, name)
                )
        self.assertEqual(offenders, [])

    def test_guard_detects_manual_and_aliased_construction(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "broken.py"
            path.write_text(
                "from core.api.patches import PatchPlan as P\n"
                "P(None)\n"
                "import core.patching.models as m\n"
                "m.GeneratedPatch(None)\n",
                encoding="utf-8",
            )
            self.assertEqual(
                sorted(self._offenders(path)),
                [(2, "P"), (4, "GeneratedPatch")],
            )

    def test_app_and_ui_do_not_bypass_commit_service(self):
        offenders = []
        for package in ("app", "ui"):
            for path in _files(package):
                tree = _parse(path)
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    if _call_name(node.func) == "PatchWriter":
                        offenders.append(
                            "%s:%d PatchWriter" % (_rel(path), node.lineno)
                        )
                    for keyword in node.keywords:
                        if keyword.arg != "confirmed":
                            continue
                        value = keyword.value
                        if (
                            isinstance(value, ast.Constant)
                            and value.value is True
                        ):
                            offenders.append(
                                "%s:%d confirmed=True"
                                % (_rel(path), node.lineno)
                            )
        self.assertEqual(offenders, [])


class DocumentMutationBoundaryTest(unittest.TestCase):
    """UI меняет документы только через ``ResolvedDocumentSession.apply``."""

    MUTATORS = (
        "apply_line_edit",
        "apply_field_edit",
        "rename_field",
        "delete_field",
        "insert_field",
        "replace_text",
        "reset",
        "undo",
        "redo",
    )

    def test_ui_does_not_call_document_mutators_directly(self):
        pattern = re.compile(
            r"\b(?:document|self\._document)\.(?:%s)\s*\("
            % "|".join(self.MUTATORS)
        )
        offenders = []
        for path in sorted((ROOT / "ui").rglob("*.py")):
            text = path.read_text(encoding="utf-8-sig")
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                offenders.append("%s:%d" % (_rel(path), line))
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()

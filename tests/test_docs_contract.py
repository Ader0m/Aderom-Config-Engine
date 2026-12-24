# -*- coding: utf-8 -*-
"""Контракт активной документации ACE.

Активные документы и README не должны содержать старые предметные пути,
имена и платформенные крючки, а также старые сущности ручного каскада
наследования `death_loot`. Единственное узкое исключение — строки
сводной таблицы ADR, явно помеченные как исторические и заменённые
ADR-69; архив и планы (история планирования) не сканируются.
"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_TOKENS = (
    "app/features/items",
    "app.features.items",
    "ctx.items",
    "ItemFeatureService",
    "ItemCatalogApiAdapter",
    "ITEM_CARD_REQUESTED",
    "ItemCardRequest",
    "ui.item_card_at_cursor",
)

STALE_PROVENANCE_TOKENS = (
    "legacy direct apply",
    "legacy fallback",
    "документы без provenance",
)

DEATH_LOOT_FORBIDDEN_TOKENS = (
    "ParentEditDialog",
    "death_loot.parent_edit",
    "descendant_sections",
    "affected_inheritors",
    "_winning_parent",
    "add_sections_plan",
    "sections_after_add",
    "build_add_edits",
    "effective_map",
    "_add_plan",
    "prompt_parent_edit",
    "PARENT_EDIT_KEY",
)

HISTORICAL_ADR_ROW = re.compile(
    r"\{\s*historical\b[^}]*superseded by ADR-69[^}]*\}"
)


def _read(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return path.read_text(encoding="cp1251")


def _active_doc_files():
    files = []
    for rel in ("README.md", "AGENTS.md"):
        path = ROOT / rel
        if path.is_file():
            files.append(path)
    patterns = ("docs/**/*.md", "docs/**/*.txt", "src/**/*.md")
    for pattern in patterns:
        for path in sorted(ROOT.glob(pattern)):
            rel = path.relative_to(ROOT)
            if rel.parts[0] == "docs":
                if "archive" in rel.parts:
                    continue
                if path.name.startswith("PLAN_"):
                    continue
            files.append(path)
    return sorted(set(files))


def _is_marked_historical_adr_row(line):
    return (
        line.lstrip().startswith("| ADR-")
        and HISTORICAL_ADR_ROW.search(line) is not None
    )


class ActiveDocumentationContractTest(unittest.TestCase):
    def test_active_docs_have_no_stale_item_tokens(self):
        offenders = []
        for path in _active_doc_files():
            text = _read(path)
            for lineno, line in enumerate(text.splitlines(), 1):
                if _is_marked_historical_adr_row(line):
                    continue
                for token in FORBIDDEN_TOKENS:
                    if token in line:
                        offenders.append(
                            "%s:%d: %s"
                            % (path.relative_to(ROOT), lineno, token)
                        )
        self.assertEqual(
            offenders,
            [],
            "старые предметные имена/пути в активной документации:\n"
            + "\n".join(offenders),
        )

    def test_historical_adr_rows_are_narrowly_marked(self):
        app_doc = _read(ROOT / "docs" / "Целевая архитектура приложения.md")
        historical_lines = [
            line
            for line in app_doc.splitlines()
            if any(token in line for token in FORBIDDEN_TOKENS)
        ]
        self.assertTrue(historical_lines)
        for line in historical_lines:
            self.assertTrue(
                _is_marked_historical_adr_row(line),
                "историческое упоминание вне явно помеченной ADR-строки: %s"
                % line,
            )

    def test_active_docs_have_no_stale_provenance_fallback_claims(self):
        offenders = []
        for path in _active_doc_files():
            text = _read(path)
            for lineno, line in enumerate(text.splitlines(), 1):
                for token in STALE_PROVENANCE_TOKENS:
                    if token in line:
                        offenders.append(
                            "%s:%d: %s"
                            % (path.relative_to(ROOT), lineno, token)
                        )
        self.assertEqual(
            offenders,
            [],
            "старые описания provenance/fallback в активной документации:\n"
            + "\n".join(offenders),
        )

    def test_active_docs_have_no_stale_death_loot_tokens(self):
        offenders = []
        for path in _active_doc_files():
            text = _read(path)
            for lineno, line in enumerate(text.splitlines(), 1):
                for token in DEATH_LOOT_FORBIDDEN_TOKENS:
                    if token in line:
                        offenders.append(
                            "%s:%d: %s"
                            % (path.relative_to(ROOT), lineno, token)
                        )
        self.assertEqual(
            offenders,
            [],
            "старые сущности ручного каскада death_loot в активной "
            "документации:\n" + "\n".join(offenders),
        )

    def test_active_docs_describe_current_item_architecture(self):
        app_doc = _read(ROOT / "docs" / "Целевая архитектура приложения.md")
        modules_doc = _read(ROOT / "docs" / "Целевая архитектура модулей.md")
        creation_doc = _read(
            ROOT / "docs" / "Инструкция для нейросети — создание модулей.md"
        )
        app_instruction = _read(
            ROOT / "docs" / "Инструкция для нейросети — работа с приложением.md"
        )
        item_readme = _read(
            ROOT / "src" / "modules" / "item_browser" / "README.md"
        )
        docs_readme = _read(ROOT / "docs" / "README.md")
        death_loot_readme = _read(
            ROOT / "src" / "modules" / "death_loot" / "README.md"
        )
        modules_readme = _read(ROOT / "src" / "modules" / "README.md")

        required = {
            "целевая архитектура приложения": (
                app_doc,
                (
                    "modules/item_browser/domain/",
                    "ctx.cache",
                    "ctx.assets",
                    "ctx.localization",
                    "ctx.textures",
                    "ctx.tasks",
                    "register_editor_section_action",
                    "EditorSectionActionContext",
                    "register_drop_mime",
                    "ADR-71",
                    "ADR-72",
                    "core.semantic.impact",
                    "refresh_resolved_sections",
                    "ResolvedImpactReport",
                    "analyze_resolved_edits_async",
                    "platform.inheritance_edit_policy",
                    "ResolvedInheritanceDialog",
                    "0.32.0",
                    "версии 5",
                    "ProjectResolvedDraft.sections",
                    "sections",
                ),
            ),
            "целевая архитектура модулей": (
                modules_doc,
                (
                    "modules/item_browser/domain/",
                    "sdk/features/items",
                    "ctx.cache",
                    "ctx.assets",
                    "ctx.localization",
                    "ctx.textures",
                    "register_editor_section_action",
                    "register_drop_mime",
                    "ADR-71",
                    "ADR-72",
                    "core.semantic.impact",
                    "analyze_resolved_edits_async",
                    "platform.inheritance_edit_policy",
                    "ResolvedInheritanceDialog",
                    "версии 5",
                ),
            ),
            "инструкция создания модулей": (
                creation_doc,
                (
                    "ctx.cache",
                    "ctx.assets",
                    "ctx.localization",
                    "ctx.textures",
                    "process_map",
                    "TaskCancelled",
                    "register_editor_section_action",
                    "register_drop_mime",
                    "modules/item_browser/domain/",
                    "analyze_resolved_edits_async",
                    "platform.inheritance_edit_policy",
                    "ResolvedInheritanceDialog",
                    "ADR-72",
                ),
            ),
            "инструкция работы с приложением": (
                app_instruction,
                (
                    "ctx.cache",
                    "ctx.assets",
                    "ctx.localization",
                    "ctx.textures",
                    "process_map",
                    "TaskCancelled",
                    "register_editor_section_action",
                    "register_drop_mime",
                    "modules/item_browser",
                    "analyze_resolved_edits_async",
                    "platform.inheritance_edit_policy",
                    "ResolvedInheritanceDialog",
                    "ADR-72",
                ),
            ),
            "README item_browser": (
                item_readme,
                (
                    "modules/item_browser/domain/",
                    "file_exists",
                    "decode_region_worker",
                    "register_editor_section_action",
                    "register_drop_mime",
                    "sdk.min",
                    "0.32.0",
                    "inheritance_edit_policy",
                    "apply_resolved_field_edit_async",
                    "ADR-72",
                ),
            ),
            "README death_loot": (
                death_loot_readme,
                (
                    "sdk.min",
                    "0.32.0",
                    "platform.inheritance_edit_policy",
                    "ResolvedInheritanceDialog",
                    "analyze_resolved_edits_async",
                    "propagate_children",
                    "preserve_children",
                    "_edit_chance",
                    "_edit_uses",
                    "_add_item",
                ),
            ),
            "README modules": (
                modules_readme,
                (
                    "ctx.documents",
                    "apply_resolved_field_edit",
                    "inheritance_mode",
                    "analyze_resolved_edits_async",
                ),
            ),
            "docs/README.md": (
                docs_readme,
                (
                    "modules/item_browser/domain/",
                    "register_editor_section_action",
                    "register_drop_mime",
                    "0.32.0",
                    "ADR-71",
                    "ADR-72",
                    "platform.inheritance_edit_policy",
                    "ResolvedInheritanceDialog",
                    "analyze_resolved_edits_async",
                    "версии 5",
                    "ProjectResolvedDraft.sections",
                ),
            ),
        }
        for label, (text, fragments) in required.items():
            for fragment in fragments:
                self.assertIn(
                    fragment,
                    text,
                    "%s: нет актуального факта %r" % (label, fragment),
                )

    def test_public_api_registry_matches_current_sdk(self):
        data = json.loads(
            (ROOT / "docs" / "architecture" / "public-api.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(data["sdk_version"], "0.32.0")

        removed = set(data.get("removed_names", ()))
        self.assertIn("ItemCardRequest", removed)
        self.assertIn("ITEM_CARD_REQUESTED", removed)
        self.assertIn("LocalizationString", removed)

        classes = data["classes"]
        self.assertIn(
            "file_exists",
            classes["src/sdk/features/assets/api.py:AssetsApi"],
        )
        self.assertIn(
            "decode_region_worker",
            classes["src/sdk/features/textures/api.py:TextureApi"],
        )
        ui = classes["src/sdk/ui/api.py:UiApi"]
        self.assertIn("register_editor_section_action", ui)
        self.assertIn("register_drop_mime", ui)


if __name__ == "__main__":
    unittest.main()

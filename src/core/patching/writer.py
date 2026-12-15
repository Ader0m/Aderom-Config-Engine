# -*- coding: utf-8 -*-
"""Безопасная запись сгенерированного патча в отдельный патч-мод.

Писатель не имеет права трогать оригинальные файлы, VFS и Overwrite.
Он принимает только проверенный патч и только каталог отдельного мода.
"""

from __future__ import annotations

import codecs
import os
import tempfile
from pathlib import Path
from typing import List, Sequence, Tuple

from core.tools.fs import normalize_path
from core.patching.models import GeneratedPatch
from core.patching.targets import validate_patch_files, validate_patch_mod_root


class PatchWriteError(Exception):
    """Патч нельзя безопасно записать."""


class PatchWriter:
    """Запись патч-файлов в отдельный каталог мода."""

    def __init__(
        self,
        require_verification: bool = True,
        require_resolver: bool = False,
        asset_rules=None,
    ):
        self.require_verification = bool(require_verification)
        self.require_resolver = bool(require_resolver)
        self.asset_rules = self._normalize_rules(asset_rules)

    @staticmethod
    def _normalize_rules(asset_rules):
        return {
            str(root).lower(): tuple(
                str(suffix).lower() for suffix in (suffixes or ())
            )
            for root, suffixes in (asset_rules or {}).items()
        }

    @staticmethod
    def _is_asset_patch(generated: GeneratedPatch, rules) -> bool:
        """Патч состоит только из зарегистрированных двоичных ресурсов."""
        if getattr(generated.plan, "format", "") != "asset":
            return False
        files = getattr(generated, "files", ()) or ()
        if not files:
            return False
        for file in files:
            rel = Path(file.relative_path)
            parts = [part.lower() for part in rel.parts]
            if (
                len(parts) < 3
                or parts[0] != "gamedata"
                or parts[1] not in rules
                or rel.suffix.lower() not in rules[parts[1]]
            ):
                return False
        return True

    def _validate(
        self,
        generated: GeneratedPatch,
        patch_mod_root,
        forbidden_roots: Sequence[Path],
        asset_rules=None,
    ) -> Path:
        rules = (
            self.asset_rules
            if asset_rules is None
            else self._normalize_rules(asset_rules)
        )

        if not generated.files:
            raise PatchWriteError("Нет файлов для записи")

        plan = generated.plan
        if plan.has_errors:
            raise PatchWriteError(
                "План содержит ошибки: %s"
                % "; ".join(issue.message for issue in plan.errors())
            )
        if not str(plan.snapshot_id or ""):
            raise PatchWriteError(
                "Патч не привязан к снимку VFS"
            )

        if plan.needs_confirmation and not plan.confirmed:
            raise PatchWriteError(
                "План содержит опасные изменения; требуется подтверждение"
            )

        if self.require_verification:
            if generated.verification is None:
                raise PatchWriteError(
                    "Патч не проверен: запись запрещена"
                )
            if not generated.verification.ok:
                raise PatchWriteError(
                    "Проверка патча не пройдена: запись запрещена"
                )

            # Бинарные ресурсы не проходят через Resolver4: для них
            # проверяется целостность файла, а не LTX/XML-модель.
            is_asset = self._is_asset_patch(generated, rules)
            if self.require_resolver and not is_asset:
                resolver_checks = [
                    check
                    for check in generated.verification.checks
                    if check.name == "resolver"
                ]
                if not resolver_checks or not any(
                    check.ok for check in resolver_checks
                ):
                    raise PatchWriteError(
                        "Патч не проверен настоящим Resolver4: запись запрещена"
                    )

        root = normalize_path(patch_mod_root)
        ok, message = validate_patch_mod_root(root, forbidden_roots)
        if not ok:
            raise PatchWriteError(message)

        ok, message = validate_patch_files(
            generated,
            allowed_configs=(".ltx", ".xml"),
            allow_scripts=True,
            asset_rules=rules,
        )
        if not ok:
            raise PatchWriteError(message)

        return root

    def plan_paths(
        self,
        generated: GeneratedPatch,
        patch_mod_root,
        forbidden_roots: Sequence[Path] = (),
        asset_rules=None,
    ) -> Tuple[Path, ...]:
        """Вернуть итоговые пути, ничего не записывая."""
        root = self._validate(
            generated,
            patch_mod_root,
            forbidden_roots,
            asset_rules=asset_rules,
        )
        return tuple(root / Path(file.relative_path) for file in generated.files)

    def write(
        self,
        generated: GeneratedPatch,
        patch_mod_root,
        forbidden_roots: Sequence[Path] = (),
        overwrite: bool = False,
        asset_rules=None,
    ) -> Tuple[Path, ...]:
        """Записать патч в отдельный мод. Возвращает записанные пути."""
        root = self._validate(
            generated,
            patch_mod_root,
            forbidden_roots,
            asset_rules=asset_rules,
        )

        prepared = []
        written: List[Path] = []

        try:
            # Сначала готовим все временные файлы. Ошибка кодировки или
            # диска не должна оставить половину патча записанной.
            for file in generated.files:
                destination = root / Path(file.relative_path)

                if destination.exists() and not overwrite:
                    raise PatchWriteError(
                        "Файл уже существует: %s" % destination
                    )

                destination.parent.mkdir(parents=True, exist_ok=True)

                fd, temp_name = tempfile.mkstemp(
                    prefix=".ace_patch_",
                    suffix=".tmp",
                    dir=str(destination.parent),
                )
                with os.fdopen(fd, "wb") as handle:
                    if file.data is not None:
                        handle.write(memoryview(file.data))
                    else:
                        # Большой текст пишем потоково: не материализуем
                        # вторую полную bytes-копию файла в памяти.
                        encoder = codecs.getincrementalencoder(
                            file.encoding
                        )(errors="strict")
                        text = str(file.text or "")
                        step = 1024 * 1024
                        for offset in range(0, len(text), step):
                            chunk = text[offset : offset + step]
                            encoded = encoder.encode(chunk)
                            if encoded:
                                handle.write(encoded)
                        tail = encoder.encode("", final=True)
                        if tail:
                            handle.write(tail)

                prepared.append((Path(temp_name), destination))

            for temp_name, destination in prepared:
                os.replace(str(temp_name), str(destination))
                written.append(destination)
        except Exception:
            # При overwrite=False уже записанные файлы можно удалить:
            # иначе неудачная запись оставит частичный патч-мод.
            if not overwrite:
                for destination in written:
                    try:
                        if destination.exists():
                            destination.unlink()
                    except OSError:
                        pass
            for temp_name, _destination in prepared:
                try:
                    if temp_name.exists():
                        temp_name.unlink()
                except OSError:
                    pass
            raise

        return tuple(written)

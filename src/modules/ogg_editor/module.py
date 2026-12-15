# -*- coding: utf-8 -*-
"""Модуль редактора комментариев .ogg.

Модуль зависит только от ``sdk`` и PyQt. Дерево VFS для звуков он
получает через ``ctx.services.game_root(forest)``; черновики и патч —
через проект платформы.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Dict, Optional

from PyQt5.QtWidgets import QFileDialog, QInputDialog, QMessageBox

from sdk import ModuleBase, TabSpec, WindowSpec
from sdk.features.projects import ProjectAssetType, ProjectSetting, ProjectSettingChoice
from sdk.contracts.events import Events

from .editor_tab import OggEditorTab
from .explorer import OggExplorerWindow, SoundOpenHandler
from .multi_edit import MultiEditDialog, common_values
from .ogg import (
    OggError,
    XraySoundComment,
    build_xray_comment,
    parse_xray_comment,
    read_comments,
    rewrite_engine_comment,
    validate_crc,
)
from .reader import OggCommentReader
from .section_links import OggSectionGraphContributor
from .sections import (
    extract_sound_paths,
    make_section_resolver,
    normalize_section_name,
    section_label,
)
from .sound_types_ui import configure_theme as configure_sound_type_theme
from .tasks import TaskRunnerMixin


OGG_SAVE_SETTING = ProjectSetting(
    key="ogg_editor.save_mode",
    label="ogg-патч",
    kind="choice",
    default="override",
    choices=(
        ProjectSettingChoice(
            value="override",
            label="Override — заменить файл целиком",
        ),
    ),
    description=(
        "Способ попадания изменённого .ogg в патч-мод. "
        "Сейчас поддерживается только полная замена файла."
    ),
)

ASSET_TYPE = ProjectAssetType(
    key="sound.ogg",
    label="Звук Ogg Vorbis",
    extensions=(".ogg",),
    vfs_root="sounds",
    save_mode_setting=OGG_SAVE_SETTING.key,
    save_modes=("override",),
)


def _is_ogg(path) -> bool:
    try:
        return Path(path).suffix.lower() in ASSET_TYPE.extensions
    except (TypeError, ValueError):
        return False


class _OggEditorProvider:
    """``audio.ogg.editor`` capability поверхности модуля."""

    def __init__(self, module):
        self._module = module

    def open_file(self, path) -> None:
        self._module._open_via_router(path)

    def add_file(self) -> None:
        self._module.add_file()


class OggEditorModule(TaskRunnerMixin, ModuleBase):
    WINDOW_KEY = "ogg_editor.window"
    WINDOW_COMMAND = "ogg_editor.window"
    OPEN_COMMAND = "ogg_editor.open"
    ADD_COMMAND = "ogg_editor.add"

    def __init__(self):
        super().__init__()
        self._saved_revisions = {}

    def init(self, ctx):
        super().init(ctx)
        try:
            configure_sound_type_theme(ctx.ui.theme_color)
        except Exception:
            pass
        self._subs = []
        self._window = None
        self._tabs: Dict[str, OggEditorTab] = {}
        self._asset_type_registered = False
        self._setting_registered = False
        self._file_reader_sub = None
        self._section_graph_contributor = None
        self._section_graph_api = None
        self._section_graph_handle = None
        self._dragdrop_enabled = False
        self._suspend_refresh = False
        self._saved_revisions = {}

        self._subs.append(
            ctx.events.subscribe(Events.TREE_READY, self._on_tree_ready)
        )
        self._subs.append(
            ctx.events.subscribe(Events.PROJECT_SAVED, self._on_project_saved)
        )
        self._subs.append(
            ctx.events.subscribe(
                Events.PROJECT_CHANGED,
                self._on_project_changed,
            )
        )
        self._subs.append(
            ctx.events.subscribe(Events.UI_TAB_CLOSED, self._on_tab_closed)
        )
        self._subs.append(
            ctx.events.subscribe(
                Events.UI_THEME_CHANGED,
                self._on_theme_changed,
            )
        )

    def _on_theme_changed(self, _payload=None):
        try:
            configure_sound_type_theme(self.ctx.ui.theme_color)
        except Exception:
            self.ctx.log("ogg_editor: не удалось обновить тему звуковых типов")
        if self._window is not None:
            try:
                self._window.refresh_theme()
            except Exception:
                self.ctx.log("ogg_editor: не удалось обновить тему окна")
        for tab in list(self._tabs.values()):
            try:
                tab.refresh_theme()
            except Exception:
                self.ctx.log("ogg_editor: не удалось обновить тему вкладки")

    def register(self, ctx):
        ctx.capabilities.provide(
            "audio.ogg.editor",
            "1.0.0",
            _OggEditorProvider(self),
        )
        self._dragdrop_enabled = (
            ctx.capabilities.optional(
                "item.section.dragdrop",
                "1.0.0",
            )
            is not None
        )
        self._asset_type_registered = ctx.projects.register_project_asset_type(
            ASSET_TYPE
        )
        if self._asset_type_registered:
            ctx.ui.log(
                "ogg_editor: зарегистрирован тип ресурса %s (%s)"
                % (ASSET_TYPE.key, ASSET_TYPE.vfs_root)
            )
        else:
            ctx.ui.log(
                "ogg_editor: не удалось зарегистрировать тип %s"
                % ASSET_TYPE.key
            )

        self._setting_registered = ctx.projects.register_project_setting(
            OGG_SAVE_SETTING
        )
        if self._setting_registered:
            ctx.ui.log(
                "ogg_editor: добавлена настройка проекта %s"
                % OGG_SAVE_SETTING.key
            )
        else:
            ctx.ui.log(
                "ogg_editor: не удалось добавить настройку %s"
                % OGG_SAVE_SETTING.key
            )

        self._file_reader_sub = ctx.projects.register_file_reader(
            OggCommentReader()
        )

        self._section_graph_contributor = OggSectionGraphContributor(ctx)
        self._section_graph_api = ctx.capabilities.require(
            "section.graph",
            "1.0.0",
        )
        self._section_graph_handle = (
            self._section_graph_api.register_contributor(
                self._section_graph_contributor
            )
        )

        ctx.ui.register_menu(
            "Инструменты",
            "Редактор звуков (.ogg)",
            self.show_window,
            "Ctrl+Alt+O",
            action="ogg_editor.window",
        )
        ctx.commands.register(self.WINDOW_COMMAND, self.show_window)
        ctx.commands.register(self.OPEN_COMMAND, self.open_file)
        ctx.commands.register(self.ADD_COMMAND, self.add_file)
        ctx.ui.register_open_handler(SoundOpenHandler(self))
        ctx.ui.register_tree_context_action(
            "Открыть в редакторе .ogg",
            self._open_via_router,
            predicate=_is_ogg,
        )

    def activate(self, ctx):
        ctx.log("Модуль редактора .ogg активирован.")

    def deactivate(self, ctx):
        if self._section_graph_handle is not None:
            try:
                self._section_graph_api.unregister_contributor(
                    self._section_graph_handle
                )
            except Exception:
                pass
            self._section_graph_handle = None
            self._section_graph_api = None
            self._section_graph_contributor = None

        if self._file_reader_sub is not None:
            try:
                self._file_reader_sub.unsubscribe()
            except Exception:
                pass
            self._file_reader_sub = None

        if self._asset_type_registered:
            try:
                ctx.projects.unregister_project_asset_type(ASSET_TYPE.key)
            except Exception:
                pass
            self._asset_type_registered = False

        if self._setting_registered:
            try:
                ctx.projects.unregister_project_setting(OGG_SAVE_SETTING.key)
            except Exception:
                pass
            self._setting_registered = False

        for sub in self._subs:
            try:
                sub.unsubscribe()
            except Exception:
                pass
        self._subs.clear()

        for tab_id, widget in list(self._tabs.items()):
            try:
                widget.dispose()
            except Exception:
                pass
            try:
                ctx.ui.close_editor_tab(tab_id)
            except Exception:
                pass
        self._tabs.clear()

        if self._window is not None:
            try:
                ctx.ui.close_module_window(self.WINDOW_KEY)
            except Exception:
                pass
            self._window = None

    # ------------------------------------------------------------ окно
    def show_window(self):
        if self._window is None:
            self._window = OggExplorerWindow(
                self.ctx,
                on_open=self._open_via_router,
                on_add=self.add_file,
                on_multi_edit=self.multi_edit,
                on_edit_field=self.edit_file_params,
                on_open_section=self.open_section,
                dragdrop_enabled=self._dragdrop_enabled,
            )
        self._window.set_game_root(self._game_root())
        self.ctx.ui.open_window(
            WindowSpec(
                key=self.WINDOW_KEY,
                title="Редактор звуков",
                kind="floating",
                state_key="ogg_editor.main",
            ),
            self._window,
        )

    def _game_root(self) -> Optional[Path]:
        forest = self.ctx.ui.workspace_forest()
        if forest is None:
            return None
        try:
            return self.ctx.services.game_root(forest)
        except Exception as exc:
            self.ctx.log("ogg_editor: не удалось определить gamedata: %s" % exc)
            return None

    def _on_tree_ready(self, _forest):
        if self._window is not None:
            self._window.set_game_root(self._game_root())

    # ------------------------------------------------------------ открытие
    def _open_via_router(self, path):
        """Открыть звук через общий маршрутизатор обработчиков."""
        return self.ctx.ui.open_document(Path(path), context="view")

    def open_file(self, path):
        path = Path(path)
        if not _is_ogg(path):
            return False

        tab_id = "ogg_editor." + hashlib.sha1(
            self.ctx.paths.key(path).encode("utf-8", "replace")
        ).hexdigest()[:16]
        spec = TabSpec(
            id=tab_id,
            title=path.name,
            kind="document_tab",
            source_path=path,
            request_id=int(
                self.ctx.ui.current_file_request_id() or 0
            ),
            close_policy="ask_if_dirty",
        )

        existing = self._tabs.get(tab_id)
        if existing is not None:
            return bool(self.ctx.ui.open_tab(spec, existing))

        widget = OggEditorTab(self.ctx, tab_id, path)
        self._tabs[tab_id] = widget
        opened = bool(self.ctx.ui.open_tab(spec, widget))
        if not opened:
            self._tabs.pop(tab_id, None)
            try:
                widget.dispose()
            except Exception:
                pass
        return opened

    def _on_tab_closed(self, tab_id):
        widget = self._tabs.pop(str(tab_id), None)
        if widget is not None:
            try:
                widget.dispose()
            except Exception:
                pass

    # ------------------------------------------------------------ добавление
    def add_file(self):
        if not self.ctx.ui.is_project_active():
            self.ctx.ui.show_error(
                "Создайте или загрузите проект, чтобы добавлять .ogg."
            )
            return

        game_root = self._game_root()
        if game_root is None:
            self.ctx.ui.show_error(
                "Сначала выполните «Пересобрать VFS», чтобы определить gamedata."
            )
            return

        source, _filter = QFileDialog.getOpenFileName(
            self._window,
            "Добавить .ogg в проект",
            "",
            "Ogg Vorbis (*.ogg);;Все файлы (*.*)",
        )
        if not source:
            return

        def read_work(_log):
            effective = self.ctx.documents.read_effective_bytes(source)
            if not effective.exists:
                raise FileNotFoundError(str(source))
            data = effective.data
            validate_crc(data)
            read_comments(data)
            return data

        def read_done(data, error):
            if error is not None:
                self.ctx.ui.show_error(
                    "Не удалось прочитать .ogg: %s" % error
                )
                return
            self._add_loaded_file(source, game_root, data)

        self._run_task(
            read_work,
            read_done,
            operation_key="ogg_editor.add:%s"
            % self.ctx.paths.key(source),
            title="OGG: добавление %s" % Path(source).name,
            on_error=lambda exc: read_done(None, exc),
        )

    def _add_loaded_file(self, source, game_root, data):
        default = ASSET_TYPE.vfs_root + "/" + Path(source).name
        relative_text, ok = QInputDialog.getText(
            self._window,
            "Путь в VFS",
            "Путь относительно gamedata (например, %s/…):"
            % ASSET_TYPE.vfs_root,
            text=default,
        )
        if not ok:
            return

        relative_text = str(relative_text or "").strip().replace("\\", "/")
        if not relative_text:
            return

        relative = Path(relative_text)
        if relative.is_absolute() or ".." in relative.parts:
            self.ctx.ui.show_error("Путь должен быть относительным и без '..'.")
            return
        if (
            not relative.parts
            or relative.parts[0].lower() != ASSET_TYPE.vfs_root
        ):
            self.ctx.ui.show_error(
                "Звуки проекта должны лежать в gamedata/%s."
                % ASSET_TYPE.vfs_root
            )
            return
        if relative.suffix.lower() not in ASSET_TYPE.extensions:
            self.ctx.ui.show_error(
                "Файл должен иметь расширение %s."
                % ", ".join(ASSET_TYPE.extensions)
            )
            return

        target = Path(game_root) / relative
        try:
            target.relative_to(game_root)
        except ValueError:
            self.ctx.ui.show_error("Путь выходит за пределы gamedata.")
            return

        if target.is_file():
            answer = QMessageBox.question(
                self._window,
                "Файл уже существует",
                "Файл уже есть в VFS. Добавить его изменённую версию "
                "в проект?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return

        # Импорт — уже готовое изменение: один вызов обновляет черновик
        # и ставит его запись в общую очередь сохранения проекта.
        if not self.ctx.projects.save_project_asset(target, data):
            return

        if self._window is not None:
            self._window.reload()
        self._open_via_router(target)

    # ------------------------------------------------------------ секции
    def open_section(self):
        forest = self.ctx.ui.workspace_forest()
        if forest is None:
            self.ctx.ui.show_error(
                "Сначала выполните «Пересобрать VFS», чтобы построить VFS."
            )
            return

        raw_section, ok = QInputDialog.getText(
            self._window,
            "Открыть секцию",
            "Имя секции (например, wpn_ak74 или [wpn_ak74]):",
        )
        section = normalize_section_name(raw_section)
        if not ok or not section:
            return
        label = section_label(section)

        config_dir = self.ctx.services.forest_scan_dir(forest)
        game_root = self.ctx.services.game_root(forest)
        overlay = self.ctx.ui.project_overlay()

        self.ctx.ui.set_status("Поиск секции %s…" % label, 5000)

        def work(log):
            graph = self.ctx.services.build_section_graph(
                forest,
                section,
                overlay=overlay,
            )
            root_path = Path(graph.root.file_path)
            if root_path.suffix.lower() == ".xml":
                raise RuntimeError(
                    "Секция найдена в XML; для звуковых полей нужен LTX."
                )
            if config_dir is None:
                raise RuntimeError("Не определён каталог configs.")

            # Берём именно resolved-текст (итоговый System.ltx), чтобы
            # учитывать include, наследование и DLTX-правки.
            text, _line_sources = self.ctx.services.assemble_resolved(
                root_path,
                forest,
                config_dir,
                overlay=overlay,
            )
            resolver = make_section_resolver(text)
            refs = resolver.field_refs(section)
            fields = [
                (key, value)
                for key, value, _line_number, _line_text in refs
            ]
            sounds_root = (
                Path(game_root) / "sounds"
                if game_root is not None
                else None
            )
            paths = extract_sound_paths(
                fields,
                sounds_root,
                resolve_section=resolver,
                include_missing=True,
                key_fn=self.ctx.paths.key,
            )
            return label, fields, paths

        def done(result, error):
            if error is not None:
                self.ctx.ui.show_error(
                    "Не удалось открыть секцию: %s" % error
                )
                return

            section_name, fields, paths = result
            if not fields:
                self.ctx.ui.set_status(
                    "Секция %s не найдена или пуста" % section_name,
                    5000,
                )
                return

            if not paths:
                self.ctx.ui.set_status(
                    "В секции %s полей: %d, но .ogg не найдены"
                    % (section_name, len(fields)),
                    6000,
                )
                return

            if self._window is not None:
                added = self._window.pin_paths(paths)
                missing = sum(
                    1 for path in paths
                    if not self._window.is_available(path)
                )
                self._window.splitter.setSizes([400, 240])
                if missing:
                    self.ctx.ui.set_status(
                        "Секция %s: ссылок %d, закреплено %d, "
                        "не найдено в VFS %d"
                        % (section_name, len(paths), added, missing),
                        7000,
                    )
                else:
                    self.ctx.ui.set_status(
                        "Секция %s: закреплено файлов %d"
                        % (section_name, added),
                        6000,
                    )

        self._run_task(
            work,
            done,
            operation_key="ogg_editor.section:%s" % section_name,
            title="OGG: секция %s" % section_name,
            on_log=self.ctx.log,
            on_error=lambda exc: done(None, exc),
        )

    # ------------------------------------------------------------ мультиредактирование
    def _background_available(self):
        return self.ctx.tasks is not None

    def _read_current_bytes(self, path):
        effective = self.ctx.documents.read_effective_bytes(path)
        if not effective.exists:
            raise FileNotFoundError(str(path))
        return bytes(effective.data)

    @staticmethod
    def _merge_multi_values(base, patch):
        base = base or XraySoundComment()
        version = (
            int(base.version)
            if patch.version is None
            else int(patch.version)
        )

        if patch.version is None:
            if patch.base_volume is not None:
                version = max(version, 2)
            if patch.max_ai_dist is not None:
                version = max(version, 3)

        return XraySoundComment(
            version=version,
            min_dist=(
                base.min_dist
                if patch.min_dist is None
                else patch.min_dist
            ),
            max_dist=(
                base.max_dist
                if patch.max_dist is None
                else patch.max_dist
            ),
            base_volume=(
                base.base_volume
                if patch.base_volume is None
                else patch.base_volume
            ),
            game_type=(
                base.game_type
                if patch.game_type is None
                else patch.game_type
            ),
            max_ai_dist=(
                base.max_ai_dist
                if patch.max_ai_dist is None
                else patch.max_ai_dist
            ),
        )

    def _refresh_open_tab(self, path, data):
        wanted = self.ctx.paths.key(path)
        for widget in self._tabs.values():
            current = self.ctx.paths.key(widget.path)
            if current != wanted:
                continue
            try:
                widget.apply_external_data(data)
            except Exception as exc:
                self.ctx.log(
                    "ogg_editor: не удалось обновить вкладку %s: %s"
                    % (path.name, exc)
                )

    def edit_file_params(self, path, params):
        if not self.ctx.ui.is_project_active():
            return False, "Создайте или загрузите проект."

        outcome = {"ok": True, "error": ""}

        def work(_log):
            data = self._read_current_bytes(path)
            validate_crc(data)
            return rewrite_engine_comment(
                data,
                build_xray_comment(params),
            )

        def done(rewritten, error):
            if error is not None:
                outcome["ok"] = False
                outcome["error"] = str(error)
                self.ctx.ui.show_error(
                    "Не удалось изменить параметры: %s" % error
                )
                return

            self._suspend_refresh = True
            try:
                if not self.ctx.projects.save_project_asset(
                    path,
                    rewritten,
                ):
                    outcome["ok"] = False
                    outcome["error"] = (
                        "Не удалось сохранить черновик проекта."
                    )
                    return
            finally:
                self._suspend_refresh = False

            self._refresh_open_tab(path, rewritten)
            self.ctx.ui.set_status(
                "Параметры сохранены в проекте: %s" % Path(path).name,
                5000,
            )

        started = self._run_task(
            work,
            done,
            operation_key="ogg_editor.edit:%s"
            % self.ctx.paths.key(path),
            title="OGG: правка %s" % Path(path).name,
        )
        if not started:
            outcome["ok"] = False
            if not outcome["error"]:
                outcome["error"] = "Не удалось запустить правку."
        return bool(outcome["ok"]), outcome["error"]

    def multi_edit(self, paths):
        if not self.ctx.ui.is_project_active():
            self.ctx.ui.show_error(
                "Создайте или загрузите проект, чтобы изменять звуки."
            )
            return

        path_list = [Path(item) for item in paths]

        def load_work(_log):
            entries = []
            errors = []
            params_list = []
            for path in path_list:
                try:
                    data = self._read_current_bytes(path)
                    validate_crc(data)
                    comments = read_comments(data)
                    params = parse_xray_comment(comments.engine_comment)
                except Exception as exc:
                    errors.append("%s: %s" % (path.name, exc))
                    continue
                entries.append((path, data, params))
                params_list.append(params)
            return entries, errors, params_list

        def load_done(result, error):
            if error is not None:
                self.ctx.ui.show_error(
                    "Не удалось прочитать файлы: %s" % error
                )
                return
            entries, errors, params_list = result or ([], [], [])

            if not entries:
                self.ctx.ui.show_error(
                    "Нечего редактировать:\n%s"
                    % "\n".join(errors[:20])
                )
                return

            dialog = MultiEditDialog(
                self._window,
                count=len(entries),
                initial=common_values(params_list),
                theme_color=self.ctx.ui.theme_color,
                open_window=self.ctx.ui.open_window,
            )
            if not self.ctx.ui.open_window(
                WindowSpec(
                    key="ogg_editor.multi_edit",
                    title="Массовое редактирование .ogg",
                    kind="dialog",
                    state_key="ogg_editor.multi_edit",
                ),
                dialog,
            ):
                return

            patch = dialog.values()
            if not patch.has_any():
                self.ctx.ui.show_error(
                    "Не задано ни одного значения для "
                    "мультиредактирования."
                )
                return

            def work(log):
                results = []
                for path, data, base in entries:
                    try:
                        params = self._merge_multi_values(base, patch)
                        comment = build_xray_comment(params)
                        rewritten = rewrite_engine_comment(data, comment)
                    except Exception as exc:
                        results.append((path, None, str(exc)))
                        log("ogg_editor: %s: %s" % (path.name, exc))
                    else:
                        results.append((path, rewritten, ""))
                return results

            def done(results, error):
                if error is not None:
                    self.ctx.ui.show_error(
                        "Мультиредактирование не выполнено: %s" % error
                    )
                    return

                failed = list(errors)
                applied = 0

                self._suspend_refresh = True
                try:
                    for path, rewritten, reason in results:
                        if rewritten is None:
                            failed.append(
                                "%s: %s" % (path.name, reason)
                            )
                            continue
                        if self.ctx.projects.save_project_asset(
                            path,
                            rewritten,
                        ):
                            applied += 1
                        else:
                            failed.append(
                                "%s: не удалось сохранить черновик"
                                % path.name
                            )
                finally:
                    self._suspend_refresh = False

                if self._window is not None:
                    self._window.exit_selection_mode()
                    self._window.reload()

                self.ctx.ui.set_status(
                    "Мультиредактирование: изменено файлов %d" % applied,
                    7000,
                )
                self.ctx.log(
                    "ogg_editor: мультиредактирование применило %d файл(ов)"
                    % applied
                )

                if failed:
                    QMessageBox.warning(
                        self._window,
                        "Мультиредактирование",
                        "Обработаны не все файлы:\n%s"
                        % "\n".join(failed[:20]),
                    )

            self._run_task(
                work,
                done,
                operation_key="ogg_editor.multi_edit",
                title="OGG: мультиредактирование",
                on_log=self.ctx.log,
                on_error=lambda exc: done(None, exc),
            )

        self._run_task(
            load_work,
            load_done,
            operation_key="ogg_editor.multi_edit:load",
            title="OGG: подготовка мультиредактирования",
        )

    # ------------------------------------------------------------ события
    def _saved_event_matches_owner(self, event, key) -> bool:
        """Соответствует ли событие текущему черновику проекта."""
        if not self.ctx.ui.is_project_active():
            return False
        drafts = tuple(self.ctx.projects.project_asset_drafts())
        for draft in drafts:
            if self.ctx.paths.key(draft.path) != key:
                continue
            if draft.dirty:
                return False
            size = int(draft.size)
            if size and size != int(event.size):
                return False
            return True
        # Минимальный контекст без перечисления черновиков: ревизию
        # проверяют обработчик модуля и вкладка. В реальном проекте
        # сохранённый asset всегда имеет запись черновика.
        return not drafts

    def _on_project_saved(self, event):
        """Единственный revision-aware обработчик PROJECT_SAVED."""
        events = (
            event if isinstance(event, (list, tuple)) else (event,)
        )
        for saved in events:
            if saved is None or saved.kind != "asset":
                continue
            path = saved.path
            if path is None or not _is_ogg(path):
                continue
            key = self.ctx.paths.key(path)
            revision = int(saved.revision)
            last = self._saved_revisions.get(key)
            if last is not None and revision <= last:
                continue
            if not self._saved_event_matches_owner(saved, key):
                continue
            self._saved_revisions[key] = revision
            for widget in tuple(self._tabs.values()):
                if self.ctx.paths.key(widget.path) != key:
                    continue
                try:
                    widget.apply_project_saved(saved)
                except Exception as exc:
                    self.ctx.log(
                        "ogg_editor: не удалось применить сохранение "
                        "%s: %s" % (path.name, exc)
                    )
            if not self._suspend_refresh and self._window is not None:
                self._window.reload()

    def _on_project_changed(self, project):
        self._saved_revisions = {}
        for widget in tuple(self._tabs.values()):
            try:
                widget.apply_project_changed(project)
            except Exception as exc:
                self.ctx.log(
                    "ogg_editor: не удалось обновить вкладку после "
                    "смены проекта: %s" % exc
                )
        if self._window is not None:
            self._window.reload()


MODULE = OggEditorModule()

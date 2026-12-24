# -*- coding: utf-8 -*-
"""Фича модуля «Лут из трупов»."""

from __future__ import annotations

import logging
from pathlib import Path

from sdk import WindowSpec
from sdk.contracts.events import Events
from sdk.features.documents import (
    INHERITANCE_MODE_ASK,
    INHERITANCE_MODE_PRESERVE,
    INHERITANCE_MODE_PROPAGATE,
    ResolvedFieldEdit,
    make_tab_id,
)

from .domain import (
    DeathLootModel,
    build_loot_model,
    item_base_section,
    item_key_for_uses,
    split_item_uses,
    validate_chance,
    validate_count,
    validate_uses,
)
from .tasks import (
    TaskRunnerMixin,
    build_loot_model_process_job,
    search_loot_model_process_job,
)
from .window import (
    WINDOW_KEY,
    DeathLootWindow,
    PickerItem,
    _image_from_rgba,
)

log = logging.getLogger(__name__)

DEATH_ROOT_SUFFIX = "items/settings/death_generic.ltx"


class DeathLootFeature(TaskRunnerMixin):
    WINDOW_KEY = WINDOW_KEY

    def __init__(self, ctx):
        self.ctx = ctx
        self._items_api = ctx.capabilities.require("items.catalog", "1.2.0")
        self._window = None
        self._model = None
        self._item_meta = {}
        self._known_sections = ()
        self._generation = ""
        self._search_key = ""
        self._search_handle = None
        self._search_active_key = ""
        self._search_pending = None
        self._root_path = None
        self._tab_id = ""
        self._title = ""
        self._retained = set()
        self._stale = True
        self._show_on_done = False
        self._disposed = False
        self._project_name = str(ctx.ui.project_name() or "")
        self._subs = [
            ctx.events.subscribe(
                Events.PROJECT_CHANGED,
                self._on_project_changed,
            ),
            ctx.events.subscribe(
                Events.PROJECT_SAVED,
                self._on_project_saved,
            ),
            ctx.events.subscribe(
                Events.TREE_READY,
                self._on_tree_ready,
            ),
            ctx.events.subscribe(
                Events.UI_THEME_CHANGED,
                self._on_theme_changed,
            ),
        ]

    # -------------------------------------------------- жизненный цикл
    def _new_window(self):
        return DeathLootWindow(
            on_refresh=self.refresh,
            on_chance_edit=self._edit_chance,
            on_count_edit=self._edit_count,
            on_uses_edit=self._edit_uses,
            on_delete_item=self._delete_item,
            on_add_item=self._add_item,
            preview_add_item=self._preview_add_item,
            on_global_search=self._search_global,
            on_window_closed=self._on_window_closed,
            on_copy_text=self.ctx.ui.copy_to_clipboard,
            theme_color=self.ctx.ui.theme_color,
        )

    def show(self):
        self._disposed = False
        if self._window is None:
            self._window = self._new_window()
        if self._model is not None and not self._stale:
            self._present_window()
            return
        self._show_on_done = True
        self._start_load()

    def refresh(self):
        self._disposed = False
        if self._window is None:
            self._window = self._new_window()
        self._show_on_done = True
        self._start_load()

    def _present_window(self):
        if self._window is None:
            return False
        return self.ctx.ui.open_window(
            WindowSpec(
                key=self.WINDOW_KEY,
                title="Лут из трупов",
                kind="floating",
                state_key=self.WINDOW_KEY,
            ),
            self._window,
        )

    def _on_window_closed(self):
        self._show_on_done = False

    def close(self):
        self._disposed = True
        self._show_on_done = False
        self._cancel_search()
        for sub in self._subs:
            try:
                sub.unsubscribe()
            except Exception:
                pass
        self._subs.clear()
        if self._window is not None:
            self.ctx.ui.close_module_window(self.WINDOW_KEY)
            self._window = None
        for tab_id in list(self._retained):
            try:
                self.ctx.documents.release_resolved_document(tab_id)
            except Exception:
                pass
        self._retained.clear()
        self._model = None

    # -------------------------------------------------- события
    def _on_project_changed(self, _payload=None):
        self._project_name = str(self.ctx.ui.project_name() or "")
        self._retained.clear()
        self._stale = True
        if self._window is not None and self._window.isVisible():
            self._start_load()

    def _on_project_saved(self, _payload=None):
        self._stale = True

    def _on_tree_ready(self, _payload=None):
        self._stale = True

    def _on_theme_changed(self, _payload=None):
        if self._window is not None:
            self._window.refresh_theme()

    # -------------------------------------------------- загрузка
    def _find_root(self, forest):
        for path in forest.files:
            candidate = Path(path)
            low = candidate.as_posix().lower()
            if low.endswith(DEATH_ROOT_SUFFIX):
                return candidate
        return None

    def _start_load(self):
        if self._disposed:
            return
        if self.ctx.tasks.operation_active("death_loot.load"):
            return
        forest = self.ctx.ui.workspace_forest()
        if forest is None:
            if self._window is not None:
                self._window.set_error("Дерево VFS ещё не построено.")
            return
        root = self._find_root(forest)
        if root is None:
            if self._window is not None:
                self._window.set_error(
                    "В VFS не найден items/settings/death_generic.ltx"
                )
            return
        config_dir = self.ctx.services.forest_scan_dir(forest)
        overlay = self.ctx.ui.project_overlay()
        generation = str(self.ctx.ui.workspace_generation())
        project_name = str(self.ctx.ui.project_name() or "")
        if self._window is not None:
            self._window.set_loading("Лут из трупов: загрузка…")

        def work(task_log):
            self.ctx.services.wait_prebuild(task_log, timeout=300)
            result = self.ctx.services.assemble_resolved(
                root,
                forest,
                config_dir,
                log=task_log,
                overlay=overlay,
                include_sections=True,
            )
            catalog = self._items_api.build_item_catalog(
                forest,
                log=task_log,
                overlay=overlay,
            )
            icons = self._items_api.load_item_icons(
                catalog,
                log=task_log,
                progress=self.ctx.tasks.progress,
            )
            rel = self.ctx.services.relative_path(forest, root)
            tab_id = make_tab_id("resolved", rel)
            title = "[Res]%s" % rel
            picker_items = []
            for entry in catalog.items:
                name = entry.name_text or entry.field("inv_name") or ""
                kind = entry.field("kind") or ""
                max_uses = 0
                use_condition = str(
                    entry.field("use_condition") or ""
                ).strip().lower()
                item_class = str(
                    entry.field("class") or ""
                ).strip().lower()
                if use_condition in ("true", "1") and item_class == "ii_food":
                    try:
                        max_uses = int(
                            float(
                                str(
                                    entry.field("max_uses") or "0"
                                ).replace(",", ".")
                            )
                        )
                    except ValueError:
                        max_uses = 0
                    if max_uses <= 1:
                        max_uses = 0
                picker_items.append(
                    PickerItem(
                        section=str(entry.section),
                        name=str(name or entry.section),
                        kind=str(kind),
                        max_uses=max_uses,
                    )
                )
            images = {}
            for icon in icons:
                image = _image_from_rgba(
                    icon.width,
                    icon.height,
                    icon.rgba,
                )
                if image is not None:
                    images[str(icon.section).lower()] = image
            known_sections = tuple(
                str(section.name).lower() for section in catalog.sections
            )
            return {
                "result": result,
                "picker_items": picker_items,
                "images": images,
                "known_sections": known_sections,
                "warnings": tuple(catalog.warnings),
                "root": root,
                "tab_id": tab_id,
                "title": title,
                "generation": generation,
                "project_name": project_name,
            }

        def done(payload, error):
            if self._disposed:
                return
            if error is not None:
                if self._window is not None:
                    self._window.set_error(str(error))
                self.ctx.ui.log("Лут из трупов: ошибка загрузки: %s" % error)
                return
            if payload is None:
                return
            if (
                payload["generation"] != str(self.ctx.ui.workspace_generation())
                or payload["project_name"] != str(self.ctx.ui.project_name() or "")
            ):
                self._stale = True
                return
            self._root_path = payload["root"]
            self._tab_id = payload["tab_id"]
            self._title = payload["title"]
            self._ensure_document(payload)
            self._item_meta = {
                str(item.section).lower(): item
                for item in payload["picker_items"]
            }
            self._known_sections = tuple(payload["known_sections"])
            self._generation = str(payload["generation"])
            if self._window is not None:
                self._window.set_catalog(
                    payload["picker_items"],
                    payload["images"],
                    payload["known_sections"],
                )
            result = payload["result"]
            self._start_model_build(
                result,
                payload["generation"],
                payload["project_name"],
            )

        self._run_task(
            work,
            done,
            operation_key="death_loot.load",
            title="Таблица дропа лута",
            on_log=self._log_task,
            depends_on=self._vfs_dependencies(),
            on_error=lambda exc: self.ctx.ui.log(
                "Лут из трупов: не удалось запустить загрузку: %s" % exc
            ),
        )

    def _log_task(self, message):
        self.ctx.ui.log(str(message))

    def _start_model_build(self, result, generation, project_name):
        def apply_model(model, error):
            if self._disposed:
                return
            if error is not None:
                self.ctx.ui.log(
                    "Лут из трупов: не удалось построить модель: %s" % error
                )
                if self._window is not None:
                    self._window.set_error(str(error))
                return
            self._model = model
            self._stale = False
            if self._window is not None:
                self._window.set_model(model)
                if self._show_on_done:
                    self._present_window()
            self._show_on_done = False
            loot_count = sum(
                1 for section in model.sections
                if section.group == "loot"
            )
            self.ctx.ui.set_status(
                "Лут из трупов: секций лута %d" % loot_count,
                4000,
            )
            for warning in model.warnings:
                self.ctx.ui.log("Лут из трупов: %s" % warning)

        launched = self._run_process(
            build_loot_model_process_job,
            result.sections,
            on_done=apply_model,
            operation_key="death_loot.model:%s" % generation,
            title="Модель таблицы дропа",
            on_error=lambda exc: self.ctx.ui.log(
                "Лут из трупов: процессная сборка модели недоступна: %s" % exc
            ),
        )
        if launched is not False:
            return
        try:
            model = build_loot_model(result.sections)
        except Exception as exc:
            apply_model(None, exc)
        else:
            apply_model(model, None)

    def _ensure_document(self, payload):
        tab_id = payload["tab_id"]
        if not self.ctx.ui.is_project_active():
            return
        if not self.ctx.documents.has_resolved_document(tab_id):
            result = payload["result"]
            applied = self.ctx.documents.update_resolved_draft(
                tab_id,
                payload["root"],
                self._title,
                result.text,
                result.text,
                tuple(result.line_sources),
                sections=tuple(result.sections),
            )
            if not applied:
                self.ctx.ui.log(
                    "Лут из трупов: не удалось создать resolved-документ %s"
                    % tab_id
                )
                return
        if self.ctx.documents.retain_resolved_document(tab_id):
            self._retained.add(tab_id)

    # -------------------------------------------------- правки
    def _can_edit(self):
        return bool(
            self._tab_id
            and self.ctx.ui.is_project_active()
            and self.ctx.documents.has_resolved_document(self._tab_id)
        )

    def _require_editable(self):
        if self._can_edit():
            return True
        self.ctx.ui.show_error(
            "Создайте проект, чтобы редактировать таблицу дропа лута."
        )
        if self._window is not None:
            self._window.refresh_current_section()
        return False

    def _apply_edits(self, edits, label):
        if not edits:
            if self._window is not None:
                self._window.refresh_current_section()
            return
        if not self._require_editable():
            return
        edits = tuple(edits)

        def progress(done, total, message):
            self.ctx.ui.set_status(
                "%s: %d/%d" % (label, done, total),
                3000,
            )

        def finished(ok, error):
            if self._disposed:
                return
            if not ok:
                self.ctx.ui.log(
                    "Лут из трупов: %s не применено: %s"
                    % (label, error or "ошибка")
                )
                self.ctx.ui.show_error(
                    "Не удалось применить изменения: %s"
                    % (error or "ошибка")
                )
                if self._window is not None:
                    self._window.refresh_current_section()
                return
            self.ctx.ui.set_status("%s: применено" % label, 3000)
            self._start_load()

        handle = self.ctx.documents.apply_resolved_edits_async(
            self._tab_id,
            edits,
            on_done=finished,
            on_progress=progress,
        )
        if handle is None:
            self.ctx.ui.show_error(
                "Не удалось запустить пакетное применение изменений."
            )
            if self._window is not None:
                self._window.refresh_current_section()

    def _preview_add_item(self, section_name, key, chance_text, callback):
        edit = ResolvedFieldEdit(
            section=str(section_name or ""),
            key=str(key or ""),
            action="set",
            value=str(chance_text or ""),
            inheritance_mode=INHERITANCE_MODE_PROPAGATE,
            blocking_value="0.0",
        )
        called = [False]

        def done(report, error):
            if called[0]:
                return
            called[0] = True
            if callable(callback):
                callback(report, error)

        if not self._tab_id:
            done(None, "Resolved-документ не открыт")
            return False
        queued = self.ctx.documents.analyze_resolved_edits_async(
            self._tab_id,
            (edit,),
            on_done=done,
        )
        if queued is False and not called[0]:
            done(None, "Не удалось запустить анализ изменений.")
        return queued

    def _edit_chance(self, section_name, item_id, text):
        if self._model is None:
            return
        normalized, error = validate_chance(text)
        if error:
            self.ctx.ui.show_error(error)
            if self._window is not None:
                self._window.refresh_current_section()
            return
        section = self._model.section(section_name)
        if section is None or section.group == "service":
            return
        edits = [
            ResolvedFieldEdit(
                section=section.name,
                key=item_id,
                action="set",
                value=normalized,
                inheritance_mode=INHERITANCE_MODE_ASK,
            )
        ]
        self._apply_edits(edits, "Правка шанса")

    def _cancel_search(self):
        handle = self._search_handle
        self._search_handle = None
        self._search_active_key = ""
        self._search_key = ""
        self._search_pending = None
        if handle is not None and handle is not True and handle is not False:
            try:
                handle.cancel()
            except Exception:
                pass

    def _search_global(self, query, kinds):
        query = str(query or "").strip()
        if not query or self._model is None:
            self._cancel_search()
            if self._window is not None:
                self._window.set_search_results(query, ())
            return
        meta_payload = tuple(
            (
                str(section),
                str(item.name),
                str(item.kind),
                int(item.max_uses),
            )
            for section, item in sorted(self._item_meta.items())
        )
        payload = (
            self._model,
            meta_payload,
            query,
            tuple(sorted(str(kind) for kind in (kinds or ()))),
            tuple(self._known_sections),
        )
        key = "death_loot.search:%s:%s:%s" % (
            self._generation,
            query.lower(),
            ",".join(payload[3]),
        )
        if key == self._search_active_key and self._search_pending is None:
            return
        if (
            self._search_pending is not None
            and self._search_pending[0] == key
        ):
            return
        self._search_key = key
        if self._window is not None:
            self._window.set_search_loading(query)
        request = (key, query, payload)
        if self._search_active_key:
            # Не запускаем новые процессы на каждую букву: держим один
            # активный поиск и только последний ожидающий запрос.
            self._search_pending = request
            return
        self._start_search(*request)

    def _start_search(self, key, query, payload):
        self._search_active_key = key
        self._search_pending = None

        def done(results, error):
            if self._disposed:
                return
            if self._search_active_key == key:
                self._search_active_key = ""
                self._search_handle = None
            if key == self._search_key:
                if error is not None:
                    self.ctx.ui.log(
                        "Лут из трупов: ошибка общего поиска: %s" % error
                    )
                    if self._window is not None:
                        self._window.set_search_results(
                            query,
                            (),
                            error=str(error),
                        )
                elif self._window is not None:
                    self._window.set_search_results(
                        query,
                        results or (),
                    )
            if self._search_active_key:
                return
            pending = self._search_pending
            if pending is not None:
                self._search_pending = None
                self._start_search(*pending)

        launched = self._run_process(
            search_loot_model_process_job,
            payload,
            on_done=done,
            operation_key=key,
            title="Поиск лута по всем секциям",
            on_error=lambda exc: self.ctx.ui.log(
                "Лут из трупов: процессный поиск недоступен: %s" % exc
            ),
        )
        if launched is False:
            if self._search_active_key == key:
                self._search_active_key = ""
                self._search_handle = None
            if key == self._search_key:
                self._search_key = ""
                if self._window is not None:
                    self._window.set_search_results(
                        query,
                        (),
                        error="Процессный поиск недоступен",
                    )
            return
        if self._search_active_key == key:
            self._search_handle = (
                launched
                if launched is not True and launched is not False
                else None
            )

    def _edit_uses(self, section_name, item_id, text):
        if self._model is None:
            return
        section = self._model.section(section_name)
        if section is None or section.group == "service":
            return
        entry = section.entry_map().get(str(item_id or "").lower())
        if entry is None:
            return
        base_section = item_base_section(entry.item_id)
        meta = self._item_meta.get(base_section)
        if meta is None or meta.max_uses <= 1:
            self.ctx.ui.show_error(
                "Предмет [%s] не поддерживает количество использований."
                % entry.item_id
            )
            if self._window is not None:
                self._window.refresh_current_section()
            return
        new_uses, error = validate_uses(text, meta.max_uses)
        if error:
            self.ctx.ui.show_error(error)
            if self._window is not None:
                self._window.refresh_current_section()
            return
        _base, old_suffix = split_item_uses(entry.item_id)
        old_uses = (
            old_suffix if old_suffix is not None else meta.max_uses
        )
        if int(new_uses) == int(old_uses):
            if self._window is not None:
                self._window.refresh_current_section()
            return
        new_key = item_key_for_uses(
            base_section,
            new_uses,
            meta.max_uses,
        )
        for other in section.entries:
            if (
                other.item_id.lower() == new_key.lower()
                and other.item_id.lower() != entry.item_id.lower()
            ):
                self.ctx.ui.show_error(
                    "В секции [%s] уже есть предмет %s."
                    % (section.name, new_key)
                )
                if self._window is not None:
                    self._window.refresh_current_section()
                return

        edits = []
        if entry.is_local and not entry.parent:
            edits.append(
                ResolvedFieldEdit(
                    section=section.name,
                    key=entry.item_id,
                    action="delete",
                    inheritance_mode=INHERITANCE_MODE_PRESERVE,
                )
            )
        else:
            edits.append(
                ResolvedFieldEdit(
                    section=section.name,
                    key=entry.item_id,
                    action="set",
                    value="0.0",
                    inheritance_mode=INHERITANCE_MODE_PRESERVE,
                )
            )
        edits.append(
            ResolvedFieldEdit(
                section=section.name,
                key=new_key,
                action="set",
                value=entry.raw_value,
                inheritance_mode=INHERITANCE_MODE_PRESERVE,
                blocking_value="0.0",
            )
        )
        if not self._model.count_for(new_key):
            old_count = self._model.count_for(entry.item_id)
            edits.append(
                ResolvedFieldEdit(
                    section="item_count",
                    key=new_key,
                    action="set",
                    value=old_count or "1, 1",
                    inheritance_mode=INHERITANCE_MODE_PRESERVE,
                    blocking_value="0.0",
                )
            )
        if (
            section.name.lower() != "clean_body"
            and not self._model.has_clean_body(new_key)
        ):
            edits.append(
                ResolvedFieldEdit(
                    section="clean_body",
                    key=new_key,
                    action="set",
                    value="0.0",
                    inheritance_mode=INHERITANCE_MODE_PRESERVE,
                    blocking_value="0.0",
                )
            )
        self._apply_edits(edits, "Правка количества использований")

    def _edit_count(self, item_id, text):
        normalized, error = validate_count(text)
        if error:
            self.ctx.ui.show_error(error)
            if self._window is not None:
                self._window.refresh_current_section()
            return
        self._apply_edits(
            [
                ResolvedFieldEdit(
                    section="item_count",
                    key=item_id,
                    action="set",
                    value=normalized,
                )
            ],
            "Правка item_count",
        )

    def _delete_item(self, section_name, item_id):
        if self._model is None:
            return
        section = self._model.section(section_name)
        if section is None or section.group == "service":
            return
        self._apply_edits(
            [
                ResolvedFieldEdit(
                    section=section.name,
                    key=item_id,
                    action="set",
                    value="0.0",
                )
            ],
            "Удаление предмета",
        )

    def _add_item(
        self,
        section_name,
        item_id,
        chance="1.0",
        count="1, 1",
        uses=None,
        excluded_sections=(),
    ):
        if self._model is None:
            return
        section = self._model.section(section_name)
        if section is None or section.group == "service":
            return
        item_id = str(item_id or "").strip()
        if not item_id:
            return
        normalized_chance, chance_error = validate_chance(chance)
        if chance_error:
            self.ctx.ui.show_error(chance_error)
            return
        normalized_count, count_error = validate_count(count)
        if count_error:
            self.ctx.ui.show_error(count_error)
            return
        key = item_id
        base = item_base_section(item_id)
        meta = self._item_meta.get(base)
        if uses is not None and meta is not None and meta.max_uses > 1:
            uses_value, uses_error = validate_uses(uses, meta.max_uses)
            if uses_error:
                self.ctx.ui.show_error(uses_error)
                return
            key = item_key_for_uses(base, uses_value, meta.max_uses)
        edits = [
            ResolvedFieldEdit(
                section=section.name,
                key=key,
                action="set",
                value=normalized_chance,
                inheritance_mode=INHERITANCE_MODE_PROPAGATE,
                blocking_value="0.0",
            )
        ]
        if not self._model.count_for(key):
            edits.append(
                ResolvedFieldEdit(
                    section="item_count",
                    key=key,
                    action="set",
                    value=normalized_count or "1, 1",
                    inheritance_mode=INHERITANCE_MODE_PRESERVE,
                    blocking_value="0.0",
                )
            )
        if (
            section.name.lower() != "clean_body"
            and not self._model.has_clean_body(key)
        ):
            edits.append(
                ResolvedFieldEdit(
                    section="clean_body",
                    key=key,
                    action="set",
                    value="0.0",
                    inheritance_mode=INHERITANCE_MODE_PRESERVE,
                    blocking_value="0.0",
                )
            )
        target_low = section.name.lower()
        seen_excluded = set()
        for name in tuple(excluded_sections or ()):
            excluded_name = str(name or "").strip()
            if not excluded_name:
                continue
            excluded_low = excluded_name.lower()
            if (
                excluded_low == target_low
                or excluded_low in seen_excluded
            ):
                continue
            excluded_section = self._model.section(excluded_name)
            if (
                excluded_section is None
                or excluded_section.group == "service"
            ):
                continue
            seen_excluded.add(excluded_low)
            edits.append(
                ResolvedFieldEdit(
                    section=excluded_section.name,
                    key=key,
                    action="set",
                    value="0.0",
                    inheritance_mode=INHERITANCE_MODE_PRESERVE,
                    blocking_value="0.0",
                )
            )
        self._apply_edits(edits, "Добавление предмета")

    # -------------------------------------------------- drag-and-drop
    def accept_item_section(self, data) -> bool:
        """Приём предмета из drag-and-drop (MIME item.section.dragdrop)."""
        if self._window is None or self._model is None:
            return False
        section = self._model.section(self._window.selected_section_name())
        if section is None or section.group == "service":
            return False
        self._add_item(section.name, data.section)
        return True

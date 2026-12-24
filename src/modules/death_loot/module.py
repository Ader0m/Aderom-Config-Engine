# -*- coding: utf-8 -*-
"""Модуль «Лут из трупов»."""

from __future__ import annotations

from sdk import ModuleBase

from .feature import DeathLootFeature


class DeathLootModule(ModuleBase):
    COMMAND = "death_loot.window"
    _feature = None

    def init(self, ctx):
        super().init(ctx)
        self._feature = DeathLootFeature(ctx)

    def register(self, ctx):
        ctx.ui.register_menu(
            "Инструменты",
            "Настроить лут из трупов",
            self._feature.show,
            "Ctrl+D",
        )
        ctx.commands.register(self.COMMAND, self._feature.show)

    def activate(self, ctx):
        ctx.log("Модуль «Лут из трупов» активирован.")

    def deactivate(self, ctx):
        if self._feature is not None:
            self._feature.close()
            self._feature = None
        ctx.log("Модуль «Лут из трупов» деактивирован.")


MODULE = DeathLootModule()

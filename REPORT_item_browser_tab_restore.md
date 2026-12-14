# Мини-отчёт: пустая вкладка карточки предмета после открытия проекта

Дата: 14.12.2026

## Симптом

После открытия проекта вкладка `[item]wpn_saiga12s_isg` пустая,
внизу сообщение: **«Не обнаружен плагин-владелец вкладки»**.

## Причина

Это не отключение `item_browser` и не потеря owner-а в `tabs.json`.
При сохранении проекта открытая карточка предмета сохраняется как
вкладка модуля:

```json
{
  "tab_id": "base.resolved:system.ltx#item:wpn_saiga12s_isg",
  "title": "[item]wpn_saiga12s_isg",
  "kind": "module",
  "owner": "item_browser"
}
```

При повторном открытии проекта платформа пытается восстановить её так:

1. `ProjectControllerMixin._restore_editor_tabs()` →
   `_restore_module_tab(record)`.
2. `_restore_module_tab()` вызывает `request_tab(tab_id)`.
3. `PlatformApi.request_tab()` отправляет `Events.UI_TAB_REQUESTED`
   и ждёт, что модуль-владелец сам создаст вкладку.
4. `item_browser` не обрабатывает `Events.UI_TAB_REQUESTED` для
   идентификаторов `...#item:<section>` (регистрирует только
   `Events.ITEM_CARD_REQUESTED` и `UI_TAB_CLOSED`).
5. Платформа не воссоздаёт `ItemCardView` и открывает заглушку
   `MissingOwnerTab` с текстом «Не обнаружен плагин-владелец вкладки».

## Дополнительный риск

В сохранённых `tabs.json` могут остаться вкладки скрытых прицельных
вариантов, например `...#item:wpn_saiga12s_isg_aimpoint`. После
группировки такие секции скрыты, поэтому при восстановлении их нужно
канонизировать через `_canonical_section()` к базовому оружию. Иначе
они также будут выглядеть осиротевшими.

## Что нужно сделать

Добавить в `item_browser` обработчик `Events.UI_TAB_REQUESTED`:

- распознавать id вида `<root_tab_id>#item:<section>`;
- канонизировать `section` (вариант прицела → базовое оружие);
- вызывать существующий `open_card(root_tab_id, section)`;
- возвращать `True`, чтобы платформа не создавала `MissingOwnerTab`.

## Статус

Код не изменялся — выполнена только диагностика по запросу.

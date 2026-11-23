# product-tasks-check

Сторож раздела «Продукты» в Notion-базе «✏️ Документооборот и точка».

`notion_mentions` только заводит задачи («Не начато») и переоткрывает их по повторному
тегу — закрыть их некому, напоминаний никуда не уходит. Этот прогон раз в сутки идёт по
открытым задачам, сверяет карточку продукта с Озмой и сайтом, закрывает сделанное и
шлёт сводкой то, что висит или разъехалось. Правила проверки — `check_ou()`; тот же
набор правил описан для ручного прогона в скилле
`roles/product-manager/skills/check-product-tasks/SKILL.md`.

Пишет только в Notion (статус задачи + строка-доказательство в теле). Озма и сайт —
только на чтение.

## Запуск

```
python3 product_tasks_check.py            # прогон: закрывает и шлёт сводку
python3 product_tasks_check.py --dry-run  # печатает, что сделал бы; ничего не меняет
python3 product_tasks_check.py --quiet    # чинит, но без сообщения в Telegram
```

Env: `NOTION_TOKEN`, `BITRIX_API_URL`, `BITRIX_API_TOKEN`, `BOT_TOKEN`;
опционально `TG_PROXY`, `PRODUCT_TASKS_CHAT` (куда слать сводку вместо лички Бэллы).
Креды Озмы — из `~/.claude.json` (`mcpServers.ozma.headers`), как у остальных ботов.

## Деплой

```
scp scripts/product_tasks_check/product_tasks_check.py root@ozma.gogol.school:/home/agentbot/bots/product-tasks-check/
scp scripts/product_tasks_check/product-tasks-check.{service,timer} root@ozma.gogol.school:/etc/systemd/system/
ssh root@ozma.gogol.school 'chown -R agentbot:agentbot /home/agentbot/bots/product-tasks-check && systemctl daemon-reload && systemctl enable --now product-tasks-check.timer'
```

Перед первым боевым прогоном — обязательно сухой:

```
ssh root@ozma.gogol.school 'sudo -u agentbot bash -c "set -a; . /home/agentbot/bots/taylor/.env; cd /home/agentbot/bots/product-tasks-check && python3 product_tasks_check.py --dry-run"'
```

Если в `.env` Тейлор нет `BITRIX_API_URL`/`BITRIX_API_TOKEN` — дописать их туда
(их же использует `sync_catalog_prices.py`).

## Тесты

```
python3 -m pytest scripts/product_tasks_check/
```

## Грабли

- **Счётчики из Озмы приходят строками.** `count(*)` возвращает `"0"` — истинное
  значение. Без приведения к числу проверка «нет занятия» молча пропускает дыру
  (поймано на живых данных 23.11.2026).
- **Колонки карточки названы с табом на конце** («Ссылка в CRM\t»,
  «Первое занятие (дата)\t») — ищем свойство по имени без хвостовых пробелов.
- **Не тегать Катю и Бэллу** в комментариях карточек продуктов: `notion_mentions`
  поймает тег и заведёт новую задачу. Поэтому доказательство пишем блоком в тело
  задачи, а не комментарием с тегом.
- **Поле «На сайте» в карточке ОУ всегда «Нет»** — им не пользуются, как признак
  готовности не годится.

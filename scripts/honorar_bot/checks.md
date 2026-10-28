# ГС Гонорар: журнал проверок

## Task 1: bot_whoami (запрос -> ожидаемое -> факт), 2026-10-28

Step 2: до создания `SELECT ... FROM public.user_functions WHERE name LIKE 'bot_%'` -> пусто (в выборке были только b2c_visit_rate_info). Факт: пусто. OK.

Вызов в FunQL без схемы: `bot_master_id('...')` (форма `public.bot_master_id(...)` даёт parse error).

| Запрос | Ожидаемое | Факт |
|---|---|---|
| bot_master_id('262293190') | 6860 (Шуйская) | 6860 |
| bot_master_id('587544') | 11362 (не 4162) | 11362 |
| bot_master_id('258008106') | 8353 (не офисная 11061) | 8353 |
| bot_master_id('214570102') | null (офис) | null |
| bot_master_id('1') | null | null |
| bot_master_id('') | null | null |
| bot_master_id(NULL) | null | null |
| bot_whoami('262293190') | {"found": true, "master_id": 6860, "first_name": "Светлана"} | совпало |
| bot_whoami('214570102') | found: false | {"found":false,"master_id":null,"first_name":null} |
| bot_whoami(NULL) | found: false | {"found":false,"master_id":null,"first_name":null} |
| named_view_query bot.whoami {tg: '262293190'} | found: true | [{"data":{"found":true,"master_id":6860,"first_name":"Светлана"}}] |

Роль bot.gs_honorar_bot (id 23): все allow_all_* = false, list_role_entities -> пусто.

## Замечания

- create_user_function для bot_whoami вернул `{"error":"","type":"internal"}`, но функция создана (id 26, enabled, DDL совпадает) и работает. Вероятно сбой ответа, не создания.
- В сырых SQL-функциях поля base.people читаются из base.contacts с префиксом: `c.people__role`, `c.people__first_name`.

## Отложено: Step 6 (ждёт Бэллу)

Пользователь `honorar-bot@gogol.school` с ролью `bot.gs_honorar_bot` ещё не создан. Не проверено:
- `GET /api/views/by_name/bot/whoami/entries?tg="262293190"` под этим пользователем -> ожидается 200 и found: true;
- `GET /api/views/anonymous/entries?__query=SELECT id FROM crm.visits_for_lessons` -> ожидается отказ;
- если вью тоже даёт отказ (у роли нет прав на base/crm) -> добавить `WITH SUPERUSER ROLE` к выборке внутри вью и повторить. Это главный риск: сейчас вью работает от моих прав, не от прав роли.

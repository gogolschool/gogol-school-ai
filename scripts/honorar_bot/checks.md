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

## Task 2: visit_rate_explain и части ставки в b2c_visit_rate_info, 2026-10-28

### Step 2: бэкап

`public.user_functions` id 21 (`b2c_visit_rate_info`), ddl 4844 символа -> `backup/2026-10-28_b2c_visit_rate_info_before_parts.sql` (выгружен через прямой API Озмы целиком, без обрезки MCP).

### Step 3: базовая линия ДО правки (снята 28.10 до изменения функции 21)

Запрос сравнения (одинаковый до и после):

```
SELECT v.id,
       b2c_visit_rate_info(v.id)->>'rate'   AS rate,
       b2c_visit_rate_info(v.id)->>'net'    AS net,
       b2c_visit_rate_info(v.id)->>'source' AS source,
       calc_visit_payout(v.id) AS pay, v."datetime" AS dt
FROM crm.visits_for_lessons AS v
WHERE v."datetime" >= '2026-09-01T00:00:00+03:00' :: datetime
ORDER BY v.id
```

Свёртка: hash = sha256 от JSON-списка `[id, rate, net, source]` по всем строкам (первые 16 знаков); суммы calc_visit_payout по месяцу МСК.

| Показатель | ДО |
|---|---|
| отметок с 01.09.2026 | 1963 |
| из них B2C (rate не null) | 154 |
| sum(rate) по B2C | 333 054 |
| sum(net) по B2C | 311 750 |
| hash [id, rate, net, source] | dc06883fb841208f |
| sum(calc_visit_payout), сентябрь 2026 | 1 002 398 |
| sum(calc_visit_payout), октябрь 2026 | 1 440 151,50 |

### Step 3: ПОСЛЕ правки функции 21 (тот же запрос, два прогона: сразу после правки и в конце задачи)

| Показатель | ДО | ПОСЛЕ |
|---|---|---|
| отметок с 01.09.2026 | 1963 | 1963 |
| B2C (rate не null) | 154 | 154 |
| sum(rate) | 333 054 | 333 054 |
| sum(net) | 311 750 | 311 750 |
| hash [id, rate, net, source] | dc06883fb841208f | dc06883fb841208f |
| sum(calc_visit_payout), сентябрь | 1 002 398 | 1 002 398 |
| sum(calc_visit_payout), октябрь | 1 440 151,50 | 1 440 151,50 |
| построчных расхождений rate/net/source/pay | — | 0 |

Новые ключи на 161763: `category 2, base_net 1750, masters 2, step 250, course_mult 1, high_extra 0, paid 23, tax 8`. Новый DDL: `scripts/honorar_bot/sql/b2c_visit_rate_info.sql` (совпадает с базой байт в байт).

### Step 5: проверки visit_rate_explain (user_functions id 27)

Сумма: `SELECT count(*), sum((visit_rate_explain(v.id)->>'sum') :: decimal), sum(calc_visit_payout(v.id)) FROM crm.visits_for_lessons AS v WHERE v."datetime" >= '2026-09-01T00:00:00+03:00' :: datetime AND v."datetime" < '2026-11-01T00:00:00+03:00' :: datetime AND calc_visit_payout(v.id) > 0` -> 243 отметки, 2 442 549,50 = 2 442 549,50. OK.
Дополнительно по всем 1963 отметкам с 01.09: explain не null, sum = calc_visit_payout у каждой, пустых/битых строк нет; ветки: catalog 1733, b2c_rules 152, b2b 50, manual 28.

| Отметка | Ожидаемое | Факт | |
|---|---|---|---|
| 161763 Пушкин 04.10 | b2c_rules; `["категория 2: 1 750 → вдвоём −250 = 1 500 ₽/ч", "+ налог 8 % → 1 631 ₽/ч × 2 ч = 3 262 ₽"]` | то же, байт в байт | OK |
| 161659 Пушкин 17.10 МК | manual; «Ставка на этом занятии поставлена вручную: 5 435 ₽/ч × 3 ч» | manual; «Ставка на этом занятии поставлена вручную: 3 261 ₽/ч × 3 ч» | ветка OK, число другое: 28.10 a.suchkova сменила rate_manually 5435 -> 3240 -> 3261 (события 94742489, 94742491); calc_visit_payout = 9 783 = 3 261 × 3 |
| 162963 Старцев 25.10 HEAD11 | catalog; начинается с «HEAD — твоя ставка из справочника» | catalog; «HEAD — твоя ставка из справочника, один: 5 320 ₽/ч × 4 ч» | OK |
| 162858 Ромашко 23.10 B2B | b2b; «B2B — подробности у аккаунта» | то же | OK (у занятия b2b_lesson_kind пуст, продукт class_type 23 B2B — см. замечание) |
| 162929 Шуйская 24.10 LAB02 | есть «Мирослав в число мастеров не входит — считаем как вдвоём» | есть (первая строка) | OK |
| 162881 Шадрин 24.10 курс | строка с «× 1,3», без «повышенная» | «категория 1, один: 2 500 → курс × 1,3 = 3 250 ₽/ч» | OK |
| 155458 режиссёр (LAB05-2026H1, is_stage_producer) | producer; «Режиссёр — оплачивается отдельно, не почасово» | то же | OK |

Прочие формы строк (по живым данным): повышенная — 161975 «категория 2: 1 750 → вдвоём −250 = 1 500 → повышенная +250 (25 платных) = 1 750 ₽/ч»; копейки — «× 2,5 ч = 3 397,50 ₽»; открытая смена сегодня — 163114 «повышенная определится ночью», «идёт — сумма появится после отметки ухода». Особых ставок (special_rate_net) в базе сейчас нет — ветка special живыми данными не проверена.

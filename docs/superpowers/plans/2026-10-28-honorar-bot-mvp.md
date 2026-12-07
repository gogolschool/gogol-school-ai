# Бот «ГС Гонорар» — минимальная версия: план реализации

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** мастер в Telegram открывает «ГС Гонорар» и видит текущий месяц, разбор любого занятия и свои
ставки — цифры прямо из Озмы; любой вопрос уходит Бэлле и Саше в операторский чат.

**Architecture:** вся логика денег и все тексты с цифрами — SQL-функции Озмы `public.bot_*` и
`public.visit_rate_explain`; их отдают наружу вью схемы `bot` с аргументом `$tg` (Telegram ID из
самого Telegram). Бот в GetMyBot (гоголевский кабинет, кабинет RU, MCP `mybot-2`) только зовёт эти
вью через подключение OzmaDB (`ds_query`, как «Спонтанный кофе») и показывает готовый текст.
Отдельный пользователь Озмы с ролью без прав на сущности — только эти вью.

**Tech Stack:** OzmaDB (PostgreSQL-функции через `create_user_function`, FunQL-вью через
`create_user_view`, роли через `create_role`), GetMyBot (реакции через MCP `mybot-2`), Telegram.

**Spec:** `docs/superpowers/specs/2026-10-26-master-pay-bot-design.md`

## Global Constraints

- Бот ничего не пишет в Озму: в вью и функциях `bot_*` только `select`; подключение OzmaDB в GetMyBot — только `ds_query`, `ds_write` не используется.
- Сумма смены = `public.calc_visit_payout(visit)`; часы = `coalesce(hours_manually, public.visit_billed_hours(visit))`. Свою формулу денег не писать.
- Пропуск к данным — `base.people.telegram_id = $tg` у карточки с `"role" = 'Мастер'`, не удалённой. Ник и телефон доступа не дают.
- Мастер видит только своё; про коллег — только фамилии на общем занятии.
- Глубина — текущий и прошлый месяц (МСК; прошлый — решение Бэллы 02.11.2026). Аванс и разбор Егором — следующие планы.
- Бот не пишет первым: реакций по расписанию и рассылок нет.
- Тексты: «на руки» = без налога, «с налогом» = к выплате; деньги — `59 795 ₽`, копейки через запятую `7 475,50`; составы: 1 — «один», 2 — «вдвоём», 3 — «втроём», 4+ — «вчетвером».
- Мастерам — только «оплата», никогда «зарплата» и «ЗП» (решение Бэллы 29.10.2026).
- Telegram-текст в HTML-режиме: имена и названия экранировать (`&`, `<`, `>`); одно сообщение ≤ 4096 символов.
- Доступ к проекту «ГС Гонорар» в GetMyBot — только Бэлла и Саша.
- Перед любой правкой существующей функции/вью — бэкап в `backup/2026-10-28_*`.

## Review Focus

1. Один Telegram ID на двух карточках (мастер А: карточки 11362 и старая 4162; мастер Б: 20365 и офисная 41; мастер В: 8353 и офисная 11061) → бот берёт карточку с ролью «Мастер». Тест — в задаче 1.
2. Чужое занятие в кнопке «Как посчитано» (подменённый `lesson_id`) → «Это занятие не из твоих», никаких цифр. Тест — в задаче 4.
3. Месяц с большим числом смен (до 28 отметок) → текст не длиннее 4096 символов. Тест — в задаче 3.
4. Отметка без ухода и занятие сегодня без «Платных на день занятия» → строки «идёт» / «повышенная определится ночью», а не 0 ₽ без пояснения. Тест — в задаче 3.
5. Пропуск (`is_skipped`) и ручные часы (`hours_manually`) на одном занятии с обычными кусками → пропуск не в списке, ручные часы видны как есть. Тест — в задаче 2.

---

### Task 1: Кто это — `bot_whoami`, схема `bot`, роль бота

**Files:**
- Create: `scripts/honorar_bot/sql/bot_whoami.sql`
- Create: `scripts/honorar_bot/checks.md` (журнал проверок: запрос → ожидаемое → факт)

**Interfaces:**
- Produces: `public.bot_master_id(_tg text) returns integer` — id карточки мастера или null.
- Produces: `public.bot_whoami(_tg text) returns jsonb` → `{"found": bool, "master_id": int|null, "first_name": text|null}`.
- Produces: схема `bot`, вью `bot.whoami { $tg string }` → одна строка, колонка `data` (jsonb `bot_whoami($tg)`), запрос вида `SELECT public.bot_whoami($tg) AS data FROM (VALUES (1)) AS t(x)`.
- Produces: роль Озмы `gs_honorar_bot` без прав на сущности.

- [ ] **Step 1: Проверки (пишем в checks.md до кода)**
  - `bot_master_id('<tg мастера З>')` = 6860 (мастер З);
  - `bot_master_id('<tg мастера А>')` = 11362 (мастер А, карточка мастера, не 4162);
  - `bot_master_id(<tg_id мастера В>)` = 8353 (карточка мастера, не офисная 11061);
  - `bot_master_id(<tg_id сотрудницы офиса>)` = null (офис, не мастер);
  - `bot_master_id('1')` = null, `bot_master_id('')` = null, `bot_master_id(null)` = null;
  - `bot_whoami('<tg мастера З>')` = `{"found": true, "master_id": 6860, "first_name": "Имя"}`.
- [ ] **Step 2: Убедиться, что функций ещё нет** — `SELECT name FROM public.user_functions WHERE name LIKE 'bot_%'` → пусто.
- [ ] **Step 3: Создать функции** через `create_user_function`, исходник в `bot_whoami.sql`. Правило выбора: `telegram_id = trim(_tg)`, `not is_deleted`, `"role" = 'Мастер'`; несколько — с последней отметкой в `crm.visits_for_lessons`, затем меньший id.
- [ ] **Step 4: Прогнать проверки Step 1** через `funql_query` — все совпадают; записать факт в checks.md.
- [ ] **Step 5: Схема, вью, роль.** `create_schema bot`; `create_user_view bot.whoami`; `create_role gs_honorar_bot` без прав на сущности. Проверка: `named_view_query bot.whoami {tg: '<tg мастера З>'}` → `found: true`.
- [ ] **Step 6: Бэлла создаёт пользователя** `honorar-bot@gogol.school` в интерфейсе Озмы с ролью `gs_honorar_bot` (пароль задаёт сама и кладёт на страницу «🔐 Токены MCP»). Проверка (Бэлла или я с её токеном через HTTP API): `GET /api/views/by_name/bot/whoami/entries?tg="<tg мастера З>"` → 200 и `found: true`; `GET /api/views/anonymous/entries?__query=SELECT id FROM crm.visits_for_lessons` → отказ в доступе. Если вью тоже даёт отказ — добавить `WITH SUPERUSER ROLE` к выборке внутри вью и повторить; результат записать в checks.md.
- [ ] **Step 7: Commit**

```bash
git add scripts/honorar_bot docs/superpowers/specs/2026-10-26-master-pay-bot-design.md docs/superpowers/plans/2026-10-28-honorar-bot-mvp.md
git commit -m "ГС Гонорар: кто это по Telegram ID, схема bot, роль бота"
```

### Task 2: Объяснение ставки смены — `visit_rate_explain`

**Files:**
- Modify: `public.b2c_visit_rate_info` (user_functions id 21) — добавить ключи в jsonb, `rate`/`net`/`source` не трогать
- Create: `scripts/honorar_bot/sql/visit_rate_explain.sql`
- Backup: `backup/2026-10-28_b2c_visit_rate_info_before_parts.sql`

**Interfaces:**
- Consumes: `calc_visit_payout(int)`, `visit_billed_hours(int)`, `b2c_visit_rate_info(int)`, `master_tax_on(int, date)`, `hrm.rates_for_masters`.
- Produces: в `b2c_visit_rate_info` новые ключи `category int, base_net numeric, masters int, step numeric, course_mult numeric, high_extra numeric, paid int, tax numeric`.
- Produces: `public.visit_rate_explain(_visit integer) returns jsonb` → `{"sum": numeric, "hours": numeric, "rate": numeric, "branch": text, "lines": [text], "masters": int|null}`; `sum` всегда = `calc_visit_payout(_visit)`; `branch` ∈ `producer | manual | special | b2c_rules | catalog | b2b`.

- [ ] **Step 1: Проверки в checks.md**
  - сумма: по всем отметкам с `calc_visit_payout > 0` за 09 и 10.2026 `sum((visit_rate_explain(id)->>'sum')::numeric)` = `sum(calc_visit_payout(id))` до копейки;
  - мастер Д 04.10, отметка 161763 (вдвоём, 2 ч): `branch = 'b2c_rules'`, `lines` = `["категория 2: 1 750 → вдвоём −250 = 1 500 ₽/ч", "+ налог 8 % → 1 631 ₽/ч × 2 ч = 3 262 ₽"]`;
  - мастер Д 17.10, отметка 161659 (МК, `rate_manually` 5435): `branch = 'manual'`, строка «Ставка на этом занятии поставлена вручную: 5 435 ₽/ч × 3 ч»;
  - мастер Е 25.10 HEAD11, отметка 162963: `branch = 'catalog'`, строка начинается с «HEAD — твоя ставка из справочника»;
  - мастер Г 23.10 B2B, отметка 162858: `branch = 'b2b'`, строка «B2B — подробности у аккаунта»;
  - мастер З 24.10 LAB02, отметка 162929: в `lines` есть «<имя режиссёра> в число мастеров не входит — считаем как вдвоём»;
  - курс (мастер И 24.10, 162881): строка с «× 1,3» и без «повышенная»;
  - режиссёр (`is_stage_producer`): `branch = 'producer'`, строка «Режиссёр — оплачивается отдельно, не почасово».
- [ ] **Step 2: Бэкап** текущего `ddl` функции 21 в `backup/2026-10-28_b2c_visit_rate_info_before_parts.sql`.
- [ ] **Step 3: Дописать ключи в `b2c_visit_rate_info`**; проверка: по всем B2C-отметкам с 01.09.2026 `rate`, `net`, `source` до и после совпадают (запрос сравнения сохранить в checks.md).
- [ ] **Step 4: Создать `visit_rate_explain`** — ветки в том же порядке, что в `calc_visit_payout`: режиссёр → B2B (`b2b_lesson_kind` не пуст) → `rate_manually` → особая ставка на продукте → `b2c_visit_rate_info` не null → справочник `hrm.rates_for_masters`. Имя коллеги для «не входит в число мастеров» — фамилия/имя из `crm.masters_for_actions.not_counted_in_masters`.
- [ ] **Step 5: Прогнать проверки Step 1** — все совпадают.
- [ ] **Step 6: Commit** — `git commit -m "ГС Гонорар: visit_rate_explain и части ставки в b2c_visit_rate_info"`.

### Task 3: Экран «Текущий месяц» — `bot_month`

**Files:**
- Create: `scripts/honorar_bot/sql/bot_month.sql`

**Interfaces:**
- Consumes: `bot_master_id(text)`, `visit_rate_explain(int)`, `paid_requests_on_day` занятий.
- Produces: `public.bot_lessons(_master integer, _month date) returns jsonb` — массив занятий месяца (МСК) по времени: `{lesson_id, date, product, hours, composition, sum, manual, open, high_pending, check}`; одно занятие = все не пропущенные отметки мастера на этом `action`.
- Produces: `public.bot_month(_tg text) returns jsonb` → `{"found": bool, "text": text, "badge": int, "buttons": [{"label": text, "lesson_id": int}]}`.
- Produces: вью `bot.month { $tg string }` → колонка `data`.

- [ ] **Step 1: Проверки в checks.md** (данные Озмы на день выполнения; эталон — те же суммы по `calc_visit_payout`)
  - мастер Д (<tg мастера Д>), октябрь: итог в `text` = `sum(calc_visit_payout)` его отметок за октябрь; строка 04.10 содержит «LAB04 · 4 ч · вдвоём → втроём»; число строк-занятий = числу различных `action` без пропусков;
  - мастер З (<tg мастера З>), 24.10: одна строка «LAB02 · 4 ч» (куски 3,5 + 0,5 склеены);
  - итог «Начислено N ₽ с налогом T %» и «на руки ≈ M ₽» (M = N × (1 − T/100), округлить до рубля);
  - `badge` у мастера Д ≥ 1, если 22.10 его отметка короче, чем у коллег; блок «⚠️ Есть что проверить» с датой и часами;
  - `bot_month('1')` = `{"found": false}`; `bot_month('<tg сотрудницы офиса>')` = `{"found": false}`;
  - длина `text` ≤ 4096 у каждого мастера с отметками в октябре (запрос по всем `telegram_id` мастеров);
  - отметка без `datetime_end` → «идёт, сумма после отметки ухода»; занятие сегодня с пустым `paid_requests_on_day` на лабе/интенсиве → «повышенная определится ночью»;
  - `buttons`: по одной на занятие, `label` вида «04.10 LAB04», `lesson_id` = id занятия.
- [ ] **Step 2: Создать `bot_lessons` и `bot_month`.** Правило «есть что проверить»: часы мастера на занятии < 0,75 × максимума часов коллег на том же занятии, или отметка без ухода старше 24 ч. Не влезает в 4096 — строки занятий короче (без состава), затем «…и ещё N занятий — выбери в кнопках».
- [ ] **Step 3: Вью `bot.month`**; проверить `named_view_query bot.month {tg: '<tg мастера Д>'}`.
- [ ] **Step 4: Прогнать проверки Step 1.**
- [ ] **Step 5: Commit** — `git commit -m "ГС Гонорар: экран текущего месяца"`.

### Task 4: «Как посчитано» и «Мои ставки» — `bot_lesson`, `bot_terms`

**Files:**
- Create: `scripts/honorar_bot/sql/bot_lesson.sql`, `scripts/honorar_bot/sql/bot_terms.sql`

**Interfaces:**
- Consumes: `bot_master_id`, `visit_rate_explain`, `bot_lessons`, `hrm.b2c_master_categories`, `hrm.b2c_category_amounts`, `hrm.b2c_rate_rules`, `hrm.master_tax_history`, `hrm.rates_for_masters`, `paid_requests_on(int, date)`.
- Produces: `public.bot_lesson(_tg text, _lesson integer) returns jsonb` → `{"found": bool, "text": text}`; чужое занятие → `{"found": false, "text": "Это занятие не из твоих"}`.
- Produces: `public.bot_terms(_tg text) returns jsonb` → `{"found": bool, "text": text}`.
- Produces: вью `bot.lesson { $tg string, $lesson int }`, `bot.terms { $tg string }` → колонка `data`.

- [ ] **Step 1: Проверки в checks.md**
  - `bot_lesson('<tg мастера Д>', <id занятия 04.10 LAB04>)`: заголовок «LAB04 · сб 04.10 · 4 ч — 5 980 ₽» (сумма = `calc_visit_payout` двух отметок), две части «15:30–17:30 · вдвоём (ты, мастер Е) · 2 ч» и «17:30–19:30 · втроём (+ мастер Ж) · 2 ч», строка «Повышенной нет: на LAB04 меньше 25 платных»;
  - `bot_lesson('<tg мастера Д>', 12129)` (занятие мастера З LAB01 17.10) → `found: false`, «Это занятие не из твоих»;
  - `bot_terms('<tg мастера Д>')`: «Категория 2», «ИП, налог 8 %», таблица лаба/интенсив 4 ч: один 7 000 / 8 000, вдвоём 6 000 / 7 000, втроём 5 000 / 6 000; курс 3 ч: 6 825 · 5 850 · 4 875; строка про LAB04 «меньше 25 платных»;
  - `bot_terms('<tg мастера Е>')` (мастер Е, категория 1): лаба один 10 000 / 11 000, втроём 8 000 / 9 000; есть строка HEAD из справочника.
- [ ] **Step 2: Создать функции и вью.** Суммы ставок — из справочников на сегодня (`start_date` ≤ сегодня, максимальная), шаг и курс — из `hrm.b2c_rate_rules`; «25+» — `paid_requests_on(product, today) >= high_rate_threshold` для его текущих лаб/интенсивов. Части «Как посчитано» — по отметкам этого мастера на занятии, по времени; коллеги в части — фамилии отметившихся в этот интервал.
- [ ] **Step 3: Прогнать проверки Step 1.**
- [ ] **Step 4: Ревью денег.** Отдать `scripts/honorar_bot/sql/*` и `checks.md` агенту `code-reviewer` (model opus, effort xhigh): совпадение с `calc_visit_payout`, утечка чужих данных, экранирование HTML. Исправить найденное.
- [ ] **Step 5: Commit** — `git commit -m "ГС Гонорар: как посчитано и мои ставки"`.

### Task 5: Режим «смотреть как мастер» — Озма

**Files:**
- Create: `scripts/honorar_bot/sql/bot_viewer.sql`
- Modify: функции `bot_month`, `bot_lesson`, `bot_terms` и вью `bot.month`, `bot.lesson`, `bot.terms` — второй аргумент `$as`; бэкап в `backup/2026-10-28_bot_views_before_as.sql`

**Interfaces:**
- Consumes: `bot_master_id(text)`, `bot_month(text)`, `bot_lesson(text,int)`, `bot_terms(text)`.
- Produces: `public.bot_viewers() returns text[]` — Telegram ID просматривающих: `{'<tg просматривающего>', '<tg Саши>'}`.
- Produces: `public.bot_effective_tg(_tg text, _as text) returns text` — `_as`, если `_tg = any(bot_viewers())` и `_as` не пуст, иначе `_tg`.
- Produces: `public.bot_masters_list(_tg text) returns jsonb` → для просматривающего `{"found": true, "buttons": [{"label": "Фамилия Имя", "tg": "<tg мастера Д>"}, …]}` (мастера с Telegram ID, поиск по фамилии); для остальных `{"found": false}`.
- Produces: вью `bot.month`, `bot.lesson`, `bot.terms` принимают `$as string null`; в `data` добавлен ключ `viewing_as` (ФИО мастера) при просмотре; вью `bot.masters { $tg string }`.

- [ ] **Step 1: Проверки в checks.md**
  - `bot_effective_tg('<tg просматривающего>', '<tg мастера Д>')` = `'<tg мастера Д>'`; `bot_effective_tg('<tg мастера Д>', '<tg мастера З>')` = `'<tg мастера Д>'` (мастер не может смотреть за другого); `bot_effective_tg('<tg просматривающего>', null)` = `'<tg просматривающего>'`;
  - `bot_month('<tg просматривающего>', '<tg мастера Д>')` = `bot_month('<tg мастера Д>')` по `text`, плюс `viewing_as` = «Фамилия Имя»;
  - `bot_month('<tg мастера Д>', '<tg мастера З>')` = `bot_month('<tg мастера Д>')` (подмена игнорируется), без `viewing_as`;
  - `bot_masters_list('<tg просматривающего>')` — 36 кнопок; `bot_masters_list('<tg мастера Д>')` = `{"found": false}`;
  - старые вызовы без `$as` дают прежний результат.
- [ ] **Step 2: Бэкап и правка** функций/вью (аргумент `_as text default null`), создание `bot_viewers`, `bot_effective_tg`, `bot_masters_list`, вью `bot.masters`.
- [ ] **Step 3: Прогнать проверки.**
- [ ] **Step 4: Commit** — `git commit -m "ГС Гонорар: режим смотреть как мастер (Озма)"`.

### Task 6: Бот в GetMyBot — проект, подключение, реакции

**Files:**
- Create: `scripts/honorar_bot/getmybot.md` — id проекта, подключения, реакций, коллекций; что делала Бэлла руками

**Interfaces:**
- Consumes: вью `bot.whoami`, `bot.month`, `bot.lesson`, `bot.terms` (ответ `result.rows[0].values[0].value` = jsonb `data`).
- Produces: бот `@gs_honorar_bot` с реакциями ниже; операторский чат «Мастера — вопросы».

- [ ] **Step 1: Руками у Бэллы** (токены и пароли я не ввожу): создать `@gs_honorar_bot` в BotFather («ГС Гонорар», about из спеки); в гоголевском кабинете — проект «ГС Гонорар», подключить канал Telegram; доступ — Бэлла и Саша; обязательная 2FA; ключ (credential) «Ozma honorar-bot» типа OAuth2 password для пользователя из задачи 1; Telegram-группа «Мастера — вопросы» (Бэлла, Саша, бот) как чат оператора. Проверить «Доступ к кабинету» — никого, кроме владельца.
- [ ] **Step 2: Подключение OzmaDB** `ozma-honorar` (`base_url` `https://ozma.gogol.school/api`, ключ из Step 1); `test_connection` → ok.
- [ ] **Step 3: Реакции** (`create_reaction`, чаты: только личные, кроме операторских):
  - «Старт / Текущий месяц» — триггеры `/start`, команда `menu`, текст «Текущий месяц»: `ds_query views/by_name/bot/month/entries?tg="{{user_id}}"` → `found` → текст из `data.text`, кнопки из `data.buttons` («Как посчитано» с параметром `lesson_id`) + «Нужна помощь»; не `found` → «Представься»;
  - «Как посчитано» — callback: `ds_query bot/lesson?tg=…&lesson=<lesson_id>` → `data.text`;
  - «Мои ставки» — текст «Мои ставки»: `ds_query bot/terms` → `data.text`;
  - «Представься» — шаг диалога, ожидается текст: «Привет! Это бот для мастеров Гоголь Школы. Пока не узнаю тебя — представься, пожалуйста: напиши имя и фамилию.» → «Передать оператору» с префиксом «Хочет подключиться: {ответ} · @{{username}} · tg {{user_id}}» → «Спасибо! Передали Бэлле и Саше — напишем здесь, как только подключим.»;
  - «Нужна помощь» — кнопки «Меня не отметили / Не тот состав мастеров / Не те часы / Не та ставка / Вопрос по ставкам / Другое» → шаг «Опиши в двух словах — можно голосом» → «Передать оператору» с префиксом «{имя} (tg {{user_id}}) · {категория}:» → «Передали Бэлле и Саше — ответят здесь.»;
  - «Любое сообщение» — последняя по порядку: «Передать оператору» с префиксом «{имя} (tg {{user_id}}) пишет:» → «Передал Бэлле и Саше, ответят здесь.»;
  - на каждом ответе — меню (reply keyboard): «Текущий месяц», «Мои ставки», «Нужна помощь».
  - «Смотреть как мастер» — команда `/как_мастер`, условие по пользователю: только Telegram ID из `bot_viewers()`: `ds_query bot/masters` → кнопки мастеров → параметр `as_tg`; все запросы экранов передают `as="{{param.as_tg}}"`; вверху каждого ответа при `data.viewing_as` — «👁 Просмотр как: {viewing_as} · /выйти»; `/выйти` очищает `as_tg`. В «Нужна помощь» в этом режиме префикс «ТЕСТ ({имя просматривающего})».
  Суммы — только во временный `ctx`, не в параметры пользователя.
- [ ] **Step 4: Проверка черновиков** (`simulate_execution_trace` / проверка черновика) с примером ответа вью мастера Д и с `found: false` — нужные ветки и тексты.
- [ ] **Step 5: Живая проверка без мастеров.** Бэлла и Саша со своих аккаунтов: «представься» → сообщение в операторском чате → реплай доходит до автора; `/как_мастер` → мастер Д, мастер З, мастер Е: «Текущий месяц» = функции задачи 3, «Как посчитано» по 2 занятиям, «Мои ставки»; «Нужна помощь» в режиме просмотра → чат с пометкой «ТЕСТ». Посторонний аккаунт (Gogol School) пишет `/как_мастер` → бот не реагирует. Записать в `getmybot.md`.
- [ ] **Step 6: Commit** — `git commit -m "ГС Гонорар: бот в GetMyBot, минимальная версия"`.

### Task 7: Приёмка без мастеров — сверка и страница вычитки

**Files:**
- Create: `scripts/honorar_bot/acceptance.md` — итог сверки и решения по вычитке
- Create: страница вычитки (HTML-артефакт) со всеми экранами

**Interfaces:**
- Consumes: `bot_lessons(int, date)`, `bot_month`, `bot_lesson`, `bot_terms`, `staffs.masters_salary_records`.

- [ ] **Step 1: Сверка сентября.** По каждому мастеру с Telegram ID: Σ`sum` из `bot_lessons(master, '2026-09-01')` против Σ`amount` строк ЗП Статуса за 09.2026. Таблица мастер / бот / ЗП / разница / причина; любая разница без причины — дефект.
- [ ] **Step 2: Страница вычитки.** Для каждого мастера с Telegram ID — текст «Текущий месяц», «Мои ставки», «Как посчитано» по 2–3 занятиям (с разными ветками: правила, ручная, HEAD/ОУ, B2B), как в Telegram. Опубликовать артефактом, ссылку — Бэлле.
- [ ] **Step 3: Список ложных флагов** «Есть что проверить» по всем мастерам за октябрь — вынести Бэлле на решение (уточнить правило / убрать из первой версии).
- [ ] **Step 4: Правки по вычитке** — тексты в функциях Озмы или реакциях GetMyBot; повторная сверка Step 1.
- [ ] **Step 5: Commit** — `git commit -m "ГС Гонорар: приёмка без мастеров"`.

### Task 8: «Прошлый месяц» — Озма

Решение Бэллы 02.11.2026: добавить экран до запуска (октябрь выплачивается до 10.11, а бот с 1.11 показывает только ноябрь). Вид экрана — ТЗ, «Экран 5. Прошлый месяц».

**Files:**
- Modify: `scripts/honorar_bot/sql/bot_month.sql`, `scripts/honorar_bot/sql/bot_lesson.sql`
- Create: `scripts/honorar_bot/sql/bot_prev_month.sql`
- Backup: `backup/2026-11-02_bot_functions_before_prev_month.sql`

**Interfaces:**
- Consumes: `bot_effective_tg(text,text)`, `bot_master_id(text)`, `bot_lessons(int,date)`, `staffs.masters_salary_records`, `staffs.masters_additional_lessons`.
- Produces: `public.bot_prev_month(_tg text, _as text default null) returns jsonb` → те же ключи, что `bot_month`: `{found, text, badge, buttons, viewing_as?}`, за прошлый календарный месяц по Москве.
- Produces: вью `bot.prev_month { $tg string, $as string null }` → колонка `data`.
- Changes: `bot_lesson` принимает занятия текущего и прошлого месяца; старше — «Это занятие не из твоих». Подписи `bot_month` и `bot_lesson` не меняются.

- [ ] **Step 1: Проверки в checks.md** (данные живые, эталон считать независимым запросом)
  - `bot_prev_month('<tg мастера Д>')`: заголовок «Октябрь 2026», итог = Σ`calc_visit_payout` его октябрьских отметок без «Иначе» и без неназначенной категории; строки занятий в том же формате, что в `bot_month`; кнопка на каждое занятие;
  - выплата: строки ЗП Статуса за месяц без «Иначе» (`fin_segment` «Иначе»). Все с датой оплаты и покрывают начисленное — «Выплачено DD.MM: N ₽ ✅»; строк нет или часть без даты — «Выплачено N ₽, остальное — до 10.<следующий месяц>» / «Начислено N ₽, выплата до 10.<следующий месяц>»; сумма больше выплаченной после выплаты — «доплатим N ₽ в следующую выплату»; меньше — «разница остаётся за тобой, возвращать ничего не нужно», без слова «долг»;
  - доп. занятия из `staffs.masters_additional_lessons` за месяц — отдельной строкой списка и в итоге, чтобы не давать ложную разницу с выплатой;
  - на данных сентября (временный вызов внутренней функции с датой) мастер Д: 81 945,50 выплачено, разница 679,50 «остаётся за тобой»; мастер В: без ложной разницы из-за доп. занятий и «Иначе»;
  - Мельникова (291249545): в октябре строка «Ой, кажется, твою оплату ещё не посчитали»;
  - `bot_prev_month('1')` и `('<tg сотрудницы офиса>')` = `{"found": false}`; мастер с чужим `as` получает свои данные; просматривающий — данные выбранного и `viewing_as`;
  - мастер без занятий в прошлом месяце — короткий текст, не ошибка;
  - `bot_lesson` по занятию прошлого месяца работает, по занятию позапрошлого — «не из твоих», по чужому — «не из твоих»;
  - текст ≤ 4096 у всех 36; нет «зарплата»/«ЗП»; NBSP в суммах; `bot_month` и прочие старые вызовы не изменились (сравнить до/после).
- [ ] **Step 2: Бэкап**, правки и создание функций, вью; md5 хранимого DDL = файлы; одна перегрузка на функцию.
- [ ] **Step 3: Прогнать проверки.**
- [ ] **Step 4: Commit** — только файлы задачи.

### Task 9: «Прошлый месяц» — GetMyBot

**Files:**
- Modify: `scripts/honorar_bot/getmybot.md`

**Interfaces:**
- Consumes: вью `bot.prev_month` (задача 8), бот `2da013fc-ccd1-496f-a92d-8589c5a5a5e8`, подключение `ozma-honorar`.

- [ ] **Step 1:** Кнопка «Прошлый месяц» во всех клавиатурах меню; реакция по тексту «Прошлый месяц» по образцу «текущий месяц» (`ds_query` с `tg="{{user_id}}"`, `as` из `as_tg`, 👁-префикс, ветки «не узнали» / «база не ответила», деньги только в `ctx`).
- [ ] **Step 2:** Выбор занятия по подписи работает на обоих экранах: поиск метки в ответе того экрана, с которого выбирают (или в обоих). Нажатие «Прошлый месяц» не должно уходить операторам ни в шаге «представься», ни в режиме `pick`.
- [ ] **Step 3:** Живая проверка делает контроллер: `/как_мастер` → мастер Д → «Прошлый месяц» → занятие октября → «Текущий месяц» → занятие ноября → `/выйти`; незнакомый аккаунт → «Прошлый месяц» → «представься», в группе пусто.
- [ ] **Step 4: Commit** — только `getmybot.md`.

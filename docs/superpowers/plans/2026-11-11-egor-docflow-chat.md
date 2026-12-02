# Егор в чате «Документооборот и точка» — план работ

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Егор Крид (@gs_fin_bot) ведёт чат «Документооборот и точка»: лента новых задач доски по топикам, 1-1, b2c-приём пересылкой, утренняя сводка и календарь напоминаний.

**Architecture:** Лента — отдельный python-скрипт без LLM по образцу `scripts/notion_mentions/` (systemd timer, Bot API Егора). Логика Егора, которую можно тестировать, выносится в чистые модули в репо (`scripts/egor_docflow/`), их копируют на сервер рядом с `bot.py` и импортируют; сам `bot.py` живёт только на сервере и правится по месту с бэкапом. Планировщик переносится из `bot.py` Ланы.

**Tech Stack:** Python 3 stdlib (urllib, json), pytest, Notion REST API 2022-06-28, Telegram Bot API, Claude Code CLI headless (уже в bot.py), systemd.

**Spec:** `docs/superpowers/specs/2026-11-11-egor-docflow-chat-design.md`

## Global Constraints

- Сервер `root@ozma.gogol.school`; всё запускается от `agentbot`; после scp — `chown agentbot:agentbot`.
- Перед правкой серверного файла — бэкап `<файл>.bak-20261111-<суть>`; перед заливкой новой версии `bot.py` — `cmp` прод-версии с той, от которой правили.
- Тексты в чат — только по-русски; без таблиц (с телефона), без служебных слов (NOOP, английские отчёты).
- Егор никому не пишет вне чата «Документооборот и точка», лички и «GS Экономика»; клиентам — никогда; оплату не отмечает.
- Запись в Notion/Озму — только после «да» в чате. Исключение: человек сам сообщает факт («написала …», реплай «пинганула»/«готово») — обновить сразу и ответить одной строкой.
- Поведение Егора в «GS Экономика» (`-1003955423634`) и в личке не меняется.
- @gs_corporate не используется ни для чего.
- Доска: data source `093cc271-287d-4273-8588-9a21b994357e`, база `38940f6e6dc341d79ce55c0ef6db79bc`.
- Notion-токен — `NOTION_TOKEN` интеграции «Claude Agents» (копия из `/home/agentbot/bots/taylor/.env` в `/home/agentbot/bots/egor/.env`).

## Review Focus

1. Notion отвечает 429/500 посреди прогона ленты → повтор, и ни одного дубля в чате: задача помечается отправленной в state только после успешной отправки.
2. Задачу удалили или архивировали между прогонами → лента молчит и тихо убирает её из state.
3. Переслали в 🧾 только файл или фото без подписи → Егор всё равно получает сообщение («пересланный файл без текста: <имя файла>»), а не пропускает его молча.
4. В названии задачи есть `<`, `>`, `&` → сообщение ленты не ломает HTML-разметку Telegram (экранирование).
5. Дата напоминания выпала на субботу или воскресенье → напоминание приходит в пятницу. Государственные праздники не учитываются, это сознательное упрощение.

---

### Task 0: Номера топиков и поля доски (без кода)

**Files:** нет (данные для констант Task 1 и Task 2).

- [x] **Step 1: id чата и топиков** (прислала Бэлла 11.11.2026; брать только по этому списку, не по порядку):
  - `CHAT_ID = -1004340296419`
  - `THREADS = {"summary": 3, "one2one": 4, "b2b": 5, "b2c": 6, "ads": 7, "rent": 8, "staff": 9, "other": 10}`
  - 1 — General (служебный), 2 — служебное сообщение о создании.
  - Админы: Бэлла `<tg владельца>` (владелец), Егор `8790470413` (can_manage_topics).
- [ ] **Step 2: Добавить 4 поля на доску** через Notion MCP `notion-update-data-source` на `collection://093cc271-…`:
  - «Компания» — text;
  - «Этап b2c» — select с вариантами: запрос, согласование, оплата, подписание, обучение, УПД отправлен;
  - «Дата запроса» — date;
  - «Последнее касание» — date.
- [ ] **Step 3: Проверить.** `notion-fetch` того же data source показывает 4 новых поля с этими именами и вариантами.

### Task 1: Лента доски `docflow_feed`

**Files:**
- Create: `scripts/docflow_feed/docflow_feed.py`
- Create: `scripts/docflow_feed/test_docflow_feed.py`
- Create: `scripts/docflow_feed/docflow-feed.service`, `scripts/docflow_feed/docflow-feed.timer`

**Interfaces:**
- Consumes: id чата и топиков из Task 0.
- Produces:
  - константы `CHAT_ID: int` и `THREADS: dict[str, int]` с ключами `"summary","one2one","b2b","b2c","ads","rent","staff","other"` (их же импортирует Task 2);
  - `CREATED_FILE = "/home/agentbot/bots/egor/created.jsonl"`: строки `{"page_id": str}`, их пишет Егор (Task 2), лента читает.

Копировать из `notion_mentions.py` как есть: `notion(method, path, body=None, tries=5)` с ретраями 429/500/502/503/504, счётчик падений `fails.json` (`FAIL_ALERT_AFTER = 3`). Отличие: предупреждение уходит в топик `summary`, а не в личку.

- [ ] **Step 1: Тесты.** Фикстуры `env`/`use` — как в `test_notion_mentions.py` (подменить `notion` и `send`).

```python
def test_topic_for_each_process():
    assert df.topic_for(["b2b клиенты"]) == "b2b"
    assert df.topic_for(["b2c от компаний"]) == "b2c"
    assert df.topic_for(["реклама"]) == "ads"
    assert df.topic_for(["аренда"]) == "rent"
    assert df.topic_for(["исполнители"]) == "staff"
    assert df.topic_for(["трудовая книжка"]) == "staff"
    for p in ["Другие задачи", "Восстановление документов", "Продукты", "Проверка", "Ai (Обучаем клодика)"]:
        assert df.topic_for([p]) == "other"
    assert df.topic_for([]) == "other"

def test_topic_for_multi_takes_first_by_priority():
    assert df.topic_for(["Продукты", "реклама", "b2c от компаний"]) == "b2c"   # порядок: b2b, b2c, ads, rent, staff

def test_first_run_seeds_state_sends_nothing(env, monkeypatch): ...      # sent == [], в state все id и статусы
def test_new_task_sends_to_its_topic(env, monkeypatch): ...              # один send(thread=THREADS["rent"]), в тексте название-ссылка, ответственный, дедлайн ДД.ММ
def test_status_to_review_sends_once(env, monkeypatch): ...              # «В работе»→«Проверка»: 1 сообщение; следующий прогон: 0
def test_other_changes_silent(env, monkeypatch): ...                     # «Не начато»→«В работе», «Проверка»→«Готово», переименование: 0
def test_task_created_by_egor_is_skipped(env, monkeypatch): ...          # id в created.jsonl → 0 сообщений, но id попадает в state
def test_vanished_task_dropped_silently(env, monkeypatch): ...           # Review Focus 2
def test_send_failure_keeps_task_unsent(env, monkeypatch): ...           # send бросает → id НЕ в state; следующий прогон шлёт ровно 1 раз (Review Focus 1)
def test_title_html_escaped(): assert "&lt;b&gt;" in df.format_new(task(title="<b>"), names={})   # Review Focus 4
def test_three_failures_alert_once_to_summary_topic(env, monkeypatch): ...
def test_dry_run_sends_and_writes_nothing(env, monkeypatch): ...
```

- [ ] **Step 2:** `cd scripts/docflow_feed && python3 -m pytest -q`. Ожидается: FAIL (модуля нет).
- [ ] **Step 3: Реализовать** в `docflow_feed.py`:
  - `topic_for(processes: list[str]) -> str`;
  - `list_tasks() -> list[dict]`: `POST /v1/data_sources/{id}/query` или `/databases/{id}/query`, как в notion_mentions; постранично; фильтр не нужен — у доски ~сотни строк;
  - `format_new(task: dict, names: dict[str, str]) -> str`: HTML, `html.escape` для всего пользовательского текста;
  - `format_review(task: dict, names: dict[str, str]) -> str`;
  - `send(thread: int, text: str) -> None`: `sendMessage(chat_id=CHAT_ID, message_thread_id=thread, parse_mode="HTML", disable_web_page_preview=True)`, токен `BOT_TOKEN`;
  - `run(dry_run: bool = False) -> None`;
  - CLI `--dry-run`.

  State `state.json`: `{"tasks": {page_id: status}}`. Имена ответственных берутся из объекта person в ответе API.
- [ ] **Step 4:** `python3 -m pytest -q`. Ожидается: все тесты зелёные.
- [ ] **Step 5: Unit-файлы.** Копия notion-mentions: `WorkingDirectory=/home/agentbot/bots/docflow-feed`, `EnvironmentFile=/home/agentbot/bots/egor/.env`, `OnCalendar=*:0/10`.
- [ ] **Step 6: Commit.**

```bash
git add scripts/docflow_feed
git commit -m "Лента доски «Документооборот и точка» в топики чата Егора"
```

- [ ] **Step 7: Деплой.**
  1. Дописать `NOTION_TOKEN` в egor `.env`, предварительно сделав бэкап `.env`.
  2. Скопировать файлы через scp в `/home/agentbot/bots/docflow-feed/`, выполнить chown.
  3. Прогнать `sudo -u agentbot bash -c "set -a; . /home/agentbot/bots/egor/.env; python3 docflow_feed.py --dry-run"`. Ожидается: без ошибок, ничего не отправлено.
  4. Боевой первый прогон (засев): ожидается 0 сообщений.
  5. Скопировать unit-файлы в `/etc/systemd/system/`, выполнить `systemctl daemon-reload && systemctl enable --now docflow-feed.timer`.
- [ ] **Step 8: Проверка вживую.** Бэлла заводит тестовую задачу с процессом «аренда». В течение 10 минут сообщение приходит в 🏠. Переводит её в «Проверка» — приходит одна строка. Потом удаляет задачу — тишина.

### Task 2: Егор в чате — маршрутизация, пересылка, персона

**Files:**
- Create: `scripts/egor_docflow/egor_docflow.py`, `scripts/egor_docflow/test_egor_docflow.py`
- Modify (на сервере): `/home/agentbot/bots/egor/bot.py`: цикл getUpdates около строк 430–460 и `run_agent`; константы `PERSONA`, `ALLOWED_TOOLS`
- Modify (на сервере): `/home/agentbot/bots/egor/guard-write.sh`: разрешить запись в `created.jsonl` и `reminders.json`

**Interfaces:**
- Consumes: `CHAT_ID`, `THREADS`, `CREATED_FILE` из Task 1 (скопировать значения в `egor_docflow.py`, без импорта между каталогами).
- Produces:
  - `message_text(msg: dict) -> str | None`: `text` или `caption`; для пересланного добавляет шапку `Переслано от <имя>, <ДД.ММ.ГГГГ ЧЧ:ММ МСК>:` из `forward_origin`; файл или фото без подписи → `пересланный файл без текста: <file_name|фото>`; реплай → добавляет `В ответ на: «<текст исходного, до 500 знаков>»`;
  - `is_addressed_docflow(msg: dict) -> bool | None`: `None`, если сообщение не из `CHAT_ID` (тогда работает старая логика bot.py); `True` для топика one2one и для пересылки в b2c; в остальных топиках `None` (старая логика по имени, тегу или реплаю);
  - `topic_note(thread: int | None) -> str`: строка контекста для промпта («Ты в топике 🧾 b2c от компаний чата Документооборот…»).

- [ ] **Step 1: Тесты.**

```python
def test_one2one_topic_always_addressed(): assert ed.is_addressed_docflow(m(thread=T["one2one"], text="привет")) is True
def test_forward_in_b2c_addressed(): assert ed.is_addressed_docflow(m(thread=T["b2c"], text="x", forward=True)) is True
def test_forward_elsewhere_not_special(): assert ed.is_addressed_docflow(m(thread=T["rent"], text="x", forward=True)) is None
def test_other_chat_not_special(): assert ed.is_addressed_docflow(m(chat=-1003955423634, text="x")) is None
def test_forward_header_with_date_msk(): assert ed.message_text(m(text="Добрый день", forward=True, fwd_name="Ольга ОТП", fwd_date=1762850400)).startswith("Переслано от Ольга ОТП, 11.11.2025 11:40 МСК:")
def test_caption_used_when_no_text(): assert ed.message_text(m(caption="счёт")) == "счёт"
def test_file_without_caption(): assert ed.message_text(m(document={"file_name": "dogovor.pdf"}, forward=True, fwd_name="X", fwd_date=0)).endswith("пересланный файл без текста: dogovor.pdf")   # Review Focus 3
def test_reply_quotes_original(): assert "В ответ на: «ОТП Банк — 5 дней без движения" in ed.message_text(m(text="пинганула", reply_text="ОТП Банк — 5 дней без движения, этап подписание"))
def test_hidden_user_forward(): assert ed.message_text(m(text="x", forward=True, fwd_hidden="Анна")).startswith("Переслано от Анна,")
```

  `fwd_date=1762850400` подобрать так, чтобы ожидаемая строка совпадала: тест фиксирует формат, а не конкретное число.
- [ ] **Step 2:** `python3 -m pytest -q`. Ожидается: FAIL.
- [ ] **Step 3: Реализовать** `egor_docflow.py` по интерфейсам выше.
- [ ] **Step 4:** `python3 -m pytest -q`. Ожидается: PASS.
- [ ] **Step 5: Commit.**

```bash
git add scripts/egor_docflow
git commit -m "Егор: разбор сообщений чата документооборота (пересылки, 1-1, реплаи)"
```

- [ ] **Step 6: Правка bot.py на сервере.**
  1. Бэкап `bot.py.bak-20261111-docflow`, `cp` на сервере.
  2. Скопировать `egor_docflow.py` в `/home/agentbot/bots/egor/`.
  3. В цикле: `text = egor_docflow.message_text(msg)`. `addressed`: если `egor_docflow.is_addressed_docflow(msg)` не `None`, взять его, иначе старое выражение.
  4. В промпт прогона добавить `egor_docflow.topic_note(thread)`.
  5. `PERSONA` дополнить блоком «ДОКУМЕНТООБОРОТ»:
     - процессы доски и маппинг топиков;
     - 4 поля b2c и правила их заполнения дословно из раздела спеки «Кто, когда и как заполняет поля»;
     - этапы b2c;
     - правило «факт от человека — без переспроса»;
     - после создания задачи на доске дописать `{"page_id": …}` в `created.jsonl`;
     - клиентам не пишешь, оплату не отмечаешь;
     - фраза «ЧЕГО ТЫ НЕ ДЕЛАЕШЬ» сужается: продукты и сайт по-прежнему не трогает, но про программы и продукты отвечает по Озме.
  6. `ALLOWED_TOOLS`: добавить `Write/Edit(//home/agentbot/bots/egor/created.jsonl)` и `Write/Edit(//home/agentbot/bots/egor/reminders.json)`. `mcp__notion` уже даёт запись.
  7. `guard-write.sh`: те же два пути.
  8. `python3 -m py_compile bot.py && systemctl restart egor-bot`.
- [ ] **Step 7: Проверка вживую.**
  - В 💬 «сколько оплат по ЛАБ-4?» → Егор отвечает без обращения по имени.
  - В 🧾 переслать тестовое сообщение «от компании» → Егор показывает карточку с 4 полями и черновиком ответа. После «да» задача на доске создана, `created.jsonl` пополнился, лента через 10 минут о ней молчит.
  - В «GS Экономика» Егор по-прежнему молчит без обращения.

### Task 3: Календарь напоминаний `docflow_reminders`

**Files:**
- Create: `scripts/egor_docflow/docflow_reminders.py`, `scripts/egor_docflow/test_docflow_reminders.py`, `scripts/egor_docflow/reminders.json`

**Interfaces:**
- Produces:
  - `due_today(today: date, reminders: list[dict], done: set[str]) -> list[dict]`: каждый элемент `{"key": str, "text": str}`, где key = `"<id>:<YYYY-MM>"` (или `"<id>:<YYYY-Www>"` для еженедельных);
  - `shift_to_workday(d: date) -> date`: суббота и воскресенье → пятница.
- Формат `reminders.json`: список `{"id": str, "text": str, "rule": "monthly", "day": int | "last_workday", "window_end": int | null}` или `{"id", "text", "rule": "weekly", "weekday": 0}`. Стартовое содержимое — таблица календаря из спеки, 7 строк, текст дословно.

- [ ] **Step 1: Тесты.**

```python
def test_monthly_on_day(): assert ids(dr.due_today(date(2026,12,1), R, set())) == {"konsol_back:2026-12"}
def test_weekend_shifts_to_friday(): assert "orf_prep:2026-12" in ids(dr.due_today(date(2026,12,18), R, set()))   # 20.12.2026 — воскресенье (Review Focus 5)
def test_window_repeats_on_last_day(): assert "konsol_back:2026-12" in ids(dr.due_today(date(2026,12,4), R, set()))  # окно 1–5, 05.12 — суббота → пятница 04.12
def test_done_suppresses_repeat(): assert "konsol_back:2026-12" not in ids(dr.due_today(date(2026,12,4), R, {"konsol_back:2026-12"}))
def test_last_workday_of_month(): assert "ads_collect:2027-01" in ids(dr.due_today(date(2027,1,29), R, set()))       # 31.01.2027 — воскресенье
def test_weekly_monday(): assert "weekly:2026-W47" in ids(dr.due_today(date(2026,11,16), R, set()))
def test_nothing_on_plain_day(): assert dr.due_today(date(2026,11,12), R, set()) == []
```

- [ ] **Step 2:** pytest → FAIL. **Step 3:** реализовать. **Step 4:** pytest → PASS.
- [ ] **Step 5: Commit.**

```bash
git add scripts/egor_docflow/docflow_reminders.py scripts/egor_docflow/test_docflow_reminders.py scripts/egor_docflow/reminders.json
git commit -m "Егор: календарь напоминаний документооборота"
```

### Task 4: Утренняя сводка и гашение напоминаний

**Files:**
- Modify (на сервере): `/home/agentbot/bots/egor/bot.py`: перенести `scheduler()` и `orch_fire()` из `/home/agentbot/bots/lana/bot.py`, оставив одну задачу `digest`; добавить обработку «готово»
- Create (на сервере): `/home/agentbot/bots/egor/reminders.json` (из репо)

**Interfaces:**
- Consumes: `due_today`, `shift_to_workday` (Task 3); `THREADS["summary"]` (Task 1); `message_text` с цитатой реплая (Task 2).
- Produces: в `state.json` поля `"reminder_msgs": {message_id: key}` и `"reminders_done": [key, …]`.

- [ ] **Step 1: Тест гашения** в `test_docflow_reminders.py`:

```python
def test_done_reply_marks_key():
    st = {"reminder_msgs": {"501": "konsol_back:2026-12"}, "reminders_done": []}
    assert dr.apply_done_reply(st, reply_to_id=501, text="Готово!") is True
    assert st["reminders_done"] == ["konsol_back:2026-12"]
    assert dr.apply_done_reply(st, reply_to_id=501, text="а что именно?") is False
```

  `apply_done_reply(state: dict, reply_to_id: int, text: str) -> bool`. Сработку дают слова «готово» или «сделано» в любом регистре, с пунктуацией. Вызов идёт в bot.py до маршрутизации к агенту. При `True` Егор отвечает «✓ отметил» и модель не запускается.
- [ ] **Step 2:** pytest → FAIL. **Step 3:** реализовать в `docflow_reminders.py`. **Step 4:** pytest → PASS. **Step 5:** commit.
- [ ] **Step 6: Сводка в bot.py.**
  1. Бэкап `bot.py.bak-20261111-digest`.
  2. Запуск в будни в 09:45 МСК.
  3. Напоминания дня (`due_today`) отправляются отдельными сообщениями в топик summary самим bot.py, без модели; их message_id запоминаются в `reminder_msgs`.
  4. Затем запуск модели с промптом `ORCH_DOCFLOW_DIGEST_PROMPT` в `silent=False` и `thread=THREADS["summary"]`. Промпт:
     - открытые задачи доски с дедлайном сегодня/завтра и просроченные, по ответственным;
     - b2c по трём порогам Кати через поля «Дата запроса», «Последнее касание», «Этап b2c», плюс конец обучения из Озмы по «Ссылка на озму - продукт» (последнее занятие продукта);
     - b2c-задачи с пустыми полями — строкой «заполнить?»;
     - если всё в сроке — одна строка «по доске всё в сроке»;
     - каждая проблемная задача — отдельной строкой, чтобы на неё можно было ответить реплаем;
     - не дублировать счета к оплате и сверку (это делает Лана).
  5. `py_compile`, restart.
- [ ] **Step 7: Проверка вживую.**
  - Временно поставить время запуска на «через 2 минуты» → в 📋 приходят сводка и, если есть, напоминания. Вернуть 09:45.
  - Реплай «готово» на напоминание → «✓ отметил», ключ попадает в `reminders_done`.
  - Реплай «пинганула» на строку b2c → Егор сразу обновляет «Последнее касание» и отвечает одной строкой.

### Task 5: Срез «до» и запуск гипотезы (операционно, без кода)

- [ ] **Step 1:** В 💬 попросить Егора: «сними срез b2c-задач для гипотезы». Он показывает открытые b2c-задачи: этап, дни без движения, пустые поля. Здесь же предлагает дозаполнить 4 поля списком. После «да» заполняет.
- [ ] **Step 2:** После «да» Егор пишет срез комментарием в карточку гипотезы `40e612c762af8101b894c0c6446b583d`.
- [ ] **Step 3:** Обновить память: `reference_bots_lana_egor_taylor.md`, раздел «Бот Егор». Записать:
  - новый чат и id топиков;
  - docflow-feed: таймер и файлы;
  - сводку в 09:45;
  - `reminders.json`;
  - `created.jsonl`;
  - бэкапы.

## Порядок и зависимости

Task 0 → Task 1 → Task 2 → (Task 3 → Task 4) → Task 5. Task 3 можно писать параллельно с Task 1 и Task 2: это чистый модуль без внешних зависимостей.

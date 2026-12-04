#!/usr/bin/env python3
"""Ежедневная проверка рекламы и b2c в 10:00 → сообщения Кате в чат «Документооборот и точка» (бот Егора).

Без LLM: Озма (HTTP API, только чтение) + Notion (поле «Карточка в Озме» для ссылки на задачу) +
Bot API Егора. Одно сообщение на договор/документ; соответствие message_id → запись пишется в
MSG_FILE, его читает bot.py Егора при реплае. Запуск — systemd-таймер docflow-checks.timer (пн–пт 10:00).
Спека: docs/superpowers/specs/2026-11-11-egor-docflow-chat-design.md

CLI:
  python3 docflow_checks.py                    # боевой прогон за сегодня
  python3 docflow_checks.py --dry-run          # напечатать, что ушло бы; ничего не шлёт и не пишет
  python3 docflow_checks.py --date 2026-11-12  # прогон «как будто сегодня» эта дата
Нужны env: NOTION_TOKEN, BOT_TOKEN (бот Егора), опционально TG_PROXY.
"""
import argparse
import datetime
import html
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

import checks

CHAT_ID = os.environ.get("TG_CHAT_DOCFLOW", "")       # чат «Документооборот и точка»
NEEDED = (("TG_CHAT_DOCFLOW", CHAT_ID),)
THREAD_ADS, THREAD_B2C, THREAD_SUMMARY, THREAD_B2B = 7, 6, 3, 5
TASKS_DB = "38940f6e6dc341d79ce55c0ef6db79bc"          # «✏️ Документооборот и точка»
CARD_PROP = "Карточка в Озме"
STATUS_PROP, STAGE_PROP = "Status", "Этап b2c"        # поля доски, по ним гасим напоминания
CLOSED_STATUS = "Готово"                              # задача закрыта — напоминать нечего
UPD_SENT_STAGE = "УПД отправлен"                      # УПД уже отправлен — гасит только УПД-напоминание
# Поля доски для порогов движения b2c-задач (см. checks.stale_due)
PROCESS_PROP, COMPANY_PROP = "Процессы", "Компания"
REQUEST_PROP, TOUCH_PROP = "Дата запроса", "Последнее касание"
SENT_PROP, SIGNED_PROP, WAY_PROP = "Закрывающие: отправлены", "Закрывающие: подписаны", "Закрывающие: способ"
PRODUCT_PROP = "Ссылка на озму - продукт"      # b2b: по ней задача связана с продуктом в Озме
B2C_PROCESS, B2B_PROCESS = "b2c от компаний", "b2b клиенты"
OZMA_CARD = {"ad": "https://ozma.gogol.school/views/ad/ad_contract_form?id=%d",
             "b2c": "https://ozma.gogol.school/views/reports/offer_invoice_form_v2?id=%d",
             "b2b": "https://ozma.gogol.school/views/reports/b2b_contract_form?id=%d"}
CLAUDE_JSON = "/home/agentbot/.claude.json"            # креды ozma MCP (Keycloak password grant)
SABY = "https://online.sbis.ru"
SABY_CRED = os.path.expanduser("~/.config/saby-mcp/credentials.json")
SABY_DOC_TYPE = "ДокОтгрИсх"                           # исходящая отгрузка, она же УПД
SABY_DAYS = 400                                        # окно списка УПД: год с запасом
MSK = datetime.timezone(datetime.timedelta(hours=3))
COPY_MAX = 256                                         # лимит текста кнопки copy_text в Bot API
CAPTION_MAX = 1024                                     # лимит подписи к файлу в Bot API
ACT_SCHEMA, ACT_TEMPLATE = "ad", "ad_act"              # печатная форма акта рекламного договора
MSG_KEEP = 500
TEST_RE = re.compile(r"тест|рога и копыта", re.I)      # тестовые счета-оферты не проверяем

ADS_QUERY = (
    "SELECT c.id AS id, c.number AS number, c.channel_name AS channel_name, "
    "c.advertiser=>name_surname AS who, c.end_date AS end_date, c.post_removal_date AS post_removal_date, "
    "c.act_signed AS act_signed, c.tg_chat AS tg_chat, c.placement_url AS placement_url "
    "FROM ad.ad_contracts AS c WHERE c.contract_date >= '2026-01-01'::date ORDER BY c.end_date")
B2C_QUERY = (
    "SELECT o.id AS id, o.counterparty=>__main AS company, o.student_name AS student, "
    "o.action=>__main AS product, o.doc_type=>__main AS doc_type, o.upd_url AS upd_url, o.date_to AS date_to, "
    "o.date_from AS date_from, o.pay_date AS pay_date, o.signed_doc_url AS signed_doc_url, "
    # сумма нужна pay_due: без неё напоминания про подписание и оплату не срабатывали вовсе
    "o.amount AS amount, "
    "o.actions_for_contacts AS request, "
    # Факт оплаты, а не срок из карточки: проводки по заявке без признака «план».
    # Их вносят из выписки ежедневно (/bank), поэтому это и есть «сходить в банк».
    "(SELECT SUM(t.amount) FROM fin.transactions AS t WHERE t.request = o.actions_for_contacts "
    "AND t.is_plan = FALSE AND t.is_deleted = FALSE) AS paid, "
    "(SELECT MAX(a.action_datetime) FROM crm.actions AS a WHERE a.parent_action = o.action "
    "AND (a.class_status IS NULL OR a.class_status <> 5)) AS last_lesson, "
    "(SELECT MIN(a.action_datetime) FROM crm.actions AS a WHERE a.parent_action = o.action "
    "AND (a.class_status IS NULL OR a.class_status <> 5)) AS first_lesson "
    "FROM reports.offer_invoices AS o WHERE o.contract_date >= '2026-03-01'::date ORDER BY o.id")

# b2b: договоры живут в своей таблице, без upd_url и без заявки. Конец программы — позднейшая
# из «pl_end_date продукта» и «последнее занятие»: у лаборатории «Атона» занятия заведены
# только до ноября, а программа идёт до сентября 2027, и по последнему занятию она бы
# «закончилась». Факта оплаты здесь нет: проводок по b2b-продукту в fin.transactions не
# бывает, а в fin.economics нет ссылки на продукт, поэтому про оплату сводка молчит.
B2B_QUERY = (
    "SELECT c.id AS id, c.doc_number AS number, c.doc_type=>__main AS doc_type, "
    "c.company_name AS company_name, c.counterparty=>__main AS org, c.amount AS amount, "
    "c.product AS product, c.product=>__main AS product_name, c.pay_date AS pay_date, "
    "c.counterparty=>inn AS inn, c.executor AS executor, "
    "c.yandex_disk_folder AS folder, c.product=>action_datetime AS product_dt, "
    "c.product=>pl_end_date AS pl_end, "
    "(SELECT MAX(a.action_datetime) FROM crm.actions AS a WHERE a.parent_action = c.product) AS last_lesson "
    "FROM reports.b2b_contracts AS c WHERE c.contract_date >= '2026-06-01'::date ORDER BY c.id")

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
MSG_FILE = "/home/agentbot/bots/egor/check_msgs.json"



# ---------- СБИС: только список исходящих УПД ----------
# Факт «УПД сделан и отправлен» берём из ЭДО, а не из поля на доске: поле заполняют не всегда,
# и по пустому полю сводка 03.12.2026 звала бы по 26 договорам, из которых 16 давно отправлены.
# Это сокращённый клиент того же сервиса, что у бота upd-signed (там он с файлами и подписями).

SABY_TRIES = 3

# Трафик agentbot правилом iptables уходит в туннель wg-eu, а СБИС с него API не отдаёт:
# TCP и TLS поднимаются, а ответа нет до таймаута. В шелле выручает http(s)_proxy из
# /etc/environment, у юнита systemd переменных нет — 04.12.2026 на этом встал upd-signed.
SABY_PROXY = os.environ.get("SABY_PROXY", "")
_saby_opener = {"value": None}


def saby_open(req, timeout):
    """Запрос в СБИС через прокси из SABY_PROXY (пусто — напрямую)."""
    if _saby_opener["value"] is None:
        _saby_opener["value"] = urllib.request.build_opener(urllib.request.ProxyHandler(
            {"http": SABY_PROXY, "https": SABY_PROXY} if SABY_PROXY else {}))
    return _saby_opener["value"].open(req, timeout=timeout)


def _saby_rpc(url, method, params, session=None, tries=SABY_TRIES):
    """Команда СБИС с повтором на обрыве связи.

    СБИС на списке документов отдаёт заголовки и замолкает на минуты: 04.12.2026 прогон так
    падал на «The read operation timed out» и вместо сводки слал в чат предупреждение. Все
    методы здесь только читают, поэтому повтор безопасен; падаем, только если не повезло трижды.
    """
    head = {"Content-Type": "application/json-rpc;charset=utf-8", "Accept": "application/json",
            "User-Agent": "gogol-school-docflow-checks/1.0"}
    if session:
        head["X-SBISSessionID"] = session
    body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 0},
                      ensure_ascii=False).encode()
    for attempt in range(tries):
        try:
            with saby_open(urllib.request.Request(url, body, head), timeout=120) as r:
                d = json.load(r) if r.length != 0 else {}
            break
        except urllib.error.HTTPError as e:          # ответ пришёл: это не обрыв, не повторяем
            if e.code == 401:
                raise SabyUnauthorized(method)
            raise RuntimeError("СБИС ответил %s на %s" % (e.code, method))
        except (TimeoutError, urllib.error.URLError, ValueError) as e:
            if attempt == tries - 1:
                raise RuntimeError("СБИС не ответил на %s за %d попытки: %s" % (method, tries, e))
            time.sleep(10 * (attempt + 1))
    if "error" in d:
        raise RuntimeError("СБИС отказал на %s: %s" % (method, (d["error"] or {}).get("message")))
    return d.get("result")


class SabyUnauthorized(RuntimeError):
    pass


_sid = {"value": ""}


def _saby_session():
    if _sid["value"]:
        return _sid["value"]
    login = os.environ.get("SABY_LOGIN", "")
    password = os.environ.get("SABY_PASSWORD", "")
    account = os.environ.get("SABY_ACCOUNT", "")
    if (not login or not password) and os.path.exists(SABY_CRED):
        with open(SABY_CRED) as f:
            c = json.load(f)
        login, password = login or c.get("login", ""), password or c.get("password", "")
        account = account or c.get("account", "")
    if not login or not password:
        raise RuntimeError("нет доступа в СБИС: ни SABY_LOGIN/SABY_PASSWORD, ни " + SABY_CRED)
    p = {"Логин": login, "Пароль": password}
    if account:
        p["НомерАккаунта"] = account
    sid = _saby_rpc(SABY + "/auth/service/", "СБИС.Аутентифицировать", {"Параметр": p})
    if not isinstance(sid, str) or not sid:
        raise RuntimeError("СБИС вернул на аутентификацию не сессию")
    _sid["value"] = sid
    return sid


def _saby(method, params):
    for attempt in (1, 2):
        try:
            return _saby_rpc(SABY + "/service/?srv=1", method, params, _saby_session())
        except SabyUnauthorized:
            _sid["value"] = ""
            if attempt == 2:
                raise RuntimeError("СБИС не принял сессию на %s даже после входа заново" % method)


SABY_AMOUNT_RE = re.compile(r"=\s*([\d \u00a0\u202f]+[.,]\d{2})")


def _rev_date(obj):
    """Дата редакции вложения или документа. «Редакция» приходит то объектом, то списком."""
    rev = (obj or {}).get("Редакция")
    items = rev if isinstance(rev, list) else ([rev] if isinstance(rev, dict) else [])
    actual = [r for r in items if (r or {}).get("Актуален") == "Да"] or items
    dates = [_ru(((r or {}).get("ДатаВремя") or "")[:10]) for r in actual if r]
    dates = [d for d in dates if d]
    return max(dates) if dates else None


def saby_signed_at(doc_id):
    """Дата подписи контрагентом, или None. Читаем документ целиком — только когда это нужно.

    Подпись — это титул покупателя со ВХОДЯЩЕЙ подписью, а дата — дата его редакции. Оба
    места легко переврать: направление в СБИС пишется «Входящая» (не «Входящий»), а своей
    «ДатаВремя» у вложения нет. С ошибкой здесь сводка звала подписывать уже подписанное.
    """
    r = _saby("СБИС.ПрочитатьДокумент", {"Документ": {"Идентификатор": doc_id}}) or {}
    full = r.get("Документ") if isinstance(r, dict) and "Документ" in r else r
    best = None
    for a in (full or {}).get("Вложение") or []:
        if (a.get("Тип") or "") not in ("УпдСчфДопПокуп", "УпдДопПокуп"):
            continue
        if not any((sg or {}).get("Направление") == "Входящая" for sg in a.get("Подпись") or []):
            continue
        at = _rev_date(a) or datetime.date.today()
        if best is None or at > best:
            best = at
    return best


def _saby_counterparty_inn(doc):
    """ИНН контрагента: у юрлица он в «СвЮЛ», у ИП — в «СвИП»/«СвФЛ»."""
    c = doc.get("Контрагент") or {}
    for key in ("СвЮЛ", "СвИП", "СвФЛ", "СвОП"):
        part = c.get(key)
        if isinstance(part, dict) and (part.get("ИНН") or "").strip():
            return part["ИНН"].strip()
    return (c.get("ИНН") or "").strip()


def saby_upd_sent(today):
    """Отправленные исходящие УПД: {(ИНН, сумма): {«number», «date»}}.

    Суммы в списке документов нет, но она есть в названии вложения титула продавца
    («Счет-фактура и УПД 05.10.26 № 5/10/0002 = 340 000.00 в т.ч. НДС …») — её и разбираем.
    Связка «ИНН + сумма» точная: у КРОКа и «Атона» по три договора на одного контрагента,
    и только сумма отличает, по какому из них УПД уже сделан.
    """
    flt = {"Тип": SABY_DOC_TYPE,
           "ДатаС": (today - datetime.timedelta(days=SABY_DAYS)).strftime("%d.%m.%Y"),
           "ДатаПо": today.strftime("%d.%m.%Y")}
    out, page = {}, 0
    while True:
        # 100, а не предельные 200: чем легче ответ, тем меньше шансов, что СБИС замолчит на
        # полпути и прогон упадёт по таймауту чтения
        flt["Навигация"] = {"Страница": page, "РазмерСтраницы": 100, "ЕстьЕще": True}
        r = _saby("СБИС.СписокДокументов", {"Фильтр": flt}) or {}
        docs = r.get("Документ") or []
        for d in docs:
            inn = _saby_counterparty_inn(d)
            if not inn:
                continue
            for a in d.get("Вложение") or []:
                m = SABY_AMOUNT_RE.search(a.get("Название") or "")
                if not m:
                    continue
                amount = float(re.sub(r"[ \u00a0\u202f]", "", m.group(1)).replace(",", "."))
                out.setdefault((inn, round(amount, 2)), {"number": d.get("Номер") or "",
                                                         "date": d.get("Дата") or "",
                                                         "id": d.get("Идентификатор") or ""})
        if not docs or not (r.get("Навигация") or {}).get("ЕстьЕще"):
            return out
        page += 1


# ---------- Озма ----------

_token = {"value": None, "until": 0.0}


def _ozma_headers():
    with open(CLAUDE_JSON) as f:
        return json.load(f)["mcpServers"]["ozma"]["headers"]


def _ozma_token(h):
    if _token["value"] and time.time() < _token["until"]:
        return _token["value"]
    data = urllib.parse.urlencode({"grant_type": "password", "client_id": h["X-Ozma-Client-ID"],
                                   "client_secret": h["X-Ozma-Client-Secret"],
                                   "username": h["X-Ozma-Username"], "password": h["X-Ozma-Password"]}).encode()
    with urllib.request.urlopen(urllib.request.Request(h["X-Ozma-Auth-URL"], data=data), timeout=60) as r:
        _token.update(value=json.load(r)["access_token"], until=time.time() + 250)
    return _token["value"]


def ozma_rows(query):
    h = _ozma_headers()
    url = h["X-Ozma-URL"].rstrip("/") + "/views/anonymous/entries?" + urllib.parse.urlencode({"__query": query})
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + _ozma_token(h)})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.load(r)
    cols = [c["name"] for c in d["info"]["columns"]]
    return [dict(zip(cols, [v.get("value") for v in row["values"]])) for row in d["result"]["rows"]]


def ozma_document(schema, template, filename, args):
    """Печатная форма Озмы — та же ручка, что кнопка «Акт (PDF)» в карточке договора. → bytes."""
    h = _ozma_headers()
    u = urllib.parse.urlsplit(h["X-Ozma-URL"])
    url = "%s://%s/report-generator/api/ozma/%s/%s/generate/%s?%s" % (
        u.scheme, u.netloc, schema, template, urllib.parse.quote(filename, safe=""),
        urllib.parse.urlencode(args))
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + _ozma_token(h)})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


def _date(v):
    return datetime.date.fromisoformat(v[:10]) if v else None


def load_ads():
    return ozma_rows(ADS_QUERY)


def load_b2c():
    return [r for r in ozma_rows(B2C_QUERY)
            if not TEST_RE.search("%s %s" % (r.get("company") or "", r.get("student") or ""))]


def load_b2b():
    rows = ozma_rows(B2B_QUERY)
    return [r for r in rows
            if not TEST_RE.search("%s %s %s" % (r.get("company_name") or "", r.get("org") or "",
                                                r.get("product_name") or ""))]


def _lesson_date(value):
    """Дата занятия (UTC → по МСК), или None."""
    if not value:
        return None
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(MSK).date()


def program_end(r):
    """Последнее занятие продукта (UTC → дата по МСК), иначе date_to документа."""
    return _lesson_date(r.get("last_lesson")) or checks.parse_ru_date(r.get("date_to"))


def _ru(s):
    """«05.10.2026» → date, или None."""
    try:
        return datetime.datetime.strptime((s or "")[:10], "%d.%m.%Y").date()
    except ValueError:
        return None


_signed = {}


def _signed_cached(upd):
    """Подпись по документу СБИС; читаем не больше одного раза за прогон."""
    doc_id = upd.get("id") or ""
    if not doc_id:
        return datetime.date.today()        # не знаем, подписан ли, — молчим
    if doc_id not in _signed:
        try:
            _signed[doc_id] = saby_signed_at(doc_id)
        except Exception as e:                                 # noqa: BLE001
            sys.stderr.write("не прочитала подпись по документу %s: %s\n" % (doc_id, e))
            _signed[doc_id] = datetime.date.today()            # не знаем — молчим
    return _signed[doc_id]


def b2b_end(r):
    """Конец b2b-программы: позднейшая из «pl_end_date продукта» и «последнее занятие».

    По занятиям нельзя: у лаборатории «Атона» заведены только занятия до ноября, а программа
    идёт до сентября 2027. По pl_end_date одной нельзя тоже — её иногда ставят на день старта.
    """
    dates = [_date(r.get("pl_end")),
             _lesson_date(r.get("last_lesson")) or _lesson_date(r.get("product_dt"))]
    dates = [d for d in dates if d]
    return max(dates) if dates else None


def program_start(r):
    """Первое занятие продукта (UTC → дата по МСК), иначе date_from документа."""
    return _lesson_date(r.get("first_lesson")) or checks.parse_ru_date(r.get("date_from"))


# ---------- Notion ----------

def notion(method, path, body=None, tries=5):
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(tries):
        req = urllib.request.Request(
            "https://api.notion.com/v1" + path, data=data, method=method,
            headers={"Authorization": "Bearer " + os.environ["NOTION_TOKEN"],
                     "Notion-Version": "2022-06-28", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < tries - 1:
                time.sleep(float(e.headers.get("Retry-After") or 2 ** attempt))
                continue
            raise


def notion_pages_with_card():
    out, cursor = [], None
    while True:
        body = {"page_size": 100, "filter": {"property": CARD_PROP, "url": {"is_not_empty": True}}}
        if cursor:
            body["start_cursor"] = cursor
        d = notion("POST", "/databases/%s/query" % TASKS_DB, body)
        out.extend(d.get("results", []))
        if not d.get("has_more"):
            return out
        cursor = d.get("next_cursor")


def notion_links():
    """{"ad:<id>" | "b2c:<id>": {"url", "status", "stage"}} по полю «Карточка в Озме»."""
    links = {}
    for p in notion_pages_with_card():
        if p.get("archived") or p.get("in_trash"):
            continue
        props = p.get("properties") or {}
        card = (props.get(CARD_PROP) or {}).get("url") or ""
        m = re.search(r"[?&]id=(\d+)", card)
        if not m:
            continue
        kind = "ad" if "/views/ad/" in card else ("b2c" if "/views/reports/offer_invoice" in card else None)
        if kind:
            links["%s:%s" % (kind, m.group(1))] = {
                "url": p["url"],
                "status": ((props.get(STATUS_PROP) or {}).get("status") or {}).get("name") or "",
                "stage": ((props.get(STAGE_PROP) or {}).get("select") or {}).get("name") or ""}
    return links


def _title(props):
    """Название задачи: ищем свойство типа title, а не имя «Задачи» — его могут переименовать."""
    for prop in (props or {}).values():
        if (prop or {}).get("type") == "title":
            return "".join(x.get("plain_text") or "" for x in prop.get("title") or []).strip()
    return ""


def _text(prop):
    return "".join(x.get("plain_text") or "" for x in (prop or {}).get("rich_text") or []).strip()


def _date_prop(prop):
    return _date(((prop or {}).get("date") or {}).get("start"))


def _card_id(prop, mark):
    """id из url-поля задачи: «…/b2b_product_form?id=12575» → 12575. Не та вьюха — None."""
    url = (prop or {}).get("url") or ""
    m = re.search(r"[?&]id=(\d+)", url)
    return int(m.group(1)) if m and mark in url else None


def notion_open_tasks():
    """Открытые задачи доски процессов b2c и b2b — для порогов движения, подписей и b2b-УПД.

    Фильтруем по статусу на стороне Notion, а процесс проверяем здесь: поле «Процессы»
    на доске живёт как multi_select, но при его смене на select фильтр молча вернул бы
    ноль задач — проверка перестала бы напоминать, и никто бы этого не заметил.
    """
    out, cursor = [], None
    while True:
        body = {"page_size": 100,
                "filter": {"property": STATUS_PROP, "status": {"does_not_equal": CLOSED_STATUS}}}
        if cursor:
            body["start_cursor"] = cursor
        d = notion("POST", "/databases/%s/query" % TASKS_DB, body)
        for p in d.get("results") or []:
            if p.get("archived") or p.get("in_trash"):
                continue
            props = p.get("properties") or {}
            raw = props.get(PROCESS_PROP) or {}
            names = [x.get("name") for x in (raw.get("multi_select") or [])]
            if raw.get("select"):
                names.append((raw["select"] or {}).get("name"))
            process = (B2C_PROCESS if B2C_PROCESS in names
                       else (B2B_PROCESS if B2B_PROCESS in names else None))
            if not process:
                continue
            out.append({
                "id": p["id"],
                "url": p.get("url") or "",
                "title": _title(props),
                "company": _text(props.get(COMPANY_PROP)),
                "process": process,
                "stage": ((props.get(STAGE_PROP) or {}).get("select") or {}).get("name") or "",
                "request": _date_prop(props.get(REQUEST_PROP)),
                "touch": _date_prop(props.get(TOUCH_PROP)),
                "sent": _date_prop(props.get(SENT_PROP)),
                "signed": _date_prop(props.get(SIGNED_PROP)),
                "way": ((props.get(WAY_PROP) or {}).get("select") or {}).get("name") or "",
                "product": _card_id(props.get(PRODUCT_PROP), "b2b_product_form")})
        if not d.get("has_more"):
            return out
        cursor = d.get("next_cursor")


def notion_b2b_products():
    """ID продуктов Озмы по ВСЕМ b2b-задачам доски, включая закрытые.

    notion_open_tasks отдаёт только незакрытые — по ним считаются пороги. Но «задачи на
    доске нет» так решать нельзя: у договоров, где задачу уже закрыли (АРД-Отель, SoftLine),
    сводка писала «задачи нет» и звала подписывать заново. Здесь — закрытые задачи, их
    product-id объединяем с открытыми.
    """
    out, cursor = set(), None
    while True:
        body = {"page_size": 100,
                "filter": {"property": STATUS_PROP, "status": {"equals": CLOSED_STATUS}}}
        if cursor:
            body["start_cursor"] = cursor
        d = notion("POST", "/databases/%s/query" % TASKS_DB, body)
        for p in d.get("results") or []:
            if p.get("archived") or p.get("in_trash"):
                continue
            pid = _card_id((p.get("properties") or {}).get(PRODUCT_PROP), "b2b_product_form")
            if pid:
                out.add(pid)
        if not d.get("has_more"):
            return out
        cursor = d.get("next_cursor")


def task_closed(task, upd_only=False):
    """Задача на доске закрыта и напоминать по ней не надо.

    Срок считается по Озме, но закрывают задачу руками на доске: статус «Готово» гасит любое
    напоминание, этап «УПД отправлен» — только напоминание про УПД. Задачи нет (поле «Карточка
    в Озме» не заполнено) — ничего не гасим, иначе потеряем документ целиком.
    """
    if not task:
        return False
    if task.get("status") == CLOSED_STATUS:
        return True
    return upd_only and task.get("stage") == UPD_SENT_STAGE


# ---------- Telegram ----------

def tg(method, body):
    proxy = os.environ.get("TG_PROXY", "")
    opener = urllib.request.build_opener(
        *([urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []))
    data = urllib.parse.urlencode(body).encode()
    with opener.open("https://api.telegram.org/bot%s/%s" % (os.environ["BOT_TOKEN"], method), data, timeout=30) as r:
        d = json.load(r)
    if not d.get("ok"):
        raise RuntimeError("Telegram %s не ok: %s" % (method, d.get("description")))
    return d


def tg_file(method, fields, content, filename):
    """Как tg(), но multipart: files-поле document — готовый файл в памяти."""
    boundary = "----docflow%d" % time.time_ns()
    body = b""
    for k, v in fields.items():
        body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                 % (boundary, k, v)).encode()
    body += ("--%s\r\nContent-Disposition: form-data; name=\"document\"; filename=\"%s\"\r\n"
             "Content-Type: application/pdf\r\n\r\n" % (boundary, filename)).encode() + content
    body += ("\r\n--%s--\r\n" % boundary).encode()
    proxy = os.environ.get("TG_PROXY", "")
    opener = urllib.request.build_opener(
        *([urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []))
    req = urllib.request.Request("https://api.telegram.org/bot%s/%s" % (os.environ["BOT_TOKEN"], method),
                                 body, {"Content-Type": "multipart/form-data; boundary=" + boundary})
    with opener.open(req, timeout=120) as r:
        d = json.load(r)
    if not d.get("ok"):
        raise RuntimeError("Telegram %s не ok: %s" % (method, d.get("description")))
    return d


def send(thread, html_text, copy, doc=None, doc_name=None):
    """Сообщение в топик (акт — файлом с подписью); кнопка «Скопировать», если текст влезает в лимит.
    → message_id того сообщения, на которое отвечают реплаем."""
    body = {"chat_id": CHAT_ID, "message_thread_id": thread, "parse_mode": "HTML",
            "disable_web_page_preview": "true"}
    if copy and len(copy) <= COPY_MAX:
        body["reply_markup"] = json.dumps(
            {"inline_keyboard": [[{"text": "Скопировать текст", "copy_text": {"text": copy}}]]}, ensure_ascii=False)
    if doc and len(html_text) <= CAPTION_MAX:
        return tg_file("sendDocument", dict(body, caption=html_text), doc, doc_name)["result"]["message_id"]
    mid = tg("sendMessage", dict(body, text=html_text))["result"]["message_id"]
    if doc:   # подпись не влезла — акт отдельным файлом реплаем на напоминание
        tg_file("sendDocument", {"chat_id": CHAT_ID, "message_thread_id": thread,
                                 "reply_to_message_id": mid}, doc, doc_name)
    return mid


# ---------- состояние ----------

def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ---------- прогон ----------


# ---------- задача на доске, которой нет ----------
# «задача в Notion не связана» в напоминании значит, что дело нигде не ведётся: Бэлла
# 03.12.2026 попросила, чтобы Егор такую задачу создавал сам, а не просто сообщал о ней.
# Чек-лист — как в шаблоне доски «Оплата от компании курса b2c» (Notion REST шаблоны не умеет).
B2C_CHECKLIST = (
    "Убрать лимит по ссылке",
    "Списаться с контактным лицом и получить карточку организации",
    "Подготовить договор или счет-оферту",
    "Сделать счет по инструкции",
    "Согласовать с Бэллой договор и счет",
    "Согласовать с контрагентом договор и счет",
    "Получить оплату (аванс)",
    "Сказать Нике, чтобы внесла оплату в СРМ",
    "Получить оригиналы или подписаться в ЭДО",
    "Сделать акт и согласовать с Бэллой",
    "Подписать акт с контрагентом",
    "Выгрузить все сканы документов/или доки из ЭДО на яндекс диск",
)


def b2c_task_title(d):
    """«АльфаСтрахование/HEAD11/Гусарова» — как у задач, которые заводят руками."""
    code = ((d.get("product") or "").split() or [""])[0]
    surname = ((d.get("student") or "").split() or [""])[0]
    parts = [d.get("company") or "компания", code, surname]
    return "/".join(x for x in parts if x)


def create_b2c_task(d, stage):
    """Создать задачу на доске по счёту-оферте и вернуть её url (или None, если не вышло)."""
    props = {
        "Задачи": {"title": [{"text": {"content": b2c_task_title(d)[:200]}}]},
        STATUS_PROP: {"status": {"name": "В работе"}},
        CARD_PROP: {"url": OZMA_CARD["b2c"] % d["id"]},
        PROCESS_PROP: {"multi_select": [{"name": B2C_PROCESS}]},
    }
    if d.get("company"):
        props[COMPANY_PROP] = {"rich_text": [{"text": {"content": d["company"][:2000]}}]}
    if stage:
        props[STAGE_PROP] = {"select": {"name": stage}}
    body = {"parent": {"database_id": TASKS_DB}, "properties": props,
            "children": [{"object": "block", "type": "to_do",
                          "to_do": {"rich_text": [{"text": {"content": t}}], "checked": False}}
                         for t in B2C_CHECKLIST]}
    try:
        page = notion("POST", "/pages", body)
    except Exception:                                      # noqa: BLE001
        traceback.print_exc()
        return None
    return "https://app.notion.com/p/" + (page.get("id") or "").replace("-", "")


def _items(today, last_sent, links, templates, tasks=(), make_task=None, known_products=()):
    """Что отправить сегодня: [(ключ, топик, html, copy, запись для MSG_FILE)].

    make_task(d, stage) — создать задачу на доске для документа, у которого её нет,
    и вернуть её url. В --dry-run и в тестах не передаётся: тогда ничего не создаём.
    """
    out = []
    for c in load_ads():
        c = dict(c, end_date=_date(c.get("end_date")), post_removal_date=_date(c.get("post_removal_date")))
        key = "ad:%d" % c["id"]
        task = links.get(key)
        if task_closed(task):
            continue
        prev = _date(last_sent.get(key))
        due = checks.ad_due(c, today, prev)
        if not due:
            continue
        ozma, nurl = OZMA_CARD["ad"] % c["id"], (task or {}).get("url")
        text, copy = checks.format_ad(c, due, nurl, ozma, templates, repeat=prev is not None)
        # акт нужен — прикладываем к напоминанию готовый PDF из Озмы, чтобы Кате было что отправить
        doc = (ACT_SCHEMA, ACT_TEMPLATE, checks.act_filename(c), {"id": c["id"]}) if due["need_act"] else None
        out.append((key, THREAD_ADS, text, copy, {"kind": "ad", "id": c["id"], "ozma": ozma, "notion": nurl,
                                                  "label": "%s %s" % (c.get("number") or "", c.get("channel_name") or "")},
                    doc))
    for d in load_b2c():
        task = links.get("b2c:%d" % d["id"])
        if task_closed(task):
            continue
        upd_sent = task_closed(task, upd_only=True)
        d = dict(d, end=program_end(d), start=program_start(d), pay_date=_date(d.get("pay_date")),
                 request=(d.get("request") or {}).get("id") if isinstance(d.get("request"), dict) else d.get("request"),
                 paid=float(d.get("paid") or 0))
        ozma, nurl = OZMA_CARD["b2c"] % d["id"], (task or {}).get("url")
        label = "%s — %s" % (d.get("company") or "", d.get("student") or "")
        created = False
        if not nurl and make_task:
            # этап ставим по тому, что уже верно про документ: деньги пришли — «обучение»,
            # нет — «оплата»; дальше этап ведёт Катя и сам upd-signed
            nurl = make_task(d, "обучение" if checks.paid_in_full(dict(d, today=today)) else "оплата")
            created = bool(nurl)
        ref = {"kind": "b2c", "id": d["id"], "ozma": ozma, "notion": nurl, "label": label}
        made = "\nЗадачи на доске не было — создала: " + nurl if created else ""
        # УПД после окончания программы и подписание с оплатой до старта — независимые напоминания,
        # у каждого свой ключ в last_sent, чтобы одно не гасило другое
        due = checks.b2c_due(d, today, _date(last_sent.get("b2c:%d" % d["id"])))
        if due and not upd_sent:
            out.append(("b2c:%d" % d["id"], THREAD_B2C, checks.format_b2c(d, due, nurl, ozma) + made,
                        None, dict(ref), None))
        pay = checks.pay_due(d, today, _date(last_sent.get("pay:%d" % d["id"])))
        if pay:
            out.append(("pay:%d" % d["id"], THREAD_B2C,
                        checks.format_pay(d, pay, nurl, ozma) + ("" if due and not upd_sent else made),
                        None, dict(ref), None))
    # Пороги движения по доске. Идут после документов: сначала то, где есть срок и бумага,
    # потом то, где задача просто стоит. Ключ — id страницы Notion, у Озмы его может не быть.
    #
    # Берём не больше STALE_MAX задач за день, самые застоявшиеся вперёд: открытых b2c-задач
    # на доске второй десяток, и вывалить их все в один топик — значит, что их перестанут
    # читать. Отправленные молчат STALE_REPEAT рабочих дней, поэтому остальные доходят
    # в следующие дни сами.
    # Задача, по которой сегодня уже ушло напоминание по документу, вторую строку не получает:
    # «оплатить до старта» и «этап оплата без движения» — это одно и то же дело, и в топике
    # они выглядели бы двумя разными напоминаниями.
    already = {ref.get("notion") for _k, _th, _t, _c, ref, _d in out if ref.get("notion")}
    # Закрывающие отправлены, а подписанных нет — по обоим процессам, b2c и b2b. Эта проверка
    # идёт до порогов движения: этап «УПД отправлен» stale_due пропускает, и до 03.12.2026
    # документ, ушедший в ЭДО, не видел никто.
    for t in tasks:
        key = "sign:%s" % t["id"]
        due = checks.sign_due(t, today, _date(last_sent.get(key)))
        if not due:
            continue
        thread = THREAD_B2B if t.get("process") == B2B_PROCESS else THREAD_B2C
        out.append((key, thread, checks.format_sign(t, due, t.get("url")), None,
                    {"kind": "task", "id": t["id"], "ozma": None, "notion": t.get("url"),
                     "label": t.get("title") or t.get("company") or ""}, None))
        already.add(t.get("url"))
    stale = []
    for t in tasks:
        if t.get("url") in already or t.get("process") != B2C_PROCESS:
            continue
        key = "stale:%s" % t["id"]
        due = checks.stale_due(t, today, _date(last_sent.get(key)))
        if due:
            stale.append((key, t, due))
    stale.sort(key=lambda x: (-x[2]["days"], x[1].get("title") or ""))
    for key, t, due in stale[:checks.STALE_MAX]:
        out.append((key, THREAD_B2C, checks.format_stale(t, due, t.get("url")), None,
                    {"kind": "task", "id": t["id"], "ozma": None, "notion": t.get("url"),
                     "label": t.get("title") or t.get("company") or ""}, None))
    # b2b: одна сводка в топик 🏢 — по каким договорам нужно сделать и отправить УПД.
    # Не напоминание на каждый договор: так решила Бэлла 03.12.2026.
    by_product = {t["product"]: t for t in tasks if t.get("process") == B2B_PROCESS and t.get("product")}
    # «задача есть» считаем по открытым И закрытым задачам, иначе закрытые выглядят как «нет»
    known = set(known_products) | set(by_product)
    b2b_items, b2b_waiting, key = [], [], "b2b:digest"
    if not (last_sent.get(key) and _date(last_sent[key]) == today):
        # СБИС недоступен — сводку пропускаем, остальные напоминания уходят как обычно:
        # без факта из ЭДО сводка позвала бы по всем договорам, включая отправленные
        try:
            upd_sent = saby_upd_sent(today)
        except Exception as e:                                  # noqa: BLE001
            sys.stderr.write("сводка b2b пропущена, СБИС не ответил: %s\n" % e)
            upd_sent = None
        for c in (load_b2b() if upd_sent is not None else []):
            task = by_product.get(c.get("product"))
            upd = upd_sent.get(((c.get("inn") or "").strip(), round(float(c.get("amount") or 0), 2)))
            due = checks.b2b_upd_needed(
                dict(c, end=b2b_end(c), sent=(task or {}).get("sent"), upd=upd), today)
            if not due:
                # УПД есть, задачи нет — проверяем, не висит ли он без подписи: такие договоры
                # не видит ни sign_due (он по доске), ни первая часть сводки
                if upd and c.get("product") not in known and b2b_end(c):
                    wait = checks.b2b_sign_waiting(
                        dict(upd_sent=_ru(upd.get("date")), upd_signed=_signed_cached(upd),
                             task=None), today)
                    if wait:
                        b2b_waiting.append({
                            "company": c.get("company_name") or c.get("org") or "",
                            "number": c.get("number") or "", "amount": c.get("amount"),
                            "upd": upd.get("number") or "", "wait": wait})
                continue
            b2b_items.append({
                "title": (task or {}).get("title") or c.get("company_name") or c.get("org") or "",
                "url": (task or {}).get("url") or "", "company": c.get("company_name") or c.get("org") or "",
                "number": c.get("number") or "", "amount": c.get("amount"),
                "executor": c.get("executor") or "",
                "no_task": c.get("product") not in known,
                "ozma": OZMA_CARD["b2b"] % c["id"], "due": due})
    if b2b_items or b2b_waiting:
        out.append((key, THREAD_B2B, checks.format_b2b_digest(b2b_items, b2b_waiting), None,
                    {"kind": "b2b_digest", "id": None, "ozma": None, "notion": None,
                     "label": "сводка b2b: УПД по %d договорам" % len(b2b_items)}, None))
    return out


def run(today, dry_run=False, only=None):
    """only — послать не всё, а один пункт по ключу (например «b2b:digest»).

    Нужно, когда часть сводки не ушла в свой час: 04.12.2026 блок b2b пропустили, потому что
    СБИС не отвечал, и досылали его отдельно — остальные напоминания при этом трогать нечем.
    """
    state = load_json(STATE_FILE, {"last_sent": {}})
    last_sent = state.setdefault("last_sent", {})
    with open(os.path.join(HERE, "templates.json"), encoding="utf-8") as f:
        templates = json.load(f)
    items = _items(today, last_sent, notion_links(), templates, notion_open_tasks(),
                   make_task=None if dry_run else create_b2c_task,
                   known_products=notion_b2b_products())
    if only:
        items = [i for i in items if i[0] == only]
    log, failed = [], 0
    msgs = load_json(MSG_FILE, {}) if not dry_run else {}
    for key, thread, text, copy, ref, doc in items:
        log.append("%s → топик %d%s" % (ref["label"], thread, " + акт" if doc else ""))
        if dry_run:
            continue
        content, name = None, None
        if doc:
            try:
                content, name = ozma_document(doc[0], doc[1], doc[2], doc[3]), doc[2]
            except Exception:   # акт не собрался — напоминание всё равно уходит, без файла
                traceback.print_exc()
        try:
            mid = send(thread, text, copy, content, name)
        except Exception:
            traceback.print_exc()
            failed += 1
            continue
        last_sent[key] = today.isoformat()
        msgs[str(mid)] = ref
        for old in list(msgs)[:-MSG_KEEP]:
            del msgs[old]
        save_json(STATE_FILE, state)
        save_json(MSG_FILE, msgs)
        time.sleep(0.5)   # не упираться в лимит Telegram на сообщения в группу
    if failed:
        raise RuntimeError("не отправлено сообщений: %d" % failed)
    return log


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--date")
    ap.add_argument("--only", help="послать только пункт с этим ключом, например b2b:digest")
    a = ap.parse_args(argv)
    today = datetime.date.fromisoformat(a.date) if a.date else datetime.datetime.now(MSK).date()
    try:
        log = run(today, dry_run=a.dry_run, only=a.only)
    except Exception as e:
        traceback.print_exc()
        if not a.dry_run:
            try:
                tg("sendMessage", {"chat_id": CHAT_ID, "message_thread_id": THREAD_SUMMARY,
                                   "text": "⚠️ Проверка рекламы и b2c в 10:00 прошла с ошибкой: " + html.escape(str(e))[:300],
                                   "parse_mode": "HTML"})
            except Exception:
                traceback.print_exc()
        return 1
    for line in log:
        print(("[dry-run] " if a.dry_run else "") + line)
    print("итого: %d" % len(log))
    return 0


def require_env():
    """Публичный репозиторий: id чатов и людей живут в .env, не в коде.
    Список переменных и к какому .env на сервере они относятся — scripts/.env.example."""
    missing = [n for n, v in NEEDED if not v]
    if missing:
        sys.exit("нет переменных окружения: %s — см. scripts/.env.example"
                 % ", ".join(missing))


if __name__ == "__main__":
    require_env()
    sys.exit(main())

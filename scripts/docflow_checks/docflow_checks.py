#!/usr/bin/env python3
"""Ежедневная проверка рекламы и b2c в 10:00 → сообщения Кате в чат «Документооборот и точка» (бот Егора).

Без LLM: Озма (HTTP API, только чтение) + Notion (поле «Карточка в Озме» для ссылки на задачу) +
Bot API Егора. Одно сообщение на договор/документ; соответствие message_id → запись пишется в
MSG_FILE, его читает bot.py Егора при реплае. Запуск — systemd-таймер docflow-checks.timer (пн–пт 10:00).
Спека: docs/superpowers/specs/2026-11-11-egor-daily-checks-ads-b2c-design.md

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

CHAT_ID = -1004340296419
THREAD_ADS, THREAD_B2C, THREAD_SUMMARY = 7, 6, 3
TASKS_DB = "38940f6e6dc341d79ce55c0ef6db79bc"          # «✏️ Документооборот и точка»
CARD_PROP = "Карточка в Озме"
STATUS_PROP, STAGE_PROP = "Status", "Этап b2c"        # поля доски, по ним гасим напоминания
CLOSED_STATUS = "Готово"                              # задача закрыта — напоминать нечего
UPD_SENT_STAGE = "УПД отправлен"                      # УПД уже отправлен — гасит только УПД-напоминание
# Поля доски для порогов движения b2c-задач (см. checks.stale_due)
PROCESS_PROP, COMPANY_PROP = "Процессы", "Компания"
REQUEST_PROP, TOUCH_PROP = "Дата запроса", "Последнее касание"
B2C_PROCESS = "b2c от компаний"
OZMA_CARD = {"ad": "https://ozma.gogol.school/views/ad/ad_contract_form?id=%d",
             "b2c": "https://ozma.gogol.school/views/reports/offer_invoice_form_v2?id=%d"}
CLAUDE_JSON = "/home/agentbot/.claude.json"            # креды ozma MCP (Keycloak password grant)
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
    "(SELECT MAX(a.action_datetime) FROM crm.actions AS a WHERE a.parent_action = o.action "
    "AND (a.class_status IS NULL OR a.class_status <> 5)) AS last_lesson, "
    "(SELECT MIN(a.action_datetime) FROM crm.actions AS a WHERE a.parent_action = o.action "
    "AND (a.class_status IS NULL OR a.class_status <> 5)) AS first_lesson "
    "FROM reports.offer_invoices AS o WHERE o.contract_date >= '2026-03-01'::date ORDER BY o.id")

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
MSG_FILE = "/home/agentbot/bots/egor/check_msgs.json"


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


def _lesson_date(value):
    """Дата занятия (UTC → по МСК), или None."""
    if not value:
        return None
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(MSK).date()


def program_end(r):
    """Последнее занятие продукта (UTC → дата по МСК), иначе date_to документа."""
    return _lesson_date(r.get("last_lesson")) or checks.parse_ru_date(r.get("date_to"))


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


def notion_b2c_open():
    """Открытые задачи доски с процессом «b2c от компаний» — для порогов движения.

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
            if B2C_PROCESS not in names:
                continue
            out.append({
                "id": p["id"],
                "url": p.get("url") or "",
                "title": _title(props),
                "company": _text(props.get(COMPANY_PROP)),
                "stage": ((props.get(STAGE_PROP) or {}).get("select") or {}).get("name") or "",
                "request": _date_prop(props.get(REQUEST_PROP)),
                "touch": _date_prop(props.get(TOUCH_PROP))})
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

def _items(today, last_sent, links, templates, tasks=()):
    """Что отправить сегодня: [(ключ, топик, html, copy, запись для MSG_FILE)]."""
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
        d = dict(d, end=program_end(d), start=program_start(d), pay_date=_date(d.get("pay_date")))
        ozma, nurl = OZMA_CARD["b2c"] % d["id"], (task or {}).get("url")
        label = "%s — %s" % (d.get("company") or "", d.get("student") or "")
        ref = {"kind": "b2c", "id": d["id"], "ozma": ozma, "notion": nurl, "label": label}
        # УПД после окончания программы и подписание с оплатой до старта — независимые напоминания,
        # у каждого свой ключ в last_sent, чтобы одно не гасило другое
        due = checks.b2c_due(d, today, _date(last_sent.get("b2c:%d" % d["id"])))
        if due and not upd_sent:
            out.append(("b2c:%d" % d["id"], THREAD_B2C, checks.format_b2c(d, due, nurl, ozma), None, dict(ref), None))
        pay = checks.pay_due(d, today, _date(last_sent.get("pay:%d" % d["id"])))
        if pay:
            out.append(("pay:%d" % d["id"], THREAD_B2C, checks.format_pay(d, pay, nurl, ozma), None, dict(ref), None))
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
    stale = []
    for t in tasks:
        if t.get("url") in already:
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
    return out


def run(today, dry_run=False):
    state = load_json(STATE_FILE, {"last_sent": {}})
    last_sent = state.setdefault("last_sent", {})
    with open(os.path.join(HERE, "templates.json"), encoding="utf-8") as f:
        templates = json.load(f)
    items = _items(today, last_sent, notion_links(), templates, notion_b2c_open())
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
    a = ap.parse_args(argv)
    today = datetime.date.fromisoformat(a.date) if a.date else datetime.datetime.now(MSK).date()
    try:
        log = run(today, dry_run=a.dry_run)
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


if __name__ == "__main__":
    sys.exit(main())

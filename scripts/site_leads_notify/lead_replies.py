#!/usr/bin/env python3
"""Вечерняя проверка «Получили ответ» по заявкам с сайта (гипотеза Насти «Качественная обработка заявок»).

Раз в день (23:15 МСК) берёт заявки из «Отчета по заявкам с сайта» (crm.report_by_orders) за последние
3 дня и смотрит переписку корпоративного Telegram @gs_corporate с этим человеком (telegram-mcp на ozma).
Считаем только сообщения после создания заявки:
  - мы писали и человек ответил (или он написал, а мы ответили) → «Получили ответ» = да;
  - мы писали, а ответа нет → нет (на следующий вечер перепроверим — может стать «да»);
  - мы в Telegram не писали → не трогаем (связались по телефону/почте или ещё не связались).
Если «Как связались» пусто, а мы писали в Telegram, — ставим Telegram.
Значения, которые админ поставил руками, не меняем: правим только пустые и свои прошлые.
Без LLM.
"""
import argparse
import datetime
import json
import os
import re
import sys
import traceback
import urllib.parse
import urllib.request

import site_leads_notify as sln

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "replies_state.json")
TG_MCP_URL = os.environ.get("TG_MCP_URL", "http://127.0.0.1:8001/mcp/")
WINDOW_DAYS = 3

# Те же заявки, что во вью crm.report_by_orders (включая лист ожидания со страниц программ —
# поле «Получили ответ» живёт там для всех строк).
LEADS_QUERY = """
SELECT f.id AS id, f.contact AS contact, f.create_datetime AS created,
  f.lead_got_reply AS got_reply, f.lead_contact_channel AS channel, p.telegram_id AS tg_id,
  (SELECT min(w.data) FROM base.communication_ways AS w WHERE w.contact = f.contact AND w.type = 'Telegram') AS tg,
  (SELECT min(w.data) FROM base.communication_ways AS w WHERE w.contact = f.contact AND w.type = 'Телефон') AS phone
FROM crm.actions_for_contacts AS f
LEFT JOIN base.people AS p ON p.id = f.contact
WHERE f.create_datetime > $$transaction_time - interval '{days} days'
  AND (f.action=>name_for_payments IN ('acting_labs_site', 'plastic_labs_site', 'cinema_labs_site',
        'intensives_msk_site', 'intensives_spb_site', 'amk_site', 'intensives_site', 'labs_site',
        'online_site', 'soft_skills_site', 'all_site')
    OR (f.action=>class_type NOT IN (6, 18, 19) AND f.request_status = 2
        AND (SELECT e.user_name FROM public.events AS e
             WHERE e.request->'entity'->>'schema' = 'crm' AND e.request->'entity'->>'name' = 'actions_for_contacts'
               AND (e.details->>'id')::int = f.id
             ORDER BY e.timestamp ASC LIMIT 1) = 'api@gogol.school'))
ORDER BY f.create_datetime, f.id
"""


# ---------- чистые функции ----------

def peers(lead):
    """Чем искать человека в Telegram: ник/ссылка, затем телефон из TG-поля, затем telegram_id."""
    out = []
    tg = sln.tg_handle(lead.get("tg"))
    if tg:
        out.append(tg)
    digits = re.sub(r"\D", "", sln._s(lead.get("phone")))
    if len(digits) == 11 and digits[0] == "8":
        digits = "7" + digits[1:]
    if len(digits) == 11 and digits[0] == "7" and "+" + digits not in out:
        out.append("+" + digits)
    if lead.get("tg_id"):
        out.append(str(lead["tg_id"]))
    return [p for p in out if p]


def verdict(messages, created):
    """(contacted_in_tg, got_reply) по сообщениям диалога после создания заявки."""
    after = [m for m in messages if m.get("date") and sln._dt(m["date"]) >= created]
    out_ = any(m.get("is_outgoing") for m in after)
    in_ = any(not m.get("is_outgoing") for m in after)
    if not out_:
        return False, None
    return True, in_


def changes(lead, contacted, reply, mine):
    """Какие поля записать. mine — значение got_reply, которое скрипт ставил раньше (или None)."""
    upd = {}
    cur = lead.get("got_reply")
    if contacted and reply is not None and reply != cur and (cur is None or cur == mine):
        upd["lead_got_reply"] = reply
    if contacted and not sln._s(lead.get("channel")):
        upd["lead_contact_channel"] = "Telegram"
    return upd


# ---------- Telegram MCP ----------

def tg_mcp_token():
    tok = os.environ.get("TG_MCP_TOKEN")
    if not tok:
        raise RuntimeError("нет TG_MCP_TOKEN в .env")
    return tok


def tg_messages(peer, limit=50):
    """Последние сообщения диалога @gs_corporate с peer; None — не нашли человека."""
    url = TG_MCP_URL + "?" + urllib.parse.urlencode({"token": tg_mcp_token()})
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "get_messages", "arguments": {"peer": peer, "limit": limit}}}
    req = urllib.request.Request(url, json.dumps(body).encode(), {
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(req, timeout=90) as r:
        raw = r.read().decode()
    data = re.findall(r"^data: (.*)$", raw, re.M)
    res = json.loads(data[-1] if data else raw)
    if "error" in res or res.get("result", {}).get("isError"):
        return None
    try:
        msgs = json.loads(res["result"]["content"][0]["text"])
    except (KeyError, IndexError, ValueError):
        return None
    return msgs if isinstance(msgs, list) else None


# ---------- Озма: запись ----------

def ozma_update(rows):
    """rows: [(id, {поле: значение})] — одной транзакцией."""
    h = sln.ozma_creds()
    body = urllib.parse.urlencode({
        "grant_type": "password", "client_id": h["X-Ozma-Client-ID"], "client_secret": h["X-Ozma-Client-Secret"],
        "username": h["X-Ozma-Username"], "password": h["X-Ozma-Password"]}).encode()
    with urllib.request.urlopen(h["X-Ozma-Auth-URL"], body, timeout=60) as r:
        token = json.load(r)["access_token"]
    ops = [{"type": "update", "entity": {"schema": "crm", "name": "actions_for_contacts"},
            "id": rid, "entries": upd} for rid, upd in rows]
    req = urllib.request.Request(h["X-Ozma-URL"].rstrip("/") + "/transaction",
                                 json.dumps({"operations": ops}).encode(),
                                 {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


# ---------- исполнитель ----------

def run(dry=False, leads=None, fetch=None, write=None, only=None, days=WINDOW_DAYS):
    leads = sln.ozma_rows(LEADS_QUERY.replace("{days}", str(int(days)))) if leads is None else leads
    fetch, write = fetch or tg_messages, write or ozma_update
    state = sln.load_json(STATE_FILE) or {}
    todo, log = [], []
    stats = {"проверено": 0, "ответили": 0, "без ответа": 0, "не писали в TG": 0, "не нашли в TG": 0}
    for lead in leads:
        if only and lead["id"] not in only:
            continue
        rid = str(lead["id"])
        stats["проверено"] += 1
        msgs = None
        for p in peers(lead):
            try:
                msgs = fetch(p)
            except Exception as e:
                log.append("заявка %s: ошибка Telegram (%s): %s" % (rid, p, e))
                msgs = None
            if msgs is not None:
                break
        if msgs is None:
            stats["не нашли в TG"] += 1
            continue
        contacted, reply = verdict(msgs, sln._dt(lead["created"]))
        if not contacted:
            stats["не писали в TG"] += 1
            continue
        stats["ответили" if reply else "без ответа"] += 1
        upd = changes(lead, contacted, reply, state.get(rid))
        if upd:
            todo.append((lead["id"], upd))
            log.append("заявка %s: %s" % (rid, upd))
    if todo and not dry:
        write(todo)
        for rid, upd in todo:
            if "lead_got_reply" in upd:
                state[str(rid)] = upd["lead_got_reply"]
        sln.save_json(STATE_FILE, state)
    log.append("итог: " + ", ".join("%s %d" % kv for kv in stats.items()) + ", записано %d" % len(todo))
    return log


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", type=int, nargs="*", help="только эти id заявок")
    ap.add_argument("--days", type=int, default=WINDOW_DAYS, help="окно в днях (бэкфилл)")
    a = ap.parse_args(argv)
    try:
        log = run(dry=a.dry_run, only=set(a.only) if a.only else None, days=a.days)
    except Exception as e:
        traceback.print_exc()
        # прогон раз в сутки — алертим сразу (свой fails.json не нужен, у уведомлялки он сбрасывается)
        if not a.dry_run and os.environ.get("BOT_TOKEN"):
            try:
                sln.tg_send("⚠️ lead-replies: вечерняя проверка «Получили ответ» упала.\n%s"
                            % sln.html.escape(str(e)[:500]), chat=sln.OWNER_CHAT, thread=None)
            except Exception:
                traceback.print_exc()
        return 1
    for line in log:
        print(("[dry-run] " if a.dry_run else "") + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())

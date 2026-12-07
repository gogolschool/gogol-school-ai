#!/usr/bin/env python3
"""Вечерняя проверка «Получили ответ» по заявкам с сайта (гипотеза Насти «Качественная обработка заявок»).

Раз в день (23:45 МСК) берёт заявки из «Отчета по заявкам с сайта» (crm.report_by_orders) за последние
3 дня и смотрит переписку корпоративного Telegram @gs_corporate с этим человеком (telegram-mcp на ozma).
Считаем только сообщения после создания заявки:
  - мы писали и человек ответил (или он написал, а мы ответили) → «Получили ответ» = да;
  - мы писали, а ответа нет → нет (на следующий вечер перепроверим — может стать «да»);
  - мы в Telegram не писали → не трогаем (связались по телефону/почте или ещё не связались).
Если «Как связались» пусто, а мы писали в Telegram, — ставим Telegram.
«Какие вопросы задал» и «Чем дело кончилось» пересказывает Claude (sonnet, без инструментов) по той же
переписке; повторно — только если переписка изменилась.
Значения, которые админ поставил или поправил руками, не меняем: правим только пустые и свои прошлые.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import traceback
import urllib.parse
import urllib.request

import site_leads_notify as sln

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "replies_state.json")
TG_MCP_URL = os.environ.get("TG_MCP_URL", "http://127.0.0.1:8001/mcp/")
WINDOW_DAYS = 3
CLAUDE = "/home/agentbot/.nvm/versions/node/v20.20.2/bin/claude"
NODE_BIN = "/home/agentbot/.nvm/versions/node/v20.20.2/bin"
MODEL = "sonnet"
LLM_TIMEOUT = 180
TRANSCRIPT_MAX = 8000                     # символов переписки в промпт
FIELD_MAX = 600                           # длина текста в поле CRM

SUMMARY_PROMPT = """Ты помогаешь администраторам школы GOGOL SCHOOL вести CRM. Человек оставил заявку на сайте
({product}, статус «{status}», заявка от {created}), и с ним переписывались в Telegram с корпоративного
аккаунта школы. Ниже переписка ПОСЛЕ заявки: «Клиент» — человек, «Школа» — наш администратор.

{transcript}

Заполни два поля карточки заявки, коротко и по-деловому, по-русски, без приветствий и оценок:
- questions — что спрашивал или о чём просил человек (его вопросы своими словами, через точку с запятой
  или короткими предложениями). Если ничего не спрашивал — пустая строка.
- outcome — чем закончилось: что мы ответили или сделали (записали в лист ожидания, передали коллеге,
  дали ссылку, предложили пробное и т.п.) и в каком состоянии диалог сейчас («ответа пока нет», если
  последнее сообщение наше и человек не ответил).
Только факты из переписки, ничего не придумывай. Каждое поле — не больше 2–3 предложений.
Ответь ТОЛЬКО JSON без пояснений: {{"questions": "...", "outcome": "..."}}"""

# Те же заявки, что во вью crm.report_by_orders (включая лист ожидания со страниц программ —
# поле «Получили ответ» живёт там для всех строк).
LEADS_QUERY = """
SELECT f.id AS id, f.contact AS contact, f.create_datetime AS created,
  f.lead_got_reply AS got_reply, f.lead_contact_channel AS channel, p.telegram_id AS tg_id,
  f.lead_questions AS questions, f.lead_outcome AS outcome, f.action AS product, f.request_status AS status,
  f.action=>name_for_payments AS nfp,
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


def transcript(messages, created):
    """Переписка после заявки по времени: «27.10 16:55 Клиент: …»."""
    after = sorted((m for m in messages if m.get("date") and sln._dt(m["date"]) >= created),
                   key=lambda m: m["date"])
    lines = []
    for m in after:
        text = sln._s(m.get("text")) or ("[вложение]" if m.get("has_media") else "")
        if not text:
            continue
        when = sln._dt(m["date"]).astimezone(sln.MSK).strftime("%d.%m %H:%M")
        lines.append("%s %s: %s" % (when, "Школа" if m.get("is_outgoing") else "Клиент", text))
    out = "\n".join(lines)
    return out[-TRANSCRIPT_MAX:]


def digest(text):
    return hashlib.sha1(text.encode()).hexdigest()


def editable(cur, mine):
    """Поле можно писать агенту: пустое или с его же прошлым текстом (админ не правил)."""
    cur = sln._s(cur)
    return not cur or (mine is not None and cur == sln._s(mine))


def summary_changes(lead, summary, prev):
    """Что записать из пересказа модели. prev — {"q", "o"} прошлого текста агента."""
    upd = {}
    for field, key, cur in (("lead_questions", "q", lead.get("questions")),
                            ("lead_outcome", "o", lead.get("outcome"))):
        new = sln._s(summary.get({"q": "questions", "o": "outcome"}[key]))[:FIELD_MAX]
        if new and new != sln._s(cur) and editable(cur, prev.get(key)):
            upd[field] = new
    return upd


def mine_of(state, rid):
    """Запись состояния по заявке; старый формат {rid: bool} → {"reply": bool}."""
    v = state.get(rid)
    if isinstance(v, bool):
        return {"reply": v}
    return dict(v or {})


# ---------- LLM ----------

def llm(prompt):
    """Один вызов Claude Code без инструментов (как у Тейлор). Токен — CLAUDE_CODE_OAUTH_TOKEN из .env Тейлор."""
    env = dict(os.environ)
    env["HOME"] = "/home/agentbot"
    env["PATH"] = NODE_BIN + ":" + env.get("PATH", "")
    for k in ("BOT_TOKEN", "TG_MCP_TOKEN", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(k, None)
    cmd = [CLAUDE, "-p", prompt, "--model", MODEL, "--tools", "", "--strict-mcp-config",
           "--disable-slash-commands", "--no-session-persistence"]
    r = subprocess.run(cmd, cwd="/tmp", env=env, capture_output=True, text=True, timeout=LLM_TIMEOUT)
    if r.returncode != 0:
        raise RuntimeError("claude rc=%s: %s" % (r.returncode, (r.stderr or r.stdout or "")[:300]))
    return r.stdout or ""


def summarize(lead, text):
    prompt = SUMMARY_PROMPT.format(
        product=sln._s((lead.get("product") or {}).get("pun")) or "программа",
        status=sln._s((lead.get("status") or {}).get("pun")),
        created=sln._dt(lead["created"]).astimezone(sln.MSK).strftime("%d.%m.%Y %H:%M"),
        transcript=text)
    out = llm(prompt)
    start, end = out.find("{"), out.rfind("}")
    if start < 0 or end < start:
        raise ValueError("нет JSON в ответе модели")
    d = json.loads(out[start:end + 1])
    return {"questions": sln._s(d.get("questions")), "outcome": sln._s(d.get("outcome"))}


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

def run(dry=False, leads=None, fetch=None, write=None, only=None, days=WINDOW_DAYS, summarizer=None,
        forms_only=False):
    leads = sln.ozma_rows(LEADS_QUERY.replace("{days}", str(int(days)))) if leads is None else leads
    fetch, write = fetch or tg_messages, write or ozma_update
    summarizer = summarizer or summarize
    state = sln.load_json(STATE_FILE) or {}
    todo, log, new_state = [], [], {}
    stats = {"проверено": 0, "ответили": 0, "без ответа": 0, "не писали в TG": 0, "не нашли в TG": 0,
             "пересказано": 0}
    for lead in leads:
        if only and lead["id"] not in only:
            continue
        if forms_only and not sln._s(lead.get("nfp")).endswith("_site"):
            continue   # только «Оставить заявку», без листа ожидания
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
        mine = mine_of(state, rid)
        upd = changes(lead, contacted, reply, mine.get("reply"))
        text = transcript(msgs, sln._dt(lead["created"]))
        want = editable(lead.get("questions"), mine.get("q")) or editable(lead.get("outcome"), mine.get("o"))
        if text and want and digest(text) != mine.get("h"):
            try:
                s = summarizer(lead, text)
                upd.update(summary_changes(lead, s, mine))
                mine["h"] = digest(text)
                stats["пересказано"] += 1
            except Exception as e:
                log.append("заявка %s: пересказ не вышел: %s" % (rid, e))
        if upd:
            todo.append((lead["id"], upd))
            log.append("заявка %s: %s" % (rid, upd))
            if "lead_got_reply" in upd:
                mine["reply"] = upd["lead_got_reply"]
            if "lead_questions" in upd:
                mine["q"] = upd["lead_questions"]
            if "lead_outcome" in upd:
                mine["o"] = upd["lead_outcome"]
        new_state[rid] = mine
    if not dry:
        if todo:
            write(todo)
        # храним всё: по выпавшим из окна заявкам агент ничего не делает, а файл крошечный
        state.update({k: v for k, v in new_state.items() if v})
        sln.save_json(STATE_FILE, state)
    log.append("итог: " + ", ".join("%s %d" % kv for kv in stats.items()) + ", записано %d" % len(todo))
    return log


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", type=int, nargs="*", help="только эти id заявок")
    ap.add_argument("--days", type=int, default=WINDOW_DAYS, help="окно в днях (бэкфилл)")
    ap.add_argument("--forms-only", action="store_true", help="только «Оставить заявку», без листа ожидания")
    a = ap.parse_args(argv)
    try:
        log = run(dry=a.dry_run, only=set(a.only) if a.only else None, days=a.days, forms_only=a.forms_only)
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
    sln.require_env()
    sys.exit(main())

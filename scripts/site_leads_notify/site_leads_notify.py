#!/usr/bin/env python3
"""Уведомления о новых заявках с сайта в топик чата поддержки Gogol Touch + контроль 40 минут.

Гипотеза Насти Котовой «Уведомления о заявках с сайта в телеграм» (Notion «🧺 Гипотезы»):
заявки разбирают за ~сутки, цель — меньше 40 минут. Раз в 2 минуты скрипт берёт свежие заявки
(те же, что во вью crm.report_by_orders) и пишет ботом @gs_reminders_bot в
«ЧАТ поддержки Gogol Touch», топик 4089. Одно сообщение на человека: если тот же человек
оставил ещё заявку в течение суток, старое сообщение дописывается, а не дублируется.

«Обработано» = админ заполнил у заявки «Комментарий» (commentary; правило Бэллы 26.10.2026) —
если комментарий был уже при первом показе, считается только его изменение. Время считаем
только рабочее — пока кто-то на смене (school_admins.admin_shifts); в день без отметок смен —
12:00–23:00 МСК. Через 40 рабочих минут без обработки бот один раз отвечает на своё сообщение
и тегает админа на смене (нет смены — Настю). Когда комментарий появился, в сообщении появляется
«✅ за N мин», а строка уходит в processed.jsonl — по нему `--report` считает метрику гипотезы.
Озма — только чтение, без LLM.
"""
import argparse
import datetime
import hashlib
import html
import json
import os
import re
import statistics
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

CHAT = os.environ.get("TG_CHAT_SUPPORT", "")    # «ЧАТ поддержки Gogol Touch»
THREAD = 4089                             # топик для заявок с сайта (создан Бэллой 26.10.2026)
OWNER_CHAT = os.environ.get("TG_OWNER_CHAT", "")  # личка владельца — только алерт о поломке
NEEDED = (("TG_CHAT_SUPPORT", CHAT), ("TG_OWNER_CHAT", OWNER_CHAT))
REQUEST_URL = "https://ozma.gogol.school/views/crm/request_form?id=%d"
STUDENT_URL = "https://ozma.gogol.school/views/crm/student_form?id=%d"
MERGE_WINDOW = datetime.timedelta(hours=24)   # новая заявка того же человека — дописываем сообщение
KEEP = datetime.timedelta(days=8)             # окно запроса 7 дней + запас
DEADLINE_MIN = 40                             # порог гипотезы, рабочие минуты
FALLBACK_HOURS = (12, 23)                     # рабочие часы МСК в день без отметок смен
DEFAULT_TAG = "@nastiiakotova"                # владелец гипотезы — если на смене никого нет
TG_FALLBACK = {26979: "@nastiiakotova"}       # у Насти Telegram не заведён в CRM

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
FAILS_FILE = os.path.join(HERE, "fails.json")
PROCESSED_FILE = os.path.join(HERE, "processed.jsonl")
FAIL_ALERT_AFTER = 3
MSK = datetime.timezone(datetime.timedelta(hours=3))

# Отбор — как во вью crm.report_by_orders, но без листа ожидания со страниц программ:
# формы сайта (агрегаторы *_site) и записи в Waiting List из Telegram-бота (api@gogol.school).
LEADS_QUERY = """
SELECT f.id AS id, f.contact AS contact, f.contact=>main_name AS who, f.action AS product,
  f.request_status AS status, f.create_datetime AS created, f.communication_method AS method,
  f.city AS city, f.commentary AS comment, p.stage AS stage, f.lead_contact_channel AS channel,
  (SELECT min(w.data) FROM base.communication_ways AS w WHERE w.contact = f.contact AND w.type = 'Telegram') AS tg,
  (SELECT min(w.data) FROM base.communication_ways AS w WHERE w.contact = f.contact AND w.type = 'Телефон') AS phone,
  (SELECT min(w.data) FROM base.communication_ways AS w WHERE w.contact = f.contact AND w.type = 'Email') AS email
FROM crm.actions_for_contacts AS f
LEFT JOIN base.people AS p ON p.id = f.contact
WHERE f.create_datetime > $$transaction_time - interval '7 days'
  AND (f.action=>name_for_payments IN ('acting_labs_site', 'plastic_labs_site', 'cinema_labs_site',
        'intensives_msk_site', 'intensives_spb_site', 'amk_site', 'intensives_site', 'labs_site',
        'online_site', 'soft_skills_site', 'all_site')
    OR (f.action=>class_type NOT IN (6, 18, 19) AND f.request_status = 2
        -- лист ожидания со страницы программы (source «Сайт») не шлём — решение Бэллы 27.10.2026;
        -- остаётся лист ожидания через Telegram-бота
        AND f.source = 'Telegram bot'
        AND (SELECT e.user_name FROM public.events AS e
             WHERE e.request->'entity'->>'schema' = 'crm' AND e.request->'entity'->>'name' = 'actions_for_contacts'
               AND (e.details->>'id')::int = f.id
             ORDER BY e.timestamp ASC LIMIT 1) = 'api@gogol.school'))
ORDER BY f.create_datetime, f.id
"""

SHIFTS_QUERY = """
SELECT s.admin AS admin, s.check_in AS cin, s.check_out AS cout,
  (SELECT min(w.data) FROM base.communication_ways AS w WHERE w.contact = s.admin AND w.type = 'Telegram') AS tg
FROM school_admins.admin_shifts AS s
WHERE s.check_in > $$transaction_time - interval '9 days'
ORDER BY s.check_in
"""


# ---------- чистые функции ----------

def _s(v):
    return (v or "").strip() if isinstance(v, str) else ("" if v is None else str(v))


def _dt(iso):
    iso = iso.replace("Z", "+00:00")
    # Python 3.10 понимает только 3 или 6 знаков долей секунды, а Озма шлёт «.91»
    iso = re.sub(r"\.(\d{1,6})(?=[+-]|$)", lambda m: "." + m.group(1).ljust(6, "0"), iso)
    return datetime.datetime.fromisoformat(iso)


def esc(v):
    return html.escape(_s(v))


def tg_handle(v):
    """'ann_zhuu' / '@ann_zhuu' / 't.me/ann_zhuu' → '@ann_zhuu'; телефон и мусор — как есть."""
    v = _s(v)
    if not v:
        return ""
    for pre in ("https://t.me/", "http://t.me/", "t.me/"):
        if v.lower().startswith(pre):
            v = v[len(pre):]
    if v.startswith("+") or v.replace(" ", "").isdigit():
        return v
    return "@" + v.lstrip("@")


def work_intervals(shifts, start, end):
    """Рабочие отрезки внутри [start, end]: смены из admin_shifts (открытая — до end);
    в МСК-день без единой отметки смены — FALLBACK_HOURS. Отрезки слиты, по времени."""
    iv = []
    days_with_shift = set()
    for s in shifts:
        cin = _dt(s["cin"])
        cout = _dt(s["cout"]) if s.get("cout") else end
        days_with_shift.add(cin.astimezone(MSK).date())
        iv.append((cin, cout))
    day = start.astimezone(MSK).date()
    while day <= end.astimezone(MSK).date():
        if day not in days_with_shift:
            a = datetime.datetime.combine(day, datetime.time(FALLBACK_HOURS[0]), MSK)
            b = datetime.datetime.combine(day, datetime.time(FALLBACK_HOURS[1]), MSK)
            iv.append((a, b))
        day += datetime.timedelta(days=1)
    clipped = sorted((max(a, start), min(b, end)) for a, b in iv if min(b, end) > max(a, start))
    merged = []
    for a, b in clipped:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def work_minutes(shifts, start, end):
    return int(sum((b - a).total_seconds() for a, b in work_intervals(shifts, start, end)) // 60)


def on_shift_tags(shifts, now):
    tags = []
    for s in shifts:
        cin = _dt(s["cin"])
        cout = _dt(s["cout"]) if s.get("cout") else None
        if cin <= now and (cout is None or cout > now):
            aid = s["admin"]["id"] if isinstance(s["admin"], dict) else s["admin"]
            tag = tg_handle(s.get("tg")) or TG_FALLBACK.get(aid, "")
            if tag.startswith("@") and tag not in tags:
                tags.append(tag)
    return tags or [DEFAULT_TAG]


def mark(info):
    if info.get("done"):
        return " ✅ за %d мин" % info.get("mins", 0)
    if info.get("reminded"):
        return " ⏰"
    return ""


def msg_text(reqs, infos=None):
    """Одно сообщение на человека; reqs — все его заявки за окно склейки, по времени."""
    infos = infos or {}
    last = reqs[-1]
    c = last["contact"]
    who = _s(last["who"]) or _s(c.get("pun")) or "Без имени"
    head = '🆕 <b>Заявка с сайта</b> — <a href="%s">%s</a>' % (STUDENT_URL % c["id"], esc(who))
    if _s(last.get("stage")):
        head += " · " + esc(last["stage"])
    lines = [head, ""]
    for r in reqs:
        when = _dt(r["created"]).astimezone(MSK).strftime("%d.%m %H:%M")
        lines.append('• <a href="%s">%s</a> — %s, %s%s' % (
            REQUEST_URL % r["id"], esc(r["product"].get("pun")), esc(r["status"].get("pun")), when,
            mark(infos.get(str(r["id"]), {}))))
    lines.append("")
    method = next((_s(r.get("method")) for r in reversed(reqs) if _s(r.get("method"))), "")
    if method:
        lines.append("Удобный способ связи: <b>%s</b>" % esc(method))
    contacts = [x for x in (esc(tg_handle(last.get("tg"))), esc(last.get("phone")), esc(last.get("email"))) if x]
    if contacts:
        lines.append(" · ".join(contacts))
    city = next((_s(r.get("city")) for r in reversed(reqs) if _s(r.get("city"))), "")
    if city:
        lines.append("Город: " + esc(city))
    for r in reqs:
        if _s(r.get("comment")):
            lines.append("Комментарий: " + esc(r["comment"]))
    if len(reqs) > 1:
        lines.append("")
        lines.append("Заявок от человека: %d — сообщение обновляется, не дублируется." % len(reqs))
    lines.append("")
    lines.append("Обработали — напишите в заявке «Комментарий» свое имя и в поле «Как связались» способ связи.")
    return "\n".join(lines)


def remind_text(r, tags):
    return ("⏰ %s, заявка %s (%s) ждёт %d рабочих минут. Свяжитесь и напишите в заявке "
            "«Комментарий» свое имя и в поле «Как связались» способ связи." % (" ".join(tags), esc(r["who"] or r["contact"].get("pun")),
                                   esc(r["product"].get("pun")), DEADLINE_MIN))


def digest(text):
    return hashlib.sha1(text.encode()).hexdigest()


def plan(leads, state, now, shifts=()):
    """Решает, что отправить. Возвращает (действия, новое состояние, обработанные).

    Действия: ("send", contact, text), ("edit", contact, msg_id, text),
    ("remind", contact, msg_id, text, rid). Обработанные — записи для processed.jsonl.
    """
    seen = dict(state.get("seen", {}))
    msgs = {k: dict(v) for k, v in state.get("msgs", {}).items()}
    reqs = {k: dict(v) for k, v in state.get("reqs", {}).items()}
    by_id = {str(r["id"]): r for r in leads}
    touched, new_msg, done_rows, reminds = [], set(), [], []

    def touch(key):
        if key not in touched:
            touched.append(key)

    groups = {}
    for r in leads:
        if str(r["id"]) not in seen:
            groups.setdefault(str(r["contact"]["id"]), []).append(r)
    for key, new in groups.items():
        ids = [str(r["id"]) for r in new]
        prev = msgs.get(key)
        if prev and prev.get("msg_id") is not None and now - _dt(prev["ts"]) <= MERGE_WINDOW:
            prev["req_ids"] = prev["req_ids"] + [i for i in ids if i not in prev["req_ids"]]
        else:
            msgs[key] = {"msg_id": None, "ts": now.isoformat(), "req_ids": ids, "hash": None}
            new_msg.add(key)
        for r in new:
            seen[str(r["id"])] = r["created"]
            reqs[str(r["id"])] = {"contact": key, "created": r["created"], "done": None, "reminded": False,
                                  "c0": _s(r.get("comment"))}
        touch(key)

    for rid, info in reqs.items():
        r = by_id.get(rid)
        if r is None or info["done"]:
            continue
        created = _dt(info["created"])
        comment = _s(r.get("comment"))
        if comment and comment != info.get("c0", ""):
            info["done"] = now.isoformat()
            info["mins"] = work_minutes(shifts, created, now)
            done_rows.append({"id": int(rid), "contact": int(info["contact"]), "created": info["created"],
                              "done": info["done"], "work_min": info["mins"], "comment": comment,
                              "channel": r.get("channel"), "reminded": info["reminded"]})
            touch(info["contact"])
        elif not info["reminded"] and info["contact"] not in new_msg \
                and work_minutes(shifts, created, now) >= DEADLINE_MIN:
            info["reminded"] = True
            reminds.append((info["contact"], remind_text(r, on_shift_tags(shifts, now)), rid))
            touch(info["contact"])

    # напоминания первыми: если прогон упадёт на правке сообщения, напоминание уже ушло
    actions = [("remind", key, msgs.get(key, {}).get("msg_id"), text, rid) for key, text, rid in reminds]
    for key in touched:
        m = msgs.get(key)
        if not m:
            continue
        rows = sorted((by_id[i] for i in m["req_ids"] if i in by_id), key=lambda r: (r["created"], r["id"]))
        if not rows:
            continue
        text = msg_text(rows, reqs)
        if key in new_msg:
            actions.append(("send", key, text))
        elif digest(text) != m.get("hash"):
            actions.append(("edit", key, m["msg_id"], text))

    seen = {k: v for k, v in seen.items() if now - _dt(v) <= KEEP}
    reqs = {k: v for k, v in reqs.items() if now - _dt(v["created"]) <= KEEP}
    msgs = {k: v for k, v in msgs.items() if now - _dt(v["ts"]) <= KEEP}
    return actions, {"seen": seen, "msgs": msgs, "reqs": reqs}, done_rows


def report(rows, since=None):
    rows = [r for r in rows if since is None or _dt(r["created"]) >= since]
    if not rows:
        return "Обработанных заявок нет."
    mins = [r["work_min"] for r in rows]
    fast = sum(1 for m in mins if m < DEADLINE_MIN)
    return ("Обработано заявок: %d\nСреднее: %.0f рабочих мин, медиана: %.0f\n"
            "Быстрее %d мин: %d (%.0f%%)\nС напоминанием: %d" % (
                len(rows), statistics.mean(mins), statistics.median(mins), DEADLINE_MIN, fast,
                100 * fast / len(rows), sum(1 for r in rows if r["reminded"])))


# ---------- Озма ----------

def ozma_creds(path=None):
    path = path or os.path.expanduser("~/.claude.json")
    with open(path) as f:
        cfg = json.load(f)
    return cfg["mcpServers"]["ozma"]["headers"]


def ozma_rows(query):
    h = ozma_creds()
    body = urllib.parse.urlencode({
        "grant_type": "password", "client_id": h["X-Ozma-Client-ID"], "client_secret": h["X-Ozma-Client-Secret"],
        "username": h["X-Ozma-Username"], "password": h["X-Ozma-Password"]}).encode()
    for attempt in range(3):
        # Keycloak изредка отвечает 401 на верные креды — повторяем (26.10.2026: 2 из ~15 прогонов)
        try:
            with urllib.request.urlopen(h["X-Ozma-Auth-URL"], body, timeout=60) as r:
                token = json.load(r)["access_token"]
            break
        except urllib.error.HTTPError as e:
            if e.code != 401 or attempt == 2:
                raise
            time.sleep(5)
    url = h["X-Ozma-URL"].rstrip("/") + "/views/anonymous/entries?" + urllib.parse.urlencode({"__query": query})
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.load(r)
    names = [c["name"] for c in d["info"]["columns"]]
    out = []
    for row in d["result"]["rows"]:
        rec = {}
        for n, v in zip(names, row["values"]):
            # ссылки отдаём {id, pun}: id — для ссылок и склейки, pun — подпись в сообщении
            rec[n] = {"id": v["value"], "pun": v.get("pun")} if "pun" in v and v["value"] is not None else v.get("value")
        out.append(rec)
    return out


# ---------- Telegram ----------

class TgError(Exception):
    pass


def tg_call(method, data):
    try:
        r = urllib.request.urlopen(
            "https://api.telegram.org/bot%s/%s" % (os.environ["BOT_TOKEN"], method),
            urllib.parse.urlencode(data).encode(), timeout=30)
    except urllib.error.HTTPError as e:
        raise TgError(json.loads(e.read() or b"{}").get("description", str(e)))
    return json.load(r)["result"]


def tg_send(text, chat=CHAT, thread=THREAD, reply_to=None):
    data = {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"}
    if thread:
        data["message_thread_id"] = thread
    if reply_to:
        data["reply_to_message_id"] = reply_to
        data["allow_sending_without_reply"] = "true"
    return tg_call("sendMessage", data)["message_id"]


def tg_edit(msg_id, text):
    try:
        tg_call("editMessageText", {"chat_id": CHAT, "message_id": msg_id, "text": text,
                                    "parse_mode": "HTML", "disable_web_page_preview": "true"})
    except TgError as e:
        if "not modified" not in str(e):
            raise


# ---------- состояние ----------

def load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_processed():
    try:
        with open(PROCESSED_FILE) as f:
            return [json.loads(x) for x in f if x.strip()]
    except FileNotFoundError:
        return []


# ---------- исполнитель ----------

def run(dry=False, now=None, leads=None, shifts=None, send=None, edit=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    leads = ozma_rows(LEADS_QUERY) if leads is None else leads
    shifts = ozma_rows(SHIFTS_QUERY) if shifts is None else shifts
    send, edit = send or tg_send, edit or tg_edit
    stored = load_json(STATE_FILE)
    if stored is None:
        # первый запуск: запоминаем, что уже есть, ничего не шлём
        seen = {str(r["id"]): r["created"] for r in leads}
        if not dry:
            save_json(STATE_FILE, {"seen": seen, "msgs": {}, "reqs": {}})
        return ["первый запуск: запомнила %d заявок, уведомлений нет" % len(seen)]
    actions, state, done_rows = plan(leads, stored, now, shifts)
    # reminded=True уже стоит в state: пишем его на диск ДО отправки, чтобы при падении
    # посреди прогона напоминание не ушло второй раз (правило Бэллы: строго одно).
    if not dry:
        save_json(STATE_FILE, state)
    log = []
    for a in actions:
        kind, key = a[0], a[1]
        m = state["msgs"][key]
        try:
            if kind == "send":
                text = a[2]
                m["msg_id"] = 0 if dry else send(text)
                m["hash"] = digest(text)
                log.append("новое сообщение: контакт %s, заявки %s" % (key, ",".join(m["req_ids"])))
            elif kind == "edit":
                text = a[3]
                if not dry:
                    try:
                        edit(a[2], text)
                    except Exception:
                        # сообщение удалили или оно слишком старое — шлём заново
                        m["msg_id"] = send(text)
                m["hash"] = digest(text)
                log.append("обновила сообщение %s: контакт %s" % (m["msg_id"], key))
            else:
                text = a[3]
                if not dry:
                    send(text, reply_to=m["msg_id"])
                log.append("напоминание: заявка %s" % a[4])
        except Exception as e:
            if kind == "send":
                # уведомление не ушло — забываем заявки, следующий прогон отправит их заново
                for rid in m["req_ids"]:
                    state["seen"].pop(rid, None)
                    state["reqs"].pop(rid, None)
                state["msgs"].pop(key, None)
            # неудачное напоминание не повторяем: reminded уже True
            log.append("ошибка (%s, контакт %s): %s" % (kind, key, e))
        if dry:
            log.append(text)
        if not dry:
            save_json(STATE_FILE, state)
        if done_rows:
            with open(PROCESSED_FILE, "a") as f:
                for row in done_rows:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
    for row in done_rows:
        log.append("обработана заявка %d за %d рабочих мин" % (row["id"], row["work_min"]))
    return log


# ---------- CLI и алерт ----------

def record_failure(err):
    fails = (load_json(FAILS_FILE) or {}).get("fails", 0) + 1
    save_json(FAILS_FILE, {"fails": fails})
    if fails == FAIL_ALERT_AFTER and os.environ.get("BOT_TOKEN"):
        try:
            tg_send("⚠️ site-leads-notify: %d прогона подряд с ошибкой — уведомления о заявках с сайта "
                    "в чат поддержки не приходят.\n%s" % (fails, html.escape(err[:500])),
                    chat=OWNER_CHAT, thread=None)
        except Exception:
            traceback.print_exc()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report", action="store_true", help="метрика гипотезы по processed.jsonl")
    ap.add_argument("--since", help="для --report: с даты YYYY-MM-DD (МСК)")
    a = ap.parse_args(argv)
    if a.report:
        since = datetime.datetime.combine(datetime.date.fromisoformat(a.since), datetime.time(), MSK) \
            if a.since else None
        print(report(load_processed(), since))
        return 0
    try:
        log = run(dry=a.dry_run)
    except Exception as e:
        traceback.print_exc()
        if not a.dry_run:
            record_failure(str(e))
        return 1
    for line in log:
        print(("[dry-run] " if a.dry_run else "") + line)
    if not a.dry_run:
        save_json(FAILS_FILE, {"fails": 0})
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

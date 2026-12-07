#!/usr/bin/env python3
"""Лента доски «✏️ Документооборот и точка» → топики чата «Документооборот и точка» (бот Егора).

Детерминированно, без LLM: Notion REST API, состояние в STATE_FILE. Запуск — systemd-таймер
docflow-feed.timer раз в 10 минут. Спека: docs/superpowers/specs/2026-11-11-egor-docflow-chat-design.md

Шлём только два события: новая задача и переход в «Проверка». Первый запуск только засевает
состояние. Задачи, которые создал сам Егор (CREATED_FILE), не объявляем. Задачу, которую сразу
завели в «Готово» (так заводят постфактум, «для истории»), тоже не объявляем — объявлять нечего.

CLI:
  python3 docflow_feed.py            # обычный прогон
  python3 docflow_feed.py --dry-run  # напечатать, что отправил бы; чат и состояние не трогает
Нужны env: NOTION_TOKEN, BOT_TOKEN (бот Егора), опционально TG_PROXY.
"""
import argparse
import html
import json
import os
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

TASKS_DB = "38940f6e6dc341d79ce55c0ef6db79bc"      # «✏️ Документооборот и точка»
CHAT_ID = os.environ.get("TG_CHAT_DOCFLOW", "")      # чат «Документооборот и точка»
NEEDED = (("TG_CHAT_DOCFLOW", CHAT_ID),)
THREADS = {"summary": 3, "one2one": 4, "b2b": 5, "b2c": 6, "ads": 7, "rent": 8,
           "staff": 9, "other": 10}                  # список Бэллы 11.11.2026, не по порядку
# «Процессы» → топик; порядок = приоритет, если процессов несколько
PROCESS_TOPICS = [
    ("b2b клиенты", "b2b"),
    ("b2c от компаний", "b2c"),
    ("реклама", "ads"),
    ("аренда", "rent"),
    ("исполнители", "staff"),
    ("трудовая книжка", "staff"),
]
REVIEW = "Проверка"                                  # переход в этот статус объявляем
DONE = "Готово"                                      # задача уже закрыта — как новую не объявляем

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
FAILS_FILE = os.path.join(HERE, "fails.json")
CREATED_FILE = "/home/agentbot/bots/egor/created.jsonl"   # пишет Егор после «да»
FAIL_ALERT_AFTER = 3


class NotionError(Exception):
    def __init__(self, code, msg):
        super().__init__("Notion %s: %s" % (code, msg))
        self.code = code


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
            raise NotionError(e.code, "%s %s → %s" % (method, path, e.read()[:300].decode("utf-8", "replace")))


def list_tasks():
    out, cursor = [], None
    while True:
        body = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        d = notion("POST", "/databases/%s/query" % TASKS_DB, body)
        out.extend(t for t in d.get("results", []) if not (t.get("archived") or t.get("in_trash")))
        if not d.get("has_more"):
            return out
        cursor = d.get("next_cursor")


# ---------- разбор задачи ----------

def topic_for(processes):
    for name, topic in PROCESS_TOPICS:
        if name in processes:
            return topic
    return "other"


def _props(t):
    return t.get("properties", {})


def status_of(t):
    return ((_props(t).get("Status") or {}).get("status") or {}).get("name")


def processes_of(t):
    return [o["name"] for o in (_props(t).get("Процессы") or {}).get("multi_select") or []]


def title_of(t):
    return "".join(x.get("plain_text", "") for x in (_props(t).get("Задачи") or {}).get("title") or []) \
        or "Без названия"


def _link(t):
    return '<a href="%s">%s</a>' % (html.escape(t.get("url", ""), quote=True), html.escape(title_of(t)))


def format_new(t):
    p = _props(t)
    people = [u.get("name") or "кто-то" for u in (p.get("Ответственный") or {}).get("people") or []]
    start = ((p.get("Дедлайн") or {}).get("date") or {}).get("start")
    amount = (p.get("Сумма") or {}).get("number")
    lines = ["🆕 " + _link(t),
             html.escape(", ".join(people)) if people else "без ответственного",
             "срок " + ".".join(reversed(start[:10].split("-"))) if start else "без срока"]
    if amount:
        lines.append("{:,.0f} ₽".format(amount).replace(",", " "))
    return "\n".join(lines)


def format_review(t):
    return "👀 На проверке: " + _link(t)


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


def _norm(pid):
    return pid.replace("-", "")


def created_by_egor():
    try:
        with open(CREATED_FILE) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return set()
    out = set()
    for line in lines:
        try:
            out.add(_norm(json.loads(line)["page_id"]))
        except (ValueError, KeyError, TypeError):
            continue
    return out


# ---------- прогон ----------

def run(dry_run=False):
    stored = load_json(STATE_FILE)
    first = stored is None
    known = dict((stored or {}).get("tasks", {}))
    egor = created_by_egor()
    live = list_tasks()
    log = []

    def commit(tid, status):
        known[tid] = status
        if not dry_run:
            save_json(STATE_FILE, {"tasks": known})

    for t in live:
        tid, status = t["id"], status_of(t)
        if first:
            known[tid] = status
            continue
        if tid not in known:
            if _norm(tid) not in egor and status != DONE:
                text, thread = format_new(t), THREADS[topic_for(processes_of(t))]
                log.append("новая: %s → %d" % (title_of(t), thread))
                if not dry_run:
                    send(thread, text)
            commit(tid, status)
        elif status != known[tid]:
            if status == REVIEW:
                thread = THREADS[topic_for(processes_of(t))]
                log.append("на проверке: %s → %d" % (title_of(t), thread))
                if not dry_run:
                    send(thread, format_review(t))
            commit(tid, status)

    live_ids = {t["id"] for t in live}
    for tid in [k for k in known if k not in live_ids]:
        del known[tid]
    if not dry_run:
        save_json(STATE_FILE, {"tasks": known})
    if first:
        log.append("первый запуск: засеяно задач %d, сообщений нет" % len(known))
    return log


# ---------- Telegram, CLI и алерт ----------

def send(thread, text):
    proxy = os.environ.get("TG_PROXY", "")
    opener = urllib.request.build_opener(
        *([urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []))
    data = urllib.parse.urlencode({"chat_id": CHAT_ID, "message_thread_id": thread, "text": text,
                                   "parse_mode": "HTML", "disable_web_page_preview": "true"}).encode()
    with opener.open("https://api.telegram.org/bot%s/sendMessage" % os.environ["BOT_TOKEN"],
                     data, timeout=30) as r:
        if not json.load(r).get("ok"):
            raise RuntimeError("Telegram sendMessage не ok")


def record_failure(err):
    fails = (load_json(FAILS_FILE) or {}).get("fails", 0) + 1
    save_json(FAILS_FILE, {"fails": fails})
    if fails == FAIL_ALERT_AFTER:
        try:
            send(THREADS["summary"], html.escape(
                "⚠️ Лента доски: %d прогона подряд с ошибкой, новые задачи не объявляются.\n%s"
                % (fails, err[:500])))
        except Exception:
            traceback.print_exc()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        log = run(dry_run=a.dry_run)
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

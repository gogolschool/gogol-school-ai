#!/usr/bin/env python3
"""Сторож раздела «Продукты»: проверяет, сделана ли работа по задаче, и закрывает её.

Скрипт notion-mentions только заводит задачи («Не начато») и переоткрывает их по
повторному тегу — закрыть их некому, напоминаний нет. Из-за этого задачи висят
открытыми, хотя продукт давно заведён, и наоборот — реальные дыры (выключенная
услуга, расхождение статусов) никто не замечает.

Этот прогон раз в сутки идёт по открытым задачам «Процессы = Продукты»,
сверяет карточку продукта в «Таблице с продуктами» с Озмой и сайтом и:
  • всё сошлось  → ставит «Готово» и дописывает в задачу, что именно проверено;
  • чего-то нет  → не трогает статус, пишет в сводку, чего не хватает;
  • расхождение  → ⚠️ в сводку (статус разъехался, услуга выключена, цена не та).

Детерминированно, без LLM: Ozma HTTP API и сайт — только чтение, пишем только в Notion.
Запуск — systemd-таймер product-tasks-check.timer раз в сутки.

CLI:
  python3 product_tasks_check.py            # обычный прогон
  python3 product_tasks_check.py --dry-run  # печатает, что сделал бы; ничего не меняет
  python3 product_tasks_check.py --quiet    # без сообщения в Telegram

Нужны env: NOTION_TOKEN; BITRIX_API_URL, BITRIX_API_TOKEN; BOT_TOKEN (сводка и алерт),
опционально TG_PROXY, PRODUCT_TASKS_CHAT (куда слать сводку вместо лички Бэллы).
Креды Озмы — из ~/.claude.json (mcpServers.ozma.headers), как у остальных ботов.
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

TASKS_DB = "38940f6e6dc341d79ce55c0ef6db79bc"   # «✏️ Документооборот и точка»
PROCESS = "Продукты"
OPEN_STATUSES = ("Не начато", "В работе")        # «Проверка» не трогаем — там человек
DONE = "Готово"
OU_TYPE = "Пробное занятие"
CANCELLED = "Отменено"

CARD_RE = re.compile(r"app\.notion\.com/p/(?:[^/\s)]*?-)?([0-9a-f]{32})")
CRM_RE = re.compile(r"class_form\?id=(\d+)")
PAY_RE = re.compile(r"/payment/(\d+)")

HERE = os.path.dirname(os.path.abspath(__file__))
FAILS_FILE = os.path.join(HERE, "fails.json")
OWNER_CHAT = os.environ.get("TG_OWNER_CHAT", "")  # личка владельца (как OWNER_CHAT у Тейлор)
NEEDED = (("TG_OWNER_CHAT", OWNER_CHAT),)
FAIL_ALERT_AFTER = 3
MSK = datetime.timezone(datetime.timedelta(hours=3))

OU_QUERY = """
SELECT a.id AS id, a.name AS name, a.class_status=>name AS status, a.is_deleted AS deleted,
  (SELECT min(l.action_datetime) FROM crm.actions AS l
    WHERE l.parent_action = a.id AND l.type = 'Занятие') AS lesson,
  (SELECT count(*) FROM crm.actions AS l
    WHERE l.parent_action = a.id AND l.type = 'Занятие'
      AND l.class_status=>name <> 'Отменено') AS lessons,
  (SELECT count(*) FROM crm.masters_for_actions AS m WHERE m.action = a.id) AS masters
FROM crm.actions AS a
WHERE a.type = 'Продукт' AND a.class_type = 6
"""


# ---------- чистые функции ----------

def _s(v):
    return (v or "").strip() if isinstance(v, str) else ("" if v is None else str(v))


def _int(v):
    """Озма отдаёт count(*) строкой — «0» истинно, поэтому приводим руками."""
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _bool(v):
    return v is True or _s(v).lower() in ("true", "t", "1", "yes")


def prop(props, name):
    """Свойство по имени, не придираясь к хвостовым пробелам и табам.

    В «Таблице с продуктами» часть колонок названа с табом на конце
    («Ссылка в CRM\t», «Первое занятие (дата)\t») — точное имя легко потерять.
    """
    key = name.strip()
    for k, v in (props or {}).items():
        if k.strip() == key:
            return v
    return None


def prop_text(props, name):
    """Текст свойства любого текстового типа (rich_text / title / url / select)."""
    p = prop(props, name) or {}
    kind = p.get("type")
    if kind in ("rich_text", "title"):
        return "".join(r.get("plain_text", "") for r in p.get(kind) or []).strip()
    if kind == "url":
        return _s(p.get("url"))
    if kind == "select":
        return _s((p.get("select") or {}).get("name"))
    if kind == "status":
        return _s((p.get("status") or {}).get("name"))
    return ""


def prop_number(props, name):
    p = prop(props, name) or {}
    return p.get("number") if p.get("type") == "number" else None


def prop_names(props, name):
    p = prop(props, name) or {}
    if p.get("type") == "multi_select":
        return [_s(o.get("name")) for o in p.get("multi_select") or []]
    return []


def prop_links(props, name):
    """Все ссылки свойства — и из rich_text, и из url."""
    p = prop(props, name) or {}
    if p.get("type") == "url":
        return [_s(p.get("url"))] if p.get("url") else []
    out = []
    for r in p.get(p.get("type")) or []:
        if isinstance(r, dict):
            href = r.get("href") or ((r.get("text") or {}).get("link") or {}).get("url")
            if href:
                out.append(href)
            else:
                out.append(r.get("plain_text", ""))
    return [x for x in out if x]


def card_id(blocks):
    """ID карточки продукта из тела задачи («Карточка продукта: [имя](ссылка)»)."""
    for b in blocks or []:
        rich = (b.get(b.get("type")) or {}).get("rich_text") or []
        for r in rich:
            href = r.get("href") or ((r.get("text") or {}).get("link") or {}).get("url") or ""
            m = CARD_RE.search(href)
            if m:
                return m.group(1)
    return None


def _first_id(rx, values):
    for v in values:
        m = rx.search(_s(v))
        if m:
            return int(m.group(1))
    return None


def read_card(page):
    props = page.get("properties") or {}
    return {
        "id": page.get("id"),
        "url": page.get("url"),
        "name": prop_text(props, "Название программы (внутр)"),
        "status": prop_text(props, "Статус"),
        "price": prop_number(props, "Стоимость"),
        "types": prop_names(props, "Тип продукта"),
        "crm": _first_id(CRM_RE, prop_links(props, "Ссылка в CRM")),
        "pay": _first_id(PAY_RE, prop_links(props, "Ссылка на оплату")),
    }


def is_ou(card):
    return OU_TYPE in card.get("types", [])


def _dt(iso):
    """'2026-11-24T17:00:00Z' → datetime в МСК."""
    if not iso:
        return None
    try:
        return datetime.datetime.fromisoformat(_s(iso).replace("Z", "+00:00")).astimezone(MSK)
    except ValueError:
        return None


def check_ou(card, product, service, now):
    """(чего не хватает, расхождения) по одному ОУ. Пусто и пусто — можно закрывать."""
    miss, warn = [], []

    if not card["crm"]:
        miss.append("в карточке пусто «Ссылка в CRM»")
    elif product is None or _bool(product.get("deleted")):
        warn.append("продукта %d нет в Озме" % card["crm"])
        product = None

    card_off = card["status"] == CANCELLED
    ozma_off = bool(product) and product.get("status") == CANCELLED
    if product is not None and card_off != ozma_off:
        warn.append("статус разъехался: в карточке «%s», в Озме «%s»"
                    % (card["status"] or "—", product.get("status") or "—"))
    if card_off and ozma_off:
        return [], []                              # отменён везде — закрывать нечего

    lesson = _dt(product.get("lesson")) if product else None
    future = lesson is None or lesson > now
    off = card_off or ozma_off          # отменён хотя бы с одной стороны

    if not off:
        if product is not None:
            if not _int(product.get("lessons")):
                miss.append("в Озме нет занятия")
            if not _int(product.get("masters")):
                miss.append("в Озме не проставлены мастера")
        if card["price"] is None:
            miss.append("в карточке пусто «Стоимость»")

    if not card["pay"]:
        if not off:
            miss.append("в карточке пусто «Ссылка на оплату»")
    elif service is None:
        warn.append("услуги %d нет на сайте" % card["pay"])
    elif ozma_off:
        if future and _s(service.get("active")) == "Y":
            warn.append("услуга %d продаётся, хотя продукт отменён" % card["pay"])
    elif card_off:
        pass                            # карточка спорит с Озмой — хватит одного ⚠️
    else:
        if future and _s(service.get("active")) != "Y":
            warn.append("услуга %d выключена на сайте" % card["pay"])
        sp, cp = service.get("price"), card["price"]
        if sp is not None and cp is not None and float(sp) != float(cp):
            warn.append("цена на сайте %g ₽ ≠ «Стоимости» %g ₽ в карточке" % (float(sp), float(cp)))

    return miss, warn


def proof(card, product, now):
    """Строка-доказательство, которую дописываем в закрытую задачу."""
    bits = []
    if product:
        bits.append("продукт %s (%d)" % (_s(product.get("name")), product["id"]))
        lesson = _dt(product.get("lesson"))
        if lesson:
            bits.append("занятие %s" % lesson.strftime("%d.%m.%Y %H:%M"))
        if _int(product.get("masters")):
            bits.append("мастеров: %d" % _int(product["masters"]))
        if product.get("status") == CANCELLED:
            bits.append("отменён везде")
    if card.get("pay"):
        bits.append("услуга %d" % card["pay"])
    if card.get("price") is not None:
        bits.append("%g ₽" % float(card["price"]))
    return "✅ Проверено автоматически %s: %s." % (now.strftime("%d.%m.%Y"), ", ".join(bits) or "расхождений нет")


def task_lines(items):
    """Строки сводки: что не так — и ссылка на саму задачу следующей строкой.

    Имена задач не уникальны (в разделе разом висят три «ОУ 1»), так что без
    ссылки непонятно, какую из них открывать. Telegram сам делает URL кликабельным,
    parse_mode не нужен — и не ломается на «ёлочках» и прочих символах в названиях.
    """
    out = []
    for name, why, url in items:
        out.append("• %s%s" % (name, (" — " + "; ".join(why)) if why else ""))
        if url:
            out.append("  " + url)
    return out


def summary(closed, pending, warned, skipped, today):
    """Текст сводки в Telegram. Пусто — значит и слать нечего."""
    if not (closed or pending or warned or skipped):
        return ""
    out = ["Продукты, сверка задач за %s" % today.strftime("%d.%m")]
    if closed:
        out.append("\n✅ Закрыто (%d): %s" % (len(closed), ", ".join(closed)))
    if warned:
        out.append("\n⚠️ Расхождения (%d):" % len(warned))
        out += task_lines(warned)
    if pending:
        out.append("\n⏳ Висят (%d):" % len(pending))
        out += task_lines(pending)
    if skipped:
        out.append("\n👀 Глазами (%d):" % len(skipped))
        out += task_lines(skipped)
    return "\n".join(out)


# ---------- Озма ----------

def ozma_creds(path=None):
    path = path or os.path.expanduser("~/.claude.json")
    with open(path) as f:
        cfg = json.load(f)
    return cfg["mcpServers"]["ozma"]["headers"]


def ozma_rows(query):
    h = ozma_creds()
    body = urllib.parse.urlencode({
        "grant_type": "password", "client_id": h["X-Ozma-Client-ID"],
        "client_secret": h["X-Ozma-Client-Secret"],
        "username": h["X-Ozma-Username"], "password": h["X-Ozma-Password"]}).encode()
    with urllib.request.urlopen(h["X-Ozma-Auth-URL"], body, timeout=60) as r:
        token = json.load(r)["access_token"]
    url = h["X-Ozma-URL"].rstrip("/") + "/views/anonymous/entries?" + urllib.parse.urlencode({"__query": query})
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.load(r)
    names = [c["name"] for c in d["info"]["columns"]]
    return [{n: (v.get("pun") if v.get("pun") is not None else v.get("value"))
             for n, v in zip(names, row["values"])} for row in d["result"]["rows"]]


def ou_products():
    return {p["id"]: p for p in ozma_rows(OU_QUERY)}


# ---------- сайт ----------

def bitrix_creds():
    api, token = os.environ.get("BITRIX_API_URL"), os.environ.get("BITRIX_API_TOKEN")
    if api and token:
        return api, token
    with open(os.path.expanduser("~/.claude.json")) as f:
        cfg = json.load(f)
    for pv in (cfg.get("projects") or {}).values():
        env = ((pv.get("mcpServers") or {}).get("gogol-school-site") or {}).get("env") or {}
        if env.get("BITRIX_API_URL") and env.get("BITRIX_API_TOKEN"):
            return env["BITRIX_API_URL"], env["BITRIX_API_TOKEN"]
    raise KeyError("BITRIX_API_URL / BITRIX_API_TOKEN")


def service(sid, _cache={}):
    """Услуга сайта по id; None — если её нет. Сеть подвела — поднимаем наверх."""
    if sid in _cache:
        return _cache[sid]
    api, token = bitrix_creds()
    req = urllib.request.Request("%s/services/%d" % (api.rstrip("/"), sid),
                                 headers={"X-Claude-Token": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            _cache[sid] = json.load(r)["data"]
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        _cache[sid] = None
    return _cache[sid]


# ---------- Notion ----------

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


def open_tasks():
    """Открытые задачи раздела «Продукты», постранично."""
    out, cursor = [], None
    while True:
        body = {"page_size": 100, "filter": {"and": [
            {"property": "Процессы", "multi_select": {"contains": PROCESS}},
            {"or": [{"property": "Status", "status": {"equals": s}} for s in OPEN_STATUSES]}]}}
        if cursor:
            body["start_cursor"] = cursor
        d = notion("POST", "/databases/%s/query" % TASKS_DB, body)
        out += [t for t in d.get("results", []) if not (t.get("archived") or t.get("in_trash"))]
        if not d.get("has_more"):
            return out
        cursor = d["next_cursor"]


def children(page_id):
    return notion("GET", "/blocks/%s/children?page_size=100" % page_id).get("results", [])


def close_task(task_id, text):
    notion("PATCH", "/pages/" + task_id, {"properties": {"Status": {"status": {"name": DONE}}}})
    notion("PATCH", "/blocks/%s/children" % task_id, {"children": [
        {"object": "block", "type": "paragraph",
         "paragraph": {"rich_text": [{"type": "text", "text": {"content": text}}]}}]})


# ---------- исполнитель ----------

def run(dry=False, now=None):
    now = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(MSK)
    tasks = open_tasks()
    products = ou_products() if tasks else {}
    closed, pending, warned, skipped, log = [], [], [], [], []

    for task in tasks:
        title = prop_text(task.get("properties") or {}, "Задачи") or "без названия"
        url = task.get("url") or "https://www.notion.so/" + task["id"].replace("-", "")
        cid = card_id(children(task["id"]))
        if not cid:
            skipped.append((title, [], url))
            log.append("%s: в теле задачи нет ссылки на карточку продукта" % title)
            continue
        card = read_card(notion("GET", "/pages/" + cid))
        name = "%s %s" % (title, card["name"]) if card["name"] and card["name"] != title else title
        if not is_ou(card):
            skipped.append((name, [], url))
            log.append("%s: тип продукта %s — проверяю только «%s»"
                       % (name, card["types"] or "не указан", OU_TYPE))
            continue

        product = products.get(card["crm"]) if card["crm"] else None
        svc = service(card["pay"]) if card["pay"] else None
        miss, warn = check_ou(card, product, svc, now)

        if warn:
            warned.append((name, warn, url))
            log.append("%s: ⚠️ %s" % (name, "; ".join(warn)))
        if miss:
            pending.append((name, miss, url))
            log.append("%s: не хватает — %s" % (name, "; ".join(miss)))
        if miss or warn:
            continue

        closed.append(name)
        text = proof(card, product, now)
        log.append("%s: закрываю — %s" % (name, text))
        if not dry:
            close_task(task["id"], text)

    return log, summary(closed, pending, warned, skipped, now.date())


# ---------- CLI и алерт ----------

def tg(chat, text):
    token = os.environ.get("BOT_TOKEN")
    if not token or not text:
        return
    proxy = os.environ.get("TG_PROXY", "")
    opener = urllib.request.build_opener(
        *([urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []))
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    opener.open("https://api.telegram.org/bot%s/sendMessage" % token, data, timeout=30)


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


def record_failure(err):
    fails = (load_json(FAILS_FILE) or {}).get("fails", 0) + 1
    save_json(FAILS_FILE, {"fails": fails})
    if fails == FAIL_ALERT_AFTER:
        try:
            tg(OWNER_CHAT, "⚠️ product-tasks-check: %d прогона подряд с ошибкой, задачи раздела "
                           "«Продукты» никто не сверяет.\n%s" % (fails, err[:500]))
        except Exception:
            traceback.print_exc()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--quiet", action="store_true", help="не слать сводку в Telegram")
    a = ap.parse_args(argv)
    try:
        log, text = run(dry=a.dry_run)
    except Exception as e:
        traceback.print_exc()
        if not a.dry_run:
            record_failure(str(e))
        return 1
    for line in log:
        print(("[dry-run] " if a.dry_run else "") + line)
    if text:
        print("\n" + text)
    if not (a.dry_run or a.quiet):
        tg(os.environ.get("PRODUCT_TASKS_CHAT") or OWNER_CHAT, text)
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

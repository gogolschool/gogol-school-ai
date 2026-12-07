#!/usr/bin/env python3
"""Лист ожидания после солдаута: сигнал об освободившемся месте и персональная ссылка.

Детерминированно, без LLM: Ozma HTTP API (только чтение) + REST API сайта (клон услуги)
+ Telegram (бот Ланы) в топик «Лист ожидания». Состояние в STATE_FILE.
Запуск — systemd-таймер waitlist-seats.timer раз в 5 минут.
Спека: docs/superpowers/specs/2026-10-15-waitlist-seats-design.md

CLI:
  python3 waitlist_seats.py              # обычный прогон
  python3 waitlist_seats.py --dry-run    # напечатать, что сделал бы; сайт, Telegram и состояние не трогает
  python3 waitlist_seats.py --test-clone SERVICE_ID "ИМЯ"   # только клон на 1 место, без Telegram
Нужны env: BOT_TOKEN (бот Ланы), BITRIX_API_URL, BITRIX_API_TOKEN; опционально TG_PROXY.
Креды Озмы — из ~/.claude.json (mcpServers.ozma.headers), как у ботов.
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

CHAT = os.environ.get("TG_CHAT_WAITLIST", "")   # «NEW GS Возвраты Рассрочки Счета»
THREAD = 1870                             # топик «Лист ожидания»
TAG = "@gs_corporate"                     # корпоративный аккаунт — тегаем в каждом сообщении
OWNER_CHAT = os.environ.get("TG_OWNER_CHAT", "")  # личка владельца — только алерт о поломке
NEEDED = (("TG_CHAT_WAITLIST", CHAT), ("TG_OWNER_CHAT", OWNER_CHAT))
PRODUCT_URL = "https://ozma.gogol.school/views/crm/class_form?id=%d"
PAY_URL = "https://gogolschool.ru/payment/%d/"
MAX_HORIZON = datetime.timedelta(days=730)  # дальше — вечные абонементы/мерч, не программы

WL, NEED_PAY = 2, 14                      # Waiting List, Требуется оплата
ENROLLED = (6, 7, 18)                     # Обучается, Прошёл, Бронь — как в limits_in_actions

# Докуда добираем из ЛО (правило Бэллы 25.11.2026): пока не прошла дата старта продукта.
# Старт прошёл — место не предлагаем, независимо от типа и числа занятий.

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
FAILS_FILE = os.path.join(HERE, "fails.json")
FAIL_ALERT_AFTER = 3
MSK = datetime.timezone(datetime.timedelta(hours=3))

PRODUCTS_QUERY = """
SELECT a.id AS id, a.name AS name, a.name_for_payments AS nfp, a."limit" AS lim,
  a.end_datetime AS ends, a.action_datetime AS starts,
  (SELECT count(1) FROM crm.actions AS l WHERE l.parent_action = a.id AND l.type = 'Занятие'
     AND (l.class_status IS NULL OR l.class_status=>name <> 'Отменено')
     AND l.action_datetime <= $$transaction_time) AS started,
  (SELECT count(1) FROM crm.actions_for_contacts AS f WHERE f.action = a.id
     AND f.request_status IN (6, 7, 18) AND (f.barter IS NULL OR NOT f.barter)) AS enrolled
FROM crm.actions AS a
WHERE a.type = 'Продукт' AND a.sold_out_at IS NOT NULL AND a.name_for_payments IS NOT NULL
  AND a."limit" IS NOT NULL
  AND (a.is_deleted IS NULL OR NOT a.is_deleted)
  AND (a.class_status IS NULL OR a.class_status=>name <> 'Отменено')
  AND a.end_datetime > $$transaction_time
ORDER BY a.id
"""

REQUESTS_QUERY = """
SELECT f.id AS id, f.action AS product, f.request_status AS status, f.contact AS contact,
  f.contact=>main_name AS who, f.create_datetime AS created,
  (SELECT min(w.data) FROM base.communication_ways AS w WHERE w.contact = f.contact AND w.type = 'Telegram') AS tg,
  (SELECT min(w.data) FROM base.communication_ways AS w WHERE w.contact = f.contact AND w.type = 'Телефон') AS phone
FROM crm.actions_for_contacts AS f
WHERE f.action IN (%s) AND (f.barter IS NULL OR NOT f.barter)
ORDER BY f.create_datetime, f.id
"""


# ---------- чистые функции ----------

def _s(v):
    return (v or "").strip() if isinstance(v, str) else ("" if v is None else str(v))


def _dt(iso):
    """ISO-дата из Озмы в datetime.

    Озма отдаёт дробные секунды как есть — иногда два знака («…:19.54+00:00»),
    а fromisoformat до Python 3.11 принимает только 3 или 6. Поэтому дробную
    часть нормализуем до микросекунд сами.
    """
    if not iso:
        return None
    s = iso.replace("Z", "+00:00")
    m = re.match(r"^(.*?)\.(\d+)([+-]\d{2}:?\d{2})?$", s)
    if m:
        head, frac, tz = m.group(1), m.group(2)[:6].ljust(6, "0"), m.group(3) or ""
        s = "%s.%s%s" % (head, frac, tz)
    return datetime.datetime.fromisoformat(s)


def watched(p, now):
    """Продукт, за которым следим: программа с солдаутом, ещё не закончилась."""
    ends = _dt(p.get("ends"))
    if ends is None or ends <= now or ends - now > MAX_HORIZON:
        return False
    return "_" not in _s(p.get("nfp"))        # иначе обрезка по «_» не попадёт в продукт


def too_late(p, now):
    """Старт продукта прошёл — место из ЛО не предлагаем.

    Дата старта — action_datetime продукта; если она не заполнена или кривая,
    страхуемся по занятиям: хотя бы одно уже началось — тоже поздно.
    """
    starts = _dt(p.get("starts"))
    return (starts is not None and starts <= now) or int(p.get("started") or 0) >= 1


def free_seats(p, reqs):
    """Свободно для очереди: лимит − записанные − уже ждущие оплату по ссылке."""
    need_pay = sum(1 for r in reqs if r["status"] == NEED_PAY)
    return int(p["lim"]) - int(p["enrolled"]) - need_pay


def person(r):
    """«Фамилия Имя» или телефон/TG/номер заявки, если имени нет."""
    return _s(r.get("who")) or _s(r.get("phone")) or _s(r.get("tg")) or "заявка %d" % r["id"]


def tg_handle(v):
    v = _s(v)
    if not v:
        return ""
    if v.startswith("http"):
        return v
    return "@" + v.lstrip("@")


def contacts_line(r):
    """TG и телефон — кроме того, что уже стоит вместо имени (person)."""
    shown = person(r)
    parts = [x for x in (tg_handle(r.get("tg")), _s(r.get("phone")))
             if x and x != shown and x.lstrip("@") != shown]
    return ", ".join(parts)


def clone_name(nfp, who):
    """NAME клона: обрезка по первому «_» в Озме даёт name_for_payments, синк сайта его не трогает."""
    return ("%s_ЛО %s" % (nfp, who.replace("_", " ")))[:250]


def esc(v):
    return html.escape(_s(v), quote=False)


def product_title(p):
    return '<a href="%s">%s</a>' % (PRODUCT_URL % p["id"], esc(p.get("name") or p.get("nfp")))


def msg_free(p, reqs, free):
    wl = [r for r in reqs if r["status"] == WL]
    pay = [r for r in reqs if r["status"] == NEED_PAY]
    busy = int(p["enrolled"]) + len(pay)
    head = "🔔 <b>Освободилось место</b> — %s\nЗанято %d из %d, свободно %d." % (
        product_title(p), busy, int(p["lim"]), free)
    if not wl:
        return head + ("\nЛист ожидания пуст — место вернулось в открытую продажу на сайте "
                       "(агент сайта откроет запись в течение 10 минут).\n" + TAG)
    lines = [head, "На сайте запись закрыта — место держим для листа ожидания.", "",
             "<b>Лист ожидания (%d)</b>, по порядку записи:" % len(wl)]
    for i, r in enumerate(wl, 1):
        c = contacts_line(r)
        d = _dt(r.get("created"))
        lines.append("%d. %s%s%s" % (i, esc(person(r)), (" — " + esc(c)) if c else "",
                                     (" (с %s)" % d.astimezone(MSK).strftime("%d.%m")) if d else ""))
    if pay:
        lines += ["", "Уже ждут оплату по ссылке: " + ", ".join(esc(person(r)) for r in pay)]
    lines += ["", "Что сделать: напишите человеку и переведите его заявку в «Требуется оплата» — "
                  "я пришлю сюда персональную ссылку на 1 место.", TAG]
    return "\n".join(lines)


def msg_link(p, r, sid):
    c = contacts_line(r)
    return "\n".join([
        "🔗 <b>Персональная ссылка</b> — %s" % product_title(p),
        "Для: <b>%s</b>%s — из листа ожидания в «Требуется оплата»." % (esc(person(r)), (" (" + esc(c) + ")") if c else ""),
        PAY_URL % sid,
        "Ссылка на одну оплату, после оплаты закроется сама. Заявка перейдёт в «Обучается» автоматически, "
        "если человек оплатит с тем же телефоном, почтой или TG, что в CRM.",
        TAG])


def msg_link_failed(p, r, err):
    return "\n".join([
        "⚠️ <b>Не смогла сделать персональную ссылку</b> — %s" % product_title(p),
        "Для: %s. Причина: %s" % (esc(person(r)), esc(err)),
        "Сделайте ссылку вручную (клон услуги на 1 место).", TAG])


def msg_paid(p, r):
    return "✅ %s оплатил(а) по персональной ссылке — %s. Заявка в «Обучается».\n%s" % (
        esc(person(r)), product_title(p), TAG)


def msg_paid_mismatch(p, r, sid):
    return "\n".join([
        "⚠️ <b>Оплата по ссылке прошла, а заявка не сдвинулась</b> — %s" % product_title(p),
        "%s всё ещё в «Требуется оплата», хотя ссылка %s выкуплена. Похоже, оплатили с другого "
        "контакта — проверьте дубль заявки и переведите вручную." % (esc(person(r)), PAY_URL % sid),
        TAG])


def msg_withdrawn(p, r, status_name):
    return "🚫 Заявка %s ушла из «Требуется оплата» в «%s» — персональную ссылку отключила. %s\n%s" % (
        esc(person(r)), esc(status_name), product_title(p), TAG)


def pick_main_service(items, nfp):
    """Основная услуга: активная, NAME == nfp; из нескольких — с «главной ссылкой»."""
    same = [i for i in items if _s(i.get("name")) == nfp and _s(i.get("active")) in ("Y", "")]
    if len(same) == 1:
        return same[0]["id"]
    main = [i for i in same if _s(i.get("mainService")) in ("Да", "Y")]
    if len(main) == 1:
        return main[0]["id"]
    return None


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
    with urllib.request.urlopen(h["X-Ozma-Auth-URL"], body, timeout=60) as r:
        token = json.load(r)["access_token"]
    url = h["X-Ozma-URL"].rstrip("/") + "/views/anonymous/entries?" + urllib.parse.urlencode({"__query": query})
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.load(r)
    names = [c["name"] for c in d["info"]["columns"]]
    # ссылки (reference) отдаём id, а не подпись: статус и продукт нужны числом
    return [{n: v.get("value") for n, v in zip(names, row["values"])} for row in d["result"]["rows"]]


def status_names():
    return {r["id"]: r["name"] for r in ozma_rows("SELECT id, name FROM crm.request_statuses")}


def load_data(now):
    products = [p for p in ozma_rows(PRODUCTS_QUERY) if watched(p, now)]
    reqs = []
    if products:
        reqs = ozma_rows(REQUESTS_QUERY % ", ".join(str(p["id"]) for p in products))
    return products, reqs


def requests_by_ids(ids):
    if not ids:
        return {}
    q = REQUESTS_QUERY.replace("f.action IN (%s) AND (f.barter IS NULL OR NOT f.barter)", "f.id IN (%s)")
    return {r["id"]: r for r in ozma_rows(q % ", ".join(str(int(i)) for i in ids))}


def products_by_ids(ids):
    if not ids:
        return {}
    q = ("SELECT a.id AS id, a.name AS name, a.name_for_payments AS nfp FROM crm.actions AS a WHERE a.id IN (%s)"
         % ", ".join(str(int(i)) for i in ids))
    return {p["id"]: p for p in ozma_rows(q)}


# ---------- сайт ----------

class SiteError(Exception):
    pass


def site(method, path, body=None, params=None):
    url = os.environ["BITRIX_API_URL"].rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(
        url, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Claude-Token": os.environ["BITRIX_API_TOKEN"], "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        raise SiteError("%s %s → HTTP %s %s" % (method, path, e.code, e.read()[:300].decode("utf-8", "replace")))
    if isinstance(d, dict) and d.get("success") is False:
        raise SiteError("%s %s → %s" % (method, path, json.dumps(d, ensure_ascii=False)[:300]))
    return d.get("data", d) if isinstance(d, dict) else d


def find_main_service(nfp):
    items, page = [], 1
    while page <= 20:
        batch = site("GET", "/services", params={"name": nfp, "active": "Y", "page": page, "pageSize": 50})["items"]
        if not batch:
            break
        items += batch
        if len(batch) < 50:
            break
        page += 1
    return pick_main_service(items, nfp)


def new_id(d):
    for key in ("id", "newId", "cloneId"):
        if isinstance(d, dict) and d.get(key):
            return int(d[key])
    raise SiteError("в ответе клона нет id: %s" % json.dumps(d, ensure_ascii=False)[:200])


def page_ok(sid):
    try:
        req = urllib.request.Request(PAY_URL % sid, headers={"User-Agent": "waitlist-seats"})
        return urllib.request.urlopen(req, timeout=30).getcode() == 200
    except urllib.error.HTTPError:
        return False


def make_link(main_sid, name):
    """Клон основной услуги на 1 оплату. Цену не трогаем — клон несёт цену основной.

    Порядок важен: свежий клон не числится в торговом каталоге, и /catalog/<id> отдаёт 404,
    пока услуге не передали quantity через PUT /services (он же регистрирует её в каталоге).
    Если настройка сорвалась — клон выключаем, чтобы не висела открытая ссылка без лимита.
    """
    sid = new_id(site("POST", "/services/%d/clone" % main_sid, {"name": name, "active": "Y"}))
    try:
        site("PUT", "/services/%d" % sid, {"quantity": 1, "properties": {"MAIN_SEVICE": ""}})
        site("PUT", "/catalog/%d" % sid, {"quantity": 1, "quantityTrace": "Y", "canBuyZero": "N"})
        info = site("GET", "/services/%d/catalog" % sid)
        cat = info.get("params") or {}
        if int(float(cat.get("quantity") or 0)) != 1 or cat.get("quantityTrace") != "Y":
            raise SiteError("клон %d: остаток %s, учёт %s — ждали 1 и Y"
                            % (sid, cat.get("quantity"), cat.get("quantityTrace")))
        base = [p for p in info.get("prices") or [] if p.get("catalogGroupId") == 1]
        if len(base) != 1 or not base[0].get("price"):
            raise SiteError("клон %d: каталожная цена %s — ждали одну ненулевую" % (sid, base))
        if not page_ok(sid):
            raise SiteError("клон %d создан, но %s не открывается" % (sid, PAY_URL % sid))
    except Exception:
        try:
            kill_link(sid)
        except Exception:
            traceback.print_exc()
        raise
    return sid


def link_quantity(sid):
    return int(float(site("GET", "/services/%d/catalog" % sid)["params"].get("quantity") or 0))


def kill_link(sid):
    site("DELETE", "/services/%d" % sid)


# ---------- Telegram ----------

def _opener():
    proxy = os.environ.get("TG_PROXY", "")
    return urllib.request.build_opener(
        *([urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []))


def tg_send(text, chat=CHAT, thread=THREAD):
    data = {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"}
    if thread:
        data["message_thread_id"] = thread
    _opener().open("https://api.telegram.org/bot%s/sendMessage" % os.environ["BOT_TOKEN"],
                   urllib.parse.urlencode(data).encode(), timeout=30)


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


# ---------- исполнитель ----------

def run(dry=False, now=None, send=None, siteapi=None):
    """Один прогон. send(text) и siteapi — для тестов; по умолчанию Telegram и сайт."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    send = send or tg_send
    siteapi = siteapi or {"find": find_main_service, "make": make_link,
                          "qty": link_quantity, "kill": kill_link}
    products, reqs = load_data(now)
    by_product = {}
    for r in reqs:
        by_product.setdefault(r["product"], []).append(r)
    stored = load_json(STATE_FILE)
    log = []

    def snapshot():
        return {str(p["id"]): sorted(r["id"] for r in by_product.get(p["id"], []) if r["status"] == WL)
                for p in products}

    def frees():
        return {str(p["id"]): free_seats(p, by_product.get(p["id"], [])) for p in products}

    if stored is None:
        state = {"wl": snapshot(), "free": frees(), "links": {}}
        if not dry:
            save_json(STATE_FILE, state)
        return ["первый запуск: запомнила %d продуктов с солдаутом, сообщений нет" % len(products)]
    state = stored

    def say(text):
        log.append(text.split("\n")[0])
        if not dry:
            send(text)

    # 1–2. по каждому продукту: персональные ссылки и освободившиеся места
    for p in products:
        key = str(p["id"])
        mine = by_product.get(p["id"], [])
        was_wl = set(state["wl"].get(key, []))
        for r in mine:
            if r["status"] != NEED_PAY or r["id"] not in was_wl or str(r["id"]) in state["links"]:
                continue
            try:
                main = siteapi["find"](p["nfp"])
                if main is None:
                    raise SiteError("не нашла однозначную основную услугу «%s» на сайте" % p["nfp"])
                if dry:
                    log.append("[dry] клон услуги %s для заявки %d (%s)" % (main, r["id"], person(r)))
                    continue
                sid = siteapi["make"](main, clone_name(p["nfp"], person(r)))
                state["links"][str(r["id"])] = {"service": sid, "product": p["id"], "created": now.isoformat()}
                save_json(STATE_FILE, state)
                say(msg_link(p, r, sid))
            except SiteError as e:
                say(msg_link_failed(p, r, str(e)))
                state["links"][str(r["id"])] = {"service": None, "product": p["id"],
                                                "created": now.isoformat(), "failed": str(e)}
                if not dry:
                    save_json(STATE_FILE, state)

        free = free_seats(p, mine)
        if free > 0 and free > state["free"].get(key, free) and not too_late(p, now):
            say(msg_free(p, mine, free))
        state["free"][key] = free
        state["wl"][key] = sorted(r["id"] for r in mine if r["status"] == WL)

    for key in list(state["wl"]):
        if key not in {str(p["id"]) for p in products}:
            state["wl"].pop(key, None)
            state["free"].pop(key, None)

    # 3. судьба выданных ссылок
    open_links = {k: v for k, v in state["links"].items() if v.get("service") and not v.get("closed")}
    if open_links:
        cur = requests_by_ids([int(k) for k in open_links])
        prods = products_by_ids({v["product"] for v in open_links.values()})
        names = status_names()
        for k, link in open_links.items():
            r = cur.get(int(k))
            p = prods.get(link["product"]) or {"id": link["product"], "name": "продукт %s" % link["product"]}
            if r is None:
                link["closed"] = "заявка удалена"
                continue
            if r["status"] in ENROLLED:
                say(msg_paid(p, r))
                link["closed"] = "оплачено"
            elif r["status"] == NEED_PAY:
                if siteapi["qty"](link["service"]) == 0:
                    say(msg_paid_mismatch(p, r, link["service"]))
                    link["closed"] = "выкуплена, заявка не сдвинулась"
            else:
                if not dry:
                    siteapi["kill"](link["service"])
                say(msg_withdrawn(p, r, names.get(r["status"], str(r["status"]))))
                link["closed"] = "отозвана"
            if link.get("closed"):
                link["closed_at"] = now.isoformat()

    if not dry:
        save_json(STATE_FILE, state)
    return log


# ---------- CLI и алерт ----------

def alert(text):
    if os.environ.get("BOT_TOKEN"):
        tg_send(text, chat=OWNER_CHAT, thread=None)


def record_failure(err):
    fails = (load_json(FAILS_FILE) or {}).get("fails", 0) + 1
    save_json(FAILS_FILE, {"fails": fails})
    if fails == FAIL_ALERT_AFTER:
        try:
            alert("⚠️ waitlist-seats: %d прогона подряд с ошибкой — сигналы об освободившихся местах "
                  "и персональные ссылки не работают.\n%s" % (fails, html.escape(err[:500])))
        except Exception:
            traceback.print_exc()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test-clone", nargs=2, metavar=("SERVICE_ID", "NAME"))
    a = ap.parse_args(argv)
    if a.test_clone:
        sid = make_link(int(a.test_clone[0]), a.test_clone[1])
        print("клон %d: %s" % (sid, PAY_URL % sid))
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

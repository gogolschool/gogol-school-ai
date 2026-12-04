#!/usr/bin/env python3
"""Контрагент подписал УПД в ЭДО → отбивка в чат, файлы на Диск, галочки и закрытие задачи.

Без LLM: СБИС (чтение) → Озма (счета-оферты, upd_url) → Яндекс.Диск (через MCP-сервер на
127.0.0.1:8005, у него свой белый список папок) → Notion (задача на доске) → бот Егора.
Запуск — systemd-таймер upd-signed.timer. Спека: docs/superpowers/specs/2026-12-03-upd-signed-watch-design.md

Что считается подписанием и как УПД связывается с задачей — в rules.py, там же тексты сообщений.

CLI:
  python3 upd_signed.py                  # обычный прогон
  python3 upd_signed.py --dry-run        # напечатать, что сделал бы; ничего не пишет и не шлёт
  python3 upd_signed.py --catch-up       # разобрать и то, что подписали до первого запуска
  python3 upd_signed.py --only 22/09/0003  # один документ по номеру (и в обход «уже сделано»)
  python3 upd_signed.py --max 5          # не больше N документов за прогон
Нужны env: NOTION_TOKEN, BOT_TOKEN, TG_CHAT_DOCFLOW, SABY_LOGIN, SABY_PASSWORD,
YANDEX_DISK_MCP_TOKEN; опционально TG_PROXY, UPD_WINDOW_DAYS, YANDEX_DISK_MCP_URL.
"""
import argparse
import datetime
import html
import json
import os
import re
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

import rules

CHAT_ID = os.environ.get("TG_CHAT_DOCFLOW", "")
THREAD_B2C, THREAD_SUMMARY = 6, 3
NEEDED = ("NOTION_TOKEN", "BOT_TOKEN", "TG_CHAT_DOCFLOW", "YANDEX_DISK_MCP_TOKEN")
NEEDED_DRY = ("NOTION_TOKEN",)      # холостой прогон только читает

# ---------- СБИС ----------
SABY = "https://online.sbis.ru"
SABY_CRED = os.path.expanduser("~/.config/saby-mcp/credentials.json")
SABY_SESSION = os.path.expanduser("~/.config/saby-mcp/session")
DOC_TYPE = "ДокОтгрИсх"                 # исходящая отгрузка, она же УПД
PAGE = 100                              # не предельные 200: лёгкий ответ реже обрывается
# Сколько назад смотрим список исходящих УПД (по дате документа, не подписи): документ
# старше окна бот не увидит вовсе, даже если подпись пришла вчера. Полгода хватает
# с запасом — самое долгое подписание у нас 53 дня (УЦ «Бюджет»), — но если понадобится
# разобрать более старое, окно поднимается переменной UPD_WINDOW_DAYS без правки кода.
WINDOW_DAYS = int(os.environ.get("UPD_WINDOW_DAYS", "180"))
# Про ненайденное зовём человека только по свежему: счета-оферты в Озме начинаются с 03.2026,
# и УПД старше этого всё равно разбирают аудитом, а не отбивкой в чат.
ORPHAN_DAYS = int(os.environ.get("UPD_ORPHAN_DAYS", "60"))
# Состояния, в которых титула покупателя быть не может: документ не читаем, экономим вызовы
NO_SIGNATURE_STATES = ("Документ редактируется", "Отправлен", "Отослано приглашение", "Удален")
TEST_RE = re.compile(r"тест|рога и копыта", re.I)

# ---------- Озма ----------
# Креды Озмы — там, где их держит бот; на машине разработчика берём свои (для --dry-run)
CLAUDE_JSON = next((p for p in (os.environ.get("CLAUDE_JSON_PATH"), "/home/agentbot/.claude.json",
                                os.path.expanduser("~/.claude.json")) if p and os.path.exists(p)),
                   "/home/agentbot/.claude.json")
OZMA_CARD = "https://ozma.gogol.school/views/reports/offer_invoice_form_v2?id=%d"
INVOICES_QUERY = (
    "SELECT o.id AS id, o.doc_number AS doc_number, o.action=>__main AS product, "
    "o.counterparty=>__main AS company, o.counterparty=>inn AS inn, o.amount AS amount, "
    "o.vat_calculated AS vat_amount, o.student_name AS student, "
    "o.yandex_disk_folder AS folder, o.upd_url AS upd_url "
    "FROM reports.offer_invoices AS o ORDER BY o.id")

# ---------- Диск ----------
DISK_MCP = os.environ.get("YANDEX_DISK_MCP_URL", "http://127.0.0.1:8005/mcp")

# ---------- Notion ----------
TASKS_DB = "38940f6e6dc341d79ce55c0ef6db79bc"
CARD_PROP = "Карточка в Озме"
STATUS_PROP, STATUS2_PROP, STAGE_PROP = "Status", "Статус", "Этап b2c"
SENT_PROP, SIGNED_PROP, WAY_PROP = "Закрывающие: отправлены", "Закрывающие: подписаны", "Закрывающие: способ"
TOUCH_PROP, DISK_PROP = "Последнее касание", "Ссылка Диск"
DONE, STAGE_DONE, STAGE_SIGNING, WAY_EDO = "Готово", "УПД отправлен", "подписание", "ЭДО"
ARCHIVE = "Архив"                       # «Статус» = Архив не трогаем: это решение человека

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
# Файл на Диск передаётся сервером Диска по локальному пути, а у него в юните PrivateTmp=yes:
# свой /tmp, нашего он не видит. Поэтому кладём рядом с ботом, в /home (ProtectHome там off).
TMP_DIR = os.environ.get("UPD_TMP_DIR") or os.path.join(HERE, "tmp")
MSG_FILE = "/home/agentbot/bots/egor/check_msgs.json"
MSG_KEEP = 500
MSK = datetime.timezone(datetime.timedelta(hours=3))


# ======================= СБИС =======================

def _saby_creds():
    login, password = os.environ.get("SABY_LOGIN", ""), os.environ.get("SABY_PASSWORD", "")
    account = os.environ.get("SABY_ACCOUNT", "")
    if (not login or not password) and os.path.exists(SABY_CRED):
        with open(SABY_CRED) as f:
            c = json.load(f)
        login, password = login or c.get("login", ""), password or c.get("password", "")
        account = account or c.get("account", "")
    if not login or not password:
        raise RuntimeError("нет доступа в СБИС: задайте SABY_LOGIN и SABY_PASSWORD или заполните " + SABY_CRED)
    return login, password, account


class SabyUnavailable(RuntimeError):
    """СБИС не ответил. Это не поломка бота: следующий прогон возьмёт то же самое."""


# Трафик agentbot правилом iptables уходит в туннель wg-eu, а СБИС с него API не отдаёт:
# TCP и TLS поднимаются, но на запрос приходит тишина до таймаута. В шелле этого не видно —
# там из /etc/environment подхватывается http(s)_proxy на локальный xray, а у юнита systemd
# переменных окружения нет, и 04.12.2026 бот встал. Адрес прокси держим в .env, не в коде.
SABY_PROXY = os.environ.get("SABY_PROXY", "")
_saby_opener = {"value": None}


def saby_open(req, timeout):
    """Запрос в СБИС через прокси из SABY_PROXY (пусто — напрямую)."""
    if _saby_opener["value"] is None:
        _saby_opener["value"] = urllib.request.build_opener(urllib.request.ProxyHandler(
            {"http": SABY_PROXY, "https": SABY_PROXY} if SABY_PROXY else {}))
    return _saby_opener["value"].open(req, timeout=timeout)


SABY_TRIES = 4
SABY_PAUSES = (15, 45, 90)               # перерывы связи с СБИС длятся минутами, а не секундами
SABY_SILENCE_H = 6                       # дольше трёх пропущенных прогонов — уже не блип


def _saby_rpc(url, method, params, session=None, tries=SABY_TRIES):
    """Команда СБИС с повтором на обрыве связи.

    СБИС на списке документов отдаёт заголовки и замолкает на минуты: 04.12.2026 оба прогона
    так упали на «The read operation timed out» и прислали в чат предупреждение вместо работы.
    Повторяем: все методы здесь только читают, так что второй запрос ничего не испортит.
    """
    head = {"Content-Type": "application/json-rpc;charset=utf-8", "Accept": "application/json",
            "User-Agent": "gogol-school-upd-signed/1.0"}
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
                raise Unauthorized(method)
            raw = e.read().decode("utf-8", "replace")
            # СБИС отдаёт ошибки кодом 500 с телом {"error": …} — разбираем его, а не падаем на HTTP
            try:
                err = (json.loads(raw) or {}).get("error") or {}
            except ValueError:
                err = {}
            if err:
                raise RuntimeError("СБИС отказал на %s: %s [%s]"
                                   % (method, err.get("message"), err.get("code")))
            raise RuntimeError("СБИС ответил %s на %s: %s" % (e.code, method, raw[:300]))
        except (TimeoutError, urllib.error.URLError, ValueError) as e:
            if attempt == tries - 1:
                raise SabyUnavailable("СБИС не ответил на %s за %d попытки: %s" % (method, tries, e))
            time.sleep(SABY_PAUSES[attempt])
    if "error" in d:
        e = d["error"]
        raise RuntimeError("СБИС отказал на %s: %s [%s]" % (method, e.get("message"), e.get("code")))
    return d.get("result")


class Unauthorized(RuntimeError):
    pass


def _saby_login():
    login, password, account = _saby_creds()
    p = {"Логин": login, "Пароль": password}
    if account:
        p["НомерАккаунта"] = account
    sid = _saby_rpc(SABY + "/auth/service/", "СБИС.Аутентифицировать", {"Параметр": p})
    if not isinstance(sid, str) or not sid:
        raise RuntimeError("СБИС вернул на аутентификацию не сессию: %r" % (sid,))
    os.makedirs(os.path.dirname(SABY_SESSION), exist_ok=True)
    with open(SABY_SESSION, "w") as f:
        f.write(sid)
    os.chmod(SABY_SESSION, 0o600)
    return sid


_sid = {"value": ""}


def _session():
    if not _sid["value"]:
        try:
            with open(SABY_SESSION) as f:
                _sid["value"] = f.read().strip()
        except FileNotFoundError:
            _sid["value"] = ""
    if not _sid["value"]:
        _sid["value"] = _saby_login()
    return _sid["value"]


def saby(method, params):
    """Команда СБИС под кэшированной сессией; 401 — входим заново (сессия живёт недолго).

    После 401 именно входим заново, а не перечитываем файл: раньше `_session()` снова брал из
    него ту же протухшую сессию, и прогон падал «не принял сессию даже после входа заново»,
    хотя входа заново и не было.
    """
    for attempt in (1, 2):
        try:
            return _saby_rpc(SABY + "/service/?srv=1", method, params,
                             _saby_login() if attempt == 2 else _session())
        except Unauthorized:
            _sid["value"] = ""
            if attempt == 2:
                raise RuntimeError("СБИС не принял сессию на %s даже после входа заново" % method)


def saby_file(url, tries=4):
    """Файл из СБИС: и PDF документа, и вложения отдаются только с заголовком сессии.

    Ссылки на PDF и архив периодически отвечают 500 на первый запрос и работают со второго,
    поэтому повторяем с паузой, а не считаем документ непригодным.
    """
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "X-SBISSessionID": _session(), "User-Agent": "gogol-school-upd-signed/1.0"})
            with saby_open(req, timeout=180) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401:
                _sid["value"] = ""
            last = "HTTP %s" % e.code
        except urllib.error.URLError as e:
            last = str(e.reason)
        if attempt < tries - 1:
            time.sleep(4 * (attempt + 1))
    raise RuntimeError("не скачался файл из СБИС (%s): %s" % (last, url[:120]))


def list_upd(window_days=None, number=None):
    """Исходящие УПД за окно (по дате документа) — см. WINDOW_DAYS."""
    days = WINDOW_DAYS if window_days is None else window_days
    today = datetime.datetime.now(MSK).date()
    flt = {"Тип": DOC_TYPE,
           "ДатаС": (today - datetime.timedelta(days=days)).strftime("%d.%m.%Y"),
           "ДатаПо": today.strftime("%d.%m.%Y")}
    if number:
        flt["Маска"] = number
    out, page = [], 0
    while True:
        flt["Навигация"] = {"Страница": page, "РазмерСтраницы": PAGE, "ЕстьЕще": True}
        r = saby("СБИС.СписокДокументов", {"Фильтр": flt}) or {}
        docs = r.get("Документ") or []
        out.extend(docs)
        if not docs or not (r.get("Навигация") or {}).get("ЕстьЕще"):
            return out
        page += 1


def read_upd(doc_id):
    r = saby("СБИС.ПрочитатьДокумент", {"Документ": {"Идентификатор": doc_id}}) or {}
    return r.get("Документ") if isinstance(r, dict) and "Документ" in r else r


def counterparty(doc):
    """ИНН и название контрагента: у юрлица они в «СвЮЛ», у ИП — в «СвФЛ»."""
    c = doc.get("Контрагент") or {}
    for key in ("СвЮЛ", "СвИП", "СвФЛ", "СвОП"):
        part = c.get(key)
        if isinstance(part, dict):
            return ((part.get("ИНН") or "").strip(),
                    (part.get("Название") or part.get("НазваниеПолное") or "").strip())
    return "", (c.get("Название") or "").strip()


def upd_facts(doc):
    """Короткая выжимка о документе — то, что нужно и для связки, и для сообщения."""
    inn, company = counterparty(doc)
    amount = doc.get("Сумма")
    try:
        amount = float(amount) if amount not in (None, "") else None
    except (TypeError, ValueError):
        amount = None
    return {"id": doc.get("Идентификатор"), "number": (doc.get("Номер") or "").strip(),
            "date": (doc.get("Дата") or "").strip(), "amount": amount, "inn": inn, "company": company,
            "pdf": doc.get("СсылкаНаPDF") or "", "zip": doc.get("СсылкаНаАрхив") or "",
            "state": rules.state_of(doc), "rev": _rev_id(doc)}


def _rev_id(doc):
    rev = doc.get("Редакция")
    if isinstance(rev, list):
        actual = [r for r in rev if (r or {}).get("Актуален") == "Да"] or rev
        return ((actual or [{}])[-1] or {}).get("Идентификатор") or ""
    return (rev or {}).get("Идентификатор") or "" if isinstance(rev, dict) else ""


def basis_of(doc):
    """Номер счёта-оферты из титула продавца. Нет титула или не скачался — пустая строка."""
    title = rules.seller_title(doc)
    link = ((title or {}).get("Файл") or {}).get("Ссылка")
    if not link:
        return ""
    try:
        raw = saby_file(link)
    except RuntimeError:
        traceback.print_exc()
        return ""
    return rules.basis_number(raw.decode("windows-1251", "replace"))


# ======================= Озма =======================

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


def ozma_set(entity_schema, entity_name, row_id, entries):
    """Одно поле одной записи. У транзакций Озмы нет dry-run — зовём только из боевого прогона."""
    h = _ozma_headers()
    body = json.dumps({"operations": [{"type": "update", "entity": {"schema": entity_schema, "name": entity_name},
                                       "id": row_id, "entries": entries}]}, ensure_ascii=False).encode()
    req = urllib.request.Request(h["X-Ozma-URL"].rstrip("/") + "/transaction", body,
                                 {"Authorization": "Bearer " + _ozma_token(h),
                                  "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def load_invoices():
    rows = ozma_rows(INVOICES_QUERY)
    return [r for r in rows if not TEST_RE.search("%s %s" % (r.get("company") or "", r.get("product") or ""))]


# ======================= Диск (через свой MCP-сервер) =======================

class DiskSays(RuntimeError):
    """Отказ со стороны сервера Диска, переданный текстом."""


class Disk:
    """Клиент MCP-сервера Диска: токен на весь Диск остаётся у него, у нас — только его токен.

    Белый список папок и запрет удаления живут на той стороне, здесь их повторять не нужно.
    """

    def __init__(self, url=DISK_MCP, token=None):
        self.url, self.token, self.sid, self.n = url, token or os.environ["YANDEX_DISK_MCP_TOKEN"], None, 0

    def _post(self, body):
        head = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer " + self.token}
        if self.sid:
            head["Mcp-Session-Id"] = self.sid
        req = urllib.request.Request(self.url, json.dumps(body, ensure_ascii=False).encode(), head)
        with urllib.request.urlopen(req, timeout=300) as r:
            if not self.sid:
                self.sid = r.headers.get("Mcp-Session-Id")
            text = r.read().decode("utf-8", "replace")
        for line in text.splitlines():            # ответ приходит кадрами SSE: «data: {…}»
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        return json.loads(text) if text.strip() else {}

    def _open(self):
        if self.sid:
            return
        self._post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                               "clientInfo": {"name": "upd-signed", "version": "1"}}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def call(self, tool, args):
        self._open()
        self.n += 1
        d = self._post({"jsonrpc": "2.0", "id": self.n + 1, "method": "tools/call",
                        "params": {"name": tool, "arguments": args}})
        if d.get("error"):
            raise RuntimeError("Диск отказал на %s: %s" % (tool, (d["error"] or {}).get("message")))
        res = d.get("result") or {}
        if res.get("isError"):
            raise RuntimeError("Диск отказал на %s: %s" % (
                tool, " ".join(c.get("text", "") for c in res.get("content") or [])[:300]))
        out = (res["structuredContent"] or {}).get("result") if "structuredContent" in res else \
            " ".join(c.get("text", "") for c in res.get("content") or [])
        # Сервер Диска отдаёт свои ошибки доступа и API текстом с isError=false
        # («Путь на Диске не найден (404).»), поэтому строка в ответе — это отказ, а не данные.
        if isinstance(out, str):
            raise DiskSays(out.strip())
        return out

    def names(self, folder):
        """Имена файлов в папке; папки нет — None (её ещё надо создать)."""
        try:
            items = self.call("list_folder", {"path": folder}) or []
        except DiskSays as e:
            if "404" in str(e):
                return None
            raise
        return [(i.get("name") if isinstance(i, dict) else str(i)) for i in items]

    def put(self, folder, name, content):
        """Файл в папку. Такой уже лежит — не перезаписываем (на той стороне это запрещено)."""
        path = folder.rstrip("/") + "/" + name
        have = self.names(folder)
        if have is None:
            self.call("create_folder", {"path": folder})
            have = []
        if name in have:
            return path, False
        os.makedirs(TMP_DIR, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="upd-", suffix=".bin", dir=TMP_DIR)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(content)
            try:
                self.call("upload", {"local_path": tmp, "disk_path": path})
            except DiskSays as e:
                if "409" not in str(e):      # 409 — такой файл уже лёг, перезаписи там нет
                    raise
                return path, False
        finally:
            os.unlink(tmp)
        return path, True


# ======================= Notion =======================

def notion(method, path, body=None, tries=5):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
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
            raise RuntimeError("Notion %s: %s %s → %s" % (
                e.code, method, path, e.read()[:300].decode("utf-8", "replace")))


def _prop_name(props):
    for prop in (props or {}).values():
        if (prop or {}).get("type") == "title":
            return "".join(x.get("plain_text") or "" for x in prop.get("title") or []).strip()
    return ""


def notion_tasks():
    """{«b2c:<id>»: задача} по полю «Карточка в Озме» — тот же ключ, что у проверок 10:00."""
    tasks, cursor = {}, None
    while True:
        body = {"page_size": 100, "filter": {"property": CARD_PROP, "url": {"is_not_empty": True}}}
        if cursor:
            body["start_cursor"] = cursor
        d = notion("POST", "/databases/%s/query" % TASKS_DB, body)
        for p in d.get("results") or []:
            if p.get("archived") or p.get("in_trash"):
                continue
            props = p.get("properties") or {}
            card = (props.get(CARD_PROP) or {}).get("url") or ""
            m = re.search(r"[?&]id=(\d+)", card)
            if not m or "/views/reports/offer_invoice" not in card:
                continue
            tasks["b2c:%s" % m.group(1)] = {
                "id": p["id"], "url": p.get("url") or "", "title": _prop_name(props),
                "status": ((props.get(STATUS_PROP) or {}).get("status") or {}).get("name") or "",
                "status2": ((props.get(STATUS2_PROP) or {}).get("status") or {}).get("name") or "",
                "stage": ((props.get(STAGE_PROP) or {}).get("select") or {}).get("name") or "",
                "way": ((props.get(WAY_PROP) or {}).get("select") or {}).get("name") or "",
                "sent": (((props.get(SENT_PROP) or {}).get("date")) or {}).get("start") or "",
                "signed": (((props.get(SIGNED_PROP) or {}).get("date")) or {}).get("start") or "",
                "touch": (((props.get(TOUCH_PROP) or {}).get("date")) or {}).get("start") or "",
                "disk": (props.get(DISK_PROP) or {}).get("url") or ""}
        if not d.get("has_more"):
            return tasks
        cursor = d.get("next_cursor")


def page_todos(page_id, depth=2):
    """Галочки задачи, включая вложенные в тоггл: в шаблоне задачи чек-лист лежит и так, и так."""
    out = []

    def walk(block_id, level):
        cursor = None
        while True:
            q = "?page_size=100" + ("&start_cursor=" + cursor if cursor else "")
            d = notion("GET", "/blocks/%s/children%s" % (block_id, q))
            for b in d.get("results") or []:
                if b.get("type") == "to_do":
                    out.append({"id": b["id"],
                                "text": "".join(x.get("plain_text") or ""
                                                for x in (b.get("to_do") or {}).get("rich_text") or []),
                                "checked": bool((b.get("to_do") or {}).get("checked"))})
                if b.get("has_children") and level < depth:
                    walk(b["id"], level + 1)
            if not d.get("has_more"):
                return
            cursor = d.get("next_cursor")

    walk(page_id, 0)
    return out


def add_comment(page_id, parts):
    """Комментарий к задаче. parts — [(текст, ссылка|None)] из rules.format_comment."""
    rich = [{"type": "text", "text": dict({"content": text}, **({"link": {"url": url}} if url else {}))}
            for text, url in parts]
    notion("POST", "/comments", {"parent": {"page_id": page_id}, "rich_text": rich})


def check_todo(block_id):
    notion("PATCH", "/blocks/%s" % block_id, {"to_do": {"checked": True}})


def task_patch(task, sig_date, upd_date, disk_url, close):
    """Что поменять в задаче. Заполняем пустое, двигаем этап и (если решено) закрываем.

    Чужое не перетираем: способ, дату отправки и ссылку на Диск ставим только там, где пусто,
    «Статус» в «Архив» не переводим обратно — это решение человека.
    """
    props = {STAGE_PROP: {"select": {"name": STAGE_DONE}},
             SIGNED_PROP: {"date": {"start": sig_date.isoformat()}}}
    if not task.get("way"):
        props[WAY_PROP] = {"select": {"name": WAY_EDO}}
    if not task.get("sent") and upd_date:
        props[SENT_PROP] = {"date": {"start": upd_date.isoformat()}}
    if disk_url and not task.get("disk"):
        props[DISK_PROP] = {"url": disk_url}
    if (task.get("touch") or "")[:10] < sig_date.isoformat():
        props[TOUCH_PROP] = {"date": {"start": sig_date.isoformat()}}
    if close:
        props[STATUS_PROP] = {"status": {"name": DONE}}
        if task.get("status2") and task["status2"] not in (DONE, ARCHIVE):
            props[STATUS2_PROP] = {"status": {"name": DONE}}
    return props


def task_reopen():
    """Аннулировали после закрытия: задачу открываем заново, дату подписания снимаем."""
    return {STATUS_PROP: {"status": {"name": "В работе"}},
            STAGE_PROP: {"select": {"name": STAGE_SIGNING}},
            SIGNED_PROP: {"date": None}}


# ======================= Telegram =======================

def tg(method, body):
    proxy = os.environ.get("TG_PROXY", "")
    opener = urllib.request.build_opener(
        *([urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []))
    data = urllib.parse.urlencode(body).encode()
    with opener.open("https://api.telegram.org/bot%s/%s" % (os.environ["BOT_TOKEN"], method),
                     data, timeout=30) as r:
        d = json.load(r)
    if not d.get("ok"):
        raise RuntimeError("Telegram %s не ok: %s" % (method, d.get("description")))
    return d


def send(text, thread=THREAD_B2C):
    return tg("sendMessage", {"chat_id": CHAT_ID, "message_thread_id": thread, "text": text,
                              "parse_mode": "HTML", "disable_web_page_preview": "true"})["result"]["message_id"]


# ======================= состояние =======================

def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def remember_msg(mid, ref):
    """message_id → запись, чтобы реплай в чате попал к Егору на нужный документ."""
    msgs = load_json(MSG_FILE, {})
    msgs[str(mid)] = ref
    for old in list(msgs)[:-MSG_KEEP]:
        del msgs[old]
    save_json(MSG_FILE, msgs)


# ======================= прогон =======================

def _ru_date(s):
    m = re.match(r"(\d{2})\.(\d{2})\.(\d{4})", (s or "").strip())
    return datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else None


def handle(upd, full, invoices, tasks, disk, dry, again=False):
    """Один подписанный УПД: Диск → Озма → Notion → текст отбивки.

    → {«log», «text», «ref», «closed», «pending»}. pending=«folder» значит, что в карточке
    документа не заполнена папка на Диске: дело не доведено, и следующий прогон вернётся к нему
    сам, как только папка появится (again=True) — второй раз человека об этом не просим.
    """
    sig = rules.signature(full)
    upd = dict(upd, basis=basis_of(full), signed_at=sig.get("at"), kind=rules.title_kind(full))
    inv, _how, why = rules.match_invoice(upd, invoices)
    if not inv:
        # Зовём человека там, где документ похож на наш: номер основания как у счёта-оферты,
        # либо основания нет вовсе, а компания среди наших b2c. Иначе это b2b, розница или
        # выплата — таких УПД большинство, и отбивка по ним была бы шумом.
        fresh = sig.get("at") and (datetime.datetime.now() - sig["at"]).days <= ORPHAN_DAYS
        if fresh and (rules.looks_like_offer(upd["basis"])
                      or (not upd["basis"] and rules.inn_known(upd["inn"], invoices))):
            return {"log": "%s: %s — задача не найдена (%s)" % (upd["company"], upd["number"], why),
                    "text": rules.format_orphan(upd, why), "ref": None, "closed": False,
                    "pending": None, "digest": None}
        return {"log": "%s: %s — %s (%s), молчу" % (
            upd["company"], upd["number"], "не нашла, подписан давно" if not fresh else "не b2c",
            why or "нет основания"),
            "text": None, "ref": None, "closed": False, "pending": None, "digest": None}

    ref = {"kind": "upd", "id": inv["id"], "ozma": OZMA_CARD % inv["id"],
           "notion": None, "label": "%s — УПД %s" % (inv.get("company") or "", upd["number"])}
    task = tasks.get("b2c:%d" % inv["id"])
    if not task:
        why = "счёт-оферта в Озме есть (id %d), а задачи с этой карточкой на доске нет" % inv["id"]
        return {"log": "%s: %s — нет задачи на доске" % (upd["company"], upd["number"]),
                "text": rules.format_orphan(upd, why), "ref": ref, "closed": False,
                "pending": None, "digest": None}
    ref["notion"] = task["url"]

    # 1. Диск. Папки у документа в Озме нет — ничего не выгружаем и задачу не закрываем.
    folder = (inv.get("folder") or "").rstrip().rstrip("/")
    if again and not folder:
        return {"log": "%s: УПД %s — всё ещё жду папку на Диске" % (inv.get("company") or "", upd["number"]),
                "text": None, "ref": ref, "closed": False, "pending": "folder", "digest": None}
    disk_info, pdf_name = None, None
    if folder:
        pdf_name, zip_name = rules.disk_names(upd, inv)
        files = []
        for name, link, label in ((pdf_name, upd["pdf"], "УПД (PDF)"), (zip_name, upd["zip"], "архив ЭДО")):
            if not link:
                continue
            if dry:
                files.append(label)
                continue
            _path, created = disk.put(folder, name, saby_file(link))
            files.append(label if created else label + " (уже был)")
        disk_info = {"folder": folder.split(":/", 1)[-1], "url": rules.disk_client_url(folder), "files": files}

    # 2. Озма: ссылка на выгруженный УПД в карточке документа — она же гасит напоминания 10:00.
    if disk_info and pdf_name and not inv.get("upd_url") and not dry:
        ozma_set("reports", "offer_invoices", inv["id"],
                 {"upd_url": rules.disk_client_url(folder + "/" + pdf_name)})

    # 3. Notion: галочки, поля, закрытие.
    todos = page_todos(task["id"])
    plan = rules.plan_todos(todos)
    close = bool(plan["close"] and disk_info)
    comment = rules.format_comment(upd, inv, sig, plan, disk_info)
    if not dry:
        for block in plan["check"]:
            check_todo(block)
        notion("PATCH", "/pages/%s" % task["id"],
               {"properties": task_patch(task, sig["at"].date(), _ru_date(upd["date"]),
                                         (disk_info or {}).get("url"), close)})
        add_comment(task["id"], comment)
    text = (rules.format_uploaded(upd, inv, task, plan, disk_info) if again
            else rules.format_signed(upd, inv, sig, task, plan, disk_info))
    return {"log": "%s: УПД %s подписан %s, задача %s%s" % (
        inv.get("company") or upd["company"], upd["number"], rules.dmy(sig["at"]),
        "закрыта" if close else "обновлена", "" if disk_info else ", папки на Диске нет"),
        "text": text, "ref": ref, "closed": close, "pending": None if disk_info else "folder",
        "comment": comment,
        "digest": {"title": task.get("title") or inv.get("company") or "", "url": task.get("url") or "",
                   "number": upd["number"], "closed": close, "left": plan["left"],
                   "pending": None if disk_info else "folder"}}


def handle_annulled(upd, inv, task, dry, annul=None):
    """Аннулировали после закрытия: задачу открываем заново и снимаем ссылку на УПД в Озме.

    Без второго шага напоминания 10:00 по этому документу молчат (их гасит upd_url), и
    задача про настоящий, исправленный УПД больше никому не попадается.
    """
    if not dry:
        if task:
            notion("PATCH", "/pages/%s" % task["id"], {"properties": task_reopen()})
        if inv and inv.get("upd_url"):
            ozma_set("reports", "offer_invoices", inv["id"], {"upd_url": None})
    return ("%s: УПД %s аннулирован, задача открыта заново, upd_url снят" % (
        (inv or {}).get("company") or upd["company"], upd["number"]),
        rules.format_annulled(upd, inv, task, annul))


def run(dry=False, catch_up=False, only=None, limit=None, verbose=False):
    state = load_json(STATE_FILE, None)
    first = state is None
    state = state or {"docs": {}}
    docs_state = state.setdefault("docs", {})
    seed = first and not catch_up and not only

    invoices = load_invoices()
    tasks = notion_tasks()
    disk = None if dry else Disk()
    log, backlog, failed, handled, digest = [], [], 0, 0, []

    def keep(key, known, facts, **extra):
        docs_state[key] = dict(known, rev=facts["rev"], state=facts["state"], **extra)
        if not dry:
            save_json(STATE_FILE, state)

    for d in list_upd(number=only):
        facts = upd_facts(d)
        if only and facts["number"] != only:
            continue
        key, known = facts["id"], docs_state.get(facts["id"]) or {}
        pending = known.get("pending")
        settled = known.get("done") and not pending
        changed = known.get("rev") != facts["rev"] or known.get("state") != facts["state"]
        if settled and not changed and not only:
            continue
        if facts["state"] in NO_SIGNATURE_STATES:
            keep(key, known, facts)
            continue
        if TEST_RE.search("%s %s" % (facts["company"], facts["number"])):
            keep(key, known, facts, done="тест")
            continue

        full = read_upd(key) or {}
        sig = rules.signature(full)
        annul = rules.annulment(full)

        if annul and known.get("closed"):
            inv, _how, _why = rules.match_invoice(dict(facts, basis=basis_of(full)), invoices)
            task = tasks.get("b2c:%d" % inv["id"]) if inv else None
            line, text = handle_annulled(facts, inv, task, dry, annul)
            log.append(line)
            if verbose and text:
                log.append("    " + text.replace("\n", "\n    "))
            if not dry:
                try:
                    send(text)
                except Exception:
                    traceback.print_exc()
                    failed += 1
            keep(key, known, facts, closed=False, pending=None)
            continue
        if not sig or annul:
            keep(key, known, facts)
            continue
        if settled and not only:
            keep(key, known, facts)
            continue
        if seed:
            # Первый прогон только засевает состояние: иначе в чат разом уедет год подписаний.
            keep(key, known, facts, done=datetime.date.today().isoformat(), seeded=True)
            backlog.append("%s — УПД %s от %s, подписан %s" % (
                facts["company"], facts["number"], facts["date"], rules.dmy(sig.get("at"))))
            continue
        if limit is not None and handled >= limit:
            log.append("дошли до --max %d, остальное в следующий прогон" % limit)
            break

        try:
            got = handle(facts, full, invoices, tasks, disk, dry, again=pending == "folder")
        except Exception as e:
            traceback.print_exc()
            log.append("%s: %s — ошибка: %s" % (facts["company"], facts["number"], e))
            failed += 1
            continue
        handled += 1
        if got.get("digest"):
            digest.append(got["digest"])
        log.append(got["log"])
        if verbose and got["text"]:
            log.append("    " + got["text"].replace("\n", "\n    "))
        if got["text"] and not dry:
            try:
                mid = send(got["text"])
                if got["ref"]:
                    remember_msg(mid, got["ref"])
            except Exception:
                traceback.print_exc()
                failed += 1
                continue       # состояние не двигаем: отбивка уйдёт в следующий прогон
        keep(key, known, facts, done=datetime.date.today().isoformat(),
             closed=got["closed"], pending=got["pending"], task=(got["ref"] or {}).get("notion"))
        if not dry:
            time.sleep(0.5)    # лимит Telegram на сообщения в группу

    # Сводка одним сообщением — после всех отбивок, чтобы было видно итог прогона целиком.
    # По одному документу её не шлём: отбивка уже всё сказала.
    if len(digest) > 1:
        text = rules.format_digest(digest, datetime.datetime.now(MSK).strftime("%d.%m.%Y"))
        log.append("сводка: закрыто %d, обновлено %d, ждут папку %d" % (
            sum(1 for i in digest if i["closed"]),
            sum(1 for i in digest if not i["closed"] and not i["pending"]),
            sum(1 for i in digest if i["pending"])))
        if verbose:
            log.append("    " + text.replace("\n", "\n    "))
        if not dry:
            try:
                send(text)
            except Exception:
                traceback.print_exc()
                failed += 1

    if not dry:
        save_json(STATE_FILE, state)
    if seed:
        log.append("первый прогон: засеяно документов %d, сообщений нет" % len(docs_state))
        log.extend("  подписан до первого прогона: " + b for b in backlog)
        if backlog:
            log.append("  разобрать их: python3 upd_signed.py --catch-up (можно с --max N)")
    if failed:
        raise RuntimeError("не доведено до конца документов: %d" % failed)
    return log


def _saby_silence(msg):
    """Помечает молчание СБИС и зовёт в чат, только если оно затянулось.

    04.12.2026 СБИС дважды замолчал на несколько минут, и чат получил два «прошло с ошибкой»,
    хотя терять было нечего: прогон раз в два часа, следующий берёт ровно то же. Пишем, когда
    молчит дольше SABY_SILENCE_H — это уже не блип, а повод идти смотреть.
    """
    state = load_json(STATE_FILE, None) or {"docs": {}}
    spell = state.get("saby_silence") or {}
    since = spell.get("since") or time.time()
    hours = (time.time() - since) / 3600.0
    say = hours >= SABY_SILENCE_H and not spell.get("warned")
    state["saby_silence"] = {"since": since, "warned": bool(spell.get("warned")) or say}
    save_json(STATE_FILE, state)
    if say:
        tg("sendMessage", {"chat_id": CHAT_ID, "message_thread_id": THREAD_SUMMARY,
                           "parse_mode": "HTML",
                           "text": "⚠️ СБИС не отвечает уже %d ч, слежение за подписанием УПД "
                                   "стоит: %s" % (int(hours), html.escape(msg)[:200])})
    return say


def _saby_back():
    """СБИС ответил — снимаем пометку и, если жаловались, говорим, что отпустило."""
    state = load_json(STATE_FILE, None)
    if not state or not state.get("saby_silence"):
        return
    warned = (state.pop("saby_silence") or {}).get("warned")
    save_json(STATE_FILE, state)
    if warned:
        tg("sendMessage", {"chat_id": CHAT_ID, "message_thread_id": THREAD_SUMMARY,
                           "text": "СБИС снова отвечает, слежение за подписанием УПД идёт."})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--catch-up", action="store_true", help="разобрать и подписанное до первого прогона")
    ap.add_argument("--only", help="номер документа СБИС")
    ap.add_argument("--max", type=int, help="не больше N документов за прогон")
    ap.add_argument("-v", "--verbose", action="store_true", help="печатать и текст отбивок")
    a = ap.parse_args(argv)
    try:
        log = run(dry=a.dry_run, catch_up=a.catch_up, only=a.only, limit=a.max, verbose=a.verbose)
    except SabyUnavailable as e:
        traceback.print_exc()
        if not a.dry_run:
            _saby_silence(str(e))
        return 0
    except Exception as e:
        traceback.print_exc()
        if not a.dry_run:
            try:
                tg("sendMessage", {"chat_id": CHAT_ID, "message_thread_id": THREAD_SUMMARY,
                                   "parse_mode": "HTML",
                                   "text": "⚠️ Слежение за подписанием УПД прошло с ошибкой: "
                                           + html.escape(str(e))[:300]})
            except Exception:
                traceback.print_exc()
        return 1
    if not a.dry_run:
        _saby_back()
    for line in log:
        print(("[dry-run] " if a.dry_run else "") + line)
    print("итого: %d" % len([x for x in log if not x.startswith("  ")]))
    return 0


def require_env(dry=False):
    """Публичный репозиторий: id чатов, токены и пароли живут в .env, не в коде.
    Список переменных и к какому .env на сервере они относятся — scripts/.env.example."""
    missing = [n for n in (NEEDED_DRY if dry else NEEDED) if not os.environ.get(n)]
    if missing:
        sys.exit("нет переменных окружения: %s — см. scripts/.env.example" % ", ".join(missing))


if __name__ == "__main__":
    require_env("--dry-run" in sys.argv)
    sys.exit(main())

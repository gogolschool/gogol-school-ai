"""Правила отбивки «контрагент подписал УПД» — чистые функции без сети.

Спека: docs/superpowers/specs/2026-12-03-upd-signed-watch-design.md

Три вещи, которые здесь решаются и которые нельзя делать «на глазок»:

1. **Что считать подписью.** Текстовое состояние документа для этого не годится: у одного и
   того же подписанного УПД оно бывает «Выполнение завершено успешно», «Доставлен»,
   «Ожидает аннулирования» и даже «Выполнение завершено с проблемами». Факт подписания —
   это появление у документа **титула покупателя** (`УпдСчфДопПокуп`/`УпдДопПокуп`) со
   входящей подписью. Дата подписания — дата редакции этого вложения.
2. **К какой задаче относится УПД.** В XML титула продавца есть `ОснПер` с номером
   счёта-оферты вида `INACHE03-3` или `OU01-202610-1` — это «код продукта + doc_number»
   из `reports.offer_invoices`. Сумма ключом быть не может: у УЦ «Бюджет» шесть УПД по
   1500 ₽ с одним ИНН, а у Авито Тех ИНН в Озме вообще пуст.
3. **Какие галочки в задаче трогать и когда закрывать.** Формулировки пунктов в задачах
   разные, поэтому ищем по подстроке; не нашли — не трогаем и говорим об этом вслух.
"""
import datetime
import html
import re

BUYER_TITLES = ("УпдСчфДопПокуп", "УпдДопПокуп")      # титул покупателя = подпись контрагента
SELLER_TITLES = ("УпдСчфДоп", "УпдДоп")               # наш титул, из него берём основание
ANNULLED = "Аннулирован по соглашению"
ANNUL_WAIT = "Ожидает аннулирования"
ANNUL_ATTACH = "АннулПредлож"                         # «Соглашение об аннулировании электронного документа»
ANNUL_RE = re.compile("ннулиров", re.I)               # «Запрос на аннулирование», «Отправка соглашения…»
INCOMING = "Входящая"

# ---------- даты ----------

def parse_dt(s):
    """«15.10.2026 12.26.20» → datetime; «15.10.2026» тоже понимаем. Иначе None."""
    if not s:
        return None
    m = re.match(r"(\d{2})\.(\d{2})\.(\d{4})(?:\s+(\d{2})\.(\d{2})\.(\d{2}))?", s.strip())
    if not m:
        return None
    d, mo, y, hh, mm, ss = m.groups()
    return datetime.datetime(int(y), int(mo), int(d), int(hh or 0), int(mm or 0), int(ss or 0))


def dmy(d):
    return d.strftime("%d.%m.%Y") if d else ""


def hm(d):
    return d.strftime("%H:%M") if d else ""


# ---------- факты о документе СБИС ----------

def state_of(doc):
    st = doc.get("Состояние")
    return (st or {}).get("Название") if isinstance(st, dict) else (st or "")


def annulment(doc):
    """Аннулирование документа: {«at», «why», «accepted»} или None.

    Состояние документа для этого не годится так же, как и для подписи: у УПД 5/10/0001,
    по которому мы 12.10.2026 отправили соглашение об аннулировании («неверно указан НДС»),
    состояние так и осталось «Выполнение завершено успешно» — и проверка 03.12 закрыла по
    его подписи задачу, которую закрывать было нельзя. Признак — служебное вложение
    «Соглашение об аннулировании» (АннулПредлож) или событие со словом «аннулирование».

    Принято аннулирование или только предложено — для нас одно и то же: подпись такого
    документа ничего не доказывает, задачу по ней закрывать нельзя. Разницу отдаём в
    «accepted», чтобы честно написать это в чат.
    """
    events = [e for e in doc.get("Событие") or [] if ANNUL_RE.search((e or {}).get("Название") or "")]
    marked = bool(events) or bool(attachments(doc, (ANNUL_ATTACH,)))
    st = state_of(doc)
    if not marked and st not in (ANNULLED, ANNUL_WAIT):
        return None
    at = max((parse_dt(e.get("ДатаВремя")) for e in events), default=None,
             key=lambda d: d or datetime.datetime.min)
    why = next((e.get("Комментарий") for e in events if (e.get("Комментарий") or "").strip()), "")
    return {"at": at, "why": (why or "").strip(), "accepted": st == ANNULLED}


def is_annulled(doc):
    """Аннулирован или аннулирование уже запрошено — в обоих случаях подпись не в счёт."""
    return annulment(doc) is not None


def annul_pending(doc):
    a = annulment(doc)
    return bool(a) and not a["accepted"]


def rev_dt(obj):
    """Дата редакции. СБИС отдаёт «Редакция» то объектом, то списком редакций
    (у документа — список, у вложения — объект), поэтому понимаем оба вида."""
    rev = (obj or {}).get("Редакция")
    if isinstance(rev, list):
        actual = [r for r in rev if (r or {}).get("Актуален") == "Да"] or rev
        return max((parse_dt((r or {}).get("ДатаВремя")) for r in actual if r), default=None)
    return parse_dt((rev or {}).get("ДатаВремя")) if isinstance(rev, dict) else None


def attachments(doc, types):
    return [a for a in doc.get("Вложение") or [] if a.get("Тип") in types]


def seller_title(doc):
    """Наш титул с файлом XML — из него читаем основание. Берём последнюю редакцию."""
    have = [a for a in attachments(doc, SELLER_TITLES) if (a.get("Файл") or {}).get("Ссылка")]
    have.sort(key=lambda a: rev_dt(a) or datetime.datetime.min)
    return have[-1] if have else None


def signature(doc):
    """Подпись контрагента: {«at», «who», «org»} или None, если титула покупателя ещё нет.

    Именно этот факт и есть «подписал»: состояние документа врёт (см. шапку модуля).
    """
    best = None
    for a in attachments(doc, BUYER_TITLES):
        sig = next((s for s in a.get("Подпись") or [] if s.get("Направление") == INCOMING), None)
        if not sig:
            continue
        at = rev_dt(a)
        cert = sig.get("Сертификат") or {}
        found = {"at": at, "who": (cert.get("ФИО") or "").strip(), "org": (cert.get("Название") or "").strip()}
        if best is None or (at and best["at"] and at > best["at"]):
            best = found
    return best


def basis_number(xml_text):
    """Номер счёта-оферты из `ОснПер` титула продавца: «INACHE03-3», «OU01-202610-1».

    Бывает и без слова «Счет-оферта» («No OU05-202609-1»), поэтому цепляемся не за
    префикс, а за сам номер: латиница/цифры, дальше дефисы и цифры.
    """
    if not xml_text:
        return ""
    m = re.search(r'<ОснПер[^>]*РеквНомерДок="([^"]*)"', xml_text)
    if not m:
        return ""
    raw = m.group(1)
    num = re.search(r"([A-Za-z]{2,}[A-Za-z0-9]*(?:-\d+)+)", raw)
    if num:
        return num.group(1)
    # Основание — не счёт-оферта (договор, счёт, «б/н»): оставляем как есть, но без слов,
    # которыми Saby начинает название, иначе в сообщении выйдет «счёта-оферты Счет № … нет».
    return re.sub(r"^(?:(?:(?:счет|счёт)[-\s]?оферта|счет|счёт|договор|акт|no|№)[\s.№]*)+", "",
                  raw.strip(), flags=re.I).strip()


# ---------- связка с документом Озмы ----------

def product_code(product):
    """«INACHE03 Иначе, 3 поток» → «INACHE03». Пусто → пусто."""
    return ((product or "").strip().split() or [""])[0]


def invoice_key(inv):
    """Ключ счёта-оферты, как он выглядит в основании УПД: «код продукта» + «-» + doc_number."""
    code, num = product_code(inv.get("product")), (inv.get("doc_number") or "").strip()
    return "%s-%s" % (code, num) if code and num else ""


def _key_in(basis, key):
    """Ключ целиком, а не как префикс: «OU01-202610-1» не должен совпасть с «…-11»."""
    return bool(key) and bool(re.search(re.escape(key) + r"(?!\d)", basis or "", re.I))


def looks_like_offer(basis):
    """Номер основания похож на счёт-оферту («OU01-202610-1»), а не на договор («26/11/16-1»).

    По этому признаку решаем, звать ли человека: УПД без похожего основания — это b2b,
    розница или выплата, и отбивка по нему была бы шумом.
    """
    return bool(re.fullmatch(r"[A-Za-z]{2,}[A-Za-z0-9]*(?:-\d+)+", (basis or "").strip()))


def inn_known(inn, invoices):
    """ИНН встречается среди счетов-оферт — значит, компания наша, b2c, и молчать нельзя."""
    inn = (inn or "").strip()
    return bool(inn) and any((i.get("inn") or "").strip() == inn for i in invoices)


def match_invoice(upd, invoices):
    """УПД → счёт-оферта Озмы. → (документ|None, как_нашли, почему_нет).

    Порядок: основание (единственный надёжный ключ) → ИНН и сумма, если кандидат ровно один.
    Ни одного или несколько — возвращаем None и причину: об этом будет отбивка «не нашла»,
    а не тишина. Документ, которого нет в offer_invoices, — это b2b, его мы не ведём.
    """
    basis = upd.get("basis") or ""
    by_basis = [i for i in invoices if _key_in(basis, invoice_key(i))]
    if len(by_basis) == 1:
        return by_basis[0], "основание", ""
    if len(by_basis) > 1:
        return None, "", "в Озме несколько счетов-оферт с номером %s" % basis
    inn, amount = (upd.get("inn") or "").strip(), upd.get("amount")
    if inn and amount is not None:
        same = [i for i in invoices
                if (i.get("inn") or "").strip() == inn and _same_money(i.get("amount"), amount)]
        if len(same) == 1:
            return same[0], "ИНН и сумма", ""
        if len(same) > 1:
            return None, "", "у этого ИНН %d счёта-оферты на ту же сумму — не выбрать" % len(same)
    if basis:
        return None, "", "счёта-оферты %s в Озме нет" % basis
    return None, "", "в УПД не указано основание, по ИНН и сумме не нашла"


def _same_money(a, b):
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) < 0.01


# ---------- галочки задачи ----------

TODO_UPLOAD = "upload"    # «Выгрузить все сканы документов/или доки из ЭДО на яндекс диск»
TODO_SIGN = "sign"        # «Подписать акт/УПД с контрагентом»
TODO_EDO = "edo"          # «Получить оригиналы или подписаться в ЭДО» — закрытию не мешает
TODO_PRE = "pre"          # шаги до УПД («сделать акт/УПД», «согласовать счёт-оферту», «сделать счёт»)
TODO_OTHER = "other"


def classify_todo(text):
    """К какому пункту чек-листа относится строка. Порядок проверок важен.

    «Получить оригиналы или подписаться в ЭДО» содержит и «подпис», и «эдо» — его надо
    отличить от «Подписать акт/УПД с контрагентом» раньше, иначе отметим не ту галочку.
    """
    t = (text or "").lower()
    if "выгруз" in t and ("диск" in t or "эдо" in t):
        return TODO_UPLOAD
    if "оригинал" in t or ("эдо" in t and "упд" not in t and "акт" not in t):
        return TODO_EDO
    if "подпис" in t and ("упд" in t or "акт" in t):
        return TODO_SIGN
    # Шаги, которые подписанный УПД доказывает сам: без согласованного счёта-оферты и
    # сделанного УПД подписать его было бы нечем. «Получить оплату» сюда не относится —
    # оплату проверяет человек.
    if "оплат" not in t and (("сделать" in t and ("акт" in t or "счет" in t or "счёт" in t))
                             or "согласовать" in t or ("выставить" in t and ("счет" in t or "счёт" in t))
                             or ("отправить" in t and ("закрывающ" in t or "акт" in t or "упд" in t))):
        return TODO_PRE
    return TODO_OTHER


def plan_todos(todos):
    """Что отметить и можно ли закрывать задачу.

    todos — [{«id», «text», «checked»}] в порядке страницы.
    → {«check»: [id…], «check_text»: [текст…], «missing»: [вид…], «left»: [текст…], «close»: bool}

    Решение Бэллы 03.12.2026: закрываем автоматом, если незакрытыми остались только пункты
    про подписание в ЭДО (их отмечают не всегда, и ждать их — значит не закрыть никогда) и
    шаги до УПД, которые подписанный УПД доказывает. Любой другой незакрытый пункт —
    «Получить оплату», записи в отчёты и прочее — закрытие останавливает.
    """
    check, check_text, missing, left = [], [], [], []
    seen = set()
    for t in todos:
        kind = classify_todo(t.get("text"))
        seen.add(kind)
        if kind in (TODO_UPLOAD, TODO_SIGN, TODO_PRE):
            if not t.get("checked"):
                check.append(t["id"])
                check_text.append((t.get("text") or "").strip())
            continue
        if not t.get("checked") and kind == TODO_OTHER:
            left.append((t.get("text") or "").strip())
    for kind in (TODO_SIGN, TODO_UPLOAD):
        if kind not in seen:
            missing.append(kind)
    return {"check": check, "check_text": check_text, "missing": missing, "left": left,
            "close": not left}


MISSING_NAME = {TODO_SIGN: "«подписать акт/УПД»", TODO_UPLOAD: "«выгрузить доки из ЭДО»"}


# ---------- Диск ----------

def safe_name(s):
    """Имя файла для Диска: пробелы, «№» и «=» оставляем (они в принятых именах есть),
    слэши и прочее, что ломает путь, выкидываем."""
    out = re.sub(r"[^0-9A-Za-zА-Яа-яёЁ№%._()=,\- ]+", " ", (s or "").strip())
    return re.sub(r"\s{2,}", " ", out).strip(" _.")[:120]


def money_name(v):
    """30000.0 → «30 000.00» — так суммы выглядят в именах файлов на Диске."""
    return "{:,.2f}".format(float(v)).replace(",", " ") if v is not None else ""


def title_kind(doc):
    """«Счет-фактура и УПД» или «УПД» — по типу титула: СЧФ+ДОП или только ДОП."""
    return "Счет-фактура и УПД" if any(
        (a.get("Тип") or "").startswith("УпдСчф") for a in doc.get("Вложение") or []) else "УПД"


def vat_name(invoice):
    """Хвост суммы: «без НДС» или «в т.ч. НДС 11 904.76» — как в именах, что кладут руками."""
    amount = (invoice or {}).get("vat_amount")
    try:
        amount = float(amount or 0)
    except (TypeError, ValueError):
        amount = 0
    return "в т.ч. НДС " + money_name(amount) if amount > 0 else "без НДС"


def surname(invoice):
    """Фамилия ученика — она стоит в скобках у имён файлов в папках компаний."""
    who = ((invoice or {}).get("student") or "").strip().split()
    return who[0] if who else ""


def disk_names(upd, invoice):
    """«Счет-фактура и УПД 08.11.26 № 8-11-0002 = 250 000.00 в т.ч. НДС 11 904.76 (Сивале, подписан).pdf».

    Образец — имена, которые уже лежат в папках компаний: иначе в одной папке окажутся два
    стиля и глазами нужный файл не найти.
    """
    num = (upd.get("number") or "без-номера").replace("/", "-")
    short = re.sub(r"\.(\d{2})(\d{2})$", r".\2", upd.get("date") or "")   # 08.11.2026 → 08.11.26
    parts = [upd.get("kind") or "УПД", short, "№", num]
    if upd.get("amount") is not None:
        parts += ["=", money_name(upd.get("amount")), vat_name(invoice)]
    who = surname(invoice)
    parts.append("(%s, подписан)" % who if who else "(подписан)")
    base = safe_name(" ".join(p for p in parts if p))
    return base + ".pdf", base + " архив ЭДО.zip"


def disk_client_url(path):
    """disk:/Папка/Файл → ссылка, какую человек открывает в вебе (так же сделаны upd_url в Озме)."""
    import urllib.parse
    rel = (path or "").split(":", 1)[-1].lstrip("/")
    return "https://disk.360.yandex.ru/client/disk/" + urllib.parse.quote(rel)


# ---------- сообщения ----------

def _a(url, text):
    return '<a href="%s">%s</a>' % (html.escape(url or "", quote=True), html.escape(text or ""))


def _money(v):
    return "{:,.0f} ₽".format(float(v)).replace(",", " ") if v is not None else ""


def _head(upd, invoice):
    company = (invoice or {}).get("company") or upd.get("company") or "контрагент"
    return "✅ %s подписал УПД" % html.escape(company)


def _doc_line(upd):
    return "УПД № %s от %s%s" % (html.escape(upd.get("number") or "?"),
                                 html.escape(upd.get("date") or "?"),
                                 " на " + _money(upd.get("amount")) if upd.get("amount") else "")


def _signed_line(sig):
    who = (sig.get("who") or "").title()
    when = "%s в %s" % (dmy(sig.get("at")), hm(sig.get("at"))) if sig.get("at") else "дата неизвестна"
    return "Подписан %s%s" % (when, ", " + html.escape(who) if who else "")


def format_signed(upd, invoice, sig, task, done, disk):
    """Отбивка «подписали, всё сделано». task — {«url», «title»}, done — результат plan_todos,
    disk — {«folder», «url», «files»} или None, если выгрузить не смогли."""
    lines = [_head(upd, invoice), ""]
    title = (task or {}).get("title") or "задача"
    second = _a(task["url"], title) if (task or {}).get("url") else html.escape(title)
    basis = upd.get("basis")
    # «Счёт-оферта» пишем только там, где основание и правда её номер: у части УПД в основании
    # стоит номер договора или счёта, и называть его счётом-офертой было бы неправдой.
    if basis:
        second += " · %s %s" % ("счёт-оферта" if looks_like_offer(basis) else "основание",
                                html.escape(basis))
    lines.append(second)
    lines.append(_doc_line(upd))
    lines.append(_signed_line(sig))
    lines.append("")
    marks = []
    if done["check"]:
        marks.append("отметила галочки")
    marks.append("этап «УПД отправлен», закрывающие подписаны " + dmy(sig.get("at")) + ", способ ЭДО")
    lines.append("В задаче: " + ", ".join(marks) + ".")
    for kind in done["missing"]:
        lines.append("Галочки %s в задаче нет — отметь руками." % MISSING_NAME[kind])
    if disk:
        lines.append("На Диске: " + _a(disk["url"], disk["folder"]) + " — " + ", ".join(disk["files"]) + ".")
    else:
        lines.append("На Диск не выгрузила — папка у документа в Озме не заполнена. "
                     "Пришли папку реплаем, залью и отмечу галочку.")
    if done["close"] and disk:
        lines.append("Больше незакрытых пунктов нет — задача закрыта, статус «Готово».")
    elif done["left"]:
        lines.append("Осталось в задаче: " + html.escape("; ".join(done["left"])) +
                     ". Задачу не закрываю — ответь «готово», закрою.")
    else:
        lines.append("Задачу закрою, когда файл ляжет на Диск.")
    return "\n".join(lines)


def format_uploaded(upd, invoice, task, done, disk):
    """Папку в Озме заполнили позже — короткая отбивка о том, что дело доведено."""
    title = (task or {}).get("title") or "задача"
    second = _a(task["url"], title) if (task or {}).get("url") else html.escape(title)
    lines = ["📎 %s: УПД № %s выгружен на Диск" % (
        html.escape((invoice or {}).get("company") or upd.get("company") or "контрагент"),
        html.escape(upd.get("number") or "?")), "", second]
    if disk:
        lines.append("На Диске: " + _a(disk["url"], disk["folder"]) + " — " + ", ".join(disk["files"]) + ".")
    if done["close"]:
        lines.append("Галочки отмечены, больше незакрытых пунктов нет — задача закрыта, статус «Готово».")
    elif done["left"]:
        lines.append("Галочки отмечены. Осталось в задаче: " + html.escape("; ".join(done["left"])) +
                     ". Задачу не закрываю — ответь «готово», закрою.")
    return "\n".join(lines)


def format_comment(upd, invoice, sig, done, disk):
    """Комментарий в самой задаче: то же, что в чате, но без ссылки на саму задачу.

    → [(текст, ссылка|None)] — куски для rich_text Notion, ссылка вешается на папку Диска.
    """
    head = "✅ УПД № %s от %s%s подписан %s%s.\n" % (
        upd.get("number") or "?", upd.get("date") or "?",
        " на " + _money(upd.get("amount")) if upd.get("amount") else "",
        dmy(sig.get("at")), " — " + (sig.get("who") or "").title() if sig.get("who") else "")
    out = [(head, None)]
    if disk:
        out.append(("Выгружено на Диск: ", None))
        out.append((disk["folder"], disk["url"]))
        out.append((" — " + ", ".join(disk["files"]) + ".\n", None))
    else:
        out.append(("На Диск не выгружено: папка у документа в Озме не заполнена.\n", None))
    tail = "Отмечено: " + "; ".join(done["check_text"]) + ". " if done.get("check_text") else ""
    tail += "Этап «УПД отправлен», «Закрывающие: подписаны» — дата подписи, способ ЭДО."
    if done["close"] and disk:
        tail += " Других незакрытых пунктов нет — задача закрыта."
    elif done["left"]:
        tail += " Не закрываю: осталось — " + "; ".join(done["left"]) + "."
    out.append((tail, None))
    return out


def format_digest(items, day):
    """Сводка в конце прогона: что закрыто, что обновлено, что ждёт папку."""
    closed = [i for i in items if i["closed"]]
    left = [i for i in items if not i["closed"] and not i["pending"]]
    waiting = [i for i in items if i["pending"]]
    lines = ["📋 Подписанные УПД, сводка за %s" % day, ""]

    def block(title, rows, tail=None):
        if not rows:
            return
        lines.append("%s: %d" % (title, len(rows)))
        for i in rows:
            row = "• " + (_a(i["url"], i["title"]) if i.get("url") else html.escape(i["title"]))
            row += " — УПД %s" % html.escape(i["number"])
            if tail and i.get(tail):
                row += ", осталось: " + html.escape("; ".join(i[tail])[:120])
            lines.append(row)
        lines.append("")

    block("Закрыла задачи", closed)
    block("Обновила, но не закрыла", left, "left")
    block("Ждут папку на Диске в карточке Озмы", waiting)
    return "\n".join(lines).strip()


def format_orphan(upd, why):
    """Подписан, но задачи/счёта-оферты нет — скорее всего b2b. Ничего не трогаем."""
    return "\n".join([
        "✅ %s подписал УПД" % html.escape(upd.get("company") or "контрагент"),
        "",
        _doc_line(upd),
        "Подписан " + dmy(upd.get("signed_at")),
        "",
        html.escape(why) + " — похоже, это b2b, а не b2c.",
        "На Диск не выгружала, в Notion ничего не трогала.",
        "Если задача есть — пришли ссылку реплаем, доделаю.",
    ])


def format_annulled(upd, invoice, task, annul=None):
    title = (task or {}).get("title") or (invoice or {}).get("company") or "задача"
    second = _a(task["url"], title) if (task or {}).get("url") else html.escape(title)
    accepted = (annul or {}).get("accepted")
    head = "♻️ %s: УПД № %s %s" % (
        html.escape((invoice or {}).get("company") or upd.get("company") or "контрагент"),
        html.escape(upd.get("number") or "?"),
        "аннулирован" if accepted else "аннулируется")
    when = dmy((annul or {}).get("at"))
    why = (annul or {}).get("why") or ""
    line = ("Аннулирование принято" if accepted else "Соглашение об аннулировании отправлено") + \
        ((" " + when) if when else "")
    if why:
        line += ": " + html.escape(why)
    return "\n".join([head, "", second, line,
                       "Задача была закрыта по подписанию — открыла заново, этап вернула на «подписание».",
                       "Ссылку на УПД в карточке Озмы убрала, иначе напоминания 10:00 по нему молчат.",
                       "Файл на Диске оставила, в названии пометила «аннулирован»."])

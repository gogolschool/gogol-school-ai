#!/usr/bin/env python3
"""Факт оплаты в «Реестре самозанятых и ИП» (Google Sheets): «Оплачено» + дата выплаты.

Детерминированно, без LLM: читает помесячные листы реестра, ищет строку по номеру
договора или ФИО с совпадением суммы и пишет две ячейки — «коммент» и «Дата вып».
Зовёт шаг разноски выписки в задаче «Выписка 8:00» (`/home/agentbot/bank-statement/prompt.md`):
факты платежа даёт модель, сопоставление и запись делает скрипт. Неоднозначное не пишет
вообще — выходит с кодом 2 и объяснением, дальше решает человек.

CLI:
  registry_paid.py --list [--month "ноябрь 2026"] [--months 3]
  registry_paid.py --mark --date 01.12.2026 --amount 63830 --number SE-26/11/17-3
  registry_paid.py --mark --date 01.12.2026 --amount 247312 --fio "Вавилина Виктория Валерьевна"
  ... --dry-run    # найти строку и напечатать, ничего не записывая

Коды возврата --mark: 0 — проставлено, 2 — не нашлось / несколько кандидатов / сумма не та,
1 — поломка (сеть, доступы, формат аргументов).

Нужны env: REGISTRY_SHEET_ID (id таблицы реестра), GS_SHEETS_KEY (путь к ключу
сервисного аккаунта Google с правом spreadsheets). REGISTRY_READONLY=1 превращает
любой --mark в --dry-run: так сухой прогон задачи не может ничего записать, даже
если модель забудет флаг.

Смотрим только первый блок листа — выплаты со счёта ООО. Блоки ниже («Зп Консоль»,
«Зп Консоль мастера», «Выплата от ИП») в реестре статусом и датой не ведутся.
"""
import argparse
import datetime
import os
import re
import sys
import warnings

# google-api-core ругается на python 3.10 сервера; вывод читает модель, шум ей ни к чему
warnings.filterwarnings("ignore", category=FutureWarning)

MONTHS = ("январь", "февраль", "март", "апрель", "май", "июнь",
          "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь")
# Строки-разделители: с них начинаются блоки, которые в реестре не ведутся статусом.
BLOCK_MARKERS = ("зп консоль", "выплата от ип")
PAID = "Оплачено"
COL_STATUS, COL_PAY_DATE = "I", "J"     # «коммент» и «Дата вып»
HEADERS = {"fio": "ФИО", "number": "№ Договора", "contract_date": "Дата закл дог",
           "amount": "Сумма", "status": "коммент", "pay_date": "Дата вып"}
EPOCH = datetime.date(1899, 12, 30)     # нулевая дата Google Sheets


# ---------- чистые функции ----------

def parse_amount(v):
    """«63 830,00» / 63830 / «63830.5» → float; мусор → None."""
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").replace(" ", "").replace(" ", "").replace(",", ".")
    s = re.sub(r"[^\d.\-]", "", s)
    if not s or s in ("-", "."):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def norm_number(v):
    """Номер договора для сравнения: регистр, пробелы и ё не считаются."""
    return re.sub(r"\s+", "", str(v or "")).upper().replace("Ё", "Е")


def norm_name(v):
    return re.sub(r"\s+", " ", str(v or "")).strip().lower().replace("ё", "е")


def fio_match(registry_fio, payment_fio):
    """Одно ли это лицо. Совпадают фамилия и имя; отчество не требуем (в выписке бывает без него)."""
    a, b = norm_name(registry_fio).split(), norm_name(payment_fio).split()
    if len(a) < 2 or len(b) < 2:
        return bool(a) and bool(b) and a[:1] == b[:1]
    return a[0] == b[0] and a[1] == b[1]


def is_paid(status, pay_date):
    """Строка уже закрыта: в «комменте» написано про оплату или стоит дата выплаты."""
    return "оплач" in norm_name(status) or str(pay_date or "").strip() != ""


def ooo_rows(values, header_row=0):
    """Строки первого блока листа: (номер строки в таблице, словарь по полям HEADERS).

    Останавливаемся на первом разделителе блоков и пропускаем пустые строки.
    """
    if not values:
        return []
    header = [str(h).strip() for h in values[header_row]]
    idx = {}
    for key, title in HEADERS.items():
        idx[key] = header.index(title) if title in header else -1
    out = []
    for n, row in enumerate(values[header_row + 1:], start=header_row + 2):
        fio = str(row[0]).strip() if row else ""
        if not fio:
            continue
        if any(m in norm_name(fio) for m in BLOCK_MARKERS):
            break
        cell = lambda key: (row[idx[key]] if 0 <= idx[key] < len(row) else "")  # noqa: E731
        out.append((n, {key: cell(key) for key in HEADERS}))
    return out


def sheet_names(titles, months_back, today):
    """Листы реестра, где может лежать неоплаченная строка: месяц today и months_back назад.

    Строка живёт на листе месяца договора, а оплачивают её часто в следующем месяце.
    Пробел в конце названия листа («сентябрь 2026 ») не мешает.
    """
    want, y, m = [], today.year, today.month
    for _ in range(months_back + 1):
        want.append("%s %d" % (MONTHS[m - 1], y))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    by_norm = {norm_name(t): t for t in titles}
    return [by_norm[w] for w in (norm_name(x) for x in want) if w in by_norm]


def pick_row(rows, amount, number=None, fio=None):
    """Единственная строка под платёж, или причина, почему её не выбрать.

    → (строка, None) либо (None, «текст для сводки»). rows: [(лист, номер, поля)].
    Номер договора важнее ФИО: по нему платёж опознаётся однозначно, а однофамильцы бывают.
    """
    if number:
        def mine(r):
            return norm_number(r[2]["number"]) == norm_number(number)
        what = "договор %s" % number
    elif fio:
        def mine(r):
            return fio_match(r[2]["fio"], fio)
        what = fio
    else:
        return None, "не задан ни --number, ни --fio"
    same = [r for r in rows if mine(r) and not is_paid(r[2]["status"], r[2]["pay_date"])]
    if not same:
        closed = [r for r in rows if mine(r)]
        if closed:
            r = closed[0]
            return None, "%s: строка %s!%d уже закрыта (%s, %s)" % (
                what, r[0], r[1], r[2]["status"] or "без статуса", fmt_date(r[2]["pay_date"]) or "без даты")
        return None, "%s: строки в реестре нет" % what
    fit = [r for r in same if amount is not None and abs((parse_amount(r[2]["amount"]) or -1) - amount) < 0.01]
    if len(fit) == 1:
        return fit[0], None
    if not fit:
        sums = ", ".join("%s!%d — %s" % (r[0], r[1], r[2]["amount"]) for r in same)
        return None, "%s: сумма платежа %s не совпала с реестром (%s)" % (what, fmt_amount(amount), sums)
    return None, "%s: подходит несколько строк (%s) — проставь руками" % (
        what, ", ".join("%s!%d" % (r[0], r[1]) for r in fit))


def parse_date(s):
    """«01.12.2026» → date. Иначе ValueError."""
    return datetime.datetime.strptime(str(s).strip(), "%d.%m.%Y").date()


def fmt_date(v):
    """Значение ячейки даты (серийный номер Sheets или текст) → «01.12.2026» или ''."""
    if isinstance(v, (int, float)) and v:
        return (EPOCH + datetime.timedelta(days=int(v))).strftime("%d.%m.%Y")
    return str(v or "").strip()


def fmt_amount(a):
    return "—" if a is None else ("%.2f" % a).rstrip("0").rstrip(".").replace(".", ",")


# ---------- Google Sheets ----------

def require_env(name):
    v = os.environ.get(name, "").strip()
    if not v:
        sys.exit("нет переменной окружения %s — см. scripts/.env.example" % name)
    return v


def sheets_api(write):
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    scope = "https://www.googleapis.com/auth/spreadsheets" + ("" if write else ".readonly")
    creds = service_account.Credentials.from_service_account_file(
        require_env("GS_SHEETS_KEY"), scopes=[scope])
    return build("sheets", "v4", credentials=creds).spreadsheets()


def load(api, sid, titles_wanted):
    """[(лист, номер строки, поля)] по нужным листам, значения без форматирования."""
    meta = api.get(spreadsheetId=sid, fields="sheets.properties.title").execute()
    titles = [s["properties"]["title"] for s in meta["sheets"]]
    sheets = [t for t in titles if norm_name(t) in {norm_name(x) for x in titles_wanted}] \
        if titles_wanted else titles
    rows = []
    for t in sheets:
        values = api.values().get(spreadsheetId=sid, range="'%s'" % t,
                                  valueRenderOption="UNFORMATTED_VALUE").execute().get("values", [])
        rows += [(t, n, f) for n, f in ooo_rows(values)]
    return sheets, rows


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true", help="неоплаченные строки реестра")
    p.add_argument("--mark", action="store_true", help="проставить оплату")
    p.add_argument("--month", help="конкретный лист, например «ноябрь 2026»")
    p.add_argument("--months", type=int, default=3, help="сколько месяцев назад смотреть (по умолчанию 3)")
    p.add_argument("--date", help="дата выплаты ДД.ММ.ГГГГ")
    p.add_argument("--amount", help="сумма платежа")
    p.add_argument("--number", help="№ договора из назначения платежа")
    p.add_argument("--fio", help="ФИО получателя — если номера договора в назначении нет")
    p.add_argument("--dry-run", action="store_true", help="только показать найденную строку")
    a = p.parse_args()
    if not (a.list or a.mark):
        p.error("нужен --list или --mark")
    if os.environ.get("REGISTRY_READONLY") == "1":
        a.dry_run = True     # сухой прогон задачи: записывать нельзя ничем

    sid = require_env("REGISTRY_SHEET_ID")
    api = sheets_api(write=a.mark and not a.dry_run)
    titles = [s["properties"]["title"] for s in
              api.get(spreadsheetId=sid, fields="sheets.properties.title").execute()["sheets"]]
    wanted = [a.month] if a.month else sheet_names(titles, a.months, datetime.date.today())
    sheets, rows = load(api, sid, wanted)
    if not rows:
        sys.exit("листы «%s» не найдены или пусты" % "», «".join(wanted))

    if a.list:
        for sheet, n, f in rows:
            if is_paid(f["status"], f["pay_date"]):
                continue
            print("%s!%d | %s | дог. %s от %s | %s" % (
                sheet, n, f["fio"], f["number"] or "—", fmt_date(f["contract_date"]) or "—", f["amount"]))
        return

    if not a.date:
        p.error("--mark требует --date")
    try:
        pay_date = parse_date(a.date)
    except ValueError:
        p.error("--date в формате ДД.ММ.ГГГГ")
    amount = parse_amount(a.amount)
    if amount is None:
        p.error("--amount не похож на сумму")

    row, why = pick_row(rows, amount, a.number, a.fio)
    if row is None:
        print(why)
        sys.exit(2)
    sheet, n, f = row
    where = "%s!%s%d:%s%d" % (sheet, COL_STATUS, n, COL_PAY_DATE, n)
    if a.dry_run:
        print("проставил бы %s: %s, %s — %s (%s)" % (
            where, PAID, pay_date.strftime("%d.%m.%Y"), f["fio"], f["number"] or "без договора"))
        return
    api.values().update(spreadsheetId=sid, range="'%s'!%s%d:%s%d" % (sheet, COL_STATUS, n, COL_PAY_DATE, n),
                        valueInputOption="USER_ENTERED",
                        body={"values": [[PAID, pay_date.strftime("%d.%m.%Y")]]}).execute()
    print("%s: %s, %s — %s (%s)" % (where, PAID, pay_date.strftime("%d.%m.%Y"),
                                    f["fio"], f["number"] or "без договора"))


if __name__ == "__main__":
    main()

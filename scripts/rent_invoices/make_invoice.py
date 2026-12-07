#!/usr/bin/env python3
"""Счёт на оплату в печатной форме 1С (xlsx).

Реквизиты сторон и банков лежат ВНЕ репозитория:
    ~/.config/gs-rent-invoices/config.json   (образец — config.example.json)

Примеры:
  # один месяц, ставка с НДС 5 %
  python3 make_invoice.py --number А91 --date 2026-11-26 \
      --row "Арендная плата за декабрь 2026 г.=1500000" --vat 5 --bank tochka

  # два месяца одним счётом (как фактически оплачен А81)
  python3 make_invoice.py --number А81 --date 2025-12-21 \
      --row "Арендная плата за январь 2026 г.=900000" \
      --row "Арендная плата за февраль 2026 г.=900000" --vat none --bank sber
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.worksheet.properties import PageSetupProperties

CONFIG_PATH = Path(
    os.environ.get("GS_RENT_INVOICES_CONFIG",
                   Path.home() / ".config" / "gs-rent-invoices" / "config.json")
)

MONTHS_GEN = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]


def load_config(path: Path = CONFIG_PATH) -> dict:
    if not path.exists():
        raise SystemExit(
            f"Нет файла реквизитов {path}. Скопируй config.example.json и заполни."
        )
    return json.loads(path.read_text(encoding="utf-8"))


# --- сумма прописью --------------------------------------------------------

ONES_M = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
ONES_F = ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
         "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят",
        "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот",
            "шестьсот", "семьсот", "восемьсот", "девятьсот"]


def _plural(n: int, forms: tuple[str, str, str]) -> str:
    n = abs(n) % 100
    if 11 <= n <= 19:
        return forms[2]
    n %= 10
    if n == 1:
        return forms[0]
    if 2 <= n <= 4:
        return forms[1]
    return forms[2]


def _triple(n: int, female: bool) -> list[str]:
    ones = ONES_F if female else ONES_M
    out: list[str] = []
    if n // 100:
        out.append(HUNDREDS[n // 100])
    rest = n % 100
    if 10 <= rest <= 19:
        out.append(TEENS[rest - 10])
    else:
        if rest // 10:
            out.append(TENS[rest // 10])
        if rest % 10:
            out.append(ones[rest % 10])
    return out


def amount_in_words(amount: Decimal) -> str:
    """1500000.00 -> 'Один миллион пятьсот тысяч рублей 00 копеек'."""
    amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    rub = int(amount)
    kop = int((amount - rub) * 100)

    groups = [
        (rub // 1_000_000_000 % 1000, ("миллиард", "миллиарда", "миллиардов"), False),
        (rub // 1_000_000 % 1000, ("миллион", "миллиона", "миллионов"), False),
        (rub // 1_000 % 1000, ("тысяча", "тысячи", "тысяч"), True),
        (rub % 1000, None, False),
    ]
    words: list[str] = []
    for value, forms, female in groups:
        if not value:
            continue
        words += _triple(value, female)
        if forms:
            words.append(_plural(value, forms))
    if not words:
        words = ["ноль"]
    text = " ".join(words)
    text = text[0].upper() + text[1:]
    return f"{text} {_plural(rub, ('рубль', 'рубля', 'рублей'))} {kop:02d} копеек"


def money(value: Decimal) -> str:
    whole, _, frac = f"{value:.2f}".partition(".")
    grouped = f"{int(whole):,}".replace(",", " ")
    return f"{grouped},{frac}"


def vat_amount(total: Decimal, rate: str) -> Decimal | None:
    """Сумма НДС «в том числе» внутри total."""
    if rate == "none":
        return None
    r = Decimal(rate)
    return (total * r / (Decimal(100) + r)).quantize(Decimal("0.01"),
                                                     rounding=ROUND_HALF_UP)


def ru_date(d: dt.date) -> str:
    return f"{d.day:02d} {MONTHS_GEN[d.month - 1]} {d.year} г."


# --- сборка файла ----------------------------------------------------------

THIN = Side(style="thin", color="000000")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def build(path: Path, *, number: str, date: dt.date, rows: list[tuple[str, Decimal]],
          vat: str, bank_key: str, config: dict, basis: str | None = None) -> Decimal:
    supplier = config["supplier"]
    buyer = config["buyer"]
    bank = config["banks"][bank_key]

    wb = Workbook()
    ws = wb.active
    ws.title = "Счёт"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = "portrait"
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.page_margins.top = ws.page_margins.bottom = 0.5
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0

    widths = {"A": 4, "B": 34, "C": 8, "D": 6, "E": 13.5, "F": 17.5}
    for col, w in widths.items():
        ws.column_dimensions[col].width = w

    f_small = Font(name="Arial", size=8)
    f_base = Font(name="Arial", size=9)
    f_bold = Font(name="Arial", size=9, bold=True)
    f_title = Font(name="Arial", size=14, bold=True)
    left_wrap = Alignment(horizontal="left", vertical="center", wrap_text=True)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    right = Alignment(horizontal="right", vertical="center")

    def put(cell: str, value, font=f_base, align=left_wrap, border=False):
        c = ws[cell]
        c.value = value
        c.font = font
        c.alignment = align
        if border:
            c.border = BOX
        return c

    # --- образец платёжного поручения
    ws.merge_cells("A1:F1")
    put("A1", "Образец заполнения платежного поручения", f_small,
        Alignment(horizontal="center"))

    ws.merge_cells("A2:D3")
    put("A2", bank["bank"], f_base, left_wrap, border=True)
    put("E2", "БИК", f_small, left_wrap, border=True)
    put("F2", bank["bik"], f_base, left_wrap, border=True)
    put("E3", "Сч. №", f_small, left_wrap, border=True)
    put("F3", bank["korr"], f_base, left_wrap, border=True)

    ws.merge_cells("A4:D4")
    put("A4", "Банк получателя", f_small, left_wrap, border=True)
    put("E4", "", border=True)
    put("F4", "", border=True)

    ws.merge_cells("A5:B5")
    put("A5", f"ИНН {supplier['inn']}", f_base, left_wrap, border=True)
    ws.merge_cells("C5:D5")
    put("C5", f"КПП {supplier.get('kpp') or '—'}", f_base, left_wrap, border=True)
    ws.merge_cells("E5:E7")
    put("E5", "Сч. №", f_small, left_wrap, border=True)
    ws.merge_cells("F5:F7")
    put("F5", bank["account"], f_base, left_wrap, border=True)

    ws.merge_cells("A6:D6")
    put("A6", supplier["bank_name"], f_base, left_wrap, border=True)
    ws.merge_cells("A7:D7")
    put("A7", "Получатель", f_small, left_wrap, border=True)
    ws.row_dimensions[6].height = 22

    # --- заголовок
    ws.merge_cells("A9:F9")
    put("A9", f"СЧЕТ № {number} от {ru_date(date)}", f_title,
        Alignment(horizontal="center"))

    # --- стороны
    r = 11
    for label, value in (
        ("Поставщик (Исполнитель):", supplier["short"]),
        ("Покупатель (Заказчик):", buyer["short"]),
        ("Основание:", basis or config["basis"]),
    ):
        ws.merge_cells(f"A{r}:B{r}")
        put(f"A{r}", label, f_bold)
        ws.merge_cells(f"C{r}:F{r}")
        put(f"C{r}", value, f_base)
        r += 1

    # --- таблица позиций
    r += 1
    for col, text in zip("ABCDEF",
                         ["№", "Товары (работы, услуги)", "Кол-во", "Ед.", "Цена", "Сумма"]):
        put(f"{col}{r}", text, f_bold, center, border=True)
    ws.row_dimensions[r].height = 26

    total = Decimal("0.00")
    for i, (name, amount) in enumerate(rows, start=1):
        r += 1
        total += amount
        put(f"A{r}", i, f_base, center, border=True)
        put(f"B{r}", name, f_base, left_wrap, border=True)
        put(f"C{r}", "1,000", f_base, center, border=True)
        put(f"D{r}", "усл.", f_base, center, border=True)
        put(f"E{r}", money(amount), f_base, right, border=True)
        put(f"F{r}", money(amount), f_base, right, border=True)

    vat_sum = vat_amount(total, vat)
    if vat_sum is None:
        vat_label, vat_value = "Без налога (НДС)", "—"
    else:
        vat_label, vat_value = f"В том числе НДС {vat} %:", money(vat_sum)

    for label, value, font in (
        ("Итого:", money(total), f_base),
        (vat_label, vat_value, f_base),
        ("Всего к оплате:", money(total), f_bold),
    ):
        r += 1
        ws.merge_cells(f"A{r}:E{r}")
        put(f"A{r}", label, font, right)
        put(f"F{r}", value, font, right)

    r += 2
    ws.merge_cells(f"A{r}:F{r}")
    put(f"A{r}", f"Всего наименований {len(rows)}, на сумму {money(total)} руб.", f_base)
    r += 1
    ws.merge_cells(f"A{r}:F{r}")
    put(f"A{r}", amount_in_words(total), f_bold)
    ws.row_dimensions[r].height = 18

    r += 2
    ws.merge_cells(f"A{r}:F{r}")
    put(f"A{r}",
        f"{supplier.get('signer_title', 'Предприниматель')}  "
        f"_______________________  ({supplier['signer']})", f_base)
    r += 1
    ws.merge_cells(f"A{r}:F{r}")
    put(f"A{r}", "М.П.", f_small, Alignment(horizontal="left"))

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return total


def parse_row(raw: str) -> tuple[str, Decimal]:
    name, _, amount = raw.rpartition("=")
    if not name:
        raise argparse.ArgumentTypeError(f"нужен формат «описание=сумма», получено: {raw}")
    return name.strip(), Decimal(amount.replace(" ", "").replace(",", "."))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--number", required=True, help="номер счёта, например А91")
    ap.add_argument("--date", required=True, help="дата счёта, YYYY-MM-DD")
    ap.add_argument("--row", action="append", required=True, type=parse_row,
                    dest="rows", help="строка счёта «описание=сумма», можно несколько")
    ap.add_argument("--vat", default="5", choices=["none", "5", "20"],
                    help="ставка НДС в сумме счёта (none — без НДС)")
    ap.add_argument("--bank", default="tochka", help="ключ банка из config.json")
    ap.add_argument("--basis", help="основание, если не дефолтное из config.json")
    ap.add_argument("--out", type=Path, help="путь к .xlsx")
    args = ap.parse_args()

    config = load_config()
    date = dt.date.fromisoformat(args.date)
    out = args.out or Path(f"Счет_{args.number}_от_{date:%Y-%m-%d}.xlsx")
    total = build(out, number=args.number, date=date, rows=args.rows,
                  vat=args.vat, bank_key=args.bank, config=config, basis=args.basis)
    print(f"{out}  —  {money(total)} руб.")


if __name__ == "__main__":
    main()

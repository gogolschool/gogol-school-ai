#!/usr/bin/env python3
"""Пакетная выписка счетов по аренде + реестр «счёт ↔ платёжка».

На вход — JSON с описанием счетов (данные вне репозитория, см. invoices.example.json):

{
  "output": "Счета",
  "invoices": [
    {
      "number": "А91",
      "date": "2026-11-26",              # как в назначении платежа (год — исправленный)
      "bank": "tochka",                  # ключ банка из config.json
      "vat": "5",                        # "none" | "5" | "20"
      "rows": [{"text": "Арендная плата за декабрь 2026 г.", "amount": 1500000}],
      "payments": [                      # платежи по этому счёту из выписки банка
        {"doc": "82", "date": "2026-12-04", "amount": 1500000, "purpose": "Оплата по счету ..."}
      ]
    }
  ]
}

Запуск:
    python3 generate_all.py invoices.json [--outdir DIR] [--pdf]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from make_invoice import build, load_config, money, ru_date, vat_amount

SOFFICE = "/Applications/LibreOffice.app/Contents/MacOS/soffice"


def ru(d: str | None) -> str:
    if not d:
        return ""
    return dt.date.fromisoformat(d).strftime("%d.%m.%Y")


def write_registry(path: Path, invoices: list[dict]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Реестр"

    headers = ["Счёт №", "Дата счёта", "Период аренды", "Сумма счёта", "НДС",
               "Платёжка №", "Назначение платежа", "Дата оплаты", "Сумма платежа"]
    widths = [10, 13, 22, 15, 14, 12, 95, 13, 15]
    head_font = Font(name="Arial", size=9, bold=True)
    base = Font(name="Arial", size=9)
    fill = PatternFill("solid", fgColor="EFEFEF")

    for i, (title, width) in enumerate(zip(headers, widths), start=1):
        c = ws.cell(row=1, column=i, value=title)
        c.font = head_font
        c.fill = fill
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"

    r = 1
    for inv in invoices:
        total = sum(Decimal(str(row["amount"])) for row in inv["rows"])
        vat = vat_amount(total, inv["vat"])
        vat_text = "без НДС" if vat is None else f"НДС {inv['vat']} % — {money(vat)}"
        period = "; ".join(row.get("period", "") for row in inv["rows"]).strip("; ")
        payments = inv.get("payments") or [{}]
        for n, pay in enumerate(payments):
            r += 1
            values = [
                inv["number"] if n == 0 else "",
                ru(inv["date"]) if n == 0 else "",
                period if n == 0 else "",
                money(total) if n == 0 else "",
                vat_text if n == 0 else "",
                pay.get("doc", ""),
                pay.get("purpose", ""),
                ru(pay.get("date")),
                money(Decimal(str(pay["amount"]))) if pay.get("amount") else "",
            ]
            for i, value in enumerate(values, start=1):
                c = ws.cell(row=r, column=i, value=value)
                c.font = base
                c.alignment = Alignment(
                    horizontal="right" if i in (4, 9) else "left",
                    vertical="top", wrap_text=(i == 7))

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("spec", type=Path, help="JSON с описанием счетов")
    ap.add_argument("--outdir", type=Path, help="куда класть файлы")
    ap.add_argument("--pdf", action="store_true", help="сконвертировать в PDF (LibreOffice)")
    args = ap.parse_args()

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    config = load_config()
    outdir = args.outdir or args.spec.parent / spec.get("output", "Счета")
    outdir.mkdir(parents=True, exist_ok=True)

    made: list[Path] = []
    for inv in spec["invoices"]:
        date = dt.date.fromisoformat(inv["date"])
        rows = [(row["text"], Decimal(str(row["amount"]))) for row in inv["rows"]]
        name = f"Счет_{inv['number']}_от_{date:%d.%m.%Y}.xlsx"
        path = outdir / name
        total = build(path, number=inv["number"], date=date, rows=rows,
                      vat=inv["vat"], bank_key=inv["bank"], config=config,
                      basis=inv.get("basis"))
        made.append(path)
        print(f"{name}  —  {money(total)} руб.  ({ru_date(date)})")

    registry = outdir / "Реестр счетов и платежей по аренде.xlsx"
    write_registry(registry, spec["invoices"])
    print(f"\nРеестр: {registry}")

    if args.pdf:
        soffice = SOFFICE if Path(SOFFICE).exists() else shutil.which("soffice")
        if not soffice:
            print("LibreOffice не найден — PDF пропущены")
            return
        pdfdir = outdir / "PDF"
        pdfdir.mkdir(exist_ok=True)
        subprocess.run([soffice, "--headless", "--convert-to", "pdf",
                        "--outdir", str(pdfdir), *map(str, made)],
                       check=True, capture_output=True)
        print(f"PDF: {pdfdir} ({len(list(pdfdir.glob('*.pdf')))} файлов)")


if __name__ == "__main__":
    main()

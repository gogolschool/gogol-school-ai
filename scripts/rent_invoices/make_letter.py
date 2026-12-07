#!/usr/bin/env python3
"""Письмо об уточнении назначения платежа (docx).

Реквизиты сторон — из того же конфига, что и счета:
    ~/.config/gs-rent-invoices/config.json

Данные письма — JSON (лежит рядом с данными по счетам, вне репозитория):

{
  "number": "",                       # исх. номер, пустой — останется прочерк
  "date": "2026-12-07",
  "subject": "Письмо об уточнении назначения платежа",
  "intro": "...",                     # абзац перед таблицей
  "payments": [
    {"doc": "155", "date": "2025-12-22", "amount": 900000,
     "was": "без НДС", "should": "в т.ч. НДС 5% 42 857,14"}
  ],
  "note": "...",                      # абзац после таблицы
  "signer_position": "Генеральный директор",
  "signer_name": "И.Г. Ромашко"
}

Запуск:  python3 make_letter.py letter.json [--out письмо.docx]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt

from make_invoice import MONTHS_GEN, load_config, money


def ru_date(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return f"{d.day:02d} {MONTHS_GEN[d.month - 1]} {d.year} г."


def short_date(iso: str) -> str:
    return dt.date.fromisoformat(iso).strftime("%d.%m.%Y")


def para(doc, text="", *, bold=False, align=WD_ALIGN_PARAGRAPH.LEFT, size=11,
         space_after=6):
    p = doc.add_paragraph()
    p.alignment = align
    p.paragraph_format.space_after = Pt(space_after)
    run = p.add_run(text)
    run.bold = bold
    run.font.size = Pt(size)
    run.font.name = "Times New Roman"
    return p


def build(spec: dict, config: dict, out: Path) -> None:
    supplier, buyer = config["supplier"], config["buyer"]
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(11)
    for section in doc.sections:
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(1.5)
        section.top_margin = Cm(2)
        section.bottom_margin = Cm(2)

    for line in buyer["letterhead"]:
        para(doc, line, bold=(line is buyer["letterhead"][0]), space_after=0)
    para(doc)
    para(doc, f"Исх. № {spec.get('number') or '____'} от {ru_date(spec['date'])}")
    para(doc)

    for line in supplier["addressee"]:
        para(doc, line, align=WD_ALIGN_PARAGRAPH.RIGHT, space_after=0)
    para(doc)

    para(doc, spec["subject"], bold=True, align=WD_ALIGN_PARAGRAPH.CENTER,
         space_after=12)
    para(doc, spec["intro"], align=WD_ALIGN_PARAGRAPH.JUSTIFY, space_after=10)

    headers = ["№", "Платёжное поручение", "Сумма, руб.",
               "Указано в назначении", "Следует читать"]
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for cell, title in zip(table.rows[0].cells, headers):
        cell.text = ""
        run = cell.paragraphs[0].add_run(title)
        run.bold = True
        run.font.size = Pt(10)
        run.font.name = "Times New Roman"
        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER

    for i, pay in enumerate(spec["payments"], start=1):
        cells = table.add_row().cells
        values = [
            str(i),
            f"№ {pay['doc']} от {short_date(pay['date'])}",
            money(Decimal(str(pay["amount"]))),
            pay["was"],
            pay["should"],
        ]
        for cell, value in zip(cells, values):
            cell.text = ""
            run = cell.paragraphs[0].add_run(value)
            run.font.size = Pt(10)
            run.font.name = "Times New Roman"
            cell.paragraphs[0].alignment = (
                WD_ALIGN_PARAGRAPH.CENTER if value is values[0]
                else WD_ALIGN_PARAGRAPH.LEFT)

    for width, col in zip([Cm(1), Cm(4.3), Cm(2.8), Cm(3.6), Cm(4.8)], table.columns):
        for cell in col.cells:
            cell.width = width

    para(doc)
    for text in spec["note"]:
        para(doc, text, align=WD_ALIGN_PARAGRAPH.JUSTIFY, space_after=10)

    para(doc)
    p = doc.add_table(rows=1, cols=2)
    p.autofit = False
    left, right = p.rows[0].cells
    left.text = ""
    for line in (spec["signer_position"], buyer["short_name"]):
        run = left.add_paragraph().add_run(line) if line != spec["signer_position"] \
            else left.paragraphs[0].add_run(line)
        run.font.size = Pt(11)
        run.font.name = "Times New Roman"
    right.text = ""
    run = right.paragraphs[0].add_run(f"_________________  {spec['signer_name']}")
    run.font.size = Pt(11)
    run.font.name = "Times New Roman"
    right.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    left.width, right.width = Cm(8), Cm(9)

    para(doc, "М.П.")

    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("spec", type=Path, help="JSON с текстом письма")
    ap.add_argument("--out", type=Path, help="путь к .docx")
    args = ap.parse_args()

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    out = args.out or args.spec.with_suffix(".docx")
    build(spec, load_config(), out)
    print(out)


if __name__ == "__main__":
    main()

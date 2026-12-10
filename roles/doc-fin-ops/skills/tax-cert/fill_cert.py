#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Заполняет шаблон справки об оплате образовательных услуг (КНД 1151158)
и сохраняет готовый PDF.

Использование:
    python3 fill_cert.py data.json
    python3 fill_cert.py data.json --out /путь/справка.pdf
    cat data.json | python3 fill_cert.py -

Формат data.json (даты строго ДД.ММ.ГГГГ):

{
  "number": "2026111701",          # номер справки: ГГГГММДД даты запроса + порядковый 01,02...
  "year": "2025",                  # отчётный год
  "amount": 255495.00,             # сумма расходов, ₽
  "same_person": 1,                # 1 — плательщик и обучающийся одно лицо, 0 — разные
  "full_time": 1,                  # очная форма: всегда 1
  "correction": "000",             # номер корректировки, по умолчанию 000
  "sign_date": "17.11.2026",       # дата справки = дата получения запроса
  "signer": {"last": "Ромашко", "first": "Илья", "middle": "Геннадьевич"},
  "payer": {
    "last": "Иванов", "first": "Пётр", "middle": "Сергеевич",
    "itn": "771234567890",         # можно "" — поле останется пустым
    "birth": "05.11.1988",
    "doc_code": "21",              # 21 = паспорт РФ
    "doc": "4515 297698",
    "issued": "12.03.2015"
  },
  "student": { ... те же поля ... } # ТОЛЬКО если same_person = 0
}

Скрипт сам:
  - чинит опечатку в наименовании организации («отвественностью» → «ответственностью»);
  - добивает ФИО и ИНН прочерками до конца клеточек (как в форме ФНС);
  - ставит «справка составлена на 001/002 страницах» и удаляет 2-ю страницу,
    если плательщик и обучающийся — одно лицо;
  - валидирует формат дат, сумму и обязательные поля; при ошибке ничего не пишет.

Зависимость: pymupdf. Если её нет: pip install pymupdf
"""

import json
import os
import re
import sys

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "reference", "spravka_template.pdf")

ORG_NAME_1 = "Общество с ограниченной ответственностью"   # ровно 40 клеток
ORG_NAME_2 = "“Гоголь Школа”"
ORG_INN = "9709053471"          # 10 знаков, добивается двумя прочерками
ORG_KPP = "770901001"

DASH = "—"                      # em dash — прочерк в клеточках
PITCH = 14.25                   # ширина одной клетки формы, pt

DATE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")

# поле -> (нужно ли добивать прочерками, чем добивать)
PAD = {
    "Text1":  "-",    # ИНН организации: 10 знаков + 2 прочерка
    # строки наименования организации (Text6.*) прочерками НЕ добиваем —
    # так в исходном шаблоне и в уже принятых ФНС справках
    "Text7.0": DASH, "Text7.1": DASH, "Text7.2": DASH,      # ФИО плательщика
    "Text17.0": DASH, "Text17.1": DASH, "Text17.2": DASH,   # ФИО подписанта
    "Text18.0": DASH, "Text18.1": DASH, "Text18.2": DASH,   # ФИО обучающегося
}

# ФИО добиваем прочерками даже когда строка пустая (нет отчества) — так требует ФНС
PAD_EMPTY = {"Text7.0", "Text7.1", "Text7.2",
             "Text17.0", "Text17.1", "Text17.2",
             "Text18.0", "Text18.1", "Text18.2"}


def fail(msg):
    print("ОШИБКА: " + msg, file=sys.stderr)
    sys.exit(1)


def split_date(value, label, errors):
    if not DATE_RE.match(value or ""):
        errors.append("%s: ожидался формат ДД.ММ.ГГГГ, получено %r" % (label, value))
        return "", "", ""
    d, m, y = value.split(".")
    return d, m, y


def person_fields(p, label, errors):
    for key in ("last", "first", "birth", "doc", "issued"):
        if not str(p.get(key, "")).strip():
            errors.append("%s: не заполнено поле %r" % (label, key))
    itn = str(p.get("itn", "")).strip()
    if itn and not re.match(r"^\d{12}$", itn):
        errors.append("%s: ИНН должен быть 12 цифр, получено %r" % (label, itn))
    code = str(p.get("doc_code", "21")).strip() or "21"
    if code != "21":
        print("ВНИМАНИЕ: %s — код вида документа %s (не паспорт РФ), проверь справочник ФНС"
              % (label, code), file=sys.stderr)
    return code, itn


def build_values(data, errors):
    v = {}

    number = str(data.get("number", "")).strip()
    if not re.match(r"^\d{8}\d{2,}$", number):
        errors.append("number: ожидался ГГГГММДД + порядковый (напр. 2026111701), получено %r" % number)
    v["Text4"] = number

    year = str(data.get("year", "")).strip()
    if not re.match(r"^\d{4}$", year):
        errors.append("year: ожидался год из 4 цифр, получено %r" % year)
    v["Text3"] = year
    v["Text5.0"] = str(data.get("correction", "000")).strip() or "000"

    v["Text1"] = ORG_INN
    v["Text2"] = ORG_KPP
    v["Text6.0"] = ORG_NAME_1
    v["Text6.1"] = ORG_NAME_2
    v["Text6.2"] = ""
    v["Text6.3"] = ""

    v["Text14.1"] = str(data.get("full_time", 1))           # очная форма
    same = int(data.get("same_person", 1))
    v["Text14.0"] = str(same)                               # одно лицо: 1 / 0

    try:
        amount = float(data["amount"])
    except (KeyError, TypeError, ValueError):
        amount = -1
        errors.append("amount: не задана или не число")
    if amount <= 0:
        errors.append("amount: сумма должна быть больше нуля, получено %r" % data.get("amount"))
    else:
        rub = int(round(amount * 100)) // 100
        kop = int(round(amount * 100)) % 100
        v["Text15.0"] = str(rub)
        v["Text16.0"] = "%02d" % kop

    payer = data.get("payer") or {}
    code, itn = person_fields(payer, "payer", errors)
    v["Text7.0"] = str(payer.get("last", "")).strip()
    v["Text7.1"] = str(payer.get("first", "")).strip()
    v["Text7.2"] = str(payer.get("middle", "")).strip()
    v["Text8"] = itn
    v["Text9.0"], v["Text10.0"], v["Text11.0"] = split_date(payer.get("birth", ""), "payer.birth", errors)
    v["Text12"] = code
    v["Text13"] = str(payer.get("doc", "")).strip()
    (v["Text9.1.0.0"], v["Text10.1.0.0"],
     v["Text11.1.0.0"]) = split_date(payer.get("issued", ""), "payer.issued", errors)

    signer = data.get("signer") or {}
    if not signer.get("last"):
        errors.append("signer: не указан подписант")
    v["Text17.0"] = str(signer.get("last", "")).strip()
    v["Text17.1"] = str(signer.get("first", "")).strip()
    v["Text17.2"] = str(signer.get("middle", "")).strip()

    (v["Text9.1.1"], v["Text10.1.1"],
     v["Text11.1.1"]) = split_date(data.get("sign_date", ""), "sign_date", errors)

    v["Text5.1"] = "001" if same == 1 else "002"

    if same == 0:
        student = data.get("student") or {}
        if not student:
            errors.append("same_person = 0, но блок student не заполнен")
        else:
            scode, sitn = person_fields(student, "student", errors)
            v["Text18.0"] = str(student.get("last", "")).strip()
            v["Text18.1"] = str(student.get("first", "")).strip()
            v["Text18.2"] = str(student.get("middle", "")).strip()
            v["Text20"] = sitn
            (v["Text21.0"], v["Text22.0"],
             v["Text23.0"]) = split_date(student.get("birth", ""), "student.birth", errors)
            v["Text25"] = scode
            v["Text260"] = str(student.get("doc", "")).strip()
            (v["Text21.1"], v["Text22.1"],
             v["Text23.1"]) = split_date(student.get("issued", ""), "student.issued", errors)
            v["Text30"] = str(data.get("sign_date", "")).strip()

    return v, same


FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Courier New.ttf",            # macOS
    "C:/Windows/Fonts/cour.ttf",                                     # Windows
    "/usr/share/fonts/truetype/msttcorefonts/Courier_New.ttf",       # Linux
]


RIGHT_ALIGN = {"Text15.0"}   # сумма расходов, рубли


def flatten(doc, fitz):
    """Впечатать значения полей в страницу шрифтом Courier New (как в справках
    из КонсультантПлюс) и убрать поля: иначе просмотрщики рисуют Helvetica,
    теряют кавычки и не раскладывают текст по клеточкам."""
    font_file = next((f for f in FONT_CANDIDATES if os.path.exists(f)), None)
    if not font_file:
        print("ВНИМАНИЕ: не найден Courier New — поля оставлены заполняемыми",
              file=sys.stderr)
        return
    font = fitz.Font(fontfile=font_file)
    for page in doc:
        items = [(w.field_name, w.field_value or "", fitz.Rect(w.rect), w.text_maxlen,
                  w.field_flags, w.text_fontsize or 12) for w in page.widgets()]
        for w in list(page.widgets()):
            page.delete_widget(w)
        page.insert_font(fontname="cn", fontfile=font_file)
        for name, value, r, maxlen, flags, fs in items:
            if not value:
                continue
            size = fs * 0.79
            y = r.y0 + (r.height + size * 0.7) / 2
            if flags & (1 << 24) and maxlen:      # comb: символ в свою клетку
                cw = r.width / maxlen
                # рубли суммы прижимаем вправо, к копейкам — как в справках КонсультантПлюс
                shift = max(0, maxlen - len(value)) if name in RIGHT_ALIGN else 0
                for i, ch in enumerate(value[:maxlen], start=shift):
                    x = r.x0 + i * cw + (cw - font.text_length(ch, size)) / 2
                    page.insert_text((x, y), ch, fontname="cn", fontsize=size)
            else:
                page.insert_text((r.x0 + 1, y), value, fontname="cn", fontsize=size)


def main():
    if len(sys.argv) < 2:
        fail("укажи JSON-файл с данными: python3 fill_cert.py data.json")

    src = sys.argv[1]
    raw = sys.stdin.read() if src == "-" else open(src, encoding="utf-8").read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        fail("не разобрался в JSON: %s" % e)

    out = data.get("out")
    if "--out" in sys.argv:
        out = sys.argv[sys.argv.index("--out") + 1]
    if not out:
        out = "spravka_%s.pdf" % str(data.get("number", "bez_nomera")).strip()

    errors = []
    values, same = build_values(data, errors)
    if errors:
        for e in errors:
            print("ОШИБКА: " + e, file=sys.stderr)
        sys.exit(1)

    try:
        import fitz  # pymupdf
    except ImportError:
        fail("нет библиотеки pymupdf. Поставь её: pip install pymupdf "
             "(или python3 -m pip install pymupdf)")

    if not os.path.exists(TEMPLATE):
        fail("не найден шаблон %s" % TEMPLATE)

    doc = fitz.open(TEMPLATE)
    for page in doc:
        for w in page.widgets():
            name = w.field_name
            if name not in values:
                continue
            text = values[name]
            pad_char = PAD.get(name)
            if pad_char and (text or name in PAD_EMPTY):
                cells = max(1, int(round(w.rect.width / PITCH)))
                if len(text) < cells:
                    text = text + pad_char * (cells - len(text))
                elif len(text) > cells:
                    print("ВНИМАНИЕ: %s — текст длиннее %d клеток, обрежется в печати: %r"
                          % (name, cells, text), file=sys.stderr)
            w.field_value = text
            w.update()

    if same == 1:
        doc.delete_page(1)          # вторую страницу не сохраняем и не печатаем

    flatten(doc, fitz)
    doc.save(out, garbage=3, deflate=True)
    doc.close()
    print(out)


if __name__ == "__main__":
    main()

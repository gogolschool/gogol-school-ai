"""Тесты правил простановки оплаты в реестре: python3 -m pytest -q"""
import datetime

import registry_paid as r

HEADER = ["ФИО", "Вид услуг", "Форма занятости", "№ Договора", "Дата закл дог", "Ссылка на договор",
          "Сумма", "Назначение платежа/Комментарий", "коммент", "Дата вып", "Чек"]


def sheet(*rows):
    return [HEADER] + list(rows)


def row(fio, number="", amount="", status="", pay_date="", contract_date=""):
    return [fio, "", "Самозанятый", number, contract_date, "", amount, "", status, pay_date, ""]


# ---------- разбор значений ----------

def test_parse_amount_registry_formats():
    assert r.parse_amount("63 830,00") == 63830.0
    assert r.parse_amount("63 830,00") == 63830.0
    assert r.parse_amount(63830) == 63830.0
    assert r.parse_amount("") is None
    assert r.parse_amount("не нужен") is None


def test_norm_number_ignores_case_and_spaces():
    assert r.norm_number(" se-26/11/17-3 ") == r.norm_number("SE-26/11/17-3")


def test_fio_match_without_patronymic_and_with_yo():
    assert r.fio_match("Родина Анжелика Андреевна", "РОДИНА АНЖЕЛИКА")
    assert r.fio_match("Милёшин Леонид Юрьевич", "Милешин Леонид Юрьевич")
    assert not r.fio_match("Родина Анжелика Андреевна", "Родин Андрей Петрович")


def test_is_paid_by_status_or_date():
    assert r.is_paid("Оплачено", "")
    assert r.is_paid("", 46357)          # дата есть, статус забыли
    assert not r.is_paid("", "")


def test_fmt_date_serial_and_text():
    assert r.fmt_date(46357) == "01.12.2026"
    assert r.fmt_date("17.11.2026") == "17.11.2026"
    assert r.fmt_date("") == ""


# ---------- границы блока ----------

def test_ooo_rows_stop_at_konsol_block():
    values = sheet(row("Родина Анжелика Андреевна", "SE-26/11/17-3", 63830),
                   [],
                   ["Зп Консоль"],
                   row("Лыкова Варвара Александровна", "SE-9", 90425))
    rows = r.ooo_rows(values)
    assert [f["fio"] for _, f in rows] == ["Родина Анжелика Андреевна"]
    assert rows[0][0] == 2          # номер строки в таблице, не в списке


def test_sheet_names_walks_back_over_new_year():
    titles = ["ООО", "январь 2027", "декабрь 2026", "ноябрь 2026", "октябрь 2026 "]
    assert r.sheet_names(titles, 2, datetime.date(2027, 1, 15)) == [
        "январь 2027", "декабрь 2026", "ноябрь 2026"]


# ---------- выбор строки ----------

def rows_of(values, sheet_title="ноябрь 2026"):
    return [(sheet_title, n, f) for n, f in r.ooo_rows(values)]


def test_pick_by_contract_number():
    rows = rows_of(sheet(row("Родина Анжелика Андреевна", "SE-26/11/17-3", 63830),
                         row("Троицкая Мария Дмитриевна", "SE-26/11/17-2", 22341)))
    picked, why = r.pick_row(rows, 63830.0, number="SE-26/11/17-3")
    assert why is None and picked[1] == 2


def test_pick_by_fio_when_no_number_in_purpose():
    rows = rows_of(sheet(row("Сохина Оксана Валерьевна", "", 9600)))
    picked, why = r.pick_row(rows, 9600.0, fio="СОХИНА ОКСАНА ВАЛЕРЬЕВНА")
    assert why is None and picked[1] == 2


def test_amount_mismatch_is_reported_not_written():
    rows = rows_of(sheet(row("Родина Анжелика Андреевна", "SE-26/11/17-3", 63830)))
    picked, why = r.pick_row(rows, 30000.0, number="SE-26/11/17-3")
    assert picked is None and "не совпала" in why


def test_already_paid_row_is_not_touched_again():
    rows = rows_of(sheet(row("Родина Анжелика Андреевна", "SE-26/11/17-3", 63830,
                             status="Оплачено", pay_date=46357)))
    picked, why = r.pick_row(rows, 63830.0, number="SE-26/11/17-3")
    assert picked is None and "уже закрыта" in why


def test_two_identical_open_rows_need_a_human():
    rows = rows_of(sheet(row("Пушкин Вадим", "IE-25/09/01-1", 65440.5),
                         row("Пушкин Вадим", "IE-25/09/01-1", 65440.5)))
    picked, why = r.pick_row(rows, 65440.5, number="IE-25/09/01-1")
    assert picked is None and "несколько строк" in why


def test_missing_row_is_reported():
    rows = rows_of(sheet(row("Троицкая Мария Дмитриевна", "SE-26/11/17-2", 22341)))
    picked, why = r.pick_row(rows, 10700.0, number="IE-26/11/11-1")
    assert picked is None and "строки в реестре нет" in why


def test_same_person_two_months_picks_the_open_one():
    rows = (rows_of(sheet(row("Вавилина Виктория Валерьевна", "IE-25/09/01-2", 247312,
                              status="Оплачено", pay_date=46356)), "ноябрь 2026")
            + rows_of(sheet(row("Вавилина Виктория Валерьевна", "IE-25/09/01-2", 247312)), "декабрь 2026"))
    picked, why = r.pick_row(rows, 247312.0, fio="Вавилина Виктория Валерьевна")
    assert why is None and picked[0] == "декабрь 2026"

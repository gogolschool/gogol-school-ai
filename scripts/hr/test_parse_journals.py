"""Тесты парсера журналов кадровика. Фикстуры синтетические (scripts/hr/fixtures)."""
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from parse_journals import (  # noqa: E402
    JournalRow,
    map_stage,
    parse_journals,
    parse_row,
    parse_vacation_period,
)

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_VACATIONS = FIXTURES / "vacations.txt"
FIXTURE_PERSONNEL = FIXTURES / "personnel.txt"
FIXTURE_CONTRACTS = FIXTURES / "contracts.txt"

STAGES = {"Не подписан", "Подписан, скана нет", "Подписан, скан есть"}


# --- map_stage ---------------------------------------------------------------

def test_note_scan_present_maps_to_signed_with_scan():
    assert map_stage("Заявление + скан") == ("Подписан, скан есть", [])


def test_note_no_scan_maps_to_signed_without_scan():
    assert map_stage("Нет скана с подписью") == ("Подписан, скана нет", [])


def test_bare_net_maps_to_unsigned_and_is_flagged():
    stage, problems = map_stage("НЕТ")
    assert stage == "Не подписан"
    assert "смысл пометки уточняется у кадровика" in problems


@pytest.mark.parametrize("note, expected", [
    ("Скан +", "Подписан, скан есть"),
    ("Скан+", "Подписан, скан есть"),
    ("Заявления нет, скан +", "Подписан, скан есть"),
    ("Заявление + скан нет", "Подписан, скана нет"),
    ("Заявления и скана нет", "Подписан, скана нет"),
    ("Скан нет", "Подписан, скана нет"),
    ("Нет заявления и скана с подписью", "Подписан, скана нет"),
    ("Нет уведомления и скана с подписью", "Подписан, скана нет"),
    ("Подписан", "Подписан, скана нет"),
    ("подписан", "Подписан, скана нет"),
    ("Подписан (опечатка в номере от 2024)", "Подписан, скана нет"),
])
def test_known_notes_map_without_problems(note, expected):
    assert map_stage(note) == (expected, [])


@pytest.mark.parametrize("note", [
    "Не подписан, скана нет",
    "Приказ не подписан, скан +",
])
def test_explicit_unsigned_beats_scan_wording(note):
    assert map_stage(note) == ("Не подписан", [])


def test_row_without_date_cell_fails_loudly_not_silently_short(tmp_path):
    src = FIXTURE_PERSONNEL.read_text(encoding="utf-8").split("\n")
    i = len(src) - 1 - src[::-1].index("3")   # п/п 3 (первая «3» это номера колонок в шапке): убираем дату
    del src[i + 1]
    broken = tmp_path / "personnel.txt"
    broken.write_text("\n".join(src), encoding="utf-8")
    with pytest.raises(ValueError, match="п/п 3"):
        parse_journals(broken)


@pytest.mark.parametrize("note", ["", "  ", "что-то новое"])
def test_empty_or_unknown_note_is_flagged_and_stays_in_allowed_stages(note):
    stage, problems = map_stage(note)
    assert stage in STAGES
    assert problems


# --- битые данные ------------------------------------------------------------

def test_malformed_year_is_flagged_not_guessed():
    row = parse_row(journal="ЛС", date_text="31.01.205", number="1/лс")
    assert row.doc_date is None
    assert any("31.01.205" in p for p in row.problems)


def test_five_digit_year_is_flagged_not_guessed():
    row = parse_row(journal="ТД", date_text="01.07.20026", number="1")
    assert row.doc_date is None
    assert any("01.07.20026" in p for p in row.problems)


def test_impossible_calendar_date_is_flagged():
    row = parse_row(journal="ЛС", date_text="31.02.2025", number="1/лс")
    assert row.doc_date is None
    assert row.problems


def test_good_row_has_no_problems_and_real_date():
    row = parse_row(journal="ЛС", date_text="29.02.2024", number="1/лс",
                    person_name="Иванова Мария Петровна", note="Подписан")
    assert row.doc_date == date(2024, 2, 29)
    assert row.problems == []
    assert row.stage == "Подписан, скана нет"


def test_odd_number_format_is_flagged():
    row = parse_row(journal="ЛС", date_text="30.04.2025", number="7лс")
    assert any("7лс" in p for p in row.problems)


def test_dative_name_is_flagged_and_kept_as_written():
    row = parse_row(journal="ОТ", date_text="21.03.2025", number="1/от",
                    person_name="Смирновой Ольге Ивановне")
    assert row.person_name == "Смирновой Ольге Ивановне"
    assert any("дательн" in p for p in row.problems)


def test_nominative_name_is_not_flagged():
    row = parse_row(journal="ОТ", date_text="21.03.2025", number="1/от",
                    person_name="Иванова Мария Петровна")
    assert not any("дательн" in p for p in row.problems)


def test_latin_letter_in_name_is_flagged():
    row = parse_row(journal="ЛС", date_text="30.04.2025", number="6/лс",
                    person_name="Сидорова Анна Pетровна")
    assert any("латин" in p for p in row.problems)


def test_note_stays_verbatim_even_when_mapped_to_stage():
    row = parse_row(journal="ЛС", date_text="29.02.2024", number="1/лс",
                    note="Заявления нет, скан +")
    assert row.note == "Заявления нет, скан +"
    assert row.stage == "Подписан, скан есть"


def test_unknown_note_problem_reaches_row():
    row = parse_row(journal="ЛС", date_text="29.02.2024", number="2/лс", note="НЕТ")
    assert "смысл пометки уточняется у кадровика" in row.problems


# --- период отпуска ------------------------------------------------------------

def test_vacation_period_end_before_start_is_flagged():
    period_from, period_to, problems = parse_vacation_period("05.05 – 26.04.2025")
    assert period_from > period_to
    assert any("конец раньше начала" in p for p in problems)


def test_vacation_period_start_takes_year_from_end():
    assert parse_vacation_period("29.04 – 10.05.2024 (10)") == (
        date(2024, 4, 29), date(2024, 5, 10), [])


@pytest.mark.parametrize("text", [
    "17.06 - 28.06.2024 (12)",     # обычный дефис
    "17.06 – 28.06.2024 (12)",     # en dash
    "17.06 — 28.06.2024 (12)",     # em dash
    "17.06–28.06.2024",            # без пробелов
])
def test_vacation_period_accepts_any_dash(text):
    assert parse_vacation_period(text) == (date(2024, 6, 17), date(2024, 6, 28), [])


def test_vacation_period_with_both_years():
    assert parse_vacation_period("11.10.2025 – 27.02.2026 (140)") == (
        date(2025, 10, 11), date(2026, 2, 27), [])


def test_vacation_period_across_new_year_without_start_year():
    assert parse_vacation_period("23.12 – 05.01.2025") == (
        date(2024, 12, 23), date(2025, 1, 5), [])


def test_vacation_period_unparseable_is_flagged_not_guessed():
    period_from, period_to, problems = parse_vacation_period("с 5 мая")
    assert (period_from, period_to) == (None, None)
    assert any("с 5 мая" in p for p in problems)


def test_vacation_period_with_broken_year_is_flagged():
    period_from, period_to, problems = parse_vacation_period("01.07 – 14.07.20026")
    assert (period_from, period_to) == (None, None)
    assert problems


def test_vacation_period_empty_is_empty_not_a_problem():
    assert parse_vacation_period("") == (None, None, [])


# --- журналы целиком ---------------------------------------------------------------

def test_multi_person_order_number_is_not_unique():
    rows = parse_journals(FIXTURE_VACATIONS)
    numbers = [r.number for r in rows]
    assert numbers.count("1/от") == 3  # 2024, 2025, 2026


def test_vacation_journal_rows():
    rows = parse_journals(FIXTURE_VACATIONS)
    assert [r.row for r in rows] == [1, 2, 3, 4, 5, 6, 7]
    assert {r.journal for r in rows} == {"ОТ"}
    first = rows[0]
    assert first.doc_date == date(2024, 4, 24)
    assert first.doc_type_name == "Ежегодный"
    assert first.period_from == date(2024, 4, 29)
    assert first.period_to == date(2024, 5, 10)
    assert first.stage == "Подписан, скан есть"
    assert first.problems == []
    # год-разделитель не стал записью и не сдвинул колонки
    assert rows[2].number == "1/от" and rows[2].doc_date == date(2025, 3, 21)


def test_vacation_journal_flags_dative_swapped_period_and_missing_note():
    rows = {r.row: r for r in parse_journals(FIXTURE_VACATIONS)}
    assert any("дательн" in p for p in rows[3].problems)
    assert any("конец раньше начала" in p for p in rows[4].problems)
    assert rows[6].note == ""          # пустое примечание не съело следующую строку
    assert rows[6].problems            # но человек его увидит
    assert not any("ячеек" in p for p in rows[6].problems)  # пустое примечание не считается сдвигом колонок
    assert rows[7].number == "2/от"


def test_vacation_journal_dash_variants_both_parsed():
    rows = {r.row: r for r in parse_journals(FIXTURE_VACATIONS)}
    assert rows[2].period_from == date(2024, 6, 17)
    assert rows[2].period_to == date(2024, 6, 28)


def test_personnel_journal_rows():
    rows = parse_journals(FIXTURE_PERSONNEL)
    assert [r.row for r in rows] == [1, 2, 3, 4, 5, 6, 7]
    assert {r.journal for r in rows} == {"ЛС"}
    assert rows[0].doc_type_name == "Прием"
    assert rows[0].person_name == "Иванова Мария Петровна"
    assert rows[0].doc_date == date(2024, 2, 29)


def test_personnel_journal_numbering_header_and_page_footer_are_not_rows():
    rows = parse_journals(FIXTURE_PERSONNEL)
    assert len(rows) == 7
    assert rows[6].doc_date == date(2025, 7, 1)  # строка после «- PAGE  2 -» на месте


def test_personnel_journal_flags():
    rows = {r.row: r for r in parse_journals(FIXTURE_PERSONNEL)}
    assert rows[2].stage == "Не подписан"
    assert "смысл пометки уточняется у кадровика" in rows[2].problems
    assert rows[4].doc_date is None
    assert any("31.01.205" in p for p in rows[4].problems)
    assert any("7лс" in p for p in rows[6].problems)
    assert any("латин" in p for p in rows[6].problems)
    assert rows[1].problems == []


def test_contracts_book_splits_contracts_and_supplements():
    rows = parse_journals(FIXTURE_CONTRACTS)
    kinds = [r.doc_type_name for r in rows]
    assert kinds.count("Трудовой договор") == 3
    assert kinds.count("Дополнительное соглашение") == 4
    assert {r.journal for r in rows} == {"ТД"}


def test_contracts_book_contract_fields():
    rows = parse_journals(FIXTURE_CONTRACTS)
    first = rows[0]
    assert (first.row, first.number) == (1, "2")
    assert first.doc_date == date(2020, 3, 1)
    assert first.person_name == "Петров П.П."
    assert first.subject == "Директор"
    assert first.stage == "Подписан, скан есть"
    assert first.problems == []
    spaced = [r for r in rows if r.number == "5"][0]   # дата и № в одной строке с пробелами
    assert spaced.doc_date == date(2023, 5, 18)


def test_contracts_book_supplement_inherits_person_and_row():
    rows = parse_journals(FIXTURE_CONTRACTS)
    first_supp = [r for r in rows if r.doc_type_name == "Дополнительное соглашение"][0]
    assert first_supp.row == 1
    assert first_supp.person_name == "Петров П.П."
    assert first_supp.number == "4"
    assert first_supp.doc_date == date(2024, 2, 29)
    assert first_supp.subject == "Повышение оклада"
    assert first_supp.stage == "Подписан, скана нет"
    assert first_supp.note == "Нет скана с подписью"


def test_contracts_book_inline_subject_and_broken_year():
    rows = parse_journals(FIXTURE_CONTRACTS)
    supps = [r for r in rows if r.doc_type_name == "Дополнительное соглашение" and r.row == 4]
    assert [s.subject for s in supps] == ["увеличении объема работ", "перевод"]
    assert supps[0].stage == "Подписан, скан есть"
    assert supps[1].doc_date is None
    assert any("01.07.20026" in p for p in supps[1].problems)


def test_contracts_book_supplements_without_contract_are_kept_and_flagged():
    rows = parse_journals(FIXTURE_CONTRACTS)
    orphan = [r for r in rows if r.row == 3]
    assert [r.doc_type_name for r in orphan] == ["Дополнительное соглашение"]
    assert orphan[0].person_name == ""
    assert any("без договора" in p for p in orphan[0].problems)


def test_unknown_journal_is_an_error(tmp_path):
    bad = tmp_path / "bad.txt"
    bad.write_text("какой-то документ\n1\n01.01.2024\n1/xx\n", encoding="utf-8")
    with pytest.raises(ValueError):
        parse_journals(bad)


@pytest.mark.skipif(shutil.which("textutil") is None, reason="нужен macOS textutil")
def test_doc_file_goes_through_textutil(tmp_path):
    doc = tmp_path / "vacations.doc"
    subprocess.run(["textutil", "-convert", "doc", "-output", str(doc),
                    str(FIXTURE_VACATIONS)], check=True)
    assert [r.number for r in parse_journals(doc)] == [r.number for r in parse_journals(FIXTURE_VACATIONS)]


def test_journalrow_is_a_dataclass_with_defaults():
    row = parse_row(journal="ЛС", date_text="29.02.2024", number="1/лс")
    assert isinstance(row, JournalRow)
    assert row.period_from is None and row.period_to is None

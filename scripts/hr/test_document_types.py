"""Инварианты справочника hr.document_types (scripts/hr/document_types.json)."""
import json
from pathlib import Path

DATA = json.loads((Path(__file__).parent / "document_types.json").read_text(encoding="utf-8"))
JOURNALS = {"ТД", "ЛС", "Отпуска", "Вне журналов"}
HIRE = {"Трудовой договор", "Приказ о приёме", "Должностная инструкция",
        "Согласие на обработку персональных данных"}
DISMISSAL = {"Приказ об увольнении", "СТД-Р / сведения о трудовой деятельности"}


def names(flag):
    return {r["name"] for r in DATA if r[flag]}


def test_nineteen_types_unique_names_and_order():
    assert len(DATA) == 19
    assert len({r["name"] for r in DATA}) == 19
    orders = [r["sort_order"] for r in DATA]
    assert len(set(orders)) == 19 and orders == sorted(orders)


def test_journal_values_allowed():
    assert {r["journal"] for r in DATA} <= JOURNALS


def test_required_sets_exact():
    assert names("is_required_on_hire") == HIRE
    assert names("is_required_on_dismissal") == DISMISSAL


def test_vacation_applications():
    need = names("needs_application")
    assert need and all(r["journal"] == "Отпуска" for r in DATA if r["name"] in need)
    assert need == {"Приказ об отпуске", "Приказ о переносе отпуска", "Приказ об отзыве из отпуска",
                    "Приказ об отпуске по беременности и родам",
                    "Приказ об отпуске по уходу за ребёнком"}


def test_required_fields_present_and_bool():
    for r in DATA:
        assert r["name"].strip()
        for k in ("is_required_on_hire", "is_required_on_dismissal", "needs_application"):
            assert isinstance(r[k], bool)

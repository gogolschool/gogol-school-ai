"""Парсер вордовских журналов внешнего кадровика.

Три журнала: приказы по личному составу (ЛС), приказы об отпусках (ОТ), книга
учёта трудовых договоров и допсоглашений (ТД). Текст берём через macOS
`textutil`: таблица приходит выпрямленной, каждая ячейка отдельной строкой.

Принцип: то, что не разбирается однозначно, не угадываем. Дата или период
остаются None, а в `problems` пишется, что именно не так, чтобы запись
проверил человек. Примечание из журнала хранится дословно в `note`; `stage`
выводится из него отдельно.

    python3 scripts/hr/parse_journals.py <файл.doc> ...   # сводка числами
"""
from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

STAGE_UNSIGNED = "Не подписан"
STAGE_NO_SCAN = "Подписан, скана нет"
STAGE_SCAN = "Подписан, скан есть"

CONTRACT = "Трудовой договор"
SUPPLEMENT = "Дополнительное соглашение"

NET_MEANING_PROBLEM = "смысл пометки уточняется у кадровика"
_NOTE_EMPTY = "примечание пусто, стадия не определена"
_NOTE_UNKNOWN = "примечание не распознано"

_DATE_LIKE = r"\d{1,2}\.\d{1,2}\.\d+"
_DATE_FULL = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
_DASH = r"[-–—]"
_PERIOD = re.compile(
    rf"(\d{{1,2}})\.(\d{{1,2}})(?:\.(\d{{4}}))?\s*{_DASH}\s*"
    rf"(\d{{1,2}})\.(\d{{1,2}})\.(\d{{4}})\s*(?:\(\s*\d+\s*\))?"
)
_NUMBER_FORMAT = {"ЛС": r"\d+/\S+", "ОТ": r"\d+/\S+", "ТД": r"\d+"}

_NO_SCAN = re.compile(r"скан\w*\s+нет|нет\s+(?:\w+\s+)*скана|скана\s+нет")
_HAS_SCAN = re.compile(r"скан\s*\+|\+\s*скан|скан\s+есть|есть\s+скан")
_UNSIGNED = re.compile(r"\bне\s+подписан")
# Отчество в дательном падеже: Иванов-ичу, -овне/-евне/-ичне. В именительном так не бывает.
_DATIVE_PATRONYMIC = re.compile(r"(ичу|вне|ичне)$")
_LATIN = re.compile(r"[A-Za-z]")


@dataclass
class JournalRow:
    journal: str
    row: int
    doc_date: date | None
    number: str
    doc_type_name: str
    person_name: str
    period_from: date | None
    period_to: date | None
    note: str
    stage: str
    problems: list[str] = field(default_factory=list)
    # Должность (для договора) или предмет (для допсоглашения); в журналах ЛС и ОТ пусто.
    subject: str = ""


def map_stage(note: str) -> tuple[str, list[str]]:
    """Примечание журнала -> (stage, problems). stage всегда одно из трёх значений."""
    text = note.strip()
    low = text.lower()
    if not low:
        return STAGE_UNSIGNED, [_NOTE_EMPTY]
    if low == "нет":
        return STAGE_UNSIGNED, [NET_MEANING_PROBLEM]
    if _UNSIGNED.search(low):  # явное «не подписан» сильнее любых слов про скан
        return STAGE_UNSIGNED, []
    if _NO_SCAN.search(low):
        return STAGE_NO_SCAN, []
    if _HAS_SCAN.search(low):
        return STAGE_SCAN, []
    if "подписан" in low:
        return STAGE_NO_SCAN, []
    return STAGE_UNSIGNED, [f"{_NOTE_UNKNOWN}: {text!r}"]


def _parse_date(text: str) -> tuple[date | None, list[str]]:
    text = text.strip()
    if not text:
        return None, ["дата пуста"]
    m = _DATE_FULL.fullmatch(text)
    if m:
        day, month, year = (int(g) for g in m.groups())
        try:
            return date(year, month, day), []
        except ValueError:
            pass
    return None, [f"дата не разобрана: {text!r}"]


def parse_vacation_period(text: str) -> tuple[date | None, date | None, list[str]]:
    """«29.04 – 10.05.2024 (10)» -> (с, по, problems). Год начала берём от конца."""
    text = text.strip()
    if not text:
        return None, None, []
    m = _PERIOD.fullmatch(text)
    if not m:
        return None, None, [f"период не разобран: {text!r}"]
    d1, m1, y1, d2, m2, y2 = m.groups()
    end_year = int(y2)
    start_year = int(y1) if y1 else end_year
    if not y1 and int(m1) == 12 and int(m2) == 1:
        start_year -= 1  # отпуск через Новый год: «23.12 – 05.01.2025»
    try:
        start = date(start_year, int(m1), int(d1))
        end = date(end_year, int(m2), int(d2))
    except ValueError:
        return None, None, [f"период не разобран: {text!r}"]
    problems = []
    if start > end:
        problems.append(f"конец раньше начала: {text!r}")
    return start, end, problems


def _check_name(name: str) -> list[str]:
    problems = []
    words = name.split()
    if _LATIN.search(name):
        problems.append(f"латинские буквы в ФИО: {name!r}")
    if len(words) >= 3 and _DATIVE_PATRONYMIC.search(words[-1].lower()):
        problems.append(f"ФИО в дательном падеже, нужно привести к именительному: {name!r}")
    return problems


def parse_row(
    journal: str,
    date_text: str,
    number: str,
    *,
    row: int = 0,
    doc_type_name: str = "",
    person_name: str = "",
    period_text: str = "",
    note: str = "",
    subject: str = "",
) -> JournalRow:
    doc_date, problems = _parse_date(date_text)
    number = number.strip()
    pattern = _NUMBER_FORMAT.get(journal)
    if pattern and not re.fullmatch(pattern, number):
        problems.append(f"нестандартный номер: {number!r}")
    person_name = person_name.strip()
    problems += _check_name(person_name)
    period_from, period_to, period_problems = parse_vacation_period(period_text)
    problems += period_problems
    note = note.strip()
    stage, stage_problems = map_stage(note)
    problems += stage_problems
    return JournalRow(
        journal=journal, row=row, doc_date=doc_date, number=number,
        doc_type_name=doc_type_name.strip(), person_name=person_name,
        period_from=period_from, period_to=period_to, note=note, stage=stage,
        problems=problems, subject=subject.strip(),
    )


# --- чтение файла ---------------------------------------------------------------

def _read_lines(path: Path) -> list[str]:
    if path.suffix.lower() == ".txt":
        text = path.read_text(encoding="utf-8")
    else:
        text = subprocess.run(
            ["textutil", "-convert", "txt", "-stdout", str(path)],
            check=True, capture_output=True, text=True,
        ).stdout
    return [line.strip() for line in text.split("\n")]


def _detect_journal(lines: list[str]) -> str:
    head = "\n".join(lines[:40])
    if "ПО ЛИЧНОМУ СОСТАВУ" in head.upper():
        return "ЛС"
    if "ПРЕДОСТАВЛЕНИИ ОТПУСКОВ" in head.upper():
        return "ОТ"
    if "трудовых договоров" in head.lower():
        return "ТД"
    raise ValueError("не удалось определить журнал по заголовку")


def _row_blocks(lines: list[str]) -> list[tuple[int, list[str]]]:
    """Режет строки на блоки по номеру п/п 1, 2, 3...: «N» на отдельной строке.

    Номера идут подряд через годы-разделители, и это отличает их от строки с
    номерами колонок в шапке. Для ЛС и ОТ после номера обязана идти дата. Для ТД
    номер может сопровождаться пустой ячейкой (запись без договора), поэтому там
    дата не требуется.
    """
    starts: list[tuple[int, int]] = []
    expected = 1
    for i, line in enumerate(lines):
        if line != str(expected):
            continue
        following = next((x for x in lines[i + 1:] if x), "")
        if not (re.match(_DATE_LIKE, following) or _is_td_header_gap(lines, i)):
            continue
        starts.append((expected, i))
        expected += 1
    if starts:
        # Пропуск здесь стал бы неотличим от «документа нет»: номер п/п, который мы не
        # приняли за начало записи, значит, парсер потерял строки. Падаем, а не молчим.
        for line in lines[starts[-1][1] + 1:]:
            if re.fullmatch(r"\d+", line) and not re.fullmatch(r"20\d\d", line):
                raise ValueError(
                    f"п/п {line} не принят за начало записи после п/п {starts[-1][0]}: "
                    "у строки нет даты, парсер потерял бы остальные записи журнала")
    blocks = []
    for k, (no, i) in enumerate(starts):
        end = starts[k + 1][1] if k + 1 < len(starts) else len(lines)
        blocks.append((no, lines[i + 1:end]))
    return blocks


def _is_td_header_gap(lines: list[str], i: int) -> bool:
    """Запись книги ТД без договора: после номера идёт пустая ячейка, а затем допсоглашение."""
    if i + 1 >= len(lines) or lines[i + 1]:
        return False
    following = next((x for x in lines[i + 1:] if x), "")
    return bool(_SUPPLEMENT.match(following))


def _clean(block: list[str]) -> list[str]:
    cells = []
    for line in block:
        if not line or re.fullmatch(r"20\d\d", line) or "PAGE" in line:
            continue
        cells.append(line)
    return cells


def _parse_vacations(lines: list[str]) -> list[JournalRow]:
    rows = []
    for no, block in _row_blocks(lines):
        cells = _clean(block)
        date_text, number, name, kind, period, *rest = cells + [""] * (6 - len(cells))
        row = parse_row("ОТ", date_text, number, row=no, doc_type_name=kind,
                        person_name=name, period_text=period, note=rest[0] if rest else "")
        _flag_shape(row, cells, 5, 6)
        rows.append(row)
    return rows


def _parse_personnel(lines: list[str]) -> list[JournalRow]:
    rows = []
    for no, block in _row_blocks(lines):
        cells = _clean(block)
        date_text, number, kind, name, *rest = cells + [""] * (5 - len(cells))
        row = parse_row("ЛС", date_text, number, row=no, doc_type_name=kind,
                        person_name=name, note=rest[0] if rest else "")
        _flag_shape(row, cells, 4, 5)
        rows.append(row)
    return rows


def _flag_shape(row: JournalRow, cells: list[str], minimum: int, maximum: int) -> None:
    """Меньше ячеек, чем колонок (примечание можно пропустить), или больше: колонки поехали."""
    if len(cells) < minimum or len(cells) > maximum:
        row.problems.append(f"в строке {len(cells)} ячеек вместо {minimum}-{maximum}, колонки могли сдвинуться")


_SUPPLEMENT = re.compile(rf"({_DATE_LIKE})\s*№\s*(\d+)\s*(.*)")
_CONTRACT_HEAD = re.compile(rf"({_DATE_LIKE})\s*(?:№\s*(\d+))?")


def _parse_contracts(lines: list[str]) -> list[JournalRow]:
    rows: list[JournalRow] = []
    for no, block in _row_blocks(lines):
        cells = _clean(block)
        person = ""
        pos = 0
        has_contract = bool(block) and bool(block[0])  # пустая ячейка после номера: договора нет
        if has_contract and cells:
            head = _CONTRACT_HEAD.fullmatch(cells[0])
            pos = 1
            if head:
                date_text, number = head.group(1), head.group(2) or ""
            else:
                date_text, number = cells[0], ""
            if not number and pos < len(cells) and re.match(r"№\s*\d+", cells[pos]):
                number = re.sub(r"\D", "", cells[pos])
                pos += 1
            position = cells[pos] if pos < len(cells) else ""
            person = cells[pos + 1] if pos + 1 < len(cells) else ""
            pos += 2
            note = ""
            if pos < len(cells) and not _SUPPLEMENT.fullmatch(cells[pos]):
                note = cells[pos]
                pos += 1
            rows.append(parse_row("ТД", date_text, number, row=no, doc_type_name=CONTRACT,
                                  person_name=person, note=note, subject=position))
        while pos < len(cells):
            m = _SUPPLEMENT.fullmatch(cells[pos])
            if not m:
                _attach_problem(rows, no, f"лишняя строка в записи {no}: {cells[pos]!r}")
                pos += 1
                continue
            date_text, number, subject = m.groups()
            pos += 1
            if not subject and pos < len(cells) and _is_free_text(cells[pos]):
                subject = cells[pos]
                pos += 1
            note = ""
            if pos < len(cells) and not _SUPPLEMENT.fullmatch(cells[pos]):
                note = cells[pos]
                pos += 1
            supp = parse_row("ТД", date_text, number, row=no, doc_type_name=SUPPLEMENT,
                             person_name=person, note=note, subject=subject)
            if not person:
                supp.problems.append(f"допсоглашение без договора в записи {no}, работник неизвестен")
            rows.append(supp)
    return rows


def _is_free_text(cell: str) -> bool:
    """Строка после «дата № n»: предмет допсоглашения, а не примечание."""
    problems = map_stage(cell)[1]
    return any(p.startswith(_NOTE_UNKNOWN) for p in problems)


def _attach_problem(rows: list[JournalRow], no: int, text: str) -> None:
    for r in reversed(rows):
        if r.row == no:
            r.problems.append(text)
            return


_PARSERS = {"ОТ": _parse_vacations, "ЛС": _parse_personnel, "ТД": _parse_contracts}


def parse_journals(path: Path) -> list[JournalRow]:
    path = Path(path)
    lines = _read_lines(path)
    return _PARSERS[_detect_journal(lines)](lines)


def _summary(path: Path) -> str:
    rows = parse_journals(path)
    kinds: dict[str, int] = {}
    for r in rows:
        kinds[r.doc_type_name] = kinds.get(r.doc_type_name, 0) + 1
    flagged = sum(1 for r in rows if r.problems)
    return f"{rows[0].journal if rows else '?'}: {len(rows)} записей, с problems: {flagged}; по видам: {kinds}"


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        print(_summary(Path(arg)))

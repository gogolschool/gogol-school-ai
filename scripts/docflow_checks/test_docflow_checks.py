"""Тесты гашения напоминаний закрытыми задачами доски «Документооборот и точка».

Срок напоминания считается по Озме, а закрывают задачу руками на доске — до 26.11.2026
скрипт статус задачи не читал вообще и продолжал напоминать про УПД по задачам в «Готово».
Здесь проверяется только это: что закрытая задача гасит напоминание, а открытая — нет.
Правила самих сроков живут в checks.py и тестами пока не покрыты.
"""
import datetime
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import docflow_checks as dc  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TODAY = datetime.date(2026, 11, 27)          # пятница, рабочий день
B2C_CARD = "https://ozma.gogol.school/views/reports/offer_invoice_form_v2?id=46"
AD_CARD = "https://ozma.gogol.school/views/ad/ad_contract_form?id=7"
TASK_URL = "https://app.notion.com/3f0612c762af81b58c4ecc2a5860152d"


@pytest.fixture
def templates():
    with open(os.path.join(HERE, "templates.json"), encoding="utf-8") as f:
        return json.load(f)


def task(status="В работе", stage=None, url=TASK_URL):
    return {"url": url, "status": status, "stage": stage or ""}


def page(pid, card, status="В работе", stage=None, archived=False):
    """Страница доски в том виде, в каком её отдаёт Notion API."""
    return {"id": pid, "url": "https://app.notion.com/" + pid, "archived": archived,
            "properties": {dc.CARD_PROP: {"type": "url", "url": card},
                           dc.STATUS_PROP: {"type": "status",
                                            "status": {"name": status} if status else None},
                           dc.STAGE_PROP: {"type": "select",
                                           "select": {"name": stage} if stage else None}}}


def b2c_doc(doc_id=46, upd_url=None, amount=None, pay_date=None, signed_doc_url=None):
    """Счёт-оферта: программа закончилась 08.11, УПД был нужен до 10.11 — на 27.11 просрочен."""
    return {"id": doc_id, "company": "Фокус Групп", "student": "Сивале Никсон Хардингтонович",
            "product": "INACHE04", "doc_type": "Счет-оферта", "upd_url": upd_url,
            "date_to": "08.11.2026", "date_from": "01.11.2026", "pay_date": pay_date,
            "signed_doc_url": signed_doc_url, "amount": amount,
            "last_lesson": "2026-11-08T12:00:00Z", "first_lesson": "2026-11-01T12:00:00Z"}


def ad_contract(contract_id=7):
    """Рекламный договор: размещение кончилось 10.11, пост не удалён и акт не подписан."""
    return {"id": contract_id, "number": "IE-26/09/11-1", "channel_name": "Канал",
            "who": "Александров Олег", "end_date": "2026-11-10", "post_removal_date": None,
            "act_signed": None, "tg_chat": None, "placement_url": "https://t.me/x/1"}


@pytest.fixture
def rows(monkeypatch):
    """Подменяем Озму: по умолчанию один просроченный счёт-оферта и один рекламный договор."""
    def use(ads=(), b2c=()):
        monkeypatch.setattr(dc, "load_ads", lambda: list(ads))
        monkeypatch.setattr(dc, "load_b2c", lambda: list(b2c))
    return use


def keys(items):
    return {i[0] for i in items}


# ---------- task_closed ----------

def test_no_task_never_closed():
    assert dc.task_closed(None) is False
    assert dc.task_closed(None, upd_only=True) is False


def test_done_status_closes_everything():
    assert dc.task_closed(task(status="Готово")) is True
    assert dc.task_closed(task(status="Готово"), upd_only=True) is True


def test_in_progress_is_open():
    assert dc.task_closed(task(status="В работе")) is False


def test_upd_sent_stage_closes_only_upd():
    t = task(status="В работе", stage="УПД отправлен")
    assert dc.task_closed(t) is False
    assert dc.task_closed(t, upd_only=True) is True


def test_other_stages_do_not_close():
    for stage in ("запрос", "согласование", "оплата", "подписание", "обучение"):
        assert dc.task_closed(task(stage=stage), upd_only=True) is False


def test_review_status_is_not_closed():
    """«Проверка» лежит в группе complete, но документ ещё не закрыт — напоминаем."""
    assert dc.task_closed(task(status="Проверка")) is False
    assert dc.task_closed(task(status="Проверка"), upd_only=True) is False


# ---------- notion_links ----------

def test_notion_links_reads_status_and_stage(monkeypatch):
    monkeypatch.setattr(dc, "notion_pages_with_card",
                        lambda: [page("p1", B2C_CARD, status="Готово", stage="УПД отправлен")])
    assert dc.notion_links() == {"b2c:46": {"url": "https://app.notion.com/p1",
                                            "status": "Готово", "stage": "УПД отправлен"}}


def test_notion_links_empty_status_and_stage(monkeypatch):
    monkeypatch.setattr(dc, "notion_pages_with_card",
                        lambda: [page("p1", B2C_CARD, status=None, stage=None)])
    assert dc.notion_links()["b2c:46"] == {"url": "https://app.notion.com/p1",
                                           "status": "", "stage": ""}


def test_notion_links_ad_kind(monkeypatch):
    monkeypatch.setattr(dc, "notion_pages_with_card", lambda: [page("p1", AD_CARD)])
    assert set(dc.notion_links()) == {"ad:7"}


def test_notion_links_skips_archived_and_cards_without_id(monkeypatch):
    monkeypatch.setattr(dc, "notion_pages_with_card", lambda: [
        page("p1", B2C_CARD, archived=True),
        page("p2", "https://ozma.gogol.school/views/reports/offer_invoice_form_v2"),
        page("p3", "")])
    assert dc.notion_links() == {}


# ---------- _items: b2c ----------

def test_b2c_overdue_sent_when_task_unknown(rows, templates):
    rows(b2c=[b2c_doc()])
    assert keys(dc._items(TODAY, {}, {}, templates)) == {"b2c:46"}


def test_b2c_silent_when_task_done(rows, templates):
    rows(b2c=[b2c_doc()])
    links = {"b2c:46": task(status="Готово")}
    assert dc._items(TODAY, {}, links, templates) == []


def test_upd_silent_but_payment_still_nudged_when_upd_sent(rows, templates):
    """Этап «УПД отправлен» гасит только УПД; подписание и оплата — отдельное напоминание."""
    rows(b2c=[b2c_doc(amount=200000)])
    links = {"b2c:46": task(status="В работе", stage="УПД отправлен")}
    assert keys(dc._items(TODAY, {}, links, templates)) == {"pay:46"}


def test_open_task_keeps_both_reminders(rows, templates):
    rows(b2c=[b2c_doc(amount=200000)])
    links = {"b2c:46": task(status="В работе", stage="оплата")}
    assert keys(dc._items(TODAY, {}, links, templates)) == {"b2c:46", "pay:46"}


def test_upd_url_in_ozma_still_silences_upd(rows, templates):
    """Старое правило не сломано: заполненный upd_url гасит УПД и без задачи на доске."""
    rows(b2c=[b2c_doc(upd_url="https://disk/upd.pdf")])
    assert dc._items(TODAY, {}, {}, templates) == []


def test_b2c_notion_url_comes_from_task(rows, templates):
    rows(b2c=[b2c_doc()])
    links = {"b2c:46": task(url="https://app.notion.com/zzz")}
    items = dc._items(TODAY, {}, links, templates)
    assert [i[4]["notion"] for i in items] == ["https://app.notion.com/zzz"]


def test_b2c_notion_url_none_without_task(rows, templates):
    rows(b2c=[b2c_doc()])
    items = dc._items(TODAY, {}, {}, templates)
    assert items[0][4]["notion"] is None


# ---------- _items: реклама ----------

def test_ad_sent_when_task_unknown(rows, templates):
    rows(ads=[ad_contract()])
    assert keys(dc._items(TODAY, {}, {}, templates)) == {"ad:7"}


def test_ad_silent_when_task_done(rows, templates):
    rows(ads=[ad_contract()])
    assert dc._items(TODAY, {}, {"ad:7": task(status="Готово")}, templates) == []


def test_ad_stage_does_not_silence_ad(rows, templates):
    """«Этап b2c» к рекламе не относится и её напоминания не гасит."""
    rows(ads=[ad_contract()])
    links = {"ad:7": task(status="В работе", stage="УПД отправлен")}
    assert keys(dc._items(TODAY, {}, links, templates)) == {"ad:7"}


def test_ad_notion_url_comes_from_task(rows, templates):
    rows(ads=[ad_contract()])
    links = {"ad:7": task(url="https://app.notion.com/yyy")}
    items = dc._items(TODAY, {}, links, templates)
    assert items[0][4]["notion"] == "https://app.notion.com/yyy"

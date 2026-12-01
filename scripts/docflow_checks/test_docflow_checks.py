"""Тесты гашения напоминаний закрытыми задачами доски «Документооборот и точка».

Срок напоминания считается по Озме, а закрывают задачу руками на доске — до 26.11.2026
скрипт статус задачи не читал вообще и продолжал напоминать про УПД по задачам в «Готово».
Здесь проверяется только это: что закрытая задача гасит напоминание, а открытая — нет.
Правила самих сроков живут в checks.py и тестами пока не покрыты.
"""
import datetime
import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import checks  # noqa: E402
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


# ---------- пороги движения b2c-задач по доске ----------
# TODAY — пятница 27.11.2026. workdays_between считает рабочие дни в (a, b].

D = datetime.date


def b2c_task(stage="оплата", company="ОТП Банк", request=None, touch=None, title="ОТП Банк/INACHE03/Пигорева"):
    return {"id": "page-1", "url": TASK_URL, "title": title, "company": company,
            "stage": stage, "request": request, "touch": touch}


def test_request_without_answer_longer_than_a_day():
    due = checks.stale_due(b2c_task(stage="запрос", request=D(2026, 11, 25)), TODAY, None)
    assert (due["kind"], due["days"]) == ("request", 2)


def test_request_within_a_day_is_silent():
    """Порог Кати — ответить не позже 1 рабочего дня, вчерашний запрос ещё в сроке."""
    assert checks.stale_due(b2c_task(stage="запрос", request=D(2026, 11, 26)), TODAY, None) is None


def test_stage_without_touch_longer_than_three_days():
    due = checks.stale_due(b2c_task(stage="оплата", touch=D(2026, 11, 23)), TODAY, None)
    assert (due["kind"], due["days"]) == ("stale", 4)


def test_three_days_without_touch_is_still_in_time():
    assert checks.stale_due(b2c_task(stage="оплата", touch=D(2026, 11, 24)), TODAY, None) is None


def test_upd_sent_stage_is_not_stale():
    """Документы после УПД ведёт b2c_due по Озме — здесь молчим, иначе напомним дважды."""
    assert checks.stale_due(b2c_task(stage="УПД отправлен", touch=D(2026, 1, 1)), TODAY, None) is None


def test_missing_fields_ask_to_fill():
    due = checks.stale_due(b2c_task(stage="", company="", touch=None), TODAY, None)
    assert due["kind"] == "empty" and due["missing"] == ["компания", "этап"]


def test_stage_in_work_without_touch_asks_to_fill():
    due = checks.stale_due(b2c_task(stage="согласование", touch=None), TODAY, None)
    assert due["kind"] == "empty" and "последнее касание" in due["missing"]


def test_repeat_not_more_often_than_three_workdays():
    t = b2c_task(stage="оплата", touch=D(2026, 11, 2))
    assert checks.stale_due(t, TODAY, D(2026, 11, 25)) is None      # 2 рабочих дня назад — молчим
    assert checks.stale_due(t, TODAY, D(2026, 11, 24))["kind"] == "stale"


def test_weekend_is_silent():
    t = b2c_task(stage="оплата", touch=D(2026, 11, 2))
    assert checks.stale_due(t, D(2026, 11, 28), None) is None       # суббота


def test_format_stale_has_link_days_and_stage():
    t = b2c_task(stage="оплата", touch=D(2026, 9, 8))
    text = checks.format_stale(t, checks.stale_due(t, TODAY, None), TASK_URL)
    assert TASK_URL in text and "ОТП Банк/INACHE03/Пигорева" in text
    assert "Этап «оплата»" in text and "08.09" in text and "раб. дн. без движения" in text


def test_stale_task_goes_to_b2c_topic(rows, templates):
    """Задача без Озма-карточки всё равно доходит до топика 🧾: ключ — id страницы Notion."""
    rows()
    items = dc._items(TODAY, {}, {}, templates, [b2c_task(stage="оплата", touch=D(2026, 9, 8))])
    assert len(items) == 1
    key, thread, text, _copy, ref, _doc = items[0]
    assert key == "stale:page-1" and thread == dc.THREAD_B2C
    assert ref["kind"] == "task" and ref["ozma"] is None and ref["notion"] == TASK_URL


def test_no_stale_line_when_document_already_reminded_today(rows, templates):
    """По ОТП Банку в проде уходило два напоминания: «оплатить до старта» и «этап без движения»."""
    rows(b2c=[b2c_doc(amount=100000)])
    links = {"b2c:46": task(url=TASK_URL)}
    t = b2c_task(stage="оплата", touch=D(2026, 9, 8))
    items = dc._items(TODAY, {}, links, templates, [t])
    assert all(not key.startswith("stale:") for key, *_ in items)
    assert any(key.startswith(("b2c:", "pay:")) for key, *_ in items)


def test_stale_capped_per_day_worst_first(rows, templates):
    """За день показываем не больше STALE_MAX задач, начиная с самых застоявшихся."""
    rows()
    tasks = []
    for n, day in enumerate([1, 20, 5, 10, 15, 25, 2], start=1):
        t = b2c_task(stage="оплата", touch=D(2026, 11, 1) + datetime.timedelta(days=day),
                     title="задача %d" % n)
        t["id"] = "page-%d" % n
        tasks.append(t)
    items = dc._items(TODAY, {}, {}, templates, tasks)
    assert len(items) == checks.STALE_MAX
    days = [int(re.search(r"касание \d\d\.\d\d — (\d+)", i[2]).group(1)) for i in items]
    assert days == sorted(days, reverse=True)


def test_notion_b2c_open_keeps_only_b2c_process(monkeypatch):
    """Процесс проверяем у себя: и multi_select, и select, и задача чужого процесса."""
    pages = [
        {"id": "a", "url": "u1", "properties": {
            "Задачи": {"type": "title", "title": [{"plain_text": "Авито/LCOURSE03/Яровая"}]},
            dc.PROCESS_PROP: {"type": "multi_select", "multi_select": [{"name": dc.B2C_PROCESS}]},
            dc.COMPANY_PROP: {"type": "rich_text", "rich_text": [{"plain_text": "Авито"}]},
            dc.STAGE_PROP: {"type": "select", "select": {"name": "оплата"}},
            dc.TOUCH_PROP: {"type": "date", "date": {"start": "2026-11-18"}},
            dc.REQUEST_PROP: {"type": "date", "date": None}}},
        {"id": "b", "url": "u2", "properties": {
            "Задачи": {"type": "title", "title": [{"plain_text": "Аренда зала"}]},
            dc.PROCESS_PROP: {"type": "multi_select", "multi_select": [{"name": "аренда"}]}}},
        {"id": "c", "url": "u3", "properties": {
            "Задачи": {"type": "title", "title": [{"plain_text": "Сбербанк/Русак"}]},
            dc.PROCESS_PROP: {"type": "select", "select": {"name": dc.B2C_PROCESS}}}},
    ]
    monkeypatch.setattr(dc, "notion", lambda *a, **k: {"results": pages, "has_more": False})
    got = dc.notion_b2c_open()
    assert [t["id"] for t in got] == ["a", "c"]
    assert got[0]["title"] == "Авито/LCOURSE03/Яровая"
    assert got[0]["company"] == "Авито" and got[0]["touch"] == D(2026, 11, 18)
    assert got[0]["request"] is None

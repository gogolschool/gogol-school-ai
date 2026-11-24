import datetime
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import product_tasks_check as pt  # noqa: E402

NOW = datetime.datetime(2026, 11, 23, 12, 0, tzinfo=pt.MSK)


def card(**kw):
    c = {"id": "card", "url": "https://app.notion.com/p/card", "name": "ОУ 2",
         "status": "Согласовано", "price": 1500, "types": [pt.OU_TYPE], "crm": 12669, "pay": 43395}
    c.update(kw)
    return c


def product(**kw):
    p = {"id": 12669, "name": "OU07-202611", "status": "Согласовано", "deleted": False,
         "lesson": "2026-11-24T17:00:00Z", "lessons": 1, "masters": 1}
    p.update(kw)
    return p


def svc(**kw):
    s = {"id": 43395, "active": "Y", "price": 1500}
    s.update(kw)
    return s


# ---------- чтение свойств Notion ----------

def rich(text, href=None):
    return {"type": "rich_text", "rich_text": [
        {"plain_text": text, "href": href, "text": {"content": text, "link": {"url": href} if href else None}}]}


def test_prop_ignores_trailing_tab():
    props = {"Ссылка в CRM\t": rich("OU07-202611", "https://ozma.gogol.school/views/crm/class_form?id=12669")}
    assert pt.prop_text(props, "Ссылка в CRM") == "OU07-202611"
    assert pt._first_id(pt.CRM_RE, pt.prop_links(props, "Ссылка в CRM")) == 12669


def test_read_card_pulls_ids_out_of_links():
    page = {"id": "c", "url": "u", "properties": {
        "Название программы (внутр)": {"type": "title", "title": [{"plain_text": "ОУ 2 "}]},
        "Статус": {"type": "select", "select": {"name": "Согласовано"}},
        "Стоимость": {"type": "number", "number": 1500},
        "Тип продукта": {"type": "multi_select", "multi_select": [{"name": "Пробное занятие"}]},
        "Ссылка в CRM\t": rich("OU07", "https://ozma.gogol.school/views/crm/class_form?id=12669"),
        "Ссылка на оплату": {"type": "url", "url": "https://gogolschool.ru/payment/43395/"}}}
    c = pt.read_card(page)
    assert (c["name"], c["crm"], c["pay"], c["price"]) == ("ОУ 2", 12669, 43395, 1500)
    assert pt.is_ou(c)


def test_card_id_from_task_body():
    blocks = [{"type": "paragraph", "paragraph": {"rich_text": [
        {"plain_text": "Карточка продукта: "},
        {"plain_text": "ОУ 2", "href": "https://app.notion.com/p/2-419612c762af808881e4f6b0abe4779e"}]}}]
    assert pt.card_id(blocks) == "419612c762af808881e4f6b0abe4779e"


def test_card_id_none_when_body_has_no_card():
    assert pt.card_id([{"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "просто текст"}]}}]) is None


# ---------- проверка ОУ ----------

def test_all_good_closes():
    assert pt.check_ou(card(), product(), svc(), NOW) == ([], [])


def test_missing_crm_link():
    miss, warn = pt.check_ou(card(crm=None), None, svc(), NOW)
    assert miss == ["в карточке пусто «Ссылка в CRM»"] and warn == []


def test_missing_pay_link_and_price():
    miss, _ = pt.check_ou(card(pay=None, price=None), product(), None, NOW)
    assert "в карточке пусто «Стоимость»" in miss
    assert "в карточке пусто «Ссылка на оплату»" in miss


def test_no_lesson_or_masters():
    miss, _ = pt.check_ou(card(), product(lessons=0, masters=0), svc(), NOW)
    assert miss == ["в Озме нет занятия", "в Озме не проставлены мастера"]


def test_counts_come_from_ozma_as_strings():
    """Озма отдаёт count(*) строкой: «0» истинно, и дыра прошла бы незамеченной."""
    miss, _ = pt.check_ou(card(), product(lessons="0", masters="0"), svc(), NOW)
    assert miss == ["в Озме нет занятия", "в Озме не проставлены мастера"]
    assert pt.check_ou(card(), product(lessons="1", masters="2"), svc(), NOW) == ([], [])
    assert "мастеров: 2" in pt.proof(card(), product(masters="2"), NOW)


def test_deleted_flag_as_string():
    _, warn = pt.check_ou(card(), product(deleted="true"), svc(), NOW)
    assert warn == ["продукта 12669 нет в Озме"]


def test_status_mismatch_card_cancelled_ozma_alive():
    """Случай 24.11: в карточке «Отменено», а продукт жив и продаётся."""
    _, warn = pt.check_ou(card(status="Отменено"), product(), svc(), NOW)
    assert warn == ["статус разъехался: в карточке «Отменено», в Озме «Согласовано»"]


def test_status_mismatch_other_way():
    """Случай ОУ 21.11: в Озме отменён, карточка этого не знает."""
    miss, warn = pt.check_ou(card(), product(status="Отменено", lessons=0, masters=0), svc(active="N"), NOW)
    assert warn == ["статус разъехался: в карточке «Согласовано», в Озме «Отменено»"]
    assert miss == []       # у отменённого не придираемся к занятию, мастерам и стоимости


def test_cancelled_product_still_on_sale():
    _, warn = pt.check_ou(card(), product(status="Отменено"), svc(active="Y"), NOW)
    assert warn[-1] == "услуга 43395 продаётся, хотя продукт отменён"


def test_cancelled_everywhere_is_closable():
    assert pt.check_ou(card(status="Отменено"), product(status="Отменено"), None, NOW) == ([], [])


def test_service_switched_off_while_lesson_ahead():
    """Случай ЛАБ-2 19.12: услуга заведена, но выключена — ссылка не работает."""
    _, warn = pt.check_ou(card(), product(), svc(active="N"), NOW)
    assert warn == ["услуга 43395 выключена на сайте"]


def test_service_off_after_lesson_is_fine():
    past = product(lesson="2026-11-17T16:30:00Z")
    assert pt.check_ou(card(), past, svc(active="N"), NOW) == ([], [])


def test_service_missing_on_site():
    _, warn = pt.check_ou(card(), product(), None, NOW)
    assert warn == ["услуги 43395 нет на сайте"]


def test_price_mismatch():
    _, warn = pt.check_ou(card(price=1500), product(), svc(price=3800), NOW)
    assert warn == ["цена на сайте 3800 ₽ ≠ «Стоимости» 1500 ₽ в карточке"]


def test_product_vanished_from_ozma():
    _, warn = pt.check_ou(card(), None, svc(), NOW)
    assert warn == ["продукта 12669 нет в Озме"]


def test_deleted_product_counts_as_missing():
    _, warn = pt.check_ou(card(), product(deleted=True), svc(), NOW)
    assert warn == ["продукта 12669 нет в Озме"]


# ---------- доказательство и сводка ----------

def test_proof_names_what_was_checked():
    assert pt.proof(card(), product(), NOW) == (
        "✅ Проверено автоматически 23.11.2026: продукт OU07-202611 (12669), "
        "занятие 24.11.2026 20:00, мастеров: 1, услуга 43395, 1500 ₽.")


def test_summary_empty_when_nothing_happened():
    assert pt.summary([], [], [], [], NOW.date()) == ""


def test_summary_has_every_section():
    text = pt.summary(["ОУ 1"], [("ОУ 3", ["нет занятия"], "https://notion.so/c")],
                      [("ОУ 2", ["услуга выключена"], "https://notion.so/b")],
                      [("ИНАЧЕ 4", [], "https://notion.so/d")], NOW.date())
    assert "✅ Закрыто (1): ОУ 1" in text
    assert "⚠️ Расхождения (1):\n• ОУ 2 — услуга выключена\n  https://notion.so/b" in text
    assert "⏳ Висят (1):\n• ОУ 3 — нет занятия\n  https://notion.so/c" in text
    assert "👀 Глазами (1):\n• ИНАЧЕ 4\n  https://notion.so/d" in text


def test_summary_line_survives_task_without_url():
    """Задача без url не должна ронять сводку — просто строка без ссылки."""
    text = pt.summary([], [], [("ОУ 5", ["нет занятия"], "")], [], NOW.date())
    assert "• ОУ 5 — нет занятия" in text
    assert "\n  " not in text


def test_summary_links_tell_apart_tasks_with_one_name():
    """Три «ОУ 1» различимы только по ссылке — ради этого всё и затевалось."""
    text = pt.summary([], [], [("ОУ 1", ["а"], "https://notion.so/1"),
                               ("ОУ 1", ["б"], "https://notion.so/2")], [], NOW.date())
    assert "https://notion.so/1" in text and "https://notion.so/2" in text


# ---------- прогон целиком ----------

class Fake:
    """Notion, Озма и сайт на заглушках: прогон без сети."""

    def __init__(self, monkeypatch, tasks, cards, products, services):
        self.cards, self.patched, self.appended = cards, [], []
        monkeypatch.setattr(pt, "open_tasks", lambda: tasks)
        monkeypatch.setattr(pt, "ou_products", lambda: products)
        monkeypatch.setattr(pt, "service", lambda sid: services.get(sid))
        monkeypatch.setattr(pt, "children", lambda tid: [{"type": "paragraph", "paragraph": {"rich_text": [
            {"plain_text": "Карточка продукта: ", "href": None},
            {"plain_text": "карточка", "href": "https://app.notion.com/p/x-" + tid}]}}])
        monkeypatch.setattr(pt, "notion", self._notion)
        monkeypatch.setattr(pt, "close_task", self._close)

    def _notion(self, method, path, body=None, tries=5):
        assert method == "GET" and path.startswith("/pages/")
        return self.cards[path.split("/")[-1]]

    def _close(self, task_id, text):
        self.patched.append(task_id)
        self.appended.append(text)


def task(tid, title):
    return {"id": tid, "archived": False,
            "properties": {"Задачи": {"type": "title", "title": [{"plain_text": title}]}}}


def page(cid, **kw):
    c = card(**kw)
    return {"id": cid, "url": "u", "properties": {
        "Название программы (внутр)": {"type": "title", "title": [{"plain_text": c["name"]}]},
        "Статус": {"type": "select", "select": {"name": c["status"]}},
        "Стоимость": {"type": "number", "number": c["price"]},
        "Тип продукта": {"type": "multi_select", "multi_select": [{"name": t} for t in c["types"]]},
        "Ссылка в CRM\t": rich("OU", "https://ozma.gogol.school/views/crm/class_form?id=%s" % c["crm"]
                               if c["crm"] else None),
        "Ссылка на оплату": {"type": "url",
                             "url": "https://gogolschool.ru/payment/%s/" % c["pay"] if c["pay"] else None}}}


def test_run_closes_only_what_is_done(monkeypatch):
    tasks = [task("aaaa" * 8, "ОУ 1"), task("bbbb" * 8, "ОУ 2")]
    cards = {"aaaa" * 8: page("aaaa" * 8), "bbbb" * 8: page("bbbb" * 8, crm=12670, pay=43396, price=None)}
    products = {12669: product(), 12670: product(id=12670)}
    fake = Fake(monkeypatch, tasks, cards, products, {43395: svc(), 43396: svc(id=43396)})
    log, text = pt.run(now=NOW)
    assert fake.patched == ["aaaa" * 8]
    assert "✅ Проверено автоматически" in fake.appended[0]
    assert "✅ Закрыто (1)" in text and "⏳ Висят (1)" in text
    assert any("не хватает" in x for x in log)


def test_run_dry_touches_nothing(monkeypatch):
    tasks = [task("aaaa" * 8, "ОУ 1")]
    fake = Fake(monkeypatch, tasks, {"aaaa" * 8: page("aaaa" * 8)}, {12669: product()}, {43395: svc()})
    log, text = pt.run(dry=True, now=NOW)
    assert fake.patched == [] and "закрываю" in log[0] and "✅ Закрыто (1)" in text


def test_run_skips_non_ou_card(monkeypatch):
    tasks = [task("aaaa" * 8, "ИНАЧЕ 4")]
    cards = {"aaaa" * 8: page("aaaa" * 8, types=["Интенсив"])}
    fake = Fake(monkeypatch, tasks, cards, {12669: product()}, {43395: svc()})
    _, text = pt.run(now=NOW)
    assert fake.patched == [] and "👀 Глазами (1)" in text


def test_run_skips_task_without_card(monkeypatch):
    tasks = [task("aaaa" * 8, "ОУ без карточки")]
    fake = Fake(monkeypatch, tasks, {}, {}, {})
    monkeypatch.setattr(pt, "children", lambda tid: [])
    _, text = pt.run(now=NOW)
    assert fake.patched == [] and "👀 Глазами (1)" in text

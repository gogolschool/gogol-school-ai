import datetime
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import waitlist_seats as ws  # noqa: E402

NOW = datetime.datetime(2026, 10, 15, 9, 0, tzinfo=datetime.timezone.utc)


def prod(pid=12050, **kw):
    p = {"id": pid, "name": "LAB03-2026H2 (ЛАБ-3 (АКТЕРСКАЯ))", "nfp": "LAB03-2026H2", "lim": 30,
         "enrolled": "30", "ends": "2026-12-05T16:30:00Z"}
    p.update(kw)
    return p


def req(rid, status, product=12050, **kw):
    r = {"id": rid, "product": product, "status": status, "contact": rid * 10, "who": "Иванова Мария %d" % rid,
         "created": "2026-10-01T10:00:00Z", "tg": "ivanova", "phone": "79990000000"}
    r.update(kw)
    return r


# ---------- чистые функции ----------

@pytest.mark.parametrize("iso, expect", [
    ("2026-11-27T08:40:19.54+00:00", datetime.datetime(2026, 11, 27, 8, 40, 19, 540000, tzinfo=datetime.timezone.utc)),
    ("2026-11-27T08:40:19.5+00:00", datetime.datetime(2026, 11, 27, 8, 40, 19, 500000, tzinfo=datetime.timezone.utc)),
    ("2026-11-27T08:40:19.123456789+00:00", datetime.datetime(2026, 11, 27, 8, 40, 19, 123456, tzinfo=datetime.timezone.utc)),
    ("2026-11-27T08:40:19.540000Z", datetime.datetime(2026, 11, 27, 8, 40, 19, 540000, tzinfo=datetime.timezone.utc)),
    ("2026-11-27T08:40:19Z", datetime.datetime(2026, 11, 27, 8, 40, 19, tzinfo=datetime.timezone.utc)),
    ("", None),
    (None, None),
])
def test_dt_accepts_any_fraction(iso, expect):
    """Озма отдаёт дробные секунды как есть, в том числе два знака."""
    assert ws._dt(iso) == expect


@pytest.mark.parametrize("kw,ok", [
    ({}, True),
    ({"ends": "2026-10-01T00:00:00Z"}, False),          # уже закончился
    ({"ends": "2070-07-04T22:00:00Z"}, False),          # вечный абонемент/мерч
    ({"nfp": "acting_labs_site"}, False),               # «_» сломает обрезку в Озме
    ({"ends": None}, False),
])
def test_watched(kw, ok):
    assert ws.watched(prod(**kw), NOW) is ok


def test_free_seats_counts_need_pay_as_taken():
    p = prod(enrolled="29")
    assert ws.free_seats(p, [req(1, ws.WL)]) == 1
    assert ws.free_seats(p, [req(1, ws.NEED_PAY)]) == 0


def test_person_fallbacks():
    assert ws.person(req(1, 2)) == "Иванова Мария 1"
    assert ws.person(req(1, 2, who="")) == "79990000000"
    assert ws.person(req(1, 2, who="", phone=None)) == "ivanova"
    assert ws.person(req(7, 2, who="", phone=None, tg=None)) == "заявка 7"


def test_tg_handle():
    assert ws.tg_handle("mashakauls") == "@mashakauls"
    assert ws.tg_handle("@ilsok1") == "@ilsok1"
    assert ws.tg_handle(None) == ""


def test_clone_name_trims_to_product():
    name = ws.clone_name("LAB03-2026H2", "Иванова_Мария")
    assert name == "LAB03-2026H2_ЛО Иванова Мария"
    assert (name + "_")[:(name + "_").index("_")] == "LAB03-2026H2"   # как getProduct в Озме


def test_pick_main_service():
    one = [{"id": 1, "name": "LAB03-2026H2", "active": "Y", "mainService": None}]
    assert ws.pick_main_service(one, "LAB03-2026H2") == 1
    many = [{"id": 1, "name": "LAB03-2026H2", "active": "Y", "mainService": None},
            {"id": 2, "name": "LAB03-2026H2", "active": "Y", "mainService": "Да"},
            {"id": 3, "name": "LAB03-2026H2_внутренняя рассрочка", "active": "Y", "mainService": None}]
    assert ws.pick_main_service(many, "LAB03-2026H2") == 2
    ambiguous = [{"id": 1, "name": "X", "active": "Y", "mainService": None},
                 {"id": 2, "name": "X", "active": "Y", "mainService": None}]
    assert ws.pick_main_service(ambiguous, "X") is None
    assert ws.pick_main_service([], "X") is None


def test_messages_have_tag_and_escape():
    p = prod(name="A <b> & B")
    r = req(1, ws.WL, who="<script>")
    for text in (ws.msg_free(p, [r], 1), ws.msg_link(p, r, 5), ws.msg_link_failed(p, r, "x"),
                 ws.msg_paid(p, r), ws.msg_paid_mismatch(p, r, 5), ws.msg_withdrawn(p, r, "Отмена")):
        assert ws.TAG in text
        assert "<script>" not in text and "A <b> &" not in text


def test_msg_free_lists_queue_in_order_and_public_when_empty():
    p = prod(enrolled="29")
    text = ws.msg_free(p, [req(1, ws.WL), req(2, ws.WL, who="Петров"), req(3, ws.NEED_PAY, who="Сидорова")], 1)
    assert "1. Иванова Мария 1 — @ivanova, 79990000000 (с 01.10)" in text
    assert "2. Петров" in text
    assert "Уже ждут оплату по ссылке: Сидорова" in text
    assert "открытую продажу" in ws.msg_free(p, [], 1)


# ---------- прогон ----------

class World:
    """Фейковые Озма, сайт и Telegram для run()."""

    def __init__(self, monkeypatch, tmp_path, products, reqs):
        self.products, self.reqs, self.sent = products, reqs, []
        self.made, self.killed, self.qty = [], [], {}
        monkeypatch.setattr(ws, "STATE_FILE", str(tmp_path / "state.json"))
        monkeypatch.setattr(ws, "load_data", lambda now: (self.products, self.reqs))
        monkeypatch.setattr(ws, "requests_by_ids", lambda ids: {r["id"]: r for r in self.reqs if r["id"] in ids})
        monkeypatch.setattr(ws, "products_by_ids", lambda ids: {p["id"]: p for p in self.products if p["id"] in ids})
        monkeypatch.setattr(ws, "status_names", lambda: {9: "Отмена", 2: "Waiting List"})

    def make(self, main, name):
        sid = 50000 + len(self.made)
        self.made.append((main, name))
        self.qty[sid] = 1
        return sid

    def run(self, dry=False):
        api = {"find": lambda nfp: 41000, "make": self.make, "qty": lambda sid: self.qty[sid],
               "kill": self.killed.append}
        return ws.run(dry=dry, now=NOW, send=self.sent.append, siteapi=api)

    def set_status(self, rid, status):
        for r in self.reqs:
            if r["id"] == rid:
                r["status"] = status


def test_first_run_is_silent(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod(enrolled="29")], [req(1, ws.WL)])
    assert "первый запуск" in w.run()[0]
    assert w.sent == []


def test_cancellation_after_soldout_alerts_once(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod()], [req(1, ws.WL)])
    w.run()
    w.products[0]["enrolled"] = "29"            # отмена
    w.run()
    assert len(w.sent) == 1 and "Освободилось место" in w.sent[0]
    w.run()                                     # место всё ещё свободно — не повторяем
    assert len(w.sent) == 1


def test_wl_to_need_pay_creates_link_then_paid(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod(enrolled="29")], [req(1, ws.WL)])
    w.run()
    w.set_status(1, ws.NEED_PAY)
    w.run()
    assert w.made == [(41000, "LAB03-2026H2_ЛО Иванова Мария 1")]
    assert "Персональная ссылка" in w.sent[-1] and "payment/50000/" in w.sent[-1]
    w.run()                                     # повторно ссылку не делаем
    assert len(w.made) == 1
    w.set_status(1, 6)
    w.products[0]["enrolled"] = "30"
    w.run()
    assert "оплатил(а)" in w.sent[-1]
    n = len(w.sent)
    w.run()
    assert len(w.sent) == n


def test_need_pay_not_from_wl_is_ignored(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod(enrolled="29")], [req(1, ws.NEED_PAY)])
    w.run()
    w.run()
    assert w.made == [] and w.sent == []


def test_paid_from_other_contact_warns(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod(enrolled="29")], [req(1, ws.WL)])
    w.run()
    w.set_status(1, ws.NEED_PAY)
    w.run()
    w.qty[50000] = 0                            # ссылку выкупили, а заявка осталась 14
    w.run()
    assert "заявка не сдвинулась" in w.sent[-1]


def test_withdrawn_kills_link(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod(enrolled="29")], [req(1, ws.WL)])
    w.run()
    w.set_status(1, ws.NEED_PAY)
    w.run()
    w.set_status(1, 9)
    w.run()
    assert w.killed == [50000]
    assert "отключила" in w.sent[-1] and "«Отмена»" in w.sent[-1]


def test_link_failure_reported_once(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod(enrolled="29")], [req(1, ws.WL)])
    w.run()
    w.set_status(1, ws.NEED_PAY)

    def boom(main, name):
        raise ws.SiteError("сайт лежит")
    w.make = boom
    w.run()
    w.run()
    fails = [t for t in w.sent if "Не смогла" in t]
    assert len(fails) == 1 and "сайт лежит" in fails[0]


def test_empty_queue_says_public(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod()], [])
    w.run()
    w.products[0]["enrolled"] = "29"
    w.run()
    assert "открытую продажу" in w.sent[0]


def test_dry_run_touches_nothing(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod(enrolled="29")], [req(1, ws.WL)])
    w.run()
    w.set_status(1, ws.NEED_PAY)
    log = w.run(dry=True)
    assert w.made == [] and w.sent == []
    assert any("[dry] клон" in line for line in log)
    w.run()                                     # после dry-run настоящий прогон всё ещё делает ссылку
    assert len(w.made) == 1


# ---------- докуда добираем: до даты старта ----------

@pytest.mark.parametrize("kw,late", [
    ({"starts": "2026-10-20T16:30:00Z"}, False),                     # старт ещё впереди
    ({"starts": "2026-10-15T09:00:00Z"}, True),                      # старт ровно сейчас
    ({"starts": "2026-10-13T16:30:00Z"}, True),                      # старт прошёл
    ({"starts": "2026-10-13T16:30:00Z", "started": "0"}, True),      # первое занятие сдвинули — всё равно поздно
    ({"starts": "2026-10-20T16:30:00Z", "started": "1"}, True),      # дата старта кривая, занятие уже прошло
    ({"starts": None}, False),                                       # даты нет и занятий нет — не отсекаем
    ({"starts": None, "started": "2"}, True),
])
def test_too_late(kw, late):
    assert ws.too_late(prod(**kw), NOW) is late


def test_no_free_seat_alert_after_product_start(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod(starts="2026-10-13T16:30:00Z", started="2")],
              [req(1, ws.WL)])
    w.run()
    w.products[0]["enrolled"] = "29"            # отмена после старта
    w.run()
    assert w.sent == []


def test_free_seat_alert_before_product_start(monkeypatch, tmp_path):
    w = World(monkeypatch, tmp_path, [prod(starts="2026-10-20T16:30:00Z", started="0")],
              [req(1, ws.WL)])
    w.run()
    w.products[0]["enrolled"] = "29"            # отмена до старта — сигнал нужен
    w.run()
    assert len(w.sent) == 1 and "Освободилось место" in w.sent[0]

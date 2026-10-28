import datetime
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lead_replies as lr  # noqa: E402

CREATED = "2026-10-26T13:00:00Z"
T0 = datetime.datetime(2026, 10, 26, 13, 0, tzinfo=datetime.timezone.utc)


def msg(minute, out):
    return {"date": (T0 + datetime.timedelta(minutes=minute)).isoformat(), "is_outgoing": out}


def lead(rid=1, **kw):
    r = {"id": rid, "contact": {"id": 9}, "created": CREATED, "got_reply": None, "channel": None,
         "tg_id": None, "tg": "zlatiik", "phone": "89267100698"}
    r.update(kw)
    return r


class Pure(unittest.TestCase):
    def test_peers(self):
        self.assertEqual(lr.peers(lead()), ["@zlatiik", "+79267100698"])
        self.assertEqual(lr.peers(lead(tg=None, phone=None, tg_id=123)), ["123"])
        self.assertEqual(lr.peers(lead(tg="+79267100698", phone="79267100698")), ["+79267100698"])

    def test_verdict(self):
        self.assertEqual(lr.verdict([msg(40, True), msg(45, False)], T0), (True, True))
        self.assertEqual(lr.verdict([msg(40, True)], T0), (True, False))
        self.assertEqual(lr.verdict([msg(-60, True), msg(-50, False)], T0), (False, None))  # до заявки не в счёт
        self.assertEqual(lr.verdict([msg(5, False), msg(30, True)], T0), (True, True))      # человек написал первым
        self.assertEqual(lr.verdict([msg(5, False)], T0), (False, None))                    # мы не отвечали

    def test_changes_respect_manual(self):
        self.assertEqual(lr.changes(lead(), True, True, None),
                         {"lead_got_reply": True, "lead_contact_channel": "Telegram"})
        # админ руками поставил «нет» — не трогаем
        self.assertEqual(lr.changes(lead(got_reply=False, channel="Звонок"), True, True, None), {})
        # своё прошлое «нет» меняем на «да»
        self.assertEqual(lr.changes(lead(got_reply=False, channel="Telegram"), True, True, False),
                         {"lead_got_reply": True})
        self.assertEqual(lr.changes(lead(), False, None, None), {})


class Runner(unittest.TestCase):
    def setUp(self):
        lr.STATE_FILE = os.path.join(tempfile.mkdtemp(), "replies_state.json")
        self.written = []

    def write(self, rows):
        self.written.extend(rows)

    def test_flow(self):
        convo = {"@zlatiik": [msg(40, True)], "@other": None}
        fetch = lambda p: convo.get(p)  # noqa: E731
        lr.run(leads=[lead(1), lead(2, tg="other", phone=None)], fetch=fetch, write=self.write)
        self.assertEqual(self.written, [(1, {"lead_got_reply": False, "lead_contact_channel": "Telegram"})])
        # на следующий вечер человек ответил — своё «нет» меняем на «да»
        convo["@zlatiik"] = [msg(40, True), msg(600, False)]
        self.written = []
        lr.run(leads=[lead(1, got_reply=False, channel="Telegram")], fetch=fetch, write=self.write)
        self.assertEqual(self.written, [(1, {"lead_got_reply": True})])

    def test_telegram_error_tries_next_peer(self):
        def fetch(p):
            if p == "@zlatiik":
                raise RuntimeError("flood wait")
            return [msg(10, True), msg(12, False)]
        log = lr.run(leads=[lead(1)], fetch=fetch, write=self.write)
        self.assertEqual(self.written[0][1]["lead_got_reply"], True)
        self.assertTrue(any("flood wait" in x for x in log))

    def test_dry_run_writes_nothing(self):
        lr.run(dry=True, leads=[lead(1)], fetch=lambda p: [msg(1, True)], write=self.write)
        self.assertEqual(self.written, [])


if __name__ == "__main__":
    unittest.main()

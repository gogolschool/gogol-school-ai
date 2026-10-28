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
    return {"date": (T0 + datetime.timedelta(minutes=minute)).isoformat(), "is_outgoing": out,
            "text": "сообщение %d" % minute}


def lead(rid=1, **kw):
    r = {"id": rid, "contact": {"id": 9}, "created": CREATED, "got_reply": None, "channel": None,
         "tg_id": None, "tg": "zlatiik", "phone": "89267100698"}
    r.update(kw)
    return r


class Pure(unittest.TestCase):
    def test_transcript_only_after_lead(self):
        msgs = [dict(msg(-5, True), text="старое"), dict(msg(20, False), text="вопрос"),
                dict(msg(10, True), text="привет"), dict(msg(30, False), text="", has_media=True)]
        self.assertEqual(lr.transcript(msgs, T0),
                         "26.10 16:10 Школа: привет\n26.10 16:20 Клиент: вопрос\n26.10 16:30 Клиент: [вложение]")

    def test_summary_respects_manual(self):
        s = {"questions": "новые вопросы", "outcome": "новый итог"}
        self.assertEqual(lr.summary_changes(lead(), s, {}),
                         {"lead_questions": "новые вопросы", "lead_outcome": "новый итог"})
        # админ написал своё — не трогаем; своё прошлое — обновляем
        self.assertEqual(lr.summary_changes(lead(questions="руками", outcome="старый агент"), s,
                                            {"q": "было агентом", "o": "старый агент"}),
                         {"lead_outcome": "новый итог"})

    def test_old_state_format(self):
        self.assertEqual(lr.mine_of({"5": True}, "5"), {"reply": True})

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
        self.calls = []

    def summ(self, lead, text):
        self.calls.append(text)
        return {"questions": "Q%d" % len(self.calls), "outcome": "O%d" % len(self.calls)}

    def write(self, rows):
        self.written.extend(rows)

    def test_flow(self):
        convo = {"@zlatiik": [msg(40, True)], "@other": None}
        fetch = lambda p: convo.get(p)  # noqa: E731
        lr.run(leads=[lead(1), lead(2, tg="other", phone=None)], fetch=fetch, write=self.write, summarizer=self.summ)
        self.assertEqual(self.written, [(1, {"lead_got_reply": False, "lead_contact_channel": "Telegram",
                                             "lead_questions": "Q1", "lead_outcome": "O1"})])
        # на следующий вечер человек ответил — своё «нет» меняем на «да»
        convo["@zlatiik"] = [msg(40, True), msg(600, False)]
        self.written = []
        lr.run(leads=[lead(1, got_reply=False, channel="Telegram", questions="Q1", outcome="O1")],
               fetch=fetch, write=self.write, summarizer=self.summ)
        self.assertEqual(self.written, [(1, {"lead_got_reply": True, "lead_questions": "Q2", "lead_outcome": "O2"})])

    def test_telegram_error_tries_next_peer(self):
        def fetch(p):
            if p == "@zlatiik":
                raise RuntimeError("flood wait")
            return [msg(10, True), msg(12, False)]
        log = lr.run(leads=[lead(1)], fetch=fetch, write=self.write, summarizer=self.summ)
        self.assertEqual(self.written[0][1]["lead_got_reply"], True)
        self.assertTrue(any("flood wait" in x for x in log))

    def test_dry_run_writes_nothing(self):
        lr.run(dry=True, leads=[lead(1)], fetch=lambda p: [msg(1, True)], write=self.write, summarizer=self.summ)
        self.assertEqual(self.written, [])



class Summaries(unittest.TestCase):
    def setUp(self):
        lr.STATE_FILE = os.path.join(tempfile.mkdtemp(), "replies_state.json")
        self.written, self.calls = [], []

    def summ(self, lead, text):
        self.calls.append(text)
        return {"questions": "Q%d" % len(self.calls), "outcome": "O%d" % len(self.calls)}

    def go(self, l, msgs):
        lr.run(leads=[l], fetch=lambda p: msgs, write=self.written.extend, summarizer=self.summ)

    def test_no_recall_if_dialog_same(self):
        msgs = [dict(msg(10, True), text="привет"), dict(msg(20, False), text="вопрос")]
        self.go(lead(), msgs)
        self.go(lead(got_reply=True, channel="Telegram", questions="Q1", outcome="O1"), msgs)
        self.assertEqual(len(self.calls), 1)

    def test_manual_edit_stops_agent(self):
        msgs = [dict(msg(10, True), text="привет")]
        self.go(lead(), msgs)
        msgs = msgs + [dict(msg(20, False), text="новое")]
        self.go(lead(got_reply=False, channel="Telegram", questions="правка админа", outcome="правка админа"), msgs)
        self.assertEqual(len(self.calls), 1)          # оба поля поправлены руками — модель не зовём

    def test_llm_failure_keeps_reply_check(self):
        def boom(lead, text):
            raise RuntimeError("401")
        log = lr.run(leads=[lead()], fetch=lambda p: [dict(msg(10, True), text="x"), dict(msg(12, False), text="y")],
                     write=self.written.extend, summarizer=boom)
        self.assertEqual(self.written, [(1, {"lead_got_reply": True, "lead_contact_channel": "Telegram"})])
        self.assertTrue(any("пересказ не вышел" in x for x in log))


if __name__ == "__main__":
    unittest.main()

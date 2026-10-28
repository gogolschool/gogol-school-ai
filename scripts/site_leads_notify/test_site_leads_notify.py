import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import site_leads_notify as s  # noqa: E402

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 10, 26, 12, 0, tzinfo=UTC)          # 15:00 МСК
SHIFT = [{"admin": {"id": 21396, "pun": "Валя"}, "cin": "2026-10-26T09:00:00Z", "cout": None, "tg": "@schvrzr"}]


def lead(rid, contact, created="2026-10-26T11:50:00Z", product="LABS-2027H1 (Весенние лаборатории 2027)",
         status="Waiting List", **kw):
    r = {"id": rid, "contact": {"id": contact, "pun": "Иванова Анна"}, "who": "Иванова Анна",
         "product": {"id": 1, "pun": product}, "status": {"id": 2, "pun": status}, "created": created,
         "method": None, "city": None, "comment": None, "stage": "Теплый", "channel": None,
         "tg": "ann_zhuu", "phone": "79150000000", "email": "a@b.ru"}
    r.update(kw)
    return r


def at(minutes):
    return NOW + datetime.timedelta(minutes=minutes)


class Pure(unittest.TestCase):
    def test_dt_short_fraction(self):
        # Озма отдаёт доли секунды без хвостовых нулей; Python 3.10 их не парсит
        want = datetime.datetime(2026, 10, 27, 14, 54, 56, 910000, tzinfo=datetime.timezone.utc)
        self.assertEqual(s._dt("2026-10-27T14:54:56.91+00:00"), want)
        self.assertEqual(s._dt("2026-10-27T14:54:56.9Z"), want.replace(microsecond=900000))
        self.assertEqual(s._dt("2026-10-27T14:54:56Z"), want.replace(microsecond=0))

    def test_tg_handle(self):
        self.assertEqual(s.tg_handle("ann"), "@ann")
        self.assertEqual(s.tg_handle("https://t.me/ann"), "@ann")
        self.assertEqual(s.tg_handle("+7915"), "+7915")
        self.assertEqual(s.tg_handle(None), "")

    def test_text(self):
        t = s.msg_text([lead(5, 9, comment="<b>?</b>", method="Telegram", city="Москва")])
        self.assertIn("request_form?id=5", t)
        self.assertIn("student_form?id=9", t)
        self.assertIn("&lt;b&gt;", t)
        self.assertIn("26.10 14:50", t)  # МСК
        self.assertIn("«Комментарий»", t)

    def test_work_minutes_only_on_shift(self):
        # заявка в 03:00 МСК, смена с 12:00 МСК → к 12:30 набежало 30 минут
        sh = [{"admin": 1, "cin": "2026-10-26T09:00:00Z", "cout": None}]
        self.assertEqual(s.work_minutes(sh, datetime.datetime(2026, 10, 26, 0, 0, tzinfo=UTC),
                                        datetime.datetime(2026, 10, 26, 9, 30, tzinfo=UTC)), 30)
        # после ухода со смены время не идёт
        sh = [{"admin": 1, "cin": "2026-10-26T09:00:00Z", "cout": "2026-10-26T18:00:00Z"}]
        self.assertEqual(s.work_minutes(sh, datetime.datetime(2026, 10, 26, 17, 50, tzinfo=UTC),
                                        datetime.datetime(2026, 10, 26, 20, 0, tzinfo=UTC)), 10)

    def test_work_minutes_fallback_day_without_shifts(self):
        # 27.10 смен не отмечено → 12:00–23:00 МСК
        self.assertEqual(s.work_minutes([], datetime.datetime(2026, 10, 27, 6, 0, tzinfo=UTC),
                                        datetime.datetime(2026, 10, 27, 9, 40, tzinfo=UTC)), 40)

    def test_on_shift_tags(self):
        self.assertEqual(s.on_shift_tags(SHIFT, NOW), ["@schvrzr"])
        nastya = [{"admin": {"id": 26979}, "cin": "2026-10-26T09:00:00Z", "cout": None, "tg": None}]
        self.assertEqual(s.on_shift_tags(nastya, NOW), ["@nastiiakotova"])
        self.assertEqual(s.on_shift_tags([], NOW), [s.DEFAULT_TAG])

    def test_one_message_per_person(self):
        acts, st, _ = s.plan([lead(1, 9), lead(2, 9, product="PI04"), lead(3, 7)], {}, NOW, SHIFT)
        self.assertEqual([a[0] for a in acts], ["send", "send"])
        self.assertEqual(st["msgs"]["9"]["req_ids"], ["1", "2"])

    def test_seen_not_resent(self):
        acts, _, _ = s.plan([lead(1, 9)], {"seen": {"1": "2026-10-26T11:50:00Z"}}, NOW, SHIFT)
        self.assertEqual(acts, [])


class Runner(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        s.STATE_FILE = os.path.join(self.d, "state.json")
        s.PROCESSED_FILE = os.path.join(self.d, "processed.jsonl")
        self.sent, self.edited = [], []
        s.run(now=at(-30), leads=[], shifts=SHIFT, send=self.send, edit=self.edit)  # первый запуск

    def send(self, text, reply_to=None):
        self.sent.append((text, reply_to))
        return 100 + len(self.sent)

    def edit(self, mid, text):
        self.edited.append((mid, text))

    def go(self, minutes, leads):
        return s.run(now=at(minutes), leads=leads, shifts=SHIFT, send=self.send, edit=self.edit)

    def test_first_run_silent(self):
        self.assertEqual(self.sent, [])

    def test_merge_followup_by_edit(self):
        self.go(0, [lead(2, 8, created="2026-10-26T12:00:00Z")])
        self.go(10, [lead(2, 8, created="2026-10-26T12:00:00Z"), lead(3, 8, product="PI04", created="2026-10-26T12:08:00Z")])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.edited[-1][0], 101)
        self.assertIn("PI04", self.edited[-1][1])

    def test_reminder_after_40_then_done(self):
        L = lead(2, 8, created="2026-10-26T12:00:00Z")
        self.go(0, [L])
        self.go(38, [L])
        self.assertEqual(len(self.sent), 1)                       # рано
        self.go(40, [L])
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[1][1], 101)                    # ответом на своё сообщение
        self.assertIn("@schvrzr", self.sent[1][0])
        self.assertIn("⏰", self.edited[-1][1])
        self.go(60, [L])
        self.assertEqual(len(self.sent), 2)                       # только одно напоминание
        log = self.go(62, [dict(L, comment="Валя: написала в TG")])
        self.assertIn("✅ за 62 мин", self.edited[-1][1])
        self.assertIn("обработана заявка 2 за 62", log[-1])
        rows = [json.loads(x) for x in open(s.PROCESSED_FILE)]
        self.assertEqual((rows[0]["id"], rows[0]["work_min"], rows[0]["reminded"]), (2, 62, True))
        n = len(self.edited)
        self.go(64, [dict(L, comment="Валя: написала в TG")])
        self.assertEqual(len(self.edited), n)                     # текст не менялся — не трогаем

    def test_done_before_deadline_no_reminder(self):
        L = lead(2, 8, created="2026-10-26T12:00:00Z")
        self.go(0, [L])
        self.go(12, [dict(L, comment="Настя")])
        self.go(50, [dict(L, comment="Настя")])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("✅ за 12 мин", self.edited[-1][1])

    def test_comment_present_at_first_sight_is_not_done(self):
        L = lead(2, 8, created="2026-10-26T12:00:00Z", comment="с сайта: хочу узнать цену")
        self.go(0, [L])
        self.go(20, [L])
        self.assertFalse(os.path.exists(s.PROCESSED_FILE))
        self.go(40, [L])
        self.assertEqual(len(self.sent), 2)                       # напоминание всё равно
        self.go(41, [dict(L, comment="с сайта: хочу узнать цену\nНастя: позвонила")])
        self.assertTrue(os.path.exists(s.PROCESSED_FILE))

    def test_edit_failure_resends(self):
        self.go(0, [lead(2, 8)])

        def bad(mid, text):
            raise RuntimeError("message to edit not found")
        s.run(now=at(5), leads=[lead(2, 8), lead(3, 8)], shifts=SHIFT, send=self.send, edit=bad)
        self.assertEqual(len(self.sent), 2)

    def test_existing_leads_never_notified_or_reminded(self):
        # заявки, которые уже были в системе к запуску, — ни уведомления, ни напоминания
        d = tempfile.mkdtemp()
        s.STATE_FILE = os.path.join(d, "state.json")
        old = [lead(1, 9, created="2026-10-20T10:00:00Z"), lead(2, 8, created="2026-10-26T11:59:00Z")]
        s.run(now=NOW, leads=old, shifts=SHIFT, send=self.send, edit=self.edit)
        for minutes in (40, 120, 600, 3000):
            s.run(now=at(minutes), leads=old, shifts=SHIFT, send=self.send, edit=self.edit)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.edited, [])

    def test_reminder_once_even_across_many_runs(self):
        L = lead(2, 8, created="2026-10-26T12:00:00Z")
        self.go(0, [L])
        for minutes in range(40, 600, 2):
            self.go(minutes, [L])
        self.assertEqual(sum(1 for t, r in self.sent if r is not None), 1)

    def test_failed_reminder_not_retried(self):
        L = lead(2, 8, created="2026-10-26T12:00:00Z")
        self.go(0, [L])

        def boom(text, reply_to=None):
            if reply_to:
                raise RuntimeError("telegram down")
            return self.send(text, reply_to)
        s.run(now=at(40), leads=[L], shifts=SHIFT, send=boom, edit=self.edit)
        self.go(42, [L])
        self.go(100, [L])
        self.assertEqual(sum(1 for t, r in self.sent if r is not None), 0)

    def test_crash_after_reminder_does_not_duplicate(self):
        L = lead(2, 8, created="2026-10-26T12:00:00Z")
        self.go(0, [L])

        def crash_edit(mid, text):
            raise KeyboardInterrupt   # падение процесса уже после напоминания
        with self.assertRaises(KeyboardInterrupt):
            s.run(now=at(40), leads=[L], shifts=SHIFT, send=self.send, edit=crash_edit)
        self.go(42, [L])
        self.assertEqual(sum(1 for t, r in self.sent if r is not None), 1)

    def test_failed_notification_retried(self):
        def down(text, reply_to=None):
            raise RuntimeError("telegram down")
        s.run(now=at(0), leads=[lead(2, 8)], shifts=SHIFT, send=down, edit=self.edit)
        self.go(2, [lead(2, 8)])
        self.assertEqual(len(self.sent), 1)

    def test_report(self):
        rows = [{"created": "2026-10-26T12:00:00Z", "work_min": m, "reminded": m >= 40} for m in (10, 30, 90)]
        out = s.report(rows)
        self.assertIn("Обработано заявок: 3", out)
        self.assertIn("медиана: 30", out)
        self.assertIn("Быстрее 40 мин: 2 (67%)", out)


if __name__ == "__main__":
    unittest.main()

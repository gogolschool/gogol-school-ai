"""Тесты правил отбивки о подписании УПД. Данные — с живых документов СБИС 03.12.2026."""
import datetime

import rules


def att(kind, rev=None, incoming=True, who="АНТОНОВ НИКОЛАЙ ВЛАДИМИРОВИЧ", org='ООО "КАМПЕЙНЕР"', link=None):
    a = {"Тип": kind, "Редакция": {"ДатаВремя": rev} if rev else {}}
    if incoming is not None:
        a["Подпись"] = [{"Направление": "Входящая" if incoming else "Исходящая",
                         "Сертификат": {"ФИО": who, "Название": org}}]
    if link:
        a["Файл"] = {"Ссылка": link, "Имя": "ON_NSCHFDOPPR_x.xml"}
    return a


# ---------- подпись ----------

def test_подпись_берётся_из_титула_покупателя():
    doc = {"Состояние": {"Название": "Доставлен"},
           "Вложение": [att("УпдСчфДоп", "12.10.2026 15.48.11", incoming=False),
                        att("УпдСчфДопПокуп", "15.10.2026 12.26.20")]}
    sig = rules.signature(doc)
    assert sig["at"] == datetime.datetime(2026, 10, 15, 12, 26, 20)
    assert sig["who"] == "АНТОНОВ НИКОЛАЙ ВЛАДИМИРОВИЧ"


def test_состояние_успешно_без_титула_покупателя_подписью_не_считается():
    """У УЦ «Бюджет» и Айриэлтора состояния «успешно»/«с проблемами» живут своей жизнью."""
    doc = {"Состояние": {"Название": "Выполнение завершено успешно"},
           "Вложение": [att("УпдСчфДоп", "12.10.2026 15.48.11", incoming=False)]}
    assert rules.signature(doc) is None


def test_доставлен_с_титулом_покупателя_это_подпись():
    doc = {"Состояние": {"Название": "Доставлен"},
           "Вложение": [att("УпдДопПокуп", "08.10.2026 08.58.43")]}
    assert rules.signature(doc)["at"].date() == datetime.date(2026, 10, 8)


def test_редакция_читается_и_списком_и_объектом():
    """У документа «Редакция» — список редакций, у вложения — объект."""
    assert rules.rev_dt({"Редакция": {"ДатаВремя": "15.10.2026 12.26.20"}}).day == 15
    assert rules.rev_dt({"Редакция": [{"Актуален": "Нет", "ДатаВремя": "01.10.2026 10.00.00"},
                                      {"Актуален": "Да", "ДатаВремя": "02.12.2026 16.26.40"}]}).month == 12
    assert rules.rev_dt({}) is None


def test_аннулирование_видно_по_состоянию():
    assert rules.is_annulled({"Состояние": {"Название": "Аннулирован по соглашению"}})
    assert rules.annul_pending({"Состояние": {"Название": "Ожидает аннулирования"}})
    assert not rules.is_annulled({"Состояние": {"Название": "Доставлен"}})
    assert rules.annulment({"Состояние": {"Название": "Доставлен"}}) is None


def test_аннулирование_видно_при_состоянии_успешно():
    """УПД 5/10/0001 УЦ «Бюджет»: подписан 08.10, 12.10 мы запросили аннулирование —
    а состояние осталось «Выполнение завершено успешно». Именно на этом проверка
    03.12.2026 закрыла задачу, которую закрывать было нельзя."""
    doc = {"Состояние": "Выполнение завершено успешно",
           "Вложение": [att("УпдДопПокуп", "08.10.2026 08.58.43"),
                        {"Тип": "АннулПредлож", "Название": "Соглашение об аннулировании электронного документа"}],
           "Событие": [{"ДатаВремя": "08.10.2026 08.58.32", "Название": "Уведомление о приеме"},
                       {"ДатаВремя": "12.10.2026 15.44.26", "Название": "Запрос на аннулирование",
                        "Комментарий": "неверно указан НДС"},
                       {"ДатаВремя": "12.10.2026 15.44.27",
                        "Название": "Отправка соглашения об аннулировании", "Комментарий": "неверно указан НДС"}]}
    a = rules.annulment(doc)
    assert a and not a["accepted"]
    assert a["at"] == datetime.datetime(2026, 10, 12, 15, 44, 27)
    assert a["why"] == "неверно указан НДС"
    assert rules.is_annulled(doc) and rules.annul_pending(doc)
    # подпись покупателя на документе есть, но закрывать по ней нельзя
    assert rules.signature(doc)["at"].date() == datetime.date(2026, 10, 8)


def test_аннулирование_только_по_вложению_без_событий():
    doc = {"Состояние": "Доставлен", "Вложение": [{"Тип": "АннулПредлож"}]}
    a = rules.annulment(doc)
    assert a and a["at"] is None and a["why"] == "" and not a["accepted"]


def test_отбивка_про_аннулирование_называет_причину_и_снятую_ссылку():
    text = rules.format_annulled({"number": "5/10/0001"}, {"company": "УЦ «Бюджет»"}, None,
                                 {"at": datetime.datetime(2026, 10, 12, 15, 44, 27),
                                  "why": "неверно указан НДС", "accepted": False})
    assert "аннулируется" in text and "12.10.2026" in text and "неверно указан НДС" in text
    assert "Озмы убрала" in text


def test_титул_продавца_берём_последней_редакции():
    doc = {"Вложение": [att("УпдДоп", "05.10.2026 17.27.05", link="a"),
                        att("УпдСчфДоп", "12.10.2026 15.48.11", link="b")]}
    assert (rules.seller_title(doc)["Файл"]["Ссылка"]) == "b"


# ---------- основание ----------

def test_основание_со_словом_счёт_оферта():
    xml = '<ОснПер РеквДатаДок="10.09.2026" РеквНаимДок="Счет-оферта No INACHE03-3 от 10.09.2026" ' \
          'РеквНомерДок="Счет-оферта No INACHE03-3"/>'
    assert rules.basis_number(xml) == "INACHE03-3"


def test_основание_без_слова_счёт_оферта():
    """УПД № 16/09/0001 УЦ «Бюджет»: в номере только «No OU05-202609-1»."""
    assert rules.basis_number('<ОснПер РеквНомерДок="No OU05-202609-1"/>') == "OU05-202609-1"


def test_основание_не_счёт_оферта_чистится_от_слов():
    """Договорное основание в сообщение попадает как «26/11/16-1», а не «Счет № 26/11/16-1»."""
    assert rules.basis_number('<ОснПер РеквНомерДок="Счет-оферта No 26/11/16-1"/>') == "26/11/16-1"
    assert rules.basis_number('<ОснПер РеквНомерДок="Договор № 26/09/16-1"/>') == "26/09/16-1"
    assert rules.basis_number('<ОснПер РеквНомерДок="б/н"/>') == "б/н"


def test_основания_нет():
    assert rules.basis_number("<Документ/>") == ""
    assert rules.basis_number("") == ""


# ---------- связка ----------

BUDGET = [
    {"id": 37, "product": "OU01-202609 Открытый урок", "doc_number": "1", "inn": "7701167339", "amount": 3800.0},
    {"id": 38, "product": "OU05-202609 Открытый урок", "doc_number": "1", "inn": "7701167339", "amount": 1500.0},
    {"id": 41, "product": "OU01-202610 Открытый урок", "doc_number": "1", "inn": "7701167339", "amount": 1500.0},
]


def test_связка_по_основанию_различает_одинаковые_суммы():
    """Шесть УПД по 1500 ₽ с одним ИНН — развести их может только основание."""
    inv, how, _ = rules.match_invoice(
        {"basis": "OU01-202610-1", "inn": "7701167339", "amount": 1500.0}, BUDGET)
    assert (inv["id"], how) == (41, "основание")


def test_ключ_не_совпадает_как_префикс():
    invoices = [{"id": 1, "product": "OU01-202610 x", "doc_number": "1"},
                {"id": 2, "product": "OU01-202610 x", "doc_number": "11"}]
    inv, _, _ = rules.match_invoice({"basis": "Счет-оферта No OU01-202610-11"}, invoices)
    assert inv["id"] == 2


def test_нет_основания_но_инн_и_сумма_уникальны():
    inv, how, _ = rules.match_invoice(
        {"basis": "", "inn": "7708001614", "amount": 250000.0},
        [{"id": 36, "product": "INACHE03 x", "doc_number": "2", "inn": "7708001614", "amount": 250000.0}])
    assert (inv["id"], how) == (36, "ИНН и сумма")


def test_инн_и_сумма_неоднозначны_не_угадываем():
    inv, _, why = rules.match_invoice({"basis": "", "inn": "7701167339", "amount": 1500.0}, BUDGET)
    assert inv is None and "не выбрать" in why


def test_пустой_инн_в_озме_не_ломает_связку():
    """У Авито Тех ИНН в offer_invoices пуст — связка по ИНН обязана просто не найтись."""
    inv, _, why = rules.match_invoice(
        {"basis": "", "inn": "9710089440", "amount": 49000.0},
        [{"id": 42, "product": "LCOURSE02 x", "doc_number": "1", "inn": None, "amount": 49000.0}])
    assert inv is None and why


def test_b2b_документ_не_находится_и_это_говорится_словами():
    """Тбанк на 510 000 — корпоративный тренинг, счёта-оферты у него нет."""
    inv, _, why = rules.match_invoice(
        {"basis": "26/11/16-1", "inn": "7710140679", "amount": 510000.0}, BUDGET)
    assert inv is None and "нет" in why


# ---------- галочки ----------

CHECKLIST = [
    {"id": "b1", "text": "Списаться с контактным лицом и получить карточку организации", "checked": True},
    {"id": "b2", "text": "Получить оригиналы или подписаться в ЭДО (если необходимо)", "checked": False},
    {"id": "b3", "text": "Получить оплату", "checked": True},
    {"id": "b4", "text": "Сделать акт/УПД", "checked": True},
    {"id": "b5", "text": "Подписать акт/УПД с контрагентом", "checked": False},
    {"id": "b6", "text": "Выгрузить все сканы документов/или доки из ЭДО на яндекс диск", "checked": False},
]


def test_пункт_про_эдо_не_путается_с_подписанием_упд():
    assert rules.classify_todo("Получить оригиналы или подписаться в ЭДО") == rules.TODO_EDO
    assert rules.classify_todo("Подписать акт/УПД с контрагентом") == rules.TODO_SIGN
    assert rules.classify_todo("Выгрузить доки из ЭДО на яндекс диск") == rules.TODO_UPLOAD
    assert rules.classify_todo("Сделать акт/УПД") == rules.TODO_PRE


def test_шаги_до_упд_подписанный_упд_доказывает():
    """Живой чек-лист Кампейнера: без согласованной оферты и сделанного УПД подписывать нечего."""
    assert rules.classify_todo("Сделать акт/УПД") == rules.TODO_PRE
    assert rules.classify_todo("Согласовать с контрагентом счет-оферту (или Договор и счет)") == rules.TODO_PRE
    assert rules.classify_todo("Сделать счет при необходимости (если Договор, а не счет-оферта)") == rules.TODO_PRE
    assert rules.classify_todo("Получить оплату") == rules.TODO_OTHER
    assert rules.classify_todo("Поставить в еж. отчете дату получения платежа и сумму") == rules.TODO_OTHER


def test_незакрытая_оплата_закрыть_не_даёт():
    plan = rules.plan_todos([dict(t, checked=False) for t in CHECKLIST])
    assert plan["close"] is False
    assert "Получить оплату" in plan["left"]       # оплату проверяет человек, не мы


def test_отмечаем_подписание_выгрузку_и_шаги_до_упд():
    plan = rules.plan_todos(CHECKLIST)
    assert plan["check"] == ["b5", "b6"]        # b4 «Сделать акт/УПД» уже отмечена


def test_незакрытый_пункт_про_эдо_закрытию_не_мешает():
    """Решение Бэллы 03.12.2026: иначе задача не закроется никогда."""
    assert rules.plan_todos(CHECKLIST)["close"] is True


def test_любой_другой_незакрытый_пункт_останавливает_закрытие():
    plan = rules.plan_todos(CHECKLIST + [{"id": "b7", "text": "Отправить справку", "checked": False}])
    assert plan["close"] is False and plan["left"] == ["Отправить справку"]


def test_галочки_нет_в_задаче_говорим_а_не_выдумываем():
    plan = rules.plan_todos([{"id": "x", "text": "Получить оплату", "checked": True}])
    assert plan["missing"] == [rules.TODO_SIGN, rules.TODO_UPLOAD] and plan["check"] == []


def test_уже_отмеченные_галочки_повторно_не_трогаем():
    done = [dict(t, checked=True) for t in CHECKLIST]
    assert rules.plan_todos(done)["check"] == []


# ---------- Диск ----------

def test_имя_файла_как_кладут_руками():
    """Образец из папки Фокус Групп: «Счет-фактура и УПД 08.11.26 № 8-11-0002 = 250 000.00
    в т.ч. НДС 11 904.76 (Сивале, подписан).pdf»."""
    pdf, zipname = rules.disk_names(
        {"number": "8/11/0002", "date": "08.11.2026", "amount": 250000.0, "kind": "Счет-фактура и УПД"},
        {"product": "INACHE04 (Иначе)", "vat_amount": 11904.76, "student": "Сивале Мария"})
    assert pdf == "Счет-фактура и УПД 08.11.26 № 8-11-0002 = 250 000.00 в т.ч. НДС 11 904.76 (Сивале, подписан).pdf"
    assert zipname.endswith(" архив ЭДО.zip")


def test_имя_файла_без_ндс_и_без_слэшей():
    """Образец из папки Кампейнер: «УПД 22.09.26 № 22-09-0003 = 30 000.00 без НДС.pdf»."""
    pdf, _ = rules.disk_names({"number": "22/09/0003", "date": "22.09.2026", "amount": 30000.0, "kind": "УПД"},
                              {"student": "Антонов Николай Владимирович", "vat_amount": 0})
    assert pdf == "УПД 22.09.26 № 22-09-0003 = 30 000.00 без НДС (Антонов, подписан).pdf"
    assert "/" not in pdf


def test_вид_титула_по_вложениям():
    assert rules.title_kind({"Вложение": [{"Тип": "УпдСчфДоп"}]}) == "Счет-фактура и УПД"
    assert rules.title_kind({"Вложение": [{"Тип": "УпдДоп"}, {"Тип": "ИзвПолуч"}]}) == "УПД"
    assert rules.title_kind({}) == "УПД"


def test_похоже_на_счёт_оферту():
    assert rules.looks_like_offer("OU01-202610-1")
    assert rules.looks_like_offer("INACHE03-3")
    assert not rules.looks_like_offer("26/11/16-1")
    assert not rules.looks_like_offer("")


def test_инн_знакомый():
    assert rules.inn_known("7701167339", BUDGET)
    assert not rules.inn_known("7710140679", BUDGET)
    assert not rules.inn_known("", BUDGET)


def test_ссылка_на_диск_как_в_озме():
    url = rules.disk_client_url("disk:/Договоры с компаниями (Реализация)/Кампейнер")
    assert url.startswith("https://disk.360.yandex.ru/client/disk/")
    assert "%D0%9A%D0%B0%D0%BC%D0%BF%D0%B5%D0%B9%D0%BD%D0%B5%D1%80" in url


# ---------- сообщения ----------

SIG = {"at": datetime.datetime(2026, 10, 15, 12, 26, 20), "who": "АНТОНОВ НИКОЛАЙ ВЛАДИМИРОВИЧ", "org": ""}
UPD = {"number": "22/09/0003", "date": "22.09.2026", "amount": 30000.0, "basis": "INACHE03-3",
       "company": "Кампейнер"}
INV = {"id": 44, "company": "Кампейнер", "student": "Антонов Николай Владимирович"}
TASK = {"url": "https://app.notion.com/p/1", "title": "INACHE03/Кампейнер/Антонов"}
DISK = {"folder": "Договоры с компаниями (Реализация)/Кампейнер",
        "url": "https://disk.360.yandex.ru/client/disk/x", "files": ["УПД (PDF)", "архив ЭДО"]}


def test_отбивка_про_закрытую_задачу():
    text = rules.format_signed(UPD, INV, SIG, TASK, rules.plan_todos(CHECKLIST), DISK)
    assert "✅ Кампейнер подписал УПД" in text
    assert "УПД № 22/09/0003 от 22.09.2026 на 30 000 ₽" in text
    assert "Подписан 15.10.2026 в 12:26, Антонов Николай Владимирович" in text
    assert "задача закрыта, статус «Готово»" in text
    assert '<a href="https://app.notion.com/p/1">' in text


def test_номер_договора_счётом_офертой_не_называем():
    text = rules.format_signed(dict(UPD, basis="26/10/30-1"), INV, SIG, TASK,
                               rules.plan_todos(CHECKLIST), DISK)
    assert "· основание 26/10/30-1" in text and "счёт-оферта" not in text


def test_отбивка_когда_закрыть_нельзя():
    plan = rules.plan_todos(CHECKLIST + [{"id": "b7", "text": "Отправить справку", "checked": False}])
    text = rules.format_signed(UPD, INV, SIG, TASK, plan, DISK)
    assert "Осталось в задаче: Отправить справку" in text
    assert "Готово" not in text


def test_отбивка_без_папки_на_диске():
    text = rules.format_signed(UPD, INV, SIG, TASK, rules.plan_todos(CHECKLIST), None)
    assert "папка у документа в Озме не заполнена" in text
    assert "статус «Готово»" not in text


def test_отбивка_про_доливку_на_диск():
    text = rules.format_uploaded(UPD, INV, TASK, rules.plan_todos(CHECKLIST), DISK)
    assert "📎 Кампейнер: УПД № 22/09/0003 выгружен на Диск" in text
    assert "задача закрыта, статус «Готово»" in text


def test_комментарий_в_задаче_без_ссылки_на_саму_задачу():
    parts = rules.format_comment(UPD, INV, SIG, rules.plan_todos(CHECKLIST), DISK)
    text = "".join(p[0] for p in parts)
    assert "✅ УПД № 22/09/0003 от 22.09.2026 на 30 000 ₽ подписан 15.10.2026" in text
    assert "Отмечено: Подписать акт/УПД с контрагентом; Выгрузить" in text
    assert "задача закрыта" in text and "app.notion.com" not in text
    assert [p[1] for p in parts if p[1]] == [DISK["url"]]       # ссылка только на папку Диска


def test_комментарий_когда_папки_нет():
    text = "".join(p[0] for p in rules.format_comment(UPD, INV, SIG, rules.plan_todos(CHECKLIST), None))
    assert "папка у документа в Озме не заполнена" in text and "задача закрыта" not in text


def test_сводка_делит_на_три_части():
    items = [{"title": "Фокус Групп", "url": "https://n/1", "number": "8/11/0002", "closed": True,
              "pending": None, "left": []},
             {"title": "Ростелеком", "url": "https://n/2", "number": "8/11/0001", "closed": False,
              "pending": None, "left": ["Поставить дату платежа"]},
             {"title": "Некстонс", "url": "", "number": "3/11/0001", "closed": False,
              "pending": "folder", "left": []}]
    text = rules.format_digest(items, "03.12.2026")
    assert "Закрыла задачи: 1" in text
    assert "Обновила, но не закрыла: 1" in text and "осталось: Поставить дату платежа" in text
    assert "Ждут папку на Диске в карточке Озмы: 1" in text


def test_сводки_нет_когда_нечего_сводить():
    assert rules.format_digest([], "03.12.2026").endswith("сводка за 03.12.2026")


def test_отбивка_когда_задачи_нет():
    text = rules.format_orphan(
        {"company": "Тбанк", "number": "18/11/0001", "date": "18.11.2026", "amount": 510000.0,
         "signed_at": datetime.datetime(2026, 11, 27, 16, 38)},
        "счёта-оферты 26/11/16-1 в Озме нет")
    assert "похоже, это b2b" in text and "в Notion ничего не трогала" in text


def test_отбивка_про_аннулирование():
    text = rules.format_annulled({"number": "5/10/0001"}, {"company": "УЦ «Бюджет»"}, TASK)
    assert "♻️" in text and "открыла заново" in text


# ---------- связь с СБИС ----------

def test_обрыв_чтения_повторяется_а_не_роняет_прогон(monkeypatch):
    """04.12.2026 СБИС замолчал на списке документов — оба прогона упали вместо работы."""
    import io
    import upd_signed as U

    calls = []

    class Resp(io.BytesIO):
        length = 10

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout=None):
        calls.append(1)
        if len(calls) < 3:
            raise TimeoutError("The read operation timed out")
        return Resp('{"result": {"Документ": []}}'.encode())

    monkeypatch.setattr(U, "saby_open", fake)
    monkeypatch.setattr(U.time, "sleep", lambda s: None)
    assert U._saby_rpc("https://x/", "СБИС.СписокДокументов", {}) == {"Документ": []}
    assert len(calls) == 3


def test_обрыв_на_каждой_попытке_говорит_про_сбис_а_не_про_сокет(monkeypatch):
    import upd_signed as U

    def fake(req, timeout=None):
        raise TimeoutError("The read operation timed out")

    monkeypatch.setattr(U, "saby_open", fake)
    monkeypatch.setattr(U.time, "sleep", lambda s: None)
    try:
        U._saby_rpc("https://x/", "СБИС.СписокДокументов", {})
    except RuntimeError as e:
        assert "СБИС не ответил" in str(e)
    else:
        assert False, "должно было упасть"


def test_разовое_молчание_сбиса_в_чат_не_идёт(monkeypatch, tmp_path):
    """Прогон раз в два часа ничего не теряет — будить чат из-за блипа незачем."""
    import upd_signed as U

    sent = []
    monkeypatch.setattr(U, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(U, "tg", lambda m, p: sent.append(p))
    assert U._saby_silence("таймаут") is False
    assert sent == []


def test_затянувшееся_молчание_сбиса_зовёт_один_раз(monkeypatch, tmp_path):
    import time as _t

    import upd_signed as U

    sent = []
    path = tmp_path / "state.json"
    monkeypatch.setattr(U, "STATE_FILE", str(path))
    monkeypatch.setattr(U, "tg", lambda m, p: sent.append(p))
    U.save_json(str(path), {"docs": {}, "saby_silence": {"since": _t.time() - 7 * 3600}})
    assert U._saby_silence("таймаут") is True
    assert U._saby_silence("таймаут") is False          # второй раз не повторяемся
    assert len(sent) == 1 and "не отвечает уже 7 ч" in sent[0]["text"]


def test_сбис_вернулся_и_об_этом_говорится(monkeypatch, tmp_path):
    import time as _t

    import upd_signed as U

    sent = []
    path = tmp_path / "state.json"
    monkeypatch.setattr(U, "STATE_FILE", str(path))
    monkeypatch.setattr(U, "tg", lambda m, p: sent.append(p))
    U.save_json(str(path), {"docs": {}, "saby_silence": {"since": _t.time(), "warned": True}})
    U._saby_back()
    assert len(sent) == 1 and "снова отвечает" in sent[0]["text"]
    assert "saby_silence" not in U.load_json(str(path), {})


def test_молчали_не_жаловались_возврат_тихий(monkeypatch, tmp_path):
    import time as _t

    import upd_signed as U

    sent = []
    path = tmp_path / "state.json"
    monkeypatch.setattr(U, "STATE_FILE", str(path))
    monkeypatch.setattr(U, "tg", lambda m, p: sent.append(p))
    U.save_json(str(path), {"docs": {}, "saby_silence": {"since": _t.time()}})
    U._saby_back()
    assert sent == []


def test_запрос_в_сбис_идёт_через_прокси_из_env(monkeypatch):
    """Без прокси СБИС молчит из-под systemd: туннель ботов он не принимает."""
    import upd_signed as U

    monkeypatch.setattr(U, "SABY_PROXY", "http://127.0.0.1:1087")
    monkeypatch.setattr(U, "_saby_opener", {"value": None})
    seen = {}

    class Op:
        def open(self, req, timeout=None):
            seen["req"] = req
            raise TimeoutError("не важно")

    monkeypatch.setattr(U.urllib.request, "build_opener", lambda *h: seen.setdefault("h", h) and Op() or Op())
    try:
        U.saby_open(U.urllib.request.Request("https://online.sbis.ru/"), timeout=1)
    except TimeoutError:
        pass
    assert seen["h"][0].proxies == {"http": "http://127.0.0.1:1087",
                                    "https": "http://127.0.0.1:1087"}

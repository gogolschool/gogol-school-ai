"""Правила ежедневной проверки рекламы и b2c (Егор Крид, 10:00) — чистые функции без сети.

Спека: docs/superpowers/specs/2026-11-11-egor-docflow-chat-design.md
Рабочие дни — пн–пт, праздники не учитываем.
"""
import datetime
import html
import re

MONTHS = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6, "июля": 7,
          "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12}
AD_REPEAT = 3        # реклама: повтор раз в 3 рабочих дня
NO_END_REPEAT = 3    # b2c без даты окончания: повтор раз в 3 рабочих дня
UPD_WORKDAYS = 2     # УПД — в течение 2 рабочих дней после окончания (SLA)
UPD_MATCH_SLACK = 7  # на сколько дней раньше конца программы УПД ещё считаем «тем самым»
SOON_WORKDAYS = 2    # «готовим УПД» / «пора подписать и оплатить» — за 2 рабочих дня до срока
PAY_WORKDAYS = 1     # договор подписан и счёт оплачен — за 1 рабочий день до старта (SLA)
DOC_TYPES = {"Счет-оферта": "счёт-оферта", "Счёт-оферта": "счёт-оферта", "Договор": "договор",
             "По форме заказчика": "договор заказчика"}

# Пороги Кати по движению b2c-задач на доске (ТЗ «Егор в чате», часть 4).
# Считаются по полям задачи, а не по Озме: до счёта-оферты документа ещё нет,
# а запрос и согласование уже идут — именно там задачи и теряются.
REQUEST_WORKDAYS = 1    # первое сообщение контакту — не позже 1 рабочего дня после запроса
STALE_WORKDAYS = 3      # этап в работе без касания дольше 3 рабочих дней
STALE_REPEAT = 3        # повтор по той же задаче — не чаще раза в 3 рабочих дня
STALE_MAX = 5           # сколько задач без движения показываем за один день
REQUEST_STAGE = "запрос"
MOVING_STAGES = ("согласование", "оплата", "подписание")
UPD_SENT_STAGE = "УПД отправлен"   # дальше документы ведёт b2c_due по Озме

# Закрывающие отправлены, а подписанных нет. Ритм — из описания полей доски:
# «ЭДО раз в 7 дней; почта и СДЭК — через 5 дней „получили?“, затем раз в 7 дней».
# Дни здесь календарные, а не рабочие: ритм недельный, и так его задала Катя.
SIGN_FIRST = {"edo": 7, "post": 5, "unknown": 5}
SIGN_REPEAT = 7
EDO_WAY = "ЭДО"


# ---------- даты ----------

def is_workday(d):
    return d.weekday() < 5


def add_workdays(d, n):
    """Шагаем по рабочим дням от d (d может быть выходным) вперёд (n>0) или назад (n<0)."""
    step = 1 if n >= 0 else -1
    left = abs(n)
    while left:
        d += datetime.timedelta(days=step)
        if is_workday(d):
            left -= 1
    return d


def next_workday_on_or_after(d):
    while not is_workday(d):
        d += datetime.timedelta(days=1)
    return d


def workdays_between(a, b):
    """Рабочих дней в (a, b]; отрицательно, если b < a."""
    if b < a:
        return -workdays_between(b, a)
    n, d = 0, a
    while d < b:
        d += datetime.timedelta(days=1)
        if is_workday(d):
            n += 1
    return n


def parse_ru_date(s):
    if not s:
        return None
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.search(r"(\d{1,2})\D{0,3}\s+([а-я]+)\s+(\d{4})", s.lower())
        if not m or m.group(2) not in MONTHS:
            return None
        day, month, year = int(m.group(1)), MONTHS[m.group(2)], int(m.group(3))
    try:
        return datetime.date(year, month, day)
    except ValueError:
        return None


def _dm(d):
    return d.strftime("%d.%m")


def _money(x):
    """1234567.0 → «1 234 567 ₽»."""
    return "{:,.0f}".format(float(x or 0)).replace(",", " ") + " ₽"


# ---------- правила ----------

def ad_due(c, today, last_sent):
    """Что напомнить по рекламному договору сегодня, или None."""
    if not is_workday(today) or last_sent == today:
        return None
    need_post = not c.get("post_removal_date")
    need_act = not c.get("act_signed")
    if not (need_post or need_act) or not c.get("end_date"):
        return None
    first = next_workday_on_or_after(c["end_date"])
    if today < first:
        return None
    if last_sent and workdays_between(last_sent, today) < AD_REPEAT:
        return None
    return {"need_post": need_post, "need_act": need_act, "days_over": workdays_between(first, today)}


def b2c_due(d, today, last_sent):
    """Что напомнить по b2c-документу сегодня, или None. stage: soon / ended / deadline / overdue / no_end."""
    if not is_workday(today) or last_sent == today or d.get("upd_url"):
        return None
    end = d.get("end")
    if end is None:
        if last_sent and workdays_between(last_sent, today) < NO_END_REPEAT:
            return None
        return {"stage": "no_end", "deadline": None, "days_over": 0}
    deadline = add_workdays(end, UPD_WORKDAYS)
    if today == add_workdays(end, -SOON_WORKDAYS):
        stage = "soon"
    elif today == next_workday_on_or_after(end):
        stage = "ended"
    elif today == deadline:
        stage = "deadline"
    elif today > deadline:
        stage = "overdue"
    else:
        return None
    return {"stage": stage, "deadline": deadline,
            "days_over": workdays_between(deadline, today) if stage == "overdue" else 0}


def paid_in_full(d):
    """Деньги по документу действительно пришли.

    `pay_date` в карточке Озмы — это и план, и факт в одном поле: у Софтлайна там стоит
    18.12 как срок оплаты, и старая проверка 19.12 сочла бы счёт оплаченным, хотя денег нет.
    Факт — проводки по заявке документа в `fin.transactions` без признака «план» (их вносят
    из банковской выписки ежедневно, скиллом /bank). Заявки у документа нет — проверить
    факт нечем, и тогда верим дате в карточке, иначе будем звать Катю по оплаченному.
    """
    amount = d.get("amount") or 0
    if d.get("request") is None:
        pay = d.get("pay_date")
        return bool(pay and pay <= d["today"])
    return (d.get("paid") or 0) >= amount


def pay_due(d, today, last_sent):
    """Подписание и оплата до старта программы, или None.

    stage: soon / deadline / overdue (срок «за день до старта»), promise (прошёл срок
    оплаты из карточки, а старт ещё впереди).

    SLA: «Договор/счёт должен быть подписан до курса и оплачен до курса — за 1 день до старта».
    """
    if not is_workday(today) or last_sent == today:
        return None
    if not d.get("amount"):
        return None     # суммы нет (пусто или 0) — оплачивать нечего, это не продажа (бартер и т.п.)
    if paid_in_full(dict(d, today=today)):
        return None     # деньги пришли. Срок закрывает только оплата: signed_doc_url в проде пуст
                        # у 22 из 32 документов, «нет скана» ≠ «не подписано», по нему напоминать нельзя
    pay = d.get("pay_date")
    need_sign = not d.get("signed_doc_url")
    start = d.get("start")
    if start is None:
        return None     # о документе без дат уже говорит b2c_due («нет даты окончания»)
    deadline = add_workdays(start, -PAY_WORKDAYS)
    if today == add_workdays(deadline, -SOON_WORKDAYS):
        stage = "soon"
    elif today == deadline:
        stage = "deadline"
    elif today > deadline:
        stage = "overdue"
    elif pay and today > pay:
        # до старта ещё далеко, но срок оплаты из карточки прошёл, а денег нет: у Софтлайна
        # это 18.12 при старте в январе — молчать до января нельзя
        stage, deadline = "promise", pay
    else:
        return None
    return {"stage": stage, "deadline": deadline, "need_sign": need_sign, "need_pay": True,
            "promised": pay,        # дата в карточке — это срок оплаты, а не её факт
            "paid": d.get("paid") or 0, "amount": d.get("amount"),
            "days_over": workdays_between(deadline, today) if stage == "overdue" else 0}


def stale_due(t, today, last_sent):
    """Открытая b2c-задача доски, по которой пора напомнить, или None.

    kind:
      request — этап «запрос» висит дольше REQUEST_WORKDAYS: контакту так и не ответили;
      stale   — этап в работе, а «Последнее касание» старше STALE_WORKDAYS;
      empty   — не заполнены поля, по которым считаются эти два порога.

    Считаем по доске, а не по Озме: на этапах «запрос» и «согласование» документа ещё
    нет, и b2c_due/pay_due такие задачи не видят вовсе. «Последнее касание» ведём руками
    (и Егор по факту от человека) — last_edited_time не годится, его двигают скрипты.
    """
    if not is_workday(today) or last_sent == today:
        return None
    if last_sent and workdays_between(last_sent, today) < STALE_REPEAT:
        return None
    stage = (t.get("stage") or "").strip()
    if stage == UPD_SENT_STAGE:
        return None
    missing = [name for name, value in (("компания", t.get("company")), ("этап", stage)) if not value]
    if stage == REQUEST_STAGE and not t.get("request"):
        missing.append("дата запроса")
    if stage in MOVING_STAGES and not t.get("touch"):
        missing.append("последнее касание")
    if missing:
        return {"kind": "empty", "missing": missing, "days": 0, "since": None}
    if stage == REQUEST_STAGE:
        days = workdays_between(t["request"], today)
        return {"kind": "request", "days": days, "since": t["request"]} if days > REQUEST_WORKDAYS else None
    if stage in MOVING_STAGES:
        days = workdays_between(t["touch"], today)
        return {"kind": "stale", "days": days, "since": t["touch"]} if days > STALE_WORKDAYS else None
    return None


def sign_due(t, today, last_sent):
    """Закрывающие отправлены, а подписанных всё нет — пора пингануть. kind: edo / post / unknown.

    До 03.12.2026 такой проверки не было вовсе: b2c_due гасится этапом «УПД отправлен», а
    stale_due этот этап пропускает — документ уходил в ЭДО и там тихо висел месяцами
    (у УЦ «Бюджет» три УПД не подписаны с 12.10).

    Подпись в ЭДО видит upd-signed (титул покупателя в СБИС, раз в два часа) и сам ставит
    дату в «Закрывающие: подписаны». Бумагу и Диадок он не видит — поэтому про них
    спрашиваем Катю, а про ЭДО просим пингануть контрагента.
    """
    if not is_workday(today) or last_sent == today:
        return None
    sent, signed = t.get("sent"), t.get("signed")
    if not sent or signed:
        return None
    way = (t.get("way") or "").strip()
    kind = "edo" if way == EDO_WAY else ("post" if way else "unknown")
    days = (today - sent).days
    if days < SIGN_FIRST[kind]:
        return None
    if last_sent and (today - last_sent).days < SIGN_REPEAT:
        return None
    return {"kind": kind, "way": way, "days": days, "since": sent}


def b2b_upd_needed(d, today):
    """Нужен ли УПД по b2b-договору, или None.

    Отдельно от b2c_due, потому что в итоге уходит не напоминание на каждый договор, а одна
    сводка в топик 🏢 — так решила Бэлла 03.12.2026.

    Факт «УПД сделан» — `upd` (нашли в ЭДО по ИНН и сумме), а не поле на доске: 03.12.2026
    из 26 договоров с законченной программой поле было пусто у всех, а в СБИС УПД лежали по 16.
    Заполненное «Закрывающие: отправлены» всё равно закрывает вопрос: так Катя отмечает то,
    что ушло не через ЭДО (бумага, Диадок) и в СБИС не видно.

    УПД засчитываем, только если он не старше конца программы: у Центрального университета
    по той же сумме 353 934 ₽ лежит УПД от 11.04.2026, а программа кончилась 12.09 — это
    другая сделка с совпавшей суммой. Неделя запаса — на УПД, выписанный в день последнего
    занятия, когда конец программы считается по более поздней pl_end_date.
    """
    end = d.get("end")
    if end is None or d.get("sent") or today < next_workday_on_or_after(end):
        return None
    upd = d.get("upd")
    if upd:
        when = parse_ru_date(upd.get("date"))
        if when is None or when >= end - datetime.timedelta(days=UPD_MATCH_SLACK):
            return None
    deadline = add_workdays(end, UPD_WORKDAYS)
    return {"end": end, "deadline": deadline, "days_over": max(0, workdays_between(deadline, today))}


# ---------- сообщения ----------

def first_name(who):
    """«Фамилия Имя» → «Имя»; одно слово — оно и есть имя; пусто — пустая строка."""
    parts = (who or "").split()
    if not parts:
        return ""
    return parts[1] if len(parts) > 1 else parts[0]


def _a(url, text):
    return '<a href="%s">%s</a>' % (html.escape(url, quote=True), html.escape(text))


def _blogger_text(c, due, templates, repeat):
    key = "post_and_act" if due["need_post"] and due["need_act"] else ("post_only" if due["need_post"] else "act_only")
    tpl = templates[key]
    name = first_name(c.get("who"))
    if not name:
        tpl = tpl.replace("{name}, добрый день!", "Добрый день!")
    url = c.get("placement_url") or ""
    if not url:
        tpl = tpl.replace(" {url}", "")
    text = tpl.format(name=name, number=c.get("number") or "", end=_dm(c["end_date"]), url=url)
    return (templates.get("repeat_prefix", "") + text) if repeat else text


def format_ad(c, due, notion_url, ozma_url, templates, repeat):
    """→ (html-сообщение, текст блогеру для копирования)."""
    channel = c.get("channel_name") or "канал без названия"
    head = "📣 " + (_a(notion_url, channel) if notion_url else html.escape(channel))
    if c.get("who"):
        head += " — " + html.escape(c["who"])
    head += " · " + _a(ozma_url, c.get("number") or "договор")
    if not notion_url:
        head += " · задача в Notion не связана"
    days = due["days_over"]
    lines = [head, "Размещение кончилось %s%s" % (
        _dm(c["end_date"]), " (сегодня)" if days == 0 else " (%d раб. дн. назад)" % days)]
    if due["need_post"]:
        lines.append("— удалить пост: " + _a(c["placement_url"], "пост") if c.get("placement_url")
                     else "— удалить пост (ссылки на пост в Озме нет)")
    if due["need_act"]:
        lines.append("— подписать акт")
    lines.append("Чат: «%s»" % html.escape(c["tg_chat"]) if c.get("tg_chat") else "Чат: чат не указан")
    copy = _blogger_text(c, due, templates, repeat)
    lines.append("<code>" + html.escape(copy) + "</code>")
    return "\n".join(lines), copy


def act_filename(c):
    """Имя файла акта — как у кнопки «Акт (PDF)» в карточке Озмы; «/» из номера убираем."""
    who = (c.get("who") or "").split()
    parts = [who[0] if who else "", "Акт", (c.get("number") or "без-номера").replace("/", "-")]
    return "_".join(x for x in parts if x) + ".pdf"


def _b2c_head(d, notion_url, ozma_url, emoji):
    surname = ((d.get("student") or "").split() or [""])[0]
    title = (d.get("company") or "компания") + (" — " + surname if surname else "")
    head = emoji + " " + (_a(notion_url, title) if notion_url else html.escape(title))
    code = ((d.get("product") or "").split() or [""])[0]
    if code:
        head += " · " + html.escape(code)
    head += " · " + _a(ozma_url, "%s №%s" % (DOC_TYPES.get(d.get("doc_type") or "", "документ"), d["id"]))
    if not notion_url:
        head += " · задача в Notion не связана"
    return head


def format_b2c(d, due, notion_url, ozma_url):
    head = _b2c_head(d, notion_url, ozma_url, "🧾")
    stage, end, dl = due["stage"], d.get("end"), due["deadline"]
    if stage == "no_end":
        body = "нет даты окончания программы — проверь продукт и даты в документе"
    elif stage == "soon":
        body = "Программа заканчивается %s — готовим УПД (срок %s)" % (_dm(end), _dm(dl))
    elif stage == "ended":
        body = "Программа закончилась %s · УПД до %s" % (_dm(end), _dm(dl))
    elif stage == "deadline":
        body = "Программа закончилась %s · сегодня последний день УПД" % _dm(end)
    else:
        body = "Программа закончилась %s · УПД был нужен до %s — просрочен на %d раб. дн." % (
            _dm(end), _dm(dl), due["days_over"])
    return head + "\n" + body


def format_pay(d, due, notion_url, ozma_url):
    head = _b2c_head(d, notion_url, ozma_url, "💰")
    what = " и ".join([x for x, need in (("подписать", due["need_sign"]), ("оплатить", due["need_pay"])) if need])
    start, dl, stage = d.get("start"), due["deadline"], due["stage"]
    if stage == "soon":
        body = "Программа начинается %s — %s до %s" % (_dm(start), what, _dm(dl))
    elif stage == "deadline":
        body = "Программа начинается %s · сегодня последний день: %s" % (_dm(start), what)
    elif stage == "promise":
        body = "Срок оплаты в карточке был %s — %s. Программа начинается %s" % (
            _dm(dl), what, _dm(start))
    else:
        body = "Программа началась %s · срок был %s — %s, просрочено на %d раб. дн." % (
            _dm(start), _dm(dl), what, due["days_over"])
    paid, amount = due.get("paid") or 0, due.get("amount") or 0
    body += "\nПо Озме " + ("пришло %s из %s" % (_money(paid), _money(amount)) if paid
                            else "оплат по этому документу нет")
    if due.get("promised") and stage != "promise":
        body += " · в карточке срок оплаты " + _dm(due["promised"])
    return head + "\n" + body


def format_sign(t, due, notion_url):
    """Строка про отправленные, но не подписанные закрывающие."""
    title = t.get("title") or t.get("company") or "задача без названия"
    head = "✍️ " + (_a(notion_url, title) if notion_url else html.escape(title))
    if due["kind"] == "edo":
        body = ("Закрывающие ушли в ЭДО %s — подписи контрагента нет %d дн. Пингануть, "
                "чтобы подписали." % (_dm(due["since"]), due["days"]))
    elif due["kind"] == "post":
        body = ("Закрывающие ушли %s (%s) — подписанных нет %d дн. Получили? Если да — поставь "
                "дату в «Закрывающие: подписаны»." % (_dm(due["since"]), html.escape(due["way"]),
                                                      due["days"]))
    else:
        body = ("Закрывающие отправлены %s, способ не указан — подписанных нет %d дн. Чем "
                "отправляли и получили ли подписанные?" % (_dm(due["since"]), due["days"]))
    return head + "\n" + body


def b2b_sign_waiting(d, today):
    """УПД в ЭДО есть, подписи контрагента нет дольше срока, задачи на доске нет, или None.

    Такие договоры не видит никто: `sign_due` считает по доске, а задачи нет (у КРОКа УПД
    на 700 000 ₽ висел без подписи 57 дней). Поэтому они идут второй частью сводки.
    """
    sent, signed = d.get("upd_sent"), d.get("upd_signed")
    if not sent or signed or d.get("task"):
        return None
    days = (today - sent).days
    if days < SIGN_FIRST["edo"]:
        return None
    return {"since": sent, "days": days}


def format_b2b_digest(items, waiting=()):
    """Одна сводка в топик 🏢: по каким b2b-договорам нужно сделать и отправить УПД.

    items: [{«title», «url», «company», «number», «amount», «executor», «due», «ozma»}];
    waiting: то же плюс «wait» — УПД отправлен, подписи нет, задачи на доске нет.
    """
    if not items:
        lines = ["🏢 <b>УПД по b2b</b>", "Договоров без УПД нет."]
        return "\n".join(lines + _b2b_waiting_lines(waiting))
    lines = ["🏢 <b>УПД по b2b: %d %s</b>" % (len(items), _plural(len(items), "договор", "договора", "договоров")),
             "Программа закончилась, а исходящего УПД в СБИС нет."]
    for it in sorted(items, key=lambda x: -x["due"]["days_over"]):
        due = it["due"]
        when = ("просрочен на %d раб. дн." % due["days_over"]) if due["days_over"] else (
            "срок до " + _dm(due["deadline"]))
        name = it.get("title") or it.get("company") or "без названия"
        head = _a(it["url"], name) if it.get("url") else html.escape(name)
        tail = " · ".join(x for x in (
            html.escape(it["number"]) if it.get("number") else "",
            _money(it["amount"]) if it.get("amount") else "",
            "закончилась " + _dm(due["end"]), when) if x)
        line = "— %s — %s" % (head, tail)
        if it.get("executor") == "ИП":
            # у ИП Ромашко ЭДО не подключён: его УПД в СБИС не появится никогда,
            # поэтому тут вопрос, а не утверждение
            line += " · исполнитель ИП, в ЭДО не видно — отметь в задаче, если отправляли"
        if it.get("no_task"):
            # именно «нет задачи», а не «нет ссылки»: у закрытой задачи ссылки тоже нет,
            # но она есть, и звать её заводить заново не надо
            line += " · задачи на доске нет"
        lines.append(line)
    lines.append("Сделать УПД, отправить контрагенту и отметить в задаче дату и способ.")
    return "\n".join(lines + _b2b_waiting_lines(waiting))


def _b2b_waiting_lines(waiting):
    """Вторая часть сводки: УПД отправлен, подписи нет, задачи на доске нет."""
    waiting = sorted(waiting, key=lambda x: -x["wait"]["days"])
    if not waiting:
        return []
    out = ["", "✍️ <b>Отправлены, но не подписаны</b> (задачи на доске нет):"]
    for it in waiting:
        tail = " · ".join(x for x in (
            html.escape(it["number"]) if it.get("number") else "",
            _money(it["amount"]) if it.get("amount") else "",
            "УПД %s ушёл %s — подписи нет %d дн." % (html.escape(it.get("upd") or ""),
                                                     _dm(it["wait"]["since"]), it["wait"]["days"])) if x)
        out.append("— %s — %s" % (html.escape(it.get("company") or "без названия"), tail))
    out.append("Пингануть, чтобы подписали, или завести задачу на доске.")
    return out


def _plural(n, one, few, many):
    n = abs(n) % 100
    if 11 <= n <= 14:
        return many
    n %= 10
    return one if n == 1 else (few if 2 <= n <= 4 else many)


STALE_EMOJI = {"request": "📨", "stale": "⏳", "empty": "❓"}


def format_stale(t, due, notion_url):
    """Строка про b2c-задачу без движения. Заголовок — название задачи: в нём уже и компания,
    и код продукта, и фамилия, а Озма-карточки у таких задач может не быть вовсе."""
    title = t.get("title") or t.get("company") or "задача без названия"
    head = STALE_EMOJI[due["kind"]] + " " + (_a(notion_url, title) if notion_url else html.escape(title))
    stage = t.get("stage") or ""
    if due["kind"] == "request":
        body = "Запрос от %s — %d раб. дн. без ответа" % (_dm(due["since"]), due["days"])
    elif due["kind"] == "stale":
        body = "Этап «%s» · касание %s — %d раб. дн. без движения" % (
            html.escape(stage), _dm(due["since"]), due["days"])
    else:
        body = "Не заполнено: " + html.escape(", ".join(due["missing"])) + " — заполнить?"
    return head + "\n" + body

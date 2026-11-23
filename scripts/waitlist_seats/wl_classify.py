"""Разбор листа ожидания: как каждая заявка попала в Waiting List и был ли набор полон в тот момент."""
import bisect
import collections
import csv
import datetime
import json

LOG_START = datetime.datetime(2023, 8, 1, tzinfo=datetime.timezone.utc)
NOW = datetime.datetime.now(datetime.timezone.utc)
ST = {1: "Первый контакт", 2: "Waiting List", 3: "Подписать договор", 4: "Отправлена ссылка на оплату",
      6: "Обучается", 7: "Прошёл", 8: "Оплачено", 9: "Отмена", 10: "Набор", 11: "Оплатил, не посетил",
      12: "Оплатил за другого", 13: "Не пришёл", 14: "Требуется оплата", 15: "Отмена без возврата",
      16: "Пропуск", 17: "Не оплатил", 18: "Бронь", 19: "Бартер", 20: "Оплатил до анонса", None: "без статуса"}


def dt(s):
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    if "." in s:                                    # дробные секунды бывают 1–6 знаков
        head, rest = s.split(".", 1)
        frac, tz = rest[:rest.index("+")], rest[rest.index("+"):]
        s = head + "." + frac.ljust(6, "0")[:6] + tz
    return datetime.datetime.fromisoformat(s)


def num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


ev = json.load(open("events.json"))
hist = json.load(open("history.json"))
cur = json.load(open("current.json"))

ins = {}
for r in ev["ins"]:
    if r["rid"]:
        ins[int(r["rid"])] = r
upd2 = collections.defaultdict(list)
for r in ev["upd2"]:
    upd2[int(r["rid"])].append(r)

timeline = collections.defaultdict(list)          # rid -> [(ts, status)]
for rid, r in ins.items():
    if num(r["st"]) is not None:
        timeline[rid].append((dt(r["ts"]), num(r["st"])))
for r in hist["st"]:
    if r["st"] is not None:
        timeline[int(r["rid"])].append((dt(r["ts"]), num(r["st"])))
for v in timeline.values():
    v.sort(key=lambda x: x[0])

barter_tl = collections.defaultdict(list)
for r in hist["st"]:
    if r["barter"] is not None:
        barter_tl[int(r["rid"])].append((dt(r["ts"]), r["barter"] == "true"))

limit_tl = collections.defaultdict(list)
for r in hist["act"]:
    if r["lim"] is not None:
        limit_tl[int(r["aid"])].append((dt(r["ts"]), num(r["lim"])))
for v in limit_tl.values():
    v.sort(key=lambda x: x[0])

prods = {p["id"]: p for p in cur["prods"]}
afc = cur["afc"]
afc_cur = {a["id"]: a for a in afc}
by_product = collections.defaultdict(list)
for a in afc:
    by_product[a["product"]].append(a)
    if a["parent"]:
        by_product[a["parent"]].append(a)


def created_at(a):
    c = dt(a.get("created"))
    if c:
        return c
    i = ins.get(a["id"])
    return dt(i["ts"]) if i else None


def status_at(a, t):
    tl = timeline.get(a["id"], [])
    i = bisect.bisect_right([x[0] for x in tl], t)
    if i:
        return tl[i - 1][1]
    c = created_at(a)
    if c is not None and c > t:
        return None                                # ещё не существовала
    if not tl:
        return a["st"]                             # истории нет — статус не менялся
    if a["id"] in ins:
        return None
    return "?"                                     # создана до журнала, статус на тот момент неизвестен


def limit_at(pid, t):
    tl = limit_tl.get(pid, [])
    before = [v for ts, v in tl if ts <= t]
    if before:
        return before[-1]
    return prods[pid]["lim"]


def occupancy(pid, t, exclude):
    c6 = c614 = paid = unknown = 0
    for a in by_product.get(pid, []):
        if a["id"] == exclude:
            continue
        s = status_at(a, t)
        if s == "?":
            unknown += 1
            continue
        if s == 6:
            c6 += 1
        if s in (6, 14):
            c614 += 1
        if s in (6, 7, 18) and not a.get("barter"):
            paid += 1
    return c6, c614, paid, unknown


def entry_into_wl(rid):
    """Событие, которым заявка ВПЕРВЫЕ вошла в Waiting List: (ts, prev_status, who).

    Первое, а не последнее: поздние перекладывания туда-обратно (тесты, ошибки) не меняют
    того, как человек изначально оказался в листе ожидания.
    """
    tl = timeline.get(rid, [])
    idx = None
    for k in range(len(tl)):
        if tl[k][1] == 2 and (k == 0 or tl[k - 1][1] != 2):
            idx = k
            break
    if idx is None:
        return None
    ts = tl[idx][0]
    if idx > 0:
        prev = tl[idx - 1][1]
    elif rid in ins and num(ins[rid]["st"]) == 2:
        prev = "insert"
    else:
        prev = "до журнала"                        # создана до 08.2023, предыдущий статус неизвестен
    who = None
    if prev == "insert":
        who = ins[rid]
    else:
        cands = [u for u in upd2.get(rid, []) if abs((dt(u["ts"]) - ts).total_seconds()) < 2]
        who = cands[0] if cands else None
    return ts, prev, who


def actor(r):
    if r is None:
        return "?"
    if r.get("u") == "api@gogol.school":
        if r.get("stype") == "api":
            return "сайт/бот"
        return "автоматика:" + (r.get("sname") or "")
    return "человек"


wlm_tl = collections.defaultdict(list)
for r in hist["act"]:
    if r["wlm"] is not None or r["fwl"] is not None:
        wlm_tl[int(r["aid"])].append((dt(r["ts"]), r["wlm"], r["fwl"]))
for v in wlm_tl.values():
    v.sort(key=lambda x: x[0])

first_paid = {}                                    # pid -> когда появилась первая оплата
for a in afc:
    tl = timeline.get(a["id"], [])
    ts = [t for t, s in tl if s in (6, 7, 18)]
    if not ts and a["st"] in (6, 7, 9, 11, 13, 15, 18):
        c = created_at(a)
        ts = [c] if c else []
    for pid in {a["product"], a["parent"]} - {None}:
        if ts and (pid not in first_paid or min(ts) < first_paid[pid]):
            first_paid[pid] = min(ts)


def wl_switch_at(pid, t):
    """Был ли в карточке включён режим «в список ожидания» на момент t."""
    w = [x for x in wlm_tl.get(pid, []) if x[0] <= t]
    if w:
        wlm = next((x[1] for x in reversed(w) if x[1] is not None), None)
        fwl = next((x[2] for x in reversed(w) if x[2] is not None), None)
        return wlm == "в список ожидания" or fwl == "true"
    if wlm_tl.get(pid):                            # переключали только позже — тогда он был в исходном
        return False
    p = prods[pid]
    return p.get("wlm") == "в список ожидания" or bool(p.get("fwl"))


def self_reason(pid, t, crm_full):
    p = prods[pid]
    if crm_full:
        return "мест в CRM не было"
    if wl_switch_at(pid, t):
        return "в карточке включён режим «в список ожидания»"
    fp = first_paid.get(pid)
    ann = dt(p.get("ann_date")) if p.get("ann_date") and "T" in p["ann_date"] else (
        dt(p["ann_date"] + "T00:00:00+00:00") if p.get("ann_date") else None)
    if p.get("ctype") == "Набор (внутренний)" or fp is None or t < fp or (ann and t < ann):
        return "до старта продаж (предзапись)"
    return "в CRM места были, сайт показывал «набор закрыт»"


rows = []
for w in cur["wl"]:
    rid, pid = w["id"], w["product"]
    p = prods.get(pid, {})
    e = entry_into_wl(rid)
    c = created_at(w)
    if e is None:
        cat, sub, ts, who = ("нет истории", "создана до 08.2023" if (c and c < LOG_START) else "не нашла события", c, "?")
        prev = None
    else:
        ts, prev, ev_who = e
        who = actor(ev_who)
        if prev == "insert":
            if who == "сайт/бот":
                src = ins[rid].get("src") or "без источника"
                cat = "сам записался в ЛО (%s)" % ("бот" if src == "Telegram bot" else "сайт" if src == "Сайт" else "сайт/бот")
            elif who == "человек":
                cat = "внесли вручную сразу в ЛО"
            else:
                cat = "создана автоматикой в ЛО"
        elif prev == "до журнала":
            cat = "перевели в ЛО, откуда — неизвестно (заявка до 08.2023)"
        else:
            if prev in (1, 10, None, 3, 4):
                cat = "лид «узнать подробнее» → перевели в ЛО"
            elif prev in (14, 17):
                cat = "начал запись, не оплатил → перевели в ЛО"
            else:
                cat = "перевели в ЛО из «%s»" % ST.get(prev, prev)
            cat += "" if who == "человек" else " (%s)" % who
        sub = None
    full = None
    if ts is not None and pid in prods:
        lim = limit_at(pid, ts)
        c6, c614, paid, unknown = occupancy(pid, ts, rid)
        if lim is None:
            full = "лимита нет"
        else:
            is_full = c6 >= lim or c614 >= lim + 5
            full = ("мест не было" if is_full else "места были") + (" (неточно)" if unknown else "")
        occ = "%s/%s (платных %s)" % (c6, lim, paid)
        if cat.startswith("сам записался"):
            sub = self_reason(pid, ts, bool(lim is not None and is_full))
    else:
        occ = ""
    ends = dt(p.get("ends"))
    rows.append({
        "id": rid, "product": p.get("nfp") or p.get("name") or pid, "pid": pid,
        "future": bool(ends and ends > NOW), "who_name": w.get("who") or "", "created": c.date().isoformat() if c else "",
        "into_wl": ts.date().isoformat() if ts else "", "category": cat, "detail": sub or "",
        "by": who, "prev": ST.get(prev, prev) if prev not in (None, "insert") else ("создание" if prev == "insert" else ""),
        "seats": full or "", "occupancy_then": occ, "wlm_now": p.get("wlm"), "fwl_now": p.get("fwl"),
        "ctype": p.get("ctype"),
    })

json.dump(rows, open("classified.json", "w"), ensure_ascii=False)
with open("classified.csv", "w", newline="") as f:
    wr = csv.DictWriter(f, fieldnames=list(rows[0]))
    wr.writeheader()
    wr.writerows(rows)

def group(r):
    c = r["category"]
    if c.startswith("сам записался"):
        return "1. Сам записался в ЛО — " + r["detail"]
    if c.startswith("лид"):
        return "2. Лид «узнать подробнее» → менеджер перевёл в ЛО"
    if c.startswith("внесли вручную"):
        return "3. Внесли вручную сразу в ЛО"
    return "4. Прочее: " + c


for r in rows:
    r["group"] = group(r)
json.dump(rows, open("classified.json", "w"), ensure_ascii=False)
with open("classified.csv", "w", newline="") as f:
    wr = csv.DictWriter(f, fieldnames=list(rows[0]))
    wr.writeheader()
    wr.writerows(rows)

C = collections.Counter
print("ВСЕГО", len(rows), "из них по будущим продуктам", sum(r["future"] for r in rows))
for scope, rs in (("все", rows), ("будущие", [r for r in rows if r["future"]])):
    print("\n==", scope)
    for g, n in sorted(C(r["group"] for r in rs).items()):
        print("%4d  %s" % (n, g))
print("\n«неточно» (часть заявок продукта старше журнала):", sum("неточно" in r["seats"] for r in rows))
print("\nпримеры «сайт показывал набор закрыт»:", [(r["product"], r["into_wl"], r["occupancy_then"]) for r in rows if "сайт показывал" in r["detail"]][:8])

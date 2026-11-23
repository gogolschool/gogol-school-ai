"""Заявки в листе ожидания, где человек прошёл (или проходит) тот же курс в другом потоке."""
import collections
import json
import re
import sys

sys.path.insert(0, "/home/agentbot/bots/waitlist-seats")
import waitlist_seats as w  # noqa: E402

PASSED, STUDYING = 7, 6
COURSE_TYPES = {"Курс", "Интенсив", "Интенсив СПБ"}


def norm(s):
    return re.sub(r"[^a-zа-яё0-9 ]", " ", (s or "").lower()).split()


def course_key(p):
    """Ключ курса: потоки одного курса получают одинаковый ключ."""
    nfp = p["nfp"] or ""
    if re.fullmatch(r"HEAD\d+", nfp) or (p["ctype"] == "Набор (внутренний)" and "HEAD" in nfp.upper()):
        return ("HEAD", "сильный")
    m = re.fullmatch(r"(LAB\d+)-\d{4}H\d(/\d)?", nfp)
    if m:
        return (m.group(1), "лаборатория")          # тот же номер, но другой сезон и мастера
    words = norm(p["topic"])
    if not words:
        return None
    if {"голос", "тело"} <= set(words) or "аутентичн" in " ".join(words):
        return ("Аутентичность: голос, тело, общение", "сильный")
    return (" ".join(words), "сильный")


prods = {p["id"]: p for p in w.ozma_rows(
    "SELECT a.id AS id, a.name_for_payments AS nfp, a.topic AS topic, a.class_type=>name AS ctype, "
    "a.action_datetime AS starts, a.end_datetime AS ends FROM crm.actions AS a WHERE a.type = 'Продукт'")}
wl = w.ozma_rows(
    "SELECT f.id AS id, f.contact AS contact, f.contact=>main_name AS who, f.action AS product, "
    "f.create_datetime AS created FROM crm.actions_for_contacts AS f "
    "WHERE f.request_status = 2 AND f.cancellation_status IS NULL")
def ident(t, v):
    """Нормализованный признак человека: телефон по последним 10 цифрам, почта/TG в нижнем регистре."""
    v = (v or "").strip().lower()
    if not v:
        return None
    if t == "Телефон":
        d = re.sub(r"\D", "", v)
        return ("tel", d[-10:]) if len(d) >= 10 else None
    if t == "Telegram":
        v = v.split("/")[-1].lstrip("@")
        return ("tg", v) if v else None
    if t == "Email":
        return ("mail", v)
    return None


ways = w.ozma_rows("SELECT c.contact AS contact, c.type AS t, c.data AS v FROM base.communication_ways AS c "
                   "WHERE c.contact IS NOT NULL AND c.type IN ('Телефон', 'Email', 'Telegram')")
owners = collections.defaultdict(set)                # признак -> контакты
idents = collections.defaultdict(set)                # контакт -> признаки
for x in ways:
    k = ident(x["t"], x["v"])
    if k:
        owners[k].add(x["contact"])
        idents[x["contact"]].add(k)


def same_people(c):
    """Контакт и его дубли по общему телефону/почте/TG (без цепочек: только прямые совпадения)."""
    out = {c}
    for k in idents.get(c, ()):
        if len(owners[k]) <= 5:                      # общий офисный телефон/почта — не признак человека
            out |= owners[k]
    return out


wl_people = {r["contact"]: same_people(r["contact"]) for r in wl}
contacts = sorted(set().union(*wl_people.values()))
enr = []
for i in range(0, len(contacts), 300):
    enr += w.ozma_rows(
        "SELECT f.id AS id, f.contact AS contact, f.action AS product, f.request_status AS st "
        "FROM crm.actions_for_contacts AS f WHERE f.request_status IN (6, 7) AND f.contact IN (%s)"
        % ",".join(map(str, contacts[i:i + 300])))
enr_by_contact = collections.defaultdict(list)
for e in enr:
    enr_by_contact[e["contact"]].append(e)
by_contact = {c: [e for cc in people for e in enr_by_contact.get(cc, [])] for c, people in wl_people.items()}

out = []
for r in wl:
    p = prods.get(r["product"])
    if not p:
        continue
    key = course_key(p)
    if not key:
        continue
    for e in by_contact.get(r["contact"], []):
        q = prods.get(e["product"])
        if not q or q["id"] == p["id"]:
            continue
        # тема курса и интенсива — один и тот же курс, сколько бы раз и в каком формате он ни шёл
        same_type = (q["ctype"] == p["ctype"] or "Набор (внутренний)" in (p["ctype"], q["ctype"])
                     or {p["ctype"], q["ctype"]} <= COURSE_TYPES)
        if not same_type:
            continue
        k2 = course_key(q)
        if not k2 or k2[0] != key[0]:
            continue
        when = "позже" if (q["starts"] or "") > (p["starts"] or "") else "раньше"
        out.append({
            "wl_id": r["id"], "who": r["who"] or "", "contact": r["contact"], "wl_product": p["nfp"],
            "wl_starts": (p["starts"] or "")[:10], "wl_future": (p["ends"] or "") > w.datetime.datetime.now(
                w.datetime.timezone.utc).isoformat(),
            "other_product": q["nfp"], "other_starts": (q["starts"] or "")[:10],
            "other_status": "прошёл" if e["st"] == PASSED else "учится",
            "when": when, "match": key[1], "course": key[0],
            "via": "та же карточка" if e["contact"] == r["contact"] else "дубль контакта %s" % e["contact"],
            "types": "%s → %s" % (p["ctype"], q["ctype"]),
        })

# одна строка на заявку ЛО: берём самое сильное подтверждение (прошёл > учится)
best = {}
for o in out:
    cur = best.get(o["wl_id"])
    if cur is None or (o["other_status"] == "прошёл" and cur["other_status"] != "прошёл"):
        best[o["wl_id"]] = o
rows = sorted(best.values(), key=lambda o: (o["match"], o["course"], o["wl_product"], o["who"]))
json.dump(rows, open("/home/agentbot/tmp-wl2/passed.json", "w"), ensure_ascii=False)

C = collections.Counter
print("заявок ЛО:", len(wl), "→ с тем же курсом в другом потоке:", len(rows))
print(C((o["match"], o["other_status"], o["when"]) for o in rows).most_common())
print(C(o["course"] for o in rows).most_common(20))
print("из них по курсам, которые ещё идут:", sum(o["wl_future"] for o in rows))
print("через дубль контакта:", sum(o["via"] != "та же карточка" for o in rows))
print("разный тип (курс↔интенсив):")
for o in rows:
    a, b = o["types"].split(" → ")
    if a != b:
        print(" ", o["wl_id"], o["who"], o["course"], o["wl_product"], "→", o["other_product"], o["types"], o["other_status"], o["when"])

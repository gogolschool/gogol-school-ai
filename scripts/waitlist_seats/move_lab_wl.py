"""Перенос ЛО со старых общих продуктов лабораторий (ACT-1 2021 = 137, labs2026 = 10716) в LABS-2027H1 (12555).

Только читает и печатает план + операции транзакции. Запись делается отдельно.
"""
import collections
import datetime
import json
import re
import sys

sys.path.insert(0, "/home/agentbot/bots/waitlist-seats")
import waitlist_seats as w  # noqa: E402

SOURCES = {137: "ACT-1 2021", 10716: "labs2026"}
TARGET = 12555
TEST_IDS = {44181, 44182, 44183}                  # Степанова (офис), Степанова (рассылки), Нуждин (Тест!)
NOW = datetime.datetime.now(datetime.timezone.utc).isoformat()

rows = w.ozma_rows(
    "SELECT f.id AS id, f.action AS product, f.contact AS contact, f.contact=>main_name AS who, "
    "f.fio_from AS fio, f.commentary AS comm, f.create_datetime AS created "
    "FROM crm.actions_for_contacts AS f WHERE f.action IN (%s) AND f.request_status = 2 "
    "AND f.cancellation_status IS NULL ORDER BY f.create_datetime" % ",".join(map(str, SOURCES)))


def ident(t, v):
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


contacts = sorted({r["contact"] for r in rows})
ways = w.ozma_rows("SELECT c.contact AS contact, c.type AS t, c.data AS v FROM base.communication_ways AS c "
                   "WHERE c.contact IS NOT NULL AND c.type IN ('Телефон', 'Email', 'Telegram')")
owners, idents = collections.defaultdict(set), collections.defaultdict(set)
for x in ways:
    k = ident(x["t"], x["v"])
    if k:
        owners[k].add(x["contact"])
        idents[x["contact"]].add(k)
people = {}
for c in contacts:
    s = {c}
    for k in idents.get(c, ()):
        if len(owners[k]) <= 5:                      # общий офисный телефон — не признак человека
            s |= owners[k]
    people[c] = s
allc = sorted(set().union(*people.values()))

# все заявки этих людей (и их дублей) на лаборатории — любые статусы, чтобы видеть и отмены
labs = w.ozma_rows(
    "SELECT g.id AS id, g.contact AS contact, g.request_status AS st, g.request_status=>name AS stn, "
    "g.action AS product, g.action=>name_for_payments AS nfp, g.action=>action_datetime AS starts, "
    "g.action=>end_datetime AS ends, g.barter AS barter FROM crm.actions_for_contacts AS g "
    "WHERE g.contact IN (%s) AND g.action=>class_type=>name = 'Лаборатория' AND g.action NOT IN (%s)"
    % (",".join(map(str, allc)), ",".join(map(str, list(SOURCES) + [TARGET]))))
in_target = {r["contact"]: r["id"] for r in w.ozma_rows(
    "SELECT g.id AS id, g.contact AS contact FROM crm.actions_for_contacts AS g WHERE g.action = %d "
    "AND g.contact IN (%s)" % (TARGET, ",".join(map(str, allc))))}

plan = []
for r in rows:
    mine = [l for l in labs if l["contact"] in people[r["contact"]]
            and (l["starts"] or "") > (r["created"] or "") and not (l["nfp"] or "").startswith("TEST")]
    passed = sorted([l for l in mine if l["st"] in (6, 7)], key=lambda l: l["starts"])
    other = [l for l in mine if l["st"] not in (6, 7)]
    dup = next((in_target[c] for c in people[r["contact"]] if c in in_target), None)
    if r["id"] in TEST_IDS:
        action, note = "test", "тест"
    elif passed:
        l = passed[0]
        verb = "Прошёл" if (l["ends"] or "") <= NOW else "Проходит"
        action, note = "passed", "%s курс в потоке %s" % (verb, l["nfp"])
    elif dup:
        action, note = "dup", "Дубль: уже стоит в ЛО LABS-2027H1 (заявка %s)" % dup
    else:
        action, note = "move", "Перенесено в LABS-2027H1 из «%s» (старая общая заявка на лаборатории с сайта)" % SOURCES[r["product"]]
    comm = (r["comm"] or "").rstrip()
    plan.append({
        "id": r["id"], "src": SOURCES[r["product"]], "who": r["who"] or r["fio"] or "", "action": action,
        "old_comm": r["comm"], "new_comm": (comm + "\n" + note) if comm else note,
        "labs_after": [(l["nfp"], l["stn"], "дубль %s" % l["contact"] if l["contact"] != r["contact"] else "") for l in mine],
        "other_after": [(l["nfp"], l["stn"]) for l in other],
    })

json.dump(plan, open("/home/agentbot/tmp-move/plan.json", "w"), ensure_ascii=False)
print("всего", len(plan), collections.Counter((p["src"], p["action"]) for p in plan))
for p in plan:
    if p["action"] != "move" or p["other_after"]:
        print(p["id"], p["src"], p["who"], p["action"], "|", p["new_comm"].split("\n")[-1], "| лабы после:", p["labs_after"])

ops = []
for p in plan:
    entries = {"commentary": p["new_comm"]}
    if p["action"] == "move":
        entries["action"] = TARGET
    else:
        entries["request_status"] = 17
    ops.append({"type": "update", "entity": {"schema": "crm", "name": "actions_for_contacts"},
                "id": p["id"], "entries": entries})
json.dump(ops, open("/home/agentbot/tmp-move/ops.json", "w"), ensure_ascii=False)

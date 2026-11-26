"""Тесты ленты доски: какие события уходят в топики, а какие нет.

Лента объявляет два события — новая задача и переход в «Проверка». Остальные правки молчат.
До 26.11.2026 новая задача объявлялась независимо от статуса, поэтому задача, заведённая сразу
в «Готово» (так заводят постфактум, «для истории»), прилетала в чат как новая.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import docflow_feed as df  # noqa: E402


def task(tid="t1", status="Не начато", title="Аренда Панасюк", processes=("аренда",),
         people=(), deadline=None, amount=None):
    props = {"Status": {"type": "status", "status": {"name": status} if status else None},
             "Процессы": {"type": "multi_select",
                          "multi_select": [{"name": p} for p in processes]},
             "Задачи": {"type": "title", "title": [{"plain_text": title}]},
             "Ответственный": {"type": "people", "people": [{"name": n} for n in people]},
             "Дедлайн": {"type": "date", "date": {"start": deadline} if deadline else None},
             "Сумма": {"type": "number", "number": amount}}
    return {"id": tid, "url": "https://app.notion.com/" + tid, "properties": props}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Состояние в tmp, Telegram и created.jsonl подменены. Возвращает список отправленного."""
    sent = []
    monkeypatch.setattr(df, "STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(df, "CREATED_FILE", str(tmp_path / "created.jsonl"))
    monkeypatch.setattr(df, "send", lambda thread, text: sent.append((thread, text)))
    return sent


@pytest.fixture
def use(monkeypatch):
    def set_tasks(tasks):
        monkeypatch.setattr(df, "list_tasks", lambda: list(tasks))
    return set_tasks


def seed(tasks, use, env):
    """Первый прогон: состояние засеяно, сообщений нет."""
    use(tasks)
    df.run()
    assert env == []


def state(tmp_path):
    with open(tmp_path / "state.json") as f:
        return json.load(f)["tasks"]


# ---------- topic_for ----------

def test_topic_for_each_process():
    assert df.topic_for(["b2b клиенты"]) == "b2b"
    assert df.topic_for(["b2c от компаний"]) == "b2c"
    assert df.topic_for(["реклама"]) == "ads"
    assert df.topic_for(["аренда"]) == "rent"
    assert df.topic_for(["исполнители"]) == "staff"
    assert df.topic_for(["трудовая книжка"]) == "staff"
    for p in ["Другие задачи", "Восстановление документов", "Продукты", "Проверка",
              "Ai (Обучаем клодика)"]:
        assert df.topic_for([p]) == "other"
    assert df.topic_for([]) == "other"


def test_topic_for_multi_takes_first_by_priority():
    assert df.topic_for(["Продукты", "реклама", "b2c от компаний"]) == "b2c"


# ---------- новая задача ----------

def test_first_run_seeds_state_sends_nothing(env, use, tmp_path):
    seed([task()], use, env)
    assert state(tmp_path) == {"t1": "Не начато"}


def test_new_task_goes_to_its_topic(env, use):
    seed([task()], use, env)
    use([task(), task(tid="t2", title="Аренда «Карлсон»", processes=("аренда",),
                      people=["Катя"], deadline="2026-11-25")])
    df.run()
    assert len(env) == 1
    thread, text = env[0]
    assert thread == df.THREADS["rent"]
    assert "🆕" in text and "Аренда «Карлсон»" in text and "Катя" in text and "25.11.2026" in text


def test_new_task_already_done_is_silent(env, use, tmp_path):
    """Задачу завели сразу закрытой — объявлять нечего, но в состояние она попадает."""
    seed([task()], use, env)
    use([task(), task(tid="t2", status="Готово")])
    df.run()
    assert env == []
    assert state(tmp_path)["t2"] == "Готово"


def test_new_task_in_review_is_announced(env, use):
    """«Проверка» — не закрытие: задачу всё равно объявляем как новую."""
    seed([task()], use, env)
    use([task(), task(tid="t2", status="Проверка")])
    df.run()
    assert len(env) == 1
    assert "🆕" in env[0][1]


def test_task_created_by_egor_is_skipped(env, use, tmp_path):
    seed([task()], use, env)
    with open(tmp_path / "created.jsonl", "w") as f:
        f.write(json.dumps({"page_id": "t2"}) + "\n")
    use([task(), task(tid="t2")])
    df.run()
    assert env == []
    assert "t2" in state(tmp_path)


def test_done_task_announced_once_never_repeats(env, use):
    """Пропущенная закрытая задача не всплывает на следующем прогоне."""
    seed([task()], use, env)
    use([task(), task(tid="t2", status="Готово")])
    df.run()
    df.run()
    assert env == []


# ---------- смена статуса ----------

def test_status_to_review_sends_once(env, use):
    seed([task(tid="t1", status="В работе")], use, env)
    use([task(tid="t1", status="Проверка")])
    df.run()
    assert len(env) == 1 and "👀 На проверке" in env[0][1]
    df.run()
    assert len(env) == 1


def test_other_status_changes_are_silent(env, use):
    seed([task(tid="t1", status="Не начато")], use, env)
    for status in ("В работе", "Готово", "Не начато"):
        use([task(tid="t1", status=status)])
        df.run()
    assert env == []


def test_reopening_from_done_is_silent(env, use, tmp_path):
    seed([task(tid="t1", status="Готово")], use, env)
    use([task(tid="t1", status="В работе")])
    df.run()
    assert env == []
    assert state(tmp_path)["t1"] == "В работе"


# ---------- исчезнувшие задачи и разметка ----------

def test_vanished_task_dropped_silently(env, use, tmp_path):
    seed([task(tid="t1"), task(tid="t2")], use, env)
    use([task(tid="t1")])
    df.run()
    assert env == []
    assert list(state(tmp_path)) == ["t1"]


def test_title_html_escaped():
    assert "&lt;b&gt;" in df.format_new(task(title="<b>"))

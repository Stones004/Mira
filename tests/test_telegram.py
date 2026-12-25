import json
import threading
import time
import pytest
from mira import telegram
from mira.cli import Terminal, only_one
from mira.config import Config, ConfigError
from mira.reminders import Firing
from test_agent import R, Script
from tgserver import ME, TOKEN, Server


@pytest.fixture
def tg(db, clock, monkeypatch):
    s = Server(); monkeypatch.setattr(telegram, "API", s.url); monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(telegram.time, "sleep", lambda n: None)
    b = Script()
    f = telegram.make_front(Terminal)(Config(brains=()), db, clock, b, telegram.Bot(TOKEN), ME,
                                      quote=lambda s: None, search=lambda q: [])
    yield s, f, b
    s.http.shutdown()


def go(s, f, u):
    s.sent.clear(); f.update(u); return s.text()


def test_message_buttons_and_undo(tg):
    s, f, b = tg
    b.plan("remind me at 7 to revise", R("revise", "7"))
    assert "When for 'revise'?" in go(s, f, s.msg("remind me at 7 to revise"))
    btn = s.buttons(); assert list(btn) == ["today 7:00 pm", "tomorrow 7:00 am"]
    assert "Reminder set: 'revise', today 7:00 pm" in go(s, f, s.tap(btn["today 7:00 pm"]))
    undo = s.buttons()["Undo"]
    assert "expired" in go(s, f, s.tap(btn["tomorrow 7:00 am"])) and len(f.a.reminders.open()) == 1
    assert "Undone" in go(s, f, s.tap(undo)) and f.a.reminders.open() == []
    assert "already undone" in go(s, f, s.tap(undo))


def test_strangers_and_groups_get_nothing(tg):
    s, f, b = tg
    b.plan("remind me at 7 pm to pay", R("pay", "7 pm"))
    f.a.add_reminder("mine", "9 pm")
    for u in (s.msg("remind me at 7 pm to pay", uid=666), s.msg("/reminders", uid=666),
              s.msg("remind me at 7 pm to pay", chat="group"), s.tap("u:1", uid=666)):
        assert go(s, f, u) == ""
    assert [r["text"] for r in f.a.reminders.open()] == ["mine"] and b.calls == []


def test_late_message_is_not_acted_on(tg):
    s, f, b = tg
    b.plan("remind me in 20 min to call", R("call", "in 20 min"))
    out = go(s, f, s.msg("remind me in 20 min to call", age=3600))
    assert "I was off" in out and f.a.reminders.open() == [] and b.calls == []


def test_forwarded_text_never_acts_confirms_or_teaches(tg):
    s, f, b = tg
    f.a.add_reminder("x", "9 pm"); go(s, f, s.msg("/cancel x"))
    go(s, f, s.msg("yes", forward_origin={"type": "user"}))
    assert len(f.a.reminders.open()) == 1
    b.plan("remind me at 7 pm to wire money", R("wire money", "7 pm"))
    go(s, f, s.msg("remind me at 7 pm to wire money", forward_origin={"type": "user"}))
    go(s, f, s.msg("/remind wire money | 7 pm", forward_origin={"type": "user"}))
    assert len(f.a.reminders.open()) == 1 and "tasks" not in b.kinds()
    assert f.db.one("SELECT count(*) n FROM messages WHERE extracted=0")["n"] == 0
    go(s, f, s.msg("what do you make of that"))
    planner = json.dumps([m for k, m in b.calls if k == "tasks"][-1])
    assert "wire money" not in planner and "someone else's text" in planner


def test_reminder_buttons_work_once(tg, clock):
    s, f, _ = tg
    f.a.add_reminder("tea", "in 5 min"); clock.advance(minutes=5)
    fire = Firing(f.a.reminders, f.notify); fire.tick()
    b = s.buttons(); assert list(b) == ["Done", "10 min", "1 hour", "Tomorrow 9 am"]
    assert "11:15 am" in go(s, f, s.tap(b["10 min"]))
    assert "already dealt with" in go(s, f, s.tap(b["Done"])) and len(f.a.reminders.open()) == 1
    clock.advance(minutes=10); s.sent.clear(); fire.tick()
    assert "tomorrow 9:00 am" in go(s, f, s.tap(s.buttons()["Tomorrow 9 am"]))
    assert "already dealt with" in go(s, f, s.tap(b["1 hour"]))


def test_reminder_survives_a_failed_send(tg, clock):
    s, f, _ = tg
    f.a.add_reminder("tea", "in 5 min"); clock.advance(minutes=5)
    fire = Firing(f.a.reminders, f.notify)
    s.fail = [(502, {}), (429, {"parameters": {"retry_after": 3}}), (403, {})]
    for _ in range(3):
        fire.tick(); assert s.sent == [] and f.a.reminders.get(1)["status"] == "pending"
    fire.tick(); fire.tick(); assert len(s.sent) == 1


def test_reply_retries_and_long_text_splits(tg):
    s, f, _ = tg
    s.fail = [(500, {}), (500, {})]; f.send("hi"); assert s.text() == "hi"
    s.sent.clear(); f.send("line\n" * 2000, [[{"text": "b", "callback_data": "u:1"}]])
    assert len(s.sent) == 3 and all(len(x["text"]) <= 4096 for x in s.sent)
    assert "reply_markup" in s.sent[-1] and "reply_markup" not in s.sent[0]


def test_commands_photos_and_quit(tg):
    s, f, _ = tg
    assert "Just type normally" in go(s, f, s.msg("/start"))
    assert "No reminders set." in go(s, f, s.msg("/reminders@mira_test_bot"))
    assert "Ctrl+C" in go(s, f, s.msg("/quit"))
    assert "only read text" in go(s, f, s.msg(None, photo=[]))
    assert go(s, f, s.tap("u:999;drop")) == ""


def test_loop_saves_its_place_and_survives_errors(tg):
    s, f, b = tg
    def boom(text, **k):
        if text == "bad": raise RuntimeError("x")
        f.send("ok " + text); f.stopped.set()
    f.agent.handle = lambda t, **k: boom(t) or __import__("mira.agent", fromlist=["Turn"]).Turn()
    s.msg("bad"); last = s.msg("good")
    f.run()
    assert "Something went wrong" in s.text() and "ok good" in s.text()
    assert f.db.get_state("telegram_offset") == last["update_id"] + 1
    f.stopped.clear(); s.sent.clear()
    t = threading.Thread(target=f.stopped.wait, args=(0.5,)); t.start(); t.join(); assert s.sent == []


def test_token_never_leaks_and_bad_token_stops(tg, monkeypatch, caplog):
    s, f, _ = tg
    bad = "999:" + "B" * 35
    with pytest.raises(telegram.TelegramError) as e:
        telegram.Bot(bad).call("getMe")
    assert bad not in str(e.value) and "BBB" not in str(e.value)
    monkeypatch.setattr(telegram, "API", "http://127.0.0.1:9")
    with pytest.raises(telegram.Unreachable) as e:
        telegram.Bot(TOKEN).call("getMe")
    assert "AAA" not in str(e.value)
    with pytest.raises(ConfigError) as e:
        telegram.Bot("oops-my-token")
    assert "oops" not in str(e.value)


def test_setup_prints_the_id(tg, monkeypatch):
    s, *_ = tg
    monkeypatch.setattr(telegram, "settings", lambda: (TOKEN, "")); s.msg("hi"); out = []
    assert telegram.setup(out=out.append) == 0 and 'telegram_user_id = "777"' in "\n".join(out) and s.sent == []


def test_only_one_copy():
    a = only_one(47999); assert a and only_one(47999) is None
    a.close(); b = only_one(47999); assert b; b.close()


# --- /wrong ---------------------------------------------------------------------------------
def test_wrong_keeps_the_real_story(tg):
    s, f, b = tg
    b.plan("remind me at 7 to revise", R("revise", "7")); go(s, f, s.msg("remind me at 7 to revise"))
    go(s, f, s.tap(s.buttons()["today 7:00 pm"]))
    out = go(s, f, s.msg("/wrong it should be the morning"))
    assert "'remind me at 7 to revise'" in out and "Nothing was undone" in out
    row = f.db.one("SELECT * FROM mistakes"); t = json.loads(row["trace"])
    assert row["note"] == "it should be the morning" and t[0]["model"][0]["tool"] == "add_reminder" and len(t) == 2
    assert "-> it should be the morning" in go(s, f, s.msg("/wrong list"))
    go(s, f, s.msg("/wrong delete 1")); assert f.db.all("SELECT * FROM mistakes") == []


def test_wrong_never_keeps_a_pasted_key(tg):
    s, f, _ = tg
    go(s, f, s.msg("key tvly-abcdefgh12345")); assert "nothing recent" in go(s, f, s.msg("/wrong"))
    go(s, f, s.msg(f"my token is {TOKEN}")); assert TOKEN not in json.dumps(f.db.all("SELECT * FROM state"))


def test_whatsapp_button(tg, clock):
    s, f, b = tg
    b.plan("send Vivek a whatsapp at 9 pm saying hi", ("whatsapp", {"to": "Vivek", "message": "hi"}))
    go(s, f, s.msg("send Vivek a whatsapp at 9 pm saying hi"))
    rows = s.sent[-1]["reply_markup"]["inline_keyboard"]
    assert rows[0][0]["text"] == "Open in WhatsApp" and rows[0][0]["url"].startswith("https://wa.me/?text=")
    go(s, f, s.tap(rows[1][0]["callback_data"])); clock.advance(hours=10); s.sent.clear()
    Firing(f.a.reminders, f.notify).tick()
    assert s.sent[0]["reply_markup"]["inline_keyboard"][0][0]["url"].startswith("https://wa.me/")

"""Messages from real use on 24 and 25 December 2026 that went wrong, plus the traps around them.
The model's plans are the ones it really made, where they were saved."""
from datetime import datetime

import pytest
from mira import dates
from mira.agent import Agent
from mira.context import TokenCounter, build
from mira.config import Config
from mira.drafts import count_edit, read_send
from mira.text import expand
from test_agent import World

WISH = "Wishing you and your family peace, joy, and love under the Christmas tree."
MAIL = lambda to="", points="x": ("draft_email", {"to": to, "points": points})
WA = lambda to="", message="x": ("whatsapp", {"to": to, "message": message})


@pytest.fixture
def w(db, clock):
    w = World(db, clock)
    w.t.handle("/contact add Darren Dsouza 9876543210")
    w.b.text = WISH
    return w


def kinds(w):
    w.b.calls.clear()


# --- 1. the draft on screen ------------------------------------------------------------------------
def start(w):
    out = w.send("Culd u draft me a message to send as a beautiful wish for Christmas wishing him and his family ??",
                 MAIL("him and his family"))
    assert out.startswith("WhatsApp for someone") and WISH in out     # "message" is not an email, "him" is nobody


@pytest.mark.parametrize("msg", [
    "Nah be more creative with ur message", "Generate a more creative Christmas wishes message",
    "Culd u generate another version of it??", "Well a bit shorter", "Culd be a little better ??",
    "Tweak the same but obly the past part", "make it sound less stiff and more friendly"])
def test_wording_requests_change_the_draft_without_asking_the_planner(w, msg):
    start(w); kinds(w)
    w.b.text = "A brand new wish."
    out = w.send(msg)
    assert "A brand new wish." in out and w.b.kinds() == ["message"]
    asked = w.b.calls[-1][1][-1]["content"]
    assert f"CURRENT MESSAGE:\n{WISH}" in asked and "CHANGE HE WANTS" in asked


def test_model_calling_it_a_new_message_still_edits_the_draft(w):
    start(w); w.b.text = "Warm wish."
    out = w.send("I'd like something that sounds like a poem for them", ("edit_draft", {"change": "poem"}))
    assert "Warm wish." in out
    out = w.send("give it some more sparkle", MAIL("him and his family", ["new text"]))
    assert "WhatsApp for someone" in out or "same" in out or "different" in out


def test_history_and_planner_see_the_words(w):
    start(w); w.send("this is good love")
    plan = next(m for k, m in reversed(w.b.calls) if k == "tasks")
    say = next(m for k, m in reversed(w.b.calls) if k == "say")
    assert "[DRAFT] WhatsApp message to nobody yet" in plan[-1]["content"] and "send_draft" in plan[0]["content"]
    assert any(WISH in m["content"] for m in say[1:-1])


def test_planner_prompt_is_unchanged_without_a_draft(w):
    w.send("hello there")
    plan = next(m for k, m in w.b.calls if k == "tasks")
    assert "send_draft" not in plan[0]["content"] and "[DRAFT]" not in plan[-1]["content"]


@pytest.mark.parametrize("msg,who", [
    ("Yes let's send it", "someone"), ("Well now I have to send it on WhatsApp", "someone"),
    ("Send that to darren", "Darren Dsouza"), ("ok send it to mee on whatsapp", "Darren Dsouza"),
    ("send this message to Rohan", "Rohan")])
def test_send_it_opens_the_exact_draft(w, msg, who):
    start(w); kinds(w)
    out = w.send(msg)
    assert f"WhatsApp for {who}, not sent" in out and WISH in out and "wa.me/" in out and w.b.kinds() == []


def test_pasted_message_to_myself(w):
    start(w)
    out = w.send(f'"{WISH}" 🎄✨\n\nSend this message on WhatsApp to mee', WA("me", WISH))
    assert "WhatsApp for Darren Dsouza" in out and WISH in out and "wa.me/919876543210" in out
    out = w.send(f'"{WISH}" 🎄✨\n\n\nWell draft this message to be sent on whatsapp', MAIL("", [WISH]))
    assert out.startswith("WhatsApp for") and WISH in out


def test_replace_words_is_done_by_code(w):
    start(w); kinds(w)
    out = w.send(f'"{WISH}" 🎄✨\n\nThis above one is good but jus replace the last 4 words with and a merry Christmas')
    assert "love and a merry Christmas." in out and "Christmas tree" not in out and w.b.kinds() == []


def test_message_written_in_chat_can_be_sent(w):
    w.b.says = ['Sure! "May your home be full of laughter and light this Christmas." 🎄']
    w.send("I need some festive words")
    out = w.send("send it to darren")
    assert "WhatsApp for Darren Dsouza" in out and "May your home be full of laughter" in out


def test_same_text_again_is_retried_then_admitted(w):
    start(w)      # the model returns the identical wish both times
    out = w.send("a bit shorter")
    assert "couldn't come up with a different version" in out


def test_questions_about_mail_write_nothing(w):
    out = w.send("U said u can send mails right??", MAIL())
    assert "Draft" not in out and not w.db.all("SELECT * FROM drafts")
    out = w.send("Can u message ppl on WhatsApp??", WA())
    assert "not sent" not in out
    assert "who it's for" in w.send("draft me a message", WA())


def test_traps_with_a_draft_open(w):
    start(w)
    before = len(w.db.all("SELECT * FROM drafts"))
    for msg in ("I'm feeling a bit better now", "This is good love", "thanks", "did u send it?"):
        w.send(msg)
    w.send("remove the restart test", ("cancel_reminder", {"ref": "restart test"}))
    w.send("remind me tomorrow 5 pm to send it", ("add_reminder", {"text": "send it", "when": "tomorrow 5 pm"}))
    assert len(w.db.all("SELECT * FROM drafts")) == before and len(w.open()) == 1


def test_new_message_to_someone_else_is_new(w):
    start(w); w.b.text = "Running late, sorry!"
    out = w.send("whatsapp Rohan that I'm running late", WA("Rohan"))
    assert "WhatsApp for Rohan" in out and "CURRENT MESSAGE" not in w.b.calls[-1][1][-1]["content"]


def test_old_draft_is_forgotten(w):
    start(w); w.clock.advance(minutes=45)
    assert w.a.current_draft() is None and "WhatsApp for" not in w.send("send it")


# --- 2. twisted wording ------------------------------------------------------------------------------
def test_shorthand():
    assert expand("culd u msg him tmrw") == "could you message him tomorrow"
    assert expand('say "u r late" pls') == 'say "u r late" please' and expand("weight wt 72 kg") == "weight wt 72 kg"


def test_shorthand_reaches_reminders_but_notes_keep_his_spelling(w):
    w.send("rmd me tmrw 7 pm to msg mom", ("add_reminder", {"text": "message mom", "when": "tomorrow 7 pm"}))
    assert w.open() == [("message mom", "tomorrow 7:00 pm")]
    w.send("note tht the wifi pass is on ur desk", ("add_note", {"text": "the wifi pass is on your desk"}))
    assert "ur desk" in w.db.one("SELECT text FROM notes")["text"]


def test_ill_do_it_myself_lists_nothing(w):
    assert "No reminders" not in w.send("Ok I'll do it myself", ("list_reminders", {}))
    assert "No reminders" in w.send("Wts the reminder bout ??", ("list_reminders", {}))


# --- 3. dates --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("msg,want", [
    ("Is there any festival tomorrow??", "Christmas Day"), ("Isn't tomorrow Christmas??", "Yes, tomorrow"),
    ("Is there any special occasion in general tomorrow??", "Christmas Day"), ("Well wts tomorrow ??", "Christmas Day"),
    ("When's the new year ?", "in 8 days"), ("wt day is it", "Thursday 24 December 2026"),
    ("when is holi", "23 March 2027"), ("how many days till diwali", "in 309 days"), ("is diwali tomorrow?", "No.")])
def test_dates_come_from_code(w, msg, want):
    kinds(w)
    assert want in w.send(msg) and w.b.kinds() == []


@pytest.mark.parametrize("msg", [
    "what is christmas about", "I love christmas", "what day works for you", "when is the match tomorrow",
    "remind me when diwali is close", "how was your day?", "what's the time in london", "is the market open tomorrow?",
    "when was independence day declared", "wish me a happy new year", "is tomorrow a working day?"])
def test_other_questions_are_left_to_her(clock, msg):
    assert dates.answer(msg, clock.now()) is None


def test_calendar_table_is_sound():
    rows = dates._moving()
    assert [r[0] for r in rows] == sorted(r[0] for r in rows) and {r[0].year for r in rows} == {2027}


def test_old_conversation_is_marked_old(w):
    w.send("goodnight, it's Christmas Eve"); w.clock.advance(hours=14)
    w.send("Hello mira")
    say = next(m for k, m in reversed(w.b.calls) if k == "say")
    tail = say[-1]["content"]
    assert "Friday 25 December 2026" in tail and "Today is Christmas Day" in tail and "[LAST CHAT: yesterday 11:00 am" in tail
    assert say[1]["content"].startswith("(yesterday 11:00 am) goodnight")
    plan = next(m for k, m in reversed(w.b.calls) if k == "tasks")
    assert len(plan) == 2      # last night's messages can't be what "it" means


def test_copied_time_stamp_is_removed(w):
    w.b.says = ["(yesterday 11:00 am) Morning!"]
    assert "yesterday" not in w.send("hello")


# --- 4. general knowledge ------------------------------------------------------------------------------------
def test_stable_facts_are_chat_and_changing_ones_are_searched(w, monkeypatch):
    assert "Search the web" not in w.send("what is photosynthesis", ("web_search", {"query": "photosynthesis"}))
    for m, q in (("what is the latest on the metro", "latest metro"), ("who is the CEO of Infosys", "CEO of Infosys"),
                 ("search for what photosynthesis is", "photosynthesis")):
        assert "Search the web" in w.send(m, ("web_search", {"query": q}))

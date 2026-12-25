"""One test per problem found in the first run on the real model (24 Dec 2026)."""
from datetime import datetime
import pytest
from test_agent import F, R, w, w_drop  # noqa: F401
from mira.chat import drop_offers
from mira.planner import check
from mira.timeparse import Ask, Exact, parse_when

NOW = datetime.fromisoformat("2026-12-24T11:00:00+05:30")
D = lambda s: datetime.fromisoformat(f"{s}:00+05:30")
T = lambda tool, **a: [{"tool": tool, "args": a}]


def test_model_adds_pm_to_his_nine(w):
    w.send("remind me at 8 pm to revise", R("revise", "8 pm"))
    w.send("make it 9 instead", ("update_reminder", {"ref": "revise", "when": "9pm"}))
    assert w.open() == [("revise", "today 9:00 pm")]


def test_his_words_beat_a_wrong_time_from_the_model(w):
    w.send("remind me at 8 pm to revise", R("revise", "8 pm"))
    w.send("make it 9 instead", ("update_reminder", {"ref": "last", "when": "7 am"}))
    assert w.open() == [("revise", "today 9:00 pm")]


def test_edit_with_two_times_asks(w):
    w.send("remind me at 8 pm to revise", R("revise", "8 pm"))
    out = w.send("move it to 9 pm or 10 pm", ("update_reminder", {"ref": "last", "when": "9:30 pm"}))
    assert "to when?" in out and w.open() == [("revise", "today 8:00 pm")]


def test_remember_question_reaches_chat(w):
    w.b.says = ["Only our recent messages."]
    out = w.send("do you remember what we talked about yesterday?", ("search_notes", {"query": "yesterday"}))
    assert "Mira: Only our recent messages." in out and "No notes" not in out


@pytest.mark.parametrize("said,kept", [
    ("Long day? Take it easy. Want me to remind you to call mom tonight at 7 pm instead of now?", "Long day? Take it easy."),
    ("Ouch. Should I set an alarm?", "Ouch."),
    ("That's rough. Is there a friend you could call?", "That's rough. Is there a friend you could call?"),
    ("Let me know how it goes, will you call him?", "Let me know how it goes, will you call him?"),
    ("Want me to tell you a joke?", "Want me to tell you a joke?")])
def test_empty_offers_are_removed(said, kept):
    assert drop_offers(said) == kept


def test_correction_makes_one_new_reminder(w):
    msg = "set a reminder for 6pm today to call the insurance guy about the claim. actually no, make that 7pm, he gets home late"
    w.send(msg, ("update_reminder", {"ref": "call insurance guy about claim", "when": "7pm today"}))
    assert w.open() == [("call insurance guy about claim", "today 7:00 pm")]


def test_real_edit_stays_an_edit(w):
    w.send("remind me at 8 pm to revise", R("revise", "8 pm"))
    w.send("remind me at 9 pm instead", ("update_reminder", {"ref": "last", "when": "9 pm"}))
    assert w.open() == [("revise", "today 9:00 pm")]


def test_vague_day_is_kept_and_only_the_rest_asked(w):
    out = w.send("remind me about the thing with Karan sometime next week", R("the thing with Karan", ""))
    assert "Which day next week" in out
    w.send("wednesday 5 pm"); assert w.open() == [("the thing with Karan", "Wed 30 Dec, 5:00 pm")]


@pytest.mark.parametrize("text,now,want", [
    ("next week monday 5pm", "2026-12-21T09:00", "2026-12-28T17:00"),   # said on a Monday
    ("next week wednesday 5pm", "2026-12-21T09:00", "2026-12-30T17:00"),
    ("weekend saturday 9 am", "2026-12-24T11:00", "2026-12-26T09:00")])
def test_next_week(text, now, want):
    assert parse_when(text, D(now)) == Exact(D(want))


@pytest.mark.parametrize("text", ["next week", "this weekend", "next month", "weekend 5 pm"])
def test_vague_days_ask(text):
    assert isinstance(parse_when(text, NOW), Ask)


def test_condition_is_explained_even_if_the_model_plans_something_else():
    p = check(T("get_quote", company="Reliance"), "keep an eye on Reliance and remind me if it drops below 2400", NOW)
    assert p.messages and not p.tasks


def test_clear_chat(w):
    w.send("hello there my friend"); w.db.set_state("summary", "old stuff")
    w.send("remind me at 8 pm to revise", R("revise", "8 pm"))
    w.send("/clear"); w.send("yes")
    assert w.db.all("SELECT * FROM messages") == [] and w.t.chat.summary() == "" and len(w.open()) == 1


def test_named_reminder_beats_last(w):
    w.send("remind me at 4 pm for the dentist appointment", R("dentist appointment", "4 pm"))
    w.send("remind me at 8 pm to revise", R("revise", "8 pm"))
    w.send("push the dentist one to friday 4 pm", ("update_reminder", {"ref": "last", "when": "friday 4 pm"}))
    assert w.open() == [("revise", "today 8:00 pm"), ("dentist appointment", "tomorrow 4:00 pm")]


# --- second real run: the checks were blocking natural phrasings -------------------------------
def seed(w, text="revise", when="8 pm"):
    w.t.handle(f"/remind {text} | {when}")


def test_unclear_edit_asks_then_moves(w):
    seed(w)
    out = w.send("no wait, 6 works better", ("update_reminder", {"ref": "'revise'", "when": "6pm"}))
    assert "Move 'revise' to today 6:00 pm?" in out and w.open() == [("revise", "today 8:00 pm")]
    w.send("yes"); assert w.open() == [("revise", "today 6:00 pm")]


def test_chat_that_only_mentions_a_time_changes_nothing(w):
    seed(w)
    w.send("I'll sleep at 9", ("update_reminder", {"ref": "last", "when": "9"}))
    w.send("no"); assert w.open() == [("revise", "today 8:00 pm")]
    out = w.send("long day tomorrow maybe", ("cancel_reminder", {"ref": "last"}))
    assert "Cancel 'revise'" in out and len(w.open()) == 1


def test_other_day_keeps_the_time(w):
    seed(w)
    w.send("push it to tomorrow, same time", ("update_reminder", {"ref": "last", "when": "tomorrow 8pm"}))
    assert w.open() == [("revise", "tomorrow 8:00 pm")]
    w.send("move it to sunday", ("update_reminder", {"ref": "last", "when": "sunday"}))
    assert w.open() == [("revise", "Sun 27 Dec, 8:00 pm")]


def test_day_only_from_the_model_does_not_hide_his_time(w):
    seed(w)
    w.send("move it to sunday 4 pm", ("update_reminder", {"ref": "last", "when": "sunday"}))
    assert w.open() == [("revise", "Sun 27 Dec, 4:00 pm")]
    out = w.send("move it to monday 4ish or 5", ("update_reminder", {"ref": "last", "when": "monday"}))
    assert "to when?" in out and w.open() == [("revise", "Sun 27 Dec, 4:00 pm")]


def test_edit_without_any_reminder_is_dropped(w):
    assert "Mira:" in w.send("6 works better", ("update_reminder", {"ref": "last", "when": "6"}))


def test_quote_questions_but_not_small_talk(w):
    assert "₹" in w.send("is Wipro up or down today", ("get_quote", {"company": "Wipro"}))
    w.quoted.clear(); w.send("Reliance was all anyone talked about at lunch", ("get_quote", {"company": "Reliance"}))
    assert w.quoted == []


def test_keys_are_not_read_or_saved(w):
    n = len(w.b.calls)
    out = w.send("here is my key tvly-dev-abc123def456")
    assert "secret key" in out and len(w.b.calls) == n
    assert "tvly" not in str(w.db.all("SELECT * FROM messages"))


def test_yes_after_a_failure_is_not_improvised(w):
    w.b.plan("price of itc", ("get_quote", {"company": "itc"}))
    from mira.tools import ToolError
    def broken(sym): raise ToolError("No price right now.")
    w.a._quote = broken
    w.send("price of itc"); assert "Nothing is waiting" in w.send("yes")


def test_passing_event_is_not_a_fact(w):
    w.b.facts = {m: [F(f)] for m, f in {
        "I had a call with Rohit today": "Darren called Rohit",
        "I went to St Joseph's for my BCA": "Darren went to St Joseph's for his BCA"}.items()}
    assert w.t.memory.learn("I had a call with Rohit today") == []
    assert len(w.t.memory.learn("I went to St Joseph's for my BCA")) == 1


# --- third real run ---------------------------------------------------------------------------
@pytest.mark.parametrize("msg,want", [("an hour later please", "today 9:00 pm"), ("half an hour earlier", "today 7:30 pm"),
                                      ("make it 20 minutes later", "today 8:20 pm")])
def test_later_counts_from_the_reminder(w, msg, want):
    seed(w)
    w.send(msg, ("update_reminder", {"ref": "last", "when": "4pm"}))
    if w.a.pending_token():
        w.send("yes")
    assert w.open() == [("revise", want)]


def test_last_in_capitals(w):
    seed(w); seed(w, "gym", "7 pm")
    w.send("let's do saturday for that", ("update_reminder", {"ref": "LAST", "when": "saturday"})); w.send("yes")
    assert ("gym", "Sat 26 Dec, 7:00 pm") in w.open()


def test_persona_and_prompts_are_english_only(w):
    w.send("long day")
    text = str([m for k, m in w.b.calls]).lower()
    assert "hinglish" not in text and "[lang" not in text and "always reply in english" in text

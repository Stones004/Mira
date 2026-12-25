from datetime import timedelta
import threading
import pytest
from mira.assistant import Assistant
from mira.db import Database
from mira.reminders import Firing, start_scheduler


class Box:
    def __init__(self, fail=0):
        self.got, self.fail = [], fail

    def __call__(self, row, late):
        if self.fail:
            self.fail -= 1
            raise RuntimeError("network down")
        self.got.append((row["text"], late))


def test_fires_once_on_time(a, clock):
    a.add_reminder("tea", "in 20 min")
    box = Box(); f = Firing(a.reminders, box)
    clock.advance(minutes=19, seconds=59); f.tick(); assert box.got == []
    clock.advance(seconds=1); f.tick(); f.tick()
    assert box.got == [("tea", False)]


def test_overdue_fires_after_restart(tmp_path, clock):
    db = Database(tmp_path / "r.db")
    Assistant(db, clock).add_reminder("tea", "in 20 min"); db.close()
    clock.advance(hours=5)
    db2 = Database(tmp_path / "r.db"); box = Box()
    Firing(Assistant(db2, clock).reminders, box).tick()
    assert box.got == [("tea", True)]
    db2.close()


def test_failed_send_is_retried_and_does_not_block_others(a, clock):
    a.add_reminder("one", "in 1 min"); a.add_reminder("two", "in 1 min")
    clock.advance(minutes=1)
    box = Box(fail=1); f = Firing(a.reminders, box)
    f.tick(); assert box.got == [("two", False)]
    f.tick(); assert box.got == [("two", False), ("one", False)]


def test_cancelled_or_done_never_fires(a, clock):
    a.add_reminder("x", "in 5 min"); a.add_reminder("y", "in 5 min")
    o = a.cancel_reminder("x"); a.choose(o.token, 0); a.done_reminder("y")
    clock.advance(minutes=6); box = Box(); Firing(a.reminders, box).tick()
    assert box.got == []


def test_change_during_send_is_not_overwritten(a, clock):
    a.add_reminder("x", "in 5 min"); clock.advance(minutes=5)
    Firing(a.reminders, lambda row, late: a.snooze_id(row["id"], 60)).tick()
    assert a.reminders.get(1)["status"] == "pending"


def test_nag_stops_at_max(a, clock):
    a.add_reminder("x", "in 5 min"); clock.advance(minutes=5)
    box = Box(); f = Firing(a.reminders, box, nag_minutes=10, nag_max=3)
    for _ in range(10):
        f.tick(); clock.advance(minutes=10)
    assert len(box.got) == 4  # first + 3


def test_scheduler_thread_fires(a, clock):
    a.add_reminder("x", "in 1 min"); done = threading.Event()
    s = start_scheduler(Firing(a.reminders, lambda r, l: done.set()), 1)
    clock.advance(minutes=1)
    assert done.wait(5); s.shutdown()


# --- ambiguity, confirm, undo -------------------------------------------------
def test_add_says_when_and_undoes(a):
    o = a.add_reminder("call mom", "tomorrow 7 pm")
    assert o.message == "Reminder set: 'call mom', tomorrow 7:00 pm."
    assert a.undo(o.undo_id).kind == "done" and a.reminders.open() == []
    assert a.undo(o.undo_id).kind == "error"


def test_ambiguous_time_saves_nothing_until_picked(a):
    o = a.add_reminder("revise", "at 7")
    assert o.options == ["today 7:00 pm", "tomorrow 7:00 am"] and a.reminders.open() == []
    a.choose(o.token, 1)
    assert a._when(a.reminders.open()[0]) == "tomorrow 7:00 am"
    assert a.choose(o.token, 1).kind == "error"  # double tap
    assert len(a.reminders.open()) == 1


def test_stale_and_replaced_options_do_nothing(a, clock):
    o1 = a.add_reminder("a", "at 7"); o2 = a.add_reminder("b", "at 7")
    assert a.choose(o1.token, 0).kind == "error"
    clock.advance(minutes=11)
    assert a.choose(o2.token, 0).kind == "error" and a.reminders.open() == []


def test_option_that_passed_while_waiting(a, clock):
    clock.advance(hours=7, minutes=55)  # 18:55
    o = a.add_reminder("x", "at 7"); clock.advance(minutes=6)
    assert a.choose(o.token, 0).kind == "ask" and a.reminders.open() == []


def test_cancel_needs_yes(a):
    a.add_reminder("x", "7pm")
    o = a.cancel_reminder("x"); assert o.kind == "confirm"
    a.choose(o.token, 1); assert len(a.reminders.open()) == 1
    o = a.cancel_reminder("x"); done = a.choose(o.token, 0)
    assert a.reminders.open() == []
    a.undo(done.undo_id); assert len(a.reminders.open()) == 1


def test_undo_refuses_if_changed_since(a):
    first = a.add_reminder("x", "7pm"); a.update_reminder("last", "8pm")
    assert a.undo(first.undo_id).kind == "error" and len(a.reminders.open()) == 1
    a.undo(); a.undo(); assert a.reminders.open() == []  # newest first works


# --- follow-ups -----------------------------------------------------------------
def test_make_it_8_instead(a):
    a.add_reminder("revise", "7 pm")
    assert a.planner_hint("make it 8 instead") == "LAST: reminder 'revise' today 7:00 pm"
    assert a.planner_hint("how are you") == ""
    assert a.update_reminder("last", "8").message == "Moved 'revise' to today 8:00 pm."


def test_stale_pointer_shows_candidates(a, clock):
    a.add_reminder("revise", "7 pm"); a.add_reminder("gym", "8 pm")
    clock.advance(minutes=11); [a.new_turn() for _ in range(4)]
    o = a.update_reminder("last", "9 pm")
    assert o.kind == "choose" and len(o.options) == 2
    assert a.choose(o.token, 0).message == "Moved 'revise' to today 9:00 pm."


@pytest.mark.parametrize("text", ["", "it", " that ", None])
def test_pronoun_only_reminder_asks(a, text):
    assert a.add_reminder(text, "8 pm").kind == "ask"
    a.add_reminder("revise", "7 pm")
    o = a.add_reminder(text, "8 pm")
    assert o.kind == "choose" and len(a.reminders.open()) == 1
    assert "8:00 pm" in a.choose(o.token, 0).message


def test_numbers_follow_the_list_he_saw(a):
    a.add_reminder("late", "9 pm"); a.list_reminders(); a.add_reminder("early", "5 pm")
    o = a.cancel_reminder("1"); assert "late" in o.message
    assert a.cancel_reminder(7).kind == "choose"


def test_outside_refs_cannot_name_internal_ids(a):
    a.add_reminder("x", "7pm")
    assert a.cancel_reminder("id:1").kind == "choose"


# --- snooze -----------------------------------------------------------------------
def fire(a, clock, *names):
    for n in names:
        a.add_reminder(n, "in 5 min")
    clock.advance(minutes=5); Firing(a.reminders, Box()).tick()


def test_snooze_one_fired(a, clock):
    fire(a, clock, "tea")
    assert a.snooze(20).message == "Snoozed 'tea' to today 11:25 am."


def test_snooze_several_fired_lists_them(a, clock):
    fire(a, clock, "tea", "call"); o = a.snooze(20)
    assert o.kind == "choose" and len(o.options) == 2
    assert "tea" in a.choose(o.token, [i for i, x in enumerate(o.options) if "tea" in x][0]).message


def test_snooze_none_fired_lists_upcoming_and_pushes_back(a):
    a.add_reminder("gym", "6 pm"); o = a.snooze(20)
    assert o.options == ["gym, today 6:00 pm"]
    assert a.choose(o.token, 0).message == "Snoozed 'gym' to today 6:20 pm."


def test_vague_snooze_offers_lengths(a, clock):
    fire(a, clock, "tea"); o = a.snooze(0)
    assert "tea" in a.choose(o.token, 0).message

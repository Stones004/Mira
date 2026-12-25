from datetime import datetime
import pytest
from mira.timeparse import Ask, Choose, Exact, parse_minutes, parse_when

NOW = datetime.fromisoformat("2026-12-24T11:00:00+05:30")  # Thursday
D = lambda s: datetime.fromisoformat(f"{s}:00+05:30")

EXACT = {
    "tomorrow 7 pm": "2026-12-25T19:00", "7pm": "2026-12-24T19:00", "9 am": "2026-12-25T09:00",
    "at 5.30 pm": "2026-12-24T17:30", "7 p.m.": "2026-12-24T19:00", "19:30": "2026-12-24T19:30",
    "09:15": "2026-12-25T09:15", "in 20 min": "2026-12-24T11:20", "20 minutes": "2026-12-24T11:20",
    "in an hour": "2026-12-24T12:00", "in half an hour": "2026-12-24T11:30",
    "in 1 hour 30 min": "2026-12-24T12:30", "1.5 hours": "2026-12-24T12:30",
    "in 3 days": "2026-12-27T11:00", "in 3 days at 5pm": "2026-12-27T17:00",
    "today at 7": "2026-12-24T19:00",           # 7 am has passed, one reading left
    "tonight at 9": "2026-12-24T21:00", "tonight at 1": "2026-12-25T01:00",
    "tomorrow morning at 8": "2026-12-25T08:00", "7 in the evening": "2026-12-24T19:00",
    "noon tomorrow": "2026-12-25T12:00", "midnight": "2026-12-25T00:00",
    "friday 6pm": "2026-12-25T18:00", "thursday 6pm": "2026-12-24T18:00",
    "thursday 9am": "2026-12-31T09:00",         # today's 9 am has passed
    "15 jan 10 am": "2027-01-15T10:00", "jan 15th at 10am": "2027-01-15T10:00",
    "15/1 10am": "2027-01-15T10:00", "3/5/2027 10am": "2027-05-03T10:00",
    "fri 25 dec 6pm": "2026-12-25T18:00", "day after tomorrow 4pm": "2026-12-26T16:00",
}


@pytest.mark.parametrize("text,want", EXACT.items())
def test_exact(text, want):
    assert parse_when(text, NOW) == Exact(D(want))


@pytest.mark.parametrize("text,want", {
    "at 7": ["2026-12-24T19:00", "2026-12-25T07:00"],
    "tomorrow at 7": ["2026-12-25T07:00", "2026-12-25T19:00"],
    "7:30": ["2026-12-24T19:30", "2026-12-25T07:30"],
    "next friday 5pm": ["2026-12-25T17:00", "2027-01-01T17:00"],
    "friday midnight": ["2026-12-25T00:00", "2026-12-26T00:00"],
    "12 tomorrow": ["2026-12-25T00:00", "2026-12-25T12:00"],
}.items())
def test_ambiguous_offers_choices(text, want):
    assert parse_when(text, NOW) == Choose(tuple(D(w) for w in want))


@pytest.mark.parametrize("text", [
    "", "evening", "tomorrow", "next friday", "today at 9 am", "yesterday 5pm", "soon", "25:00",
    "13 pm", "7:75", "31 feb 5pm", "sunday 25 dec 5pm", "in 0 min", "quarter to 8", "7 or 8 pm",
    "tomorrow monday 5pm", "in 99999999999 days", "whenever infosys reports", "every day at 7 pm",
    "not tomorrow 5pm", "kal subah 8 baje", "5 pm 6 pm"])
def test_unclear_asks_instead_of_guessing(text):
    assert isinstance(parse_when(text, NOW), Ask)


def test_moving_keeps_day_and_half():
    base = D("2026-12-26T19:00")
    assert parse_when("8", NOW, base) == Exact(D("2026-12-26T20:00"))
    assert parse_when("8 am", NOW, base) == Exact(D("2026-12-26T08:00"))
    assert parse_when("tomorrow 8pm", NOW, base) == Exact(D("2026-12-25T20:00"))


@pytest.mark.parametrize("text,want", [("20", 20), ("20 min", 20), ("1.5 hours", 90), ("an hour", 60),
                                       ("a bit", None), ("0", None), ("20 bananas", None)])
def test_minutes(text, want):
    assert parse_minutes(text) == want


@pytest.mark.parametrize("text,want", {
    "in twenty minutes": "2026-12-24T11:20", "in a quarter of an hour": "2026-12-24T11:15",
    "in an hour and a half": "2026-12-24T12:30", "the 4th at 9pm": "2027-01-04T21:00",
    "24th at 9pm": "2026-12-24T21:00", "31st 8 am": "2026-12-31T08:00"}.items())
def test_more_phrases(text, want):
    assert parse_when(text, NOW) == Exact(D(want))


@pytest.mark.parametrize("text,want", [
    ("snooze that for like twenty minutes", 20), ("a quarter of an hour", 15), ("delay it by an hour and a half", 90),
    ("give me 10 more minutes", 10), ("2 and a half hours", 150), ("snooze it", None), ("10 min or 20 min", None)])
def test_find_minutes(text, want):
    from mira.timeparse import find_minutes
    assert find_minutes(text) == want

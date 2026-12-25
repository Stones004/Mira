"""Dates and festivals, worked out by code. A 4B model said New Year was two days after 24 December.

answer() replies to plain date questions without the model. calendar_lines() gives the model
ready-made facts for everything else. Festivals that move each year come from data/festivals.csv.
"""
import csv
import re
from datetime import date, datetime, timedelta
from functools import lru_cache

from .config import ROOT
from .text import expand
from .timeparse import DAY_RE, DAYS, MONTH_RE, _calendar

FIXED = {  # (month, day): (name, other names)
    (1, 1): ("New Year's Day", "new year|new years|new year's"),
    (1, 26): ("Republic Day", ""),
    (2, 14): ("Valentine's Day", "valentine|valentines|valentines day"),
    (3, 8): ("International Women's Day", "women's day|womens day"),
    (8, 15): ("Independence Day", ""),
    (9, 5): ("Teachers' Day", "teachers day|teacher's day"),
    (10, 2): ("Gandhi Jayanti", "gandhi's birthday"),
    (10, 31): ("Halloween", ""),
    (11, 14): ("Children's Day", "childrens day"),
    (12, 24): ("Christmas Eve", "xmas eve"),
    (12, 25): ("Christmas Day", "christmas|xmas|x-mas"),
    (12, 31): ("New Year's Eve", "new year eve|new years eve"),
}


@lru_cache(maxsize=1)
def _moving():
    with open(ROOT / "data" / "festivals.csv", encoding="utf-8") as f:
        return [(date.fromisoformat(r["date"]), r["name"], r["other names"], r["moves"]) for r in csv.DictReader(f)]


def last_known_year():
    return max(d.year for d, *_ in _moving())


def occasions(start, end):
    """[(date, name, other names, moves)] from start to end, both included."""
    out = [m for m in _moving() if start <= m[0] <= end]
    for y in range(start.year, end.year + 1):
        for (m, d), (name, other) in FIXED.items():
            if start <= date(y, m, d) <= end:
                out.append((date(y, m, d), name, other, ""))
    return sorted(out, key=lambda o: o[0])


def on(day):
    return [o[1] for o in occasions(day, day)]


def full(day):
    return f"{day:%A} {day.day} {day:%B %Y}"


def away(day, today):
    n = (day - today).days
    return ("today" if n == 0 else "tomorrow" if n == 1 else "yesterday" if n == -1 else
            f"in {n} days" if n > 0 else f"{-n} days ago")


def _line(o, today):
    moon = ", though it can shift by a day with the moon" if o[3] else ""
    return f"{o[1]}: {full(o[0])}, {away(o[0], today)}{moon}"


def calendar_lines(now):
    today = now.date()
    lines = []
    for label, day in (("Today", today), ("Tomorrow", today + timedelta(days=1))):
        lines.append(f"{label}, {full(day)}: {', '.join(on(day)) or 'no festival or special day'}")
    after = occasions(today + timedelta(days=2), today + timedelta(days=366))[:3]
    return lines + [_line(o, today) for o in after]


# --- questions she can answer without the model --------------------------------------------------
LEAD = r"^\W*(?:(?:hey|hi|ok|okay|so|well|and|but|mira|also|btw|please|tell me|do you know|can you tell me)\W+)*"
OTHER_JOB = re.compile(r"\b(?:remind\w*|note|search|google|price|share|stock|market|draft|message|whats\s?app|e-?mail|"
                       r"move|cancel|snooze|wish|write|open|closed|weather|exam|plan|gift|celebrat\w*|feel\w*|love|hate|my|"
                       r"your|we|movie|recipe|when was|when did|declared|started|why|how do|how does|how is|history|meaning)\b", re.I)
QUESTION = re.compile(r"\?|^(?:what|when|which|how many|how long|is|isn'?t|was|are|any|do we have|does)\b", re.I)
OCCASION = re.compile(r"\b(?:festivals?|holidays?|(?:special|important) (?:day|occasion|event)s?|occasions?|celebrations?)\b", re.I)
DATE_WORD = rf"(?:\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{MONTH_RE}(?:\s+\d{{4}})?|{MONTH_RE}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s+\d{{4}})?)"


def _named(text, today):
    """The next time an occasion named in the text comes round, or None. Second value: was one named at all?"""
    best = None
    for o in occasions(date(today.year - 1, 1, 1), date(max(today.year + 1, last_known_year()), 12, 31)):
        names = [n for n in [*o[1].lower().split(" / "), *o[2].split("|")] if n]
        for n in names:
            if re.search(rf"\b{re.escape(n)}(?!\w)", text):
                if best is None or len(n) > best[0]:
                    best = (len(n), o[1])
    if not best:
        return None, False
    coming = [o for o in occasions(today, date(max(today.year + 1, last_known_year()), 12, 31)) if o[1] == best[1]]
    return (coming[0] if coming else None), True


def _day(text, today):
    """The one day the text talks about, or None."""
    if re.search(r"\bday after tomorrow\b", text):
        return today + timedelta(days=2)
    for word, n in (("tomorrow", 1), ("yesterday", -1), ("today", 0), ("tonight", 0)):
        if re.search(rf"\b{word}\b", text):
            return today + timedelta(days=n)
    m = re.search(rf"\b{DATE_WORD}\b", text)
    if m:
        return _calendar(m[0], today)
    m = re.search(rf"\b(next\s+)?({DAY_RE})\b", text)
    if m and not m[1]:   # "next friday" means different days to different people
        i = next(i for i, n in enumerate(DAYS) if n.startswith(m[2][:3]))
        return today + timedelta(days=(i - today.weekday()) % 7 or 7)
    return None


def _span(text, today):
    """(first day, last day, words) for "this week", "next month"..."""
    week = today - timedelta(days=today.weekday())
    first = today.replace(day=1)
    nxt = (first + timedelta(days=32)).replace(day=1)
    if re.search(r"\bnext week\b", text):
        return week + timedelta(days=7), week + timedelta(days=13), "next week"
    if re.search(r"\b(?:this )?week(?:end)?\b", text):
        return today, week + timedelta(days=6), "in the rest of this week"
    if re.search(r"\bnext month\b", text):
        return nxt, (nxt + timedelta(days=32)).replace(day=1) - timedelta(days=1), "next month"
    if re.search(r"\bthis month\b", text):
        return today, nxt - timedelta(days=1), "in the rest of this month"
    return None


def answer(message, now, plans=None):
    """A reply to a plain date, time or festival question, or None to leave it to her.
    plans(day) gives his reminders on that day, for "what's tomorrow"."""
    text = re.sub(LEAD, "", expand(message).lower().replace("’", "'"), flags=re.I).strip()
    today = now.date()
    if not text or len(text.split()) > 14 or OTHER_JOB.search(text) or not QUESTION.search(text):
        return None
    if re.search(rf"^(?:what'?s|what is)?\s*(?:the )?(?:current |exact )?time(?: is it)?(?: right)?(?: now)?\W*$|^what time is it\b[\w ]*\W*$", text):
        return f"It's {now.strftime('%I:%M %p').lstrip('0').lower()} on {full(today)}."

    day = _day(text, today)
    if re.search(r"^what(?:'?s| is| do i have)?\s*(?:on |up |happening |special |there )?(?:for )?(?:today|tomorrow)\W*$", text):
        special = f": {', '.join(on(day))}" if on(day) else ""
        return f"{away(day, today).capitalize()} is {full(day)}{special}." + (f"\n{plans(day)}" if plans else "")

    named, known = _named(text, today)
    if known:
        rel = re.search(r"\b(?:is|isn'?t|was|are)\b.*\b(?:today|tomorrow|yesterday)\b", text)
        if rel and day and not re.match(r"when|how|what", text):
            if named and named[0] == day or any(o in on(day) for o in [named and named[1]]):
                return f"Yes, {away(day, today)}, {full(day)}, is {named[1]}."
            return f"No. {_line(named, today)}." if named else None
        if re.match(r"when\b|how (?:many|long|far)\b|what (?:day|date)\b|what'?s the date\b|which (?:day|date)\b|(?:is|does)\b.*\bwhen\b", text):
            if not named:
                return f"I only have festival dates up to December {last_known_year()}."
            return f"{_line(named, today)}."
        return None

    if OCCASION.search(text):
        span = _span(text, today)
        if day:
            names = on(day)
            head = f"{away(day, today).capitalize()} is {full(day)}" if abs((day - today).days) < 2 else full(day)
            if names:
                return f"{head}: {', '.join(names)}."
            soon = occasions(day + timedelta(days=1), day + timedelta(days=366))
            return f"{head}. No festival or special day on my list." + (f" Next is {_line(soon[0], today)}." if soon else "")
        if span:
            found = occasions(span[0], span[1])
            return ("\n".join(_line(o, today) for o in found) if found else f"Nothing on my list {span[2]}.")
        if re.search(r"\b(?:next|coming|upcoming|soon|when|what|any)\b", text) and not re.search(r"\b(?:is|are) (?:a|an)\b", text):
            return "Coming up:\n" + "\n".join(_line(o, today) for o in occasions(today, today + timedelta(days=366))[:4])
        return None

    if re.search(r"^(?:what|which)(?:'?s| is| was)?\s*(?:the )?(?:day|date|month|year)?\b.*\b(?:date|day|month|year)\b|^what (?:day|date|month|year)\b|^(?:today|tomorrow)'?s? date", text) or \
            re.fullmatch(r"(?:what'?s |what is )?(?:the )?(?:date|day)(?: today)?\W*", text):
        left = re.sub(rf"\b(?:what'?s?|which|is|was|it|the|day|date|month|year|of|on|today'?s?|tomorrow'?s?|yesterday'?s?|now|right|"
                      rf"after|this|current|week|falls?|will|be|does|do|have|{DAY_RE}|{DATE_WORD})\b", " ", text)
        if re.search(r"\w", left):
            return None
        d = day or (None if re.search(rf"\bnext\b|\b{DAY_RE}\b", text) else today)
        if d is None:
            return None
        return f"{away(d, today).capitalize()} is {full(d)}." if abs((d - today).days) < 2 else f"{full(d)}, {away(d, today)}."

    m = re.search(r"^how (?:many days|long|far)\b.*\b(?:until|till|til|to|before|left for|is)\b(.+)", text)
    if m and day and day >= today and not re.search(r"\w", re.sub(
            rf"\b(?:{DATE_WORD}|{DAY_RE}|tomorrow|from|now|the|away|left|are|there|is|today)\b", " ", m[1])):
        return f"{full(day)} is {away(day, today)}."
    return None

"""Turn "tomorrow at 8" or "in 20 min" into a datetime.

Rule: never guess silently. The result is one of
  Exact(when)          one meaning
  Choose(options)      several meanings, show them as buttons
  Ask(question)        something is missing or already past
Any word that isn't understood gives Ask, not a partial guess.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta


@dataclass(frozen=True)
class Exact:
    when: datetime


@dataclass(frozen=True)
class Choose:
    options: tuple[datetime, ...]


@dataclass(frozen=True)
class Ask:
    question: str


DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY_RE = (r"mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?|"
          r"fri(?:day)?|sat(?:urday)?|sun(?:day)?")
MONTH_RE = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
            r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
UNITS = {"m": 1, "h": 60, "d": 1440, "w": 10080}
NUM = r"\d+(?:\.\d+)?"
DUR_RE = re.compile(
    rf"\b(half an|an?|one|{NUM})\s*(minutes?|mins?|m|hours?|hrs?|hr|h|days?|weeks?)\b")
FILLER = {"sometime", "at", "on", "by", "the", "in", "this", "me", "of", "around",
          "after", "from", "now", "and", "to", "for", "o'clock", "oclock", "please"}
PERIODS = {
    "am": r"morning",
    "pm": r"afternoon|evening",
    "night": r"tonight|night",
}
MAX_DAYS = 366 * 5


WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
         "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45,
         "forty-five": 45, "forty": 40, "fifty": 50, "sixty": 60, "ninety": 90}
_HR = r"(?:hours?|hrs?)"


def plain_numbers(s):
    """"twenty minutes" -> "20 minutes", "an hour and a half" -> "90 min"."""
    s = re.sub(rf"\b(?:a\s+)?quarter of an {_HR}\b", "15 min", s, flags=re.I)
    s = re.sub(rf"\b(?:three quarters|3 quarters) of an {_HR}\b", "45 min", s, flags=re.I)
    for w in sorted(WORDS, key=len, reverse=True):
        s = re.sub(rf"\b{w}\b", str(WORDS[w]), s, flags=re.I)
    s = re.sub(rf"\b(an?|one|\d+) {_HR} and a half\b|\b(\d+) and a half {_HR}\b",
               lambda m: f"{int((int(m[1] or m[2]) if (m[1] or m[2]).isdigit() else 1) * 60 + 30)} min", s, flags=re.I)
    s = re.sub(rf"\bhalf (?:an )?{_HR}\b", "30 min", s, flags=re.I)
    return s


def find_minutes(text):
    """The one length of time in a sentence, or None if there is none or more than one."""
    s = re.sub(r"(\d|\ban?|\bone)\s+more\b", r"\1", plain_numbers(text.lower()))
    hits = list(DUR_RE.finditer(s))
    if not hits:
        return None
    joined = all(re.fullmatch(r"\s*(?:and)?\s*", s[a.end():b.start()]) for a, b in zip(hits, hits[1:]))
    return parse_minutes(s[hits[0].start():hits[-1].end()]) if joined else None


def find_when(text, now, base=None):
    """The one time phrase in a sentence that parses fully, in his words, or None."""
    words = [w for w in text.split() if re.search(r"\w", w)]   # a loose "??" is not a word
    best = []
    for size in range(min(8, len(words)), 0, -1):
        for i in range(len(words) - size + 1):
            if any(i < e and b < i + size for b, e in best):
                continue
            part = " ".join(words[i:i + size]).strip(" ,.;!?")
            if part.lower().split()[0] in FILLER - {"in", "after"} or not re.search(r"\d|noon|midnight|hour", part, re.I):
                continue
            if not isinstance(parse_when(part, now, base), Ask):
                best.append((i, i + size))
    return " ".join(words[best[0][0]:best[0][1]]).strip(" ,.;!?") if len(best) == 1 else None


def _calendar(text, today):
    """"15 jan", "jan 15th 2027" or "15/1" (day first). Without a year: the next one still to come."""
    nums = [int(n) for n in re.findall(r"\d+", text)]
    name = re.search(r"[a-z]{3,}", re.sub(r"\d+(?:st|nd|rd|th)", " ", text).replace(" of ", " "))
    if name:
        month = 1 + ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"].index(name[0][:3])
        day, year = nums[0], nums[1:]
    else:
        day, month, year = nums[0], nums[1], nums[2:]
    for y in year or range(today.year, today.year + 9):   # 9 years always holds a 29 February
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if year or d >= today:
            return d
    return None


def _duration(text):
    """(timedelta, has_day_unit, remaining text) or None."""
    total, days, hit = 0.0, False, False

    def eat(m):
        nonlocal total, days, hit
        hit = True
        n = {"half an": 0.5, "a": 1, "an": 1, "one": 1}.get(m[1]) or float(m[1])
        unit = m[2][0]
        days |= unit in "dw"
        total += n * UNITS[unit]
        return " "

    rest = DUR_RE.sub(eat, text)
    return (timedelta(minutes=total), days, rest) if hit else None


def parse_minutes(text: str) -> int | None:
    """"20 min", "1.5 hours" or a bare "20" -> whole minutes."""
    text = plain_numbers(text.lower().strip())
    if re.fullmatch(r"\d+", text):
        return int(text) or None
    d = _duration(text)
    if not d or set(d[2].split()) - FILLER:
        return None
    return round(d[0].total_seconds() / 60) or None


def parse_when(text: str, now: datetime, base: datetime | None = None):
    """`base` is the current due time when moving a reminder: "8" then keeps its day and am/pm."""
    try:
        return _parse(text, now, base)
    except (OverflowError, ValueError):
        return _no()


def _no():
    return Ask("I couldn't work out that time. Try something like 'tomorrow 7 pm' or 'in 20 min'.")


def _parse(text, now, base):
    s = " " + re.sub(r"[,;!?]", " ", plain_numbers(text.lower().strip())).rstrip(". ") + " "
    s = re.sub(r"\b([ap])\.\s?m\b\.?", r"\1m", s)
    if not s.strip():
        return Ask("When should I remind you?")
    if base:
        m = re.fullmatch(r"\s*(\d+) min (later|earlier)\s*", s)
        if m:
            when = base + timedelta(minutes=int(m[1]) * (1 if m[2] == "later" else -1))
            return Exact(when) if when > now else Ask("That time has already passed. When should it be?")
        s = re.sub(r"\b(?:at )?(?:the )?same time\b", " ", s)

    # --- time of day -------------------------------------------------------
    hour = minute = None
    meridiem = None
    is24 = False
    m = re.search(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)\b", s)
    if m:
        hour, minute, meridiem = int(m[1]), int(m[2] or 0), m[3]
        if not 1 <= hour <= 12:
            return _no()
        s = s[:m.start()] + " " + s[m.end():]
    else:
        m = re.search(r"\b(\d{1,2}):(\d{2})\b", s)
        if m:
            hour, minute = int(m[1]), int(m[2])
            is24 = m[1].startswith("0") or hour > 12
            s = s[:m.start()] + " " + s[m.end():]

    period = None
    for key, words in PERIODS.items():
        m = re.search(rf"\b({words})\b", s)
        if m:
            if m[1] == "tonight":
                s = s[:m.start()] + " today " + s[m.end():]
            else:
                s = s[:m.start()] + " " + s[m.end():]
            period = key
            break
    midnight = noon = False
    if re.search(r"\bmidnight\b", s):
        midnight, s = True, re.sub(r"\bmidnight\b", " ", s)
    elif re.search(r"\bnoon\b", s):
        noon, s = True, re.sub(r"\bnoon\b", " ", s)

    # --- durations ---------------------------------------------------------
    offset_date = None
    d = _duration(s)
    if d:
        delta, has_days, s = d
        if delta <= timedelta(0) or delta.days > MAX_DAYS:
            return _no()
        clock_given = hour is not None or period or midnight or noon
        if not clock_given and not re.search(r"\d", s):
            if set(s.split()) - FILLER:
                return _no()
            # Round up to the minute only for display sanity; seconds are dropped.
            return Exact((now + delta).replace(microsecond=0))
        if not has_days or delta.seconds:
            return _no()
        offset_date = (now + delta).date()

    # --- date --------------------------------------------------------------
    date, options = offset_date, None

    def take(pattern):
        nonlocal s
        m = re.search(pattern, s)
        if m:
            s = s[:m.start()] + " " + s[m.end():]
        return m

    found = []
    if re.search(r"\bnext (?:month|year)\b", s):
        return Ask("Which date, and what time?")
    if take(r"\b(?:this |the )?weekend\b"):
        if not re.search(r"\bsat|\bsun", s):
            return Ask("Saturday or Sunday, and what time?")
    if take(r"\bnext week\b"):   # with a weekday: that day in the Monday-to-Sunday week after this one
        m = take(rf"\b({DAY_RE})\b")
        if not m:
            return Ask("Which day next week, and what time?")
        idx = next(i for i, n in enumerate(DAYS) if n.startswith(m[1][:3]))
        found.append(now.date() + timedelta(days=7 - now.weekday() + idx))
    if take(r"\bday after tomorrow\b"):
        found.append((now + timedelta(days=2)).date())
    if take(r"\b(?:tomorrow|tmrw|tmr|tomo)\b"):
        found.append((now + timedelta(days=1)).date())
    if take(r"\btoday\b"):
        found.append(now.date())
    m = (take(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{MONTH_RE}(?:\s+\d{{4}})?\b")
         or take(rf"\b{MONTH_RE}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s+\d{{4}})?\b")
         or take(r"\b\d{1,2}/\d{1,2}(?:/\d{4})?\b"))
    if m:
        day = _calendar(m[0], now.date())
        if not day:
            return _no()
        found.append(day)
    m = take(r"\b(\d{1,2})(?:st|nd|rd|th)\b")   # "the 4th": the next one still to come
    if m:
        day = now.date()
        for _ in range(62):
            day_ok = day.day == int(m[1])
            if day_ok:
                break
            day += timedelta(days=1)
        if not day_ok:
            return _no()
        found.append(day)
    m = take(rf"\b(next\s+)?({DAY_RE})\b")
    if m:
        idx = next(i for i, n in enumerate(DAYS) if n.startswith(m[2][:3]))
        ahead = (idx - now.weekday()) % 7
        first = now.date() + timedelta(days=ahead or 7)
        if m[1]:
            if ahead == 0:
                found.append(first)
            else:  # "next Friday" means different things to different people
                options = [first, first + timedelta(days=7)]
        elif found:
            if any(f.weekday() != idx for f in found):
                return Ask(f"That date isn't a {DAYS[idx].title()}. Which day did you mean?")
        else:
            found.append(now.date() if ahead == 0 else first)
            weekday_today = ahead == 0
    else:
        weekday_today = False
    if not m or m[1] or ahead:
        weekday_today = False
    if len(set(found)) > 1 or (found and (options or date)):
        return _no()
    if found:
        date = found[0]

    # --- bare hour ("at 7") --------------------------------------------------
    if hour is None and not midnight and not noon:
        m = take(r"\b(\d{1,2})\b")
        if m:
            hour, minute = int(m[1]), 0
            is24 = hour > 12 or hour == 0
    if set(s.split()) - FILLER:
        return _no()
    if hour is not None and (hour > 23 or minute > 59 or midnight or noon):
        return _no()

    if hour is None and not midnight and not noon:
        if base and (date or options) and not period:   # moved to another day: keep its time
            hour, minute, is24 = base.hour, base.minute, True
        elif period or date or options:
            return Ask("What time?")
        else:
            return _no()

    # --- combine -------------------------------------------------------------
    explicit_date = date is not None or options is not None
    days = options or [date or (base.date() if base else now.date())]

    def at(day, h, mi=0, plus=0):
        return datetime.combine(day + timedelta(days=plus), time(h, mi), now.tzinfo)

    def candidates(day):
        if noon:
            return [at(day, 12)]
        if midnight:
            # "today midnight" is the coming one; "Friday midnight" could be either end
            if not explicit_date or day == now.date():
                return [at(day, 0, 0, 1)]
            return [at(day, 0), at(day, 0, 0, 1)]
        if is24:
            return [at(day, hour, minute)]
        h12 = hour % 12
        am, pm = at(day, h12, minute), at(day, h12 + 12, minute)
        if meridiem:
            return [am if meridiem == "am" else pm]
        if period == "am":
            return [am, pm] if hour == 12 else [am]
        if period == "pm":
            return [pm]
        if period == "night":
            if hour == 12 or hour < 5:
                return [at(day, h12, minute, 1)]  # after midnight, so the next calendar day
            return [pm]
        if base and not explicit_date:
            return [am if base.hour < 12 else pm]
        return [am, pm]

    opts = [c for day in days for c in candidates(day)]
    future = [c for c in opts if c > now]
    if not explicit_date:
        # No day given: each reading means its next occurrence.
        future = [c if c > now else c + timedelta(days=1) for c in opts]
        future = [c for c in future if c > now]
    elif weekday_today and not future:
        future = [c + timedelta(days=7) for c in opts]
    future = sorted(set(future))
    if not future:
        return Ask("That time has already passed. When should it be?")
    if (future[0] - now).days > MAX_DAYS:
        return _no()
    return Exact(future[0]) if len(future) == 1 else Choose(tuple(future))

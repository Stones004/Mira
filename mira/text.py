"""Small text checks shared by the planner guards and the memory step."""
import re

from rapidfuzz import fuzz

MONTHS = ("january february march april june july august september october november december "
          "jan feb apr jun jul aug sep sept oct nov dec").split()  # "may"/"mar" are too ambiguous
SMALL = set("""a an the of to for in on at by is am are was were be been do does did has have had i me my mine
you your he she it its they them we us our this that these those and or but so if then with from about as
not no yes will would can could should just please also too""".split())


def tokens(s):
    """Lowercase words. "7 pm", "7pm" and "7 p.m." all become 7pm."""
    s = s.lower().replace("’", "'")
    s = re.sub(r"(\d)\s*([ap])\.?\s?m\b\.?", r"\1\2m", s)
    return re.findall(r"[a-z\u0900-\u097f]+(?:'[a-z]+)?|\d+(?:[.:]\d+)*(?:[ap]m)?", s)


def content(s):
    return [t for t in tokens(s) if t not in SMALL and not t.endswith("'s") or t[:1].isdigit()] or tokens(s)


def digits(s):
    return set(re.findall(r"\d+", s))


def new_numbers(output, source):
    """Digits or month names in the output that he never gave."""
    out = set(tokens(output))
    src = set(tokens(source))
    found = digits(output) - digits(source)
    months = {m[:3] for m in MONTHS if m in src}
    return found | {m for m in MONTHS if m in out and m[:3] not in months}


def has_word(word, words):
    return any(word == w or (min(len(word), len(w)) >= 4 and
                             (fuzz.ratio(word, w) >= 80 or w.startswith(word) or word.startswith(w)))
               for w in words)


def rephrased(a, b, now, base=None):
    """True if two time phrases mean exactly the same thing."""
    from .timeparse import Ask, parse_when
    x, y = parse_when(a, now, base), parse_when(b, now, base)
    return not isinstance(x, Ask) and x == y


def overlap(output, source):
    """Share of the output's content words that appear in the source."""
    out, src = content(output), tokens(source)
    return sum(has_word(w, src) for w in out) / len(out) if out else 0.0


def looks_pasted(s):
    """Forwarded or copied text is other people's words: not planned from, not learned from."""
    return (len(s.split()) > 400 or
            bool(re.search(r"^\s*(from|subject|to|sent|cc)\s*:|forwarded message|^\s*>|wrote:\s*$",
                           s, re.I | re.M)))


def drop_quotes(s):
    """Removes quoted speech, which may be someone else talking."""
    return re.sub(r"\"[^\"]{8,}\"|“[^”]{8,}”|(?<!\w)'(?:[^']|(?<=\w)'(?=\w)){8,}'(?!\w)", " … ", s)


def clean_line(s, limit=200):
    """For text from the web: one line, no invisible or control characters."""
    s = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\x00-\x1f\x7f]", " ", s or "")
    s = " ".join(s.split())
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"

"""One matcher for company names, contacts and reminders.

  Match(one item)      safe to use, and the caller always shows which one it was
  Options(few items)   ambiguous or only roughly similar, show as buttons
  NoMatch()

A Match needs every word he typed to be found in exactly one item. Anything looser
becomes Options, so a wrong silent pick needs a typo that lands on a different real name.
"""
import csv
import re
from dataclasses import dataclass
from pathlib import Path

from rapidfuzz import fuzz

STOP = {"the", "a", "an", "one", "ltd", "limited", "of", "my", "to", "about", "share",
        "shares", "stock", "price", "company", "reminder"}
WORD_OK = 80      # provisional: set by judgement, not tuned on real messages yet
SUGGEST = 60      # provisional


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    names: tuple[str, ...]


@dataclass(frozen=True)
class Match:
    item: Item


@dataclass(frozen=True)
class Options:
    items: tuple[Item, ...]


@dataclass(frozen=True)
class NoMatch:
    pass


def norm(s):
    s = re.sub(r"\.(ns|bo)\b", "", s.lower())
    return " ".join(re.sub(r"[^\w\s]", " ", s.replace("&", " and ")).split())


def _words(s):
    words = norm(s).split()
    return [w for w in words if w not in STOP] or words


def _word_score(q, name_words):
    best = 0
    for w in name_words:
        # Short words such as TCS and ITC are too easy to confuse, so they must be exact.
        score = 100 if q == w else (0 if min(len(q), len(w)) <= 3 else fuzz.ratio(q, w))
        best = max(best, score)
    return best


def resolve(query, items, learned=None, limit=5):
    q = norm(query)
    if not q:
        return NoMatch()
    by_key = {i.key: i for i in items}
    if learned and learned.get(q) in by_key:
        return Match(by_key[learned[q]])
    exact = [i for i in items if q in {norm(n) for n in i.names}]
    if len(exact) == 1:
        return Match(exact[0])
    if exact:
        return Options(tuple(exact[:limit]))

    qw = _words(query)
    full, rough = [], []
    for i in items:
        best_min = best_avg = 0
        for n in i.names:
            scores = [_word_score(w, _words(n)) for w in qw]
            best_min = max(best_min, min(scores))
            best_avg = max(best_avg, sum(scores) / len(scores), fuzz.ratio(q, norm(n)))
        if best_min >= WORD_OK:
            full.append((best_avg, i))
        elif best_avg >= SUGGEST:
            rough.append((best_avg, i))
    if len(full) == 1:
        return Match(full[0][1])
    pool = full or rough
    if not pool:
        return NoMatch()
    pool.sort(key=lambda p: (-p[0], p[1].label))
    return Options(tuple(i for _, i in pool[:limit]))


class Aliases:
    """Names he taught by tapping an option. Only ever learned from his own choice."""

    def __init__(self, db):
        self.db = db

    def get(self, kind):
        return {r["alias"]: r["target"] for r in
                self.db.all("SELECT alias, target FROM aliases WHERE kind=?", (kind,))}

    def learn(self, kind, typed, key):
        if norm(typed):
            with self.db.tx() as c:
                c.execute("INSERT OR REPLACE INTO aliases VALUES (?,?,?)", (kind, norm(typed), key))

    def forget(self, kind, typed):
        with self.db.tx() as c:
            return c.execute("DELETE FROM aliases WHERE kind=? AND alias=?",
                             (kind, norm(typed))).rowcount > 0


def load_tickers(path: Path):
    with open(path, encoding="utf-8", newline="") as f:
        # Indices such as ^NSEI have no .NS ending.
        full = lambda s: s if s.startswith("^") else f"{s}.NS"
        return [Item(full(r["symbol"]), f"{r['name']} ({full(r['symbol'])})",
                     (r["symbol"], r["name"], *filter(None, r["aliases"].split("|"))))
                for r in csv.DictReader(f)]


def contact_items(db, need=""):
    """need: only contacts that have an 'email' or a 'phone'."""
    return [Item(str(r["id"]), f"{r['name']} <{r['email'] or '+' + r['phone']}>", (r["name"], r["email"] or r["name"]))
            for r in db.all("SELECT * FROM contacts ORDER BY name") if not need or r[need]]

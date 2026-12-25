"""Long-term facts. A side channel: runs after the reply, never delays it.

The model suggests facts from ONE message of his. Code decides what is kept.
"""
import json
import logging
import re

from rapidfuzz import fuzz

from .brain import BrainError
from .clock import to_db
from .text import content, digits, drop_quotes, has_word, looks_pasted, new_numbers, tokens

log = logging.getLogger("mira")
CATEGORIES = ["personal", "work", "study", "finance", "preferences", "people"]

PROMPT = """You pick out lasting facts about Darren from one message he wrote. Output JSON.

Save only things he states about himself or people in his life that will still matter in a month: \
where he lives, work, studies, family and friends' names, likes and dislikes, long-term plans, fixed dates.
Do save, even when said in passing: what to call him, what he studies or is working on, what he likes or \
dislikes, and how or when he prefers to do things.
Do NOT save: moods or feelings, what he did or ate today, questions, jokes, requests and commands, \
guesses ("might", "maybe"), or anything someone else said.

For each fact:
- content: one short English sentence starting with "Darren". Use only details from the message. Copy names, \
numbers and dates exactly. Never add or work out a date.
- category: personal, work, study, finance, preferences or people.
- sensitive: true for health, money amounts, religion, politics or relationships.
- replaces: the number of the known fact this one corrects or updates, otherwise 0.
If a known fact already says it, leave it out. Most messages have nothing to save: return {"facts": []}.

Example. Message: "ugh long day. btw I switched to the data team last week"
Output: {"facts": [{"content": "Darren works on the data team", "category": "work", "sensitive": false, "replaces": 0}]}
Example. Message: "extra chillies please, I love spicy food"
Output: {"facts": [{"content": "Darren likes spicy food", "category": "preferences", "sensitive": false, "replaces": 0}]}"""

SCHEMA = {"type": "object", "required": ["facts"], "properties": {"facts": {"type": "array", "items": {
    "type": "object", "required": ["content", "category", "sensitive", "replaces"], "properties": {
        "content": {"type": "string"}, "category": {"type": "string", "enum": CATEGORIES},
        "sensitive": {"type": "boolean"}, "replaces": {"type": "integer"}}}}}}

RELATIVE = re.compile(r"\b(today|tonight|tomorrow|yesterday|now|this (?:week|morning|evening|month)|"
                      r"next (?:week|month)|last (?:week|night)|recently)\b", re.I)
PASSING = re.compile(r"\b(?:today|tonight|yesterday|last night|this (?:morning|afternoon|evening)|just now)\b", re.I)
EVENT = re.compile(r"^Darren (?:had|has had|called|met|spoke|talked|ate|drank|watched|went|visited|saw|bought|woke|slept)\b", re.I)
MOOD = re.compile(r"\b(feels?|feeling|tired|exhausted|sad|lonely|upset|angry|stress(?:ed)?|anxious|bored|"
                  r"happy|excited|worried|only one who)\b", re.I)
SECRET = re.compile(r"\b(password|passcode|otp|pin|cvv)\b|(?:\d[ -]?){9,}", re.I)
SENSITIVE = re.compile(r"\b(health|doctor|hospital|medic\w+|diagnos\w+|allerg\w+|therap\w+|salary|loan|debt|"
                       r"income|religio\w+|politic\w+|girlfriend|boyfriend|breakup|divorce\w*)\b", re.I)
TOPIC = {
    "work": "work job office manager boss team client meeting project colleague internship salary",
    "study": "study exam thesis college university class course assignment professor revise paper semester",
    "finance": "stock share shares invest investment portfolio price market money bank mutual fund budget",
    "people": "mom dad mother father sister brother friend family flatmate cousin girlfriend wife",
    "personal": "home live lives moved birthday bike gym weekend trip",
}


def check_fact(fact, message, known):
    """None if the fact may be saved, else the reason it may not."""
    text = " ".join(str(fact.get("content", "")).split())
    said = drop_quotes(message)
    if not 2 <= len(tokens(text)) <= 40:
        return "empty or too long"
    if SECRET.search(text):
        return "looks like a password or an account number"
    if new_numbers(text, said):
        return "contains a number or month he didn't write"
    if RELATIVE.search(text):
        return "tied to a passing moment"
    if EVENT.search(text) and PASSING.search(said):
        return "something that happened today, not a lasting fact"
    if MOOD.search(text):
        return "a mood, not a fact"
    src = tokens(said)
    names = [t.lower() for t in re.findall(r"(?<!^)\b[A-Z][a-z]+", text) if t != "Darren"]
    if any(not has_word(n, src) for n in names):
        return "names something he didn't mention"
    own = [w for w in content(text) if not w.startswith("darren")]
    if not any(has_word(w, src) for w in own):
        return "not found in his message"
    for k in known:
        if digits(k["content"]) == digits(text) and fuzz.token_sort_ratio(k["content"].lower(), text.lower()) >= 92:
            return "already known"
    return None


class Memory:
    def __init__(self, db, clock, brain):
        self.db, self.clock, self.brain = db, clock, brain

    def all(self):
        return self.db.all("SELECT * FROM facts WHERE superseded_by IS NULL ORDER BY category, id")

    # --- reading ---------------------------------------------------------------
    def relevant(self, message, limit=12):
        """Preferences, plus facts on the message's topic or sharing a word with it.
        A sensitive fact needs a shared word."""
        words = tokens(message)
        topics = {c for c, keys in TOPIC.items() if any(has_word(w, keys.split()) for w in words)}
        scored = []
        for f in self.all():
            shared = sum(has_word(w, words) for w in content(f["content"]) if not w.startswith("darren"))
            score = 3 * shared
            if not f["sensitive"]:
                score += 2 * (f["category"] in topics) + (f["category"] == "preferences")
            if score:
                scored.append((-score, -f["id"], f["content"]))
        return [c for _, _, c in sorted(scored)[:limit]]

    # --- learning ----------------------------------------------------------------
    def suggest(self, message):
        """The model's raw suggestions, and the numbered facts it was shown."""
        words = tokens(message)
        known = sorted(self.all(), key=lambda f: (-sum(has_word(w, words) for w in content(f["content"])),
                                                 -f["id"]))[:15]
        listing = "\n".join(f"{n}. {f['content']}" for n, f in enumerate(known, 1)) or "(none)"
        r = self.brain.chat([{"role": "system", "content": PROMPT},
                             {"role": "user", "content": f"KNOWN FACTS:\n{listing}\n\nMESSAGE:\n{message}"}],
                            temperature=0, max_tokens=300, schema=SCHEMA)
        try:
            facts = json.loads(r.text)["facts"]
            assert isinstance(facts, list)
        except (ValueError, KeyError, TypeError, AssertionError) as e:
            raise BrainError("The memory step returned unusable output.") from e
        return [f for f in facts if isinstance(f, dict)], known

    def learn(self, message):
        """Returns the lines saved, for showing to him."""
        if len(tokens(message)) < 3 or looks_pasted(message):
            return []
        said = drop_quotes(message)
        facts, shown = self.suggest(said)
        saved = []
        for f in facts[:3]:
            reason = check_fact(f, message, self.all())
            if reason:
                log.info("Fact not saved (%s)", reason)
                continue
            text = " ".join(f["content"].split())
            category = f.get("category") if f.get("category") in CATEGORIES else "personal"
            n = f.get("replaces")
            old = shown[n - 1] if isinstance(n, int) and 1 <= n <= len(shown) else None
            if old and not (old["category"] == category or
                            any(has_word(w, tokens(old["content"])) for w in content(text)
                                if not w.startswith("darren"))):
                old = None  # unrelated: keep both rather than lose one
            self.save(text, category, bool(f.get("sensitive")) or bool(SENSITIVE.search(text)),
                      old["id"] if old else None)
            saved.append(text + (f" (was: {old['content']})" if old else ""))
        return saved

    def save(self, text, category, sensitive=False, replaces=None):
        now = to_db(self.clock.now())
        with self.db.tx() as c:
            fid = c.execute("INSERT INTO facts (category, content, sensitive, created_at, updated_at) "
                            "VALUES (?,?,?,?,?)", (category, text, int(sensitive), now, now)).lastrowid
            if replaces:
                c.execute("UPDATE facts SET superseded_by=?, updated_at=? WHERE id=?", (fid, now, replaces))
        return fid

    # --- /memory -------------------------------------------------------------------
    def listing(self):
        rows = self.all()
        self.db.set_state("last_facts", [r["id"] for r in rows])
        if not rows:
            return "I haven't saved anything about you yet."
        return "\n".join(f"{n}. [{r['category']}{', sensitive' if r['sensitive'] else ''}] {r['content']}"
                         for n, r in enumerate(rows, 1))

    def by_number(self, n):
        ids = self.db.get_state("last_facts", [])
        return self.db.one("SELECT * FROM facts WHERE id=? AND superseded_by IS NULL",
                           (ids[n - 1],)) if 1 <= n <= len(ids) else None

    def edit(self, fid, text):
        with self.db.tx() as c:
            c.execute("UPDATE facts SET content=?, updated_at=? WHERE id=?",
                      (" ".join(text.split()), to_db(self.clock.now()), fid))

    def forget(self, fid):
        """Deletes the fact and the older versions it replaced."""
        with self.db.tx() as c:
            c.execute("""WITH RECURSIVE old(id) AS (
                           SELECT ? UNION SELECT f.id FROM facts f JOIN old ON f.superseded_by = old.id)
                         DELETE FROM facts WHERE id IN (SELECT id FROM old)""", (fid,))

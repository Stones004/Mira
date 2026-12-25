"""What the planner (B6) and the Telegram buttons (B7) will call.

Every method returns an Outcome. When something is ambiguous it holds options; the
choice comes back through choose(token, index). IDs live here and are never shown to
or written by the model.
"""
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import drafts
from .clock import from_db, nice, to_db
from .reminders import Reminders
from .resolver import Aliases, Item, Match, NoMatch, Options, contact_items, resolve
from .text import content, digits, expand, has_word, tokens
from .timeparse import Ask, Choose, Exact, parse_when
from .tools import ToolError, fetch_quote, quote_line, read_results, search_key, web_search, whatsapp_link, write_email, write_text

FIRED_WINDOW_MIN = 30
RECENT_MIN, RECENT_TURNS = 10, 3
DRAFT_MIN = 30
PENDING_MIN = 10
KEEP_ACTIONS_DAYS = 2          # the undo log holds copies of text, so it is short-lived
TABLES = {"reminder": "reminders", "note": "notes"}
_YES = (r"y|yes+|yeah|yea|yep|yup|ya|sure|ok|okay|alright|sounds good|go ahead|go for it|(?:let'?s )?do it|please do|"
        r"yes do it|confirm|correct|right")
_NO = r"n|no|nope|nah|don'?t|cancel|leave it|never ?mind|not now|skip"
YES = re.compile(rf"^\W*(?:{_YES})(?:\W+(?:{_YES}|please|thanks|mira))*\W*$", re.I)
NO = re.compile(rf"^\W*(?:{_NO})(?:\W+(?:{_NO}|thanks|thank you|please|mira))*\W*$", re.I)
ORDINALS = {"first": 0, "1st": 0, "second": 1, "2nd": 1, 
            "third": 2, "3rd": 2, "fourth": 3, "4th": 3, "fifth": 4, "5th": 4}
PICK_FILLER = {"the", "one", "please", "option", "number", "no", "i", "mean", "meant", "at"}
POINTER_WORDS = re.compile(
    r"\b(it|that|this one|instead|actually|same|change|make it|move it|cancel|undo)\b|^\s*no\b",
    re.I)
PRONOUN_ONLY = re.compile(r"^\W*(it|that|this|them|same)?\W*$", re.I)


@dataclass
class Outcome:
    kind: str                      # done | choose | confirm | ask | list | error
    message: str
    options: list[str] = field(default_factory=list)
    token: str | None = None       # identifies the options, so stale buttons can't act
    undo_id: int | None = None
    history: str | None = None     # what later prompts see instead of the message
    draft: bool = False            # shows a draft, so she adds no remark of her own
    link: str = ""                 # opened by his own tap: (button text is fixed by the front end)


class Assistant:
    def __init__(self, db, clock, brain=None, tickers=(), quote=fetch_quote, search=web_search,
                 memory=None):
        self.db, self.clock, self.brain = db, clock, brain
        self.reminders = Reminders(db, clock)
        self.aliases = Aliases(db)
        self.tickers, self._quote, self._search = list(tickers), quote, search
        self.memory = memory
        with db.tx() as c:
            c.execute("DELETE FROM actions WHERE created_at<?",
                      (to_db(clock.now() - timedelta(days=KEEP_ACTIONS_DAYS)),))

    # --- turns, pending choices ----------------------------------------------
    def new_turn(self):
        self.db.set_state("turn", self.turn + 1)

    @property
    def turn(self):
        return self.db.get_state("turn", 0)

    def _offer(self, message, choices, kind="choose"):
        """choices: list of (label, method name, args)."""
        token = secrets.token_hex(4)
        self.db.set_state("pending", {
            "token": token, "at": to_db(self.clock.now()),
            "kind": kind, "message": message, "labels": [label for label, _, _ in choices],
            "calls": [[method, args] for _, method, args in choices]})
        return Outcome(kind, message, [label for label, _, _ in choices], token)

    def pending_token(self):
        p = self.db.get_state("pending")
        if not p:
            return None
        age = self.clock.now() - from_db(p["at"], self.clock.tz)
        return p["token"] if age <= timedelta(minutes=PENDING_MIN) else None

    def choose(self, token, index):
        if not token or token != self.pending_token():
            return Outcome("error", "Those options have expired. Ask me again.")
        calls = self.db.get_state("pending")["calls"]
        if not 0 <= index < len(calls):
            return Outcome("error", f"Pick a number from 1 to {len(calls)}.")
        self.db.set_state("pending", None)
        method, args = calls[index]
        return getattr(self, method)(*args)

    def _ask(self, question, what, method, args):
        """Asks for one missing detail. `args` holds "?" where his answer belongs."""
        self.db.set_state("pending", {
            "token": secrets.token_hex(4), "at": to_db(self.clock.now()), "kind": "ask",
            "message": question, "what": what, "labels": [], "calls": [[method, args]]})
        return Outcome("ask", question)

    def drop_pending(self):
        """Clears whatever was waiting and returns its question, or None."""
        p = self.db.get_state("pending") if self.pending_token() else None
        self.db.set_state("pending", None)
        return p["message"] if p else None

    def answer(self, message):
        """Uses a typed reply on the waiting question. None if it isn't an answer to it."""
        if not self.pending_token():
            return None
        p = self.db.get_state("pending")
        words = tokens(message)
        short = len(words) <= 4
        if p["kind"] == "ask":
            if NO.match(message):
                self.db.set_state("pending", None)
                return self._nothing()
            value = self._read_answer(p["what"], message)
            if value is None:
                return None
            method, args = p["calls"][0]
            self.db.set_state("pending", None)
            return getattr(self, method)(*[value if a == "?" else a for a in args])
        n = len(p["calls"])
        if p["kind"] == "confirm" and YES.match(message):
            return self.choose(p["token"], 0)
        if NO.match(message):
            self.db.set_state("pending", None)
            return self._nothing()
        if p["kind"] == "confirm":
            return None
        m = re.fullmatch(r"\W*(\d)\W*", message)
        if m and 1 <= int(m[1]) <= n:
            return self.choose(p["token"], int(m[1]) - 1)
        picks = {ORDINALS[w] for w in words if w in ORDINALS}
        if short and len(picks) == 1 and max(picks) < n:
            return self.choose(p["token"], picks.pop())
        wanted = [w for w in words if w not in PICK_FILLER]
        if wanted and len(wanted) <= 4:
            hits = [i for i, label in enumerate(p["labels"])
                    if all(self._in_label(w, label) for w in wanted)]
            if len(hits) == 1:
                return self.choose(p["token"], hits[0])
            if len(hits) > 1:
                return Outcome(p["kind"], p["message"], p["labels"], p["token"])
        return None

    @staticmethod
    def _in_label(word, label):
        words = tokens(label)
        return (word in words or has_word(word, [w for w in words if len(w) >= 4]) and len(word) >= 4
                or word in ("am", "pm") and any(w.endswith(word) and w[0].isdigit() for w in words))

    def _read_answer(self, what, message):
        text = " ".join(message.split())
        if what == "when" or what.startswith("after:"):
            text = expand(text)
        if what == "when":
            return text if not isinstance(parse_when(text, self.clock.now()), Ask) else None
        if what.startswith("after:"):
            ok = [t for t in (text, f"{what[6:]} {text}") if not isinstance(parse_when(t, self.clock.now()), Ask)]
            return text if ok else None
        if what == "symbol":
            t = text.upper().removesuffix(".NS")
            return t if re.fullmatch(r"[A-Z0-9&-]{1,15}", t) else None
        return text if 0 < len(text.split()) <= 15 and not text.endswith("?") else None

    def _nothing(self):
        return Outcome("done", "Okay, left as it is.")

    # --- action log, undo ------------------------------------------------------
    def _row(self, entity, rid):
        return self.db.one(f"SELECT * FROM {TABLES[entity]} WHERE id=?", (rid,))

    def _logged(self, tool, rid, change, entity="reminder"):
        with self.db.tx() as c:
            before = self._row(entity, rid) if rid else None
            rid = change() if rid is None else (change(), rid)[1]
            after = self._row(entity, rid)
            aid = c.execute(
                "INSERT INTO actions (tool, entity, entity_id, before, after, created_at, turn) "
                "VALUES (?,?,?,?,?,?,?)",
                (tool, entity, rid, json.dumps(before) if before else None,
                 json.dumps(after) if after else None, to_db(self.clock.now()), self.turn)).lastrowid
        return rid, aid

    def undo(self, action_id=None):
        a = (self.db.one("SELECT * FROM actions WHERE id=?", (action_id,)) if action_id else
             self.db.one("SELECT * FROM actions WHERE undone=0 ORDER BY id DESC LIMIT 1"))
        if not a:
            return Outcome("error", "Nothing to undo.")
        if a["undone"]:
            return Outcome("error", "That was already undone.")
        table = TABLES[a["entity"]]
        old = json.loads(a["before"]) if a["before"] else None
        after = json.loads(a["after"]) if a["after"] else None
        row = self._row(a["entity"], a["entity_id"])
        if row != after:
            return Outcome("error", f"'{(after or old)['text']}' has changed since then, so I left it alone.")
        with self.db.tx() as c:
            if old is None:
                c.execute(f"DELETE FROM {table} WHERE id=?", (row["id"],))
                msg = f"Undone. '{row['text']}' is no longer {'set' if a['entity'] == 'reminder' else 'saved'}."
            elif row is None:
                c.execute(f"INSERT INTO {table} ({', '.join(old)}) VALUES ({', '.join('?' * len(old))})",
                          list(old.values()))
                msg = f"Undone. '{old['text']}' is back."
            else:
                cols = [k for k in old if k != "id"]
                c.execute(f"UPDATE reminders SET {', '.join(k + '=?' for k in cols)} WHERE id=?",
                          [old[k] for k in cols] + [old["id"]])
                state = "" if old["status"] == "pending" else f" ({old['status']})"
                msg = f"Undone. '{old['text']}' is back to {self._when(old)}{state}."
            c.execute("UPDATE actions SET undone=1 WHERE id=?", (a["id"],))
        return Outcome("done", msg)

    def last_reminder(self, recent_only=True):
        """The reminder he most recently touched, if it is still open."""
        a = self.db.one("SELECT * FROM actions WHERE undone=0 AND entity='reminder' "
                        "ORDER BY id DESC LIMIT 1")
        if not a:
            return None
        if recent_only:
            age = self.clock.now() - from_db(a["created_at"], self.clock.tz)
            if age > timedelta(minutes=RECENT_MIN) and self.turn - a["turn"] > RECENT_TURNS:
                return None
        row = self.reminders.get(a["entity_id"])
        return row if row and row["status"] in ("pending", "fired") else None

    def planner_hint(self, message):
        """One line of context for follow-ups such as 'make it 8 instead', else ''."""
        row = self.last_reminder() if POINTER_WORDS.search(message) else None
        return f"LAST: reminder '{row['text'][:60]}' {self._when(row)}" if row else ""

    # --- reminders ---------------------------------------------------------------
    def _when(self, row):
        return nice(self.reminders.due(row), self.clock.now())

    def _label(self, row):
        fired = " (went off)" if row["status"] == "fired" else ""
        return f"{row['text']}, {self._when(row)}{fired}"

    def _iso(self, dt):
        return dt.isoformat()

    def add_reminder(self, text, when):
        text = " ".join((text or "").split())
        if PRONOUN_ONLY.match(text):
            last = self.last_reminder()
            if last:
                return self._offer(
                    f"Change '{last['text']}', or is this a new reminder?",
                    [(f"Change '{last['text']}'", "update_reminder", ["last", when]),
                     ("New reminder", "_ask_text", [when])])
            return self._ask_text(when)
        r = parse_when(when or "", self.clock.now())
        if isinstance(r, Ask):
            if (when or "").strip():  # keep a day he already gave: "tomorrow" + "7 pm"
                return self._ask(r.question, f"after:{when}", "_add_day_time", [text, when, "?"])
            return self._ask("When should I remind you?", "when", "add_reminder", [text, "?"])
        if isinstance(r, Choose):
            return self._offer(f"When for '{text}'?", [
                (nice(o, self.clock.now()), "_add_at", [text, self._iso(o)]) for o in r.options])
        return self._add_at(text, self._iso(r.when))

    def _ask_text(self, when=""):
        return self._ask("What should I remind you about?", "text", "add_reminder", ["?", when])

    def _add_day_time(self, text, day, answer):
        """His answer may be a full time by itself or only complete the day he gave first."""
        now = self.clock.now()
        both = parse_when(f"{day} {answer}", now)
        return self.add_reminder(text, answer if isinstance(both, Ask) else f"{day} {answer}")

    def _passed(self, when):
        return datetime.fromisoformat(when) <= self.clock.now()

    def _add_at(self, text, when, link=""):
        if self._passed(when):
            return Outcome("ask", "That time has already passed. When should it be?")
        dt = datetime.fromisoformat(when)
        _, aid = self._logged("add_reminder", None, lambda: self.reminders.add(text, dt, link))
        return Outcome("done", f"Reminder set: '{text}', {nice(dt, self.clock.now())}.", undo_id=aid)

    def list_reminders(self):
        rows = self.reminders.open()
        self.db.set_state("last_list", [r["id"] for r in rows])
        if not rows:
            return Outcome("list", "No reminders set.")
        return Outcome("list", "\n".join(f"{n}. {self._label(r)}" for n, r in enumerate(rows, 1)))

    def _find(self, ref, method, args, question):
        """ref: 'last', a number from the last list shown, words, or None.
        Returns (row, None) or (None, Outcome)."""
        rows = self.reminders.open()
        if not rows:
            return None, Outcome("error", "There are no open reminders.")
        if isinstance(ref, str):
            ref = ref.strip()
            ref = "last" if ref.lower() == "last" else ref
            if re.fullmatch(r"#?\d+", ref):
                ref = int(ref.lstrip("#"))
        if isinstance(ref, int):
            shown = self.db.get_state("last_list", [])
            row = self.reminders.get(shown[ref - 1]) if 1 <= ref <= len(shown) else None
            if row and row["status"] in ("pending", "fired"):
                return row, None
            message = f"I don't have an open reminder number {ref}. {question}"
        elif ref in ("last", "", None):
            row = self.last_reminder()
            if row and ref == "last":
                return row, None
            message = question
        else:
            by_id = {str(r["id"]): r for r in rows}
            found = resolve(ref, [Item(k, r["text"], (r["text"],)) for k, r in by_id.items()])
            if isinstance(found, Match):
                return by_id[found.item.key], None
            if isinstance(found, Options):
                rows, message = [by_id[i.key] for i in found.items], question
            else:
                message = f"Nothing matches '{ref}'. {question}"
        return None, self._offer(message, [
            (self._label(r), method, [f"id:{r['id']}", *args]) for r in rows[:5]])

    def _target(self, ref, method, args, question):
        if isinstance(ref, str) and ref.startswith("id:"):  # only from our own options
            row = self.reminders.get(int(ref[3:]))
            if row and row["status"] in ("pending", "fired"):
                return row, None
            return None, Outcome("error", "That reminder is already closed.")
        return self._find(ref, method, args, question)

    @staticmethod
    def _clean(ref):
        """Refs from outside may never use the internal id: form."""
        return ref[3:] if isinstance(ref, str) and ref.startswith("id:") else ref

    def update_reminder(self, ref, when):
        return self._update(self._clean(ref), when)

    def offer_update(self, ref, when):
        """Asks before moving, for messages that only sounded like an edit."""
        row, _ = self._find(self._clean(ref), "_update", [when], "Which one should I move?")
        r = parse_when(when, self.clock.now(), base=self.reminders.due(row)) if row else None
        if not isinstance(r, Exact):
            return self.update_reminder(ref, when)   # these paths already ask
        return self._offer(f"Move '{row['text']}' to {nice(r.when, self.clock.now())}?", [
            ("Yes, move it", "_move_to", [row["id"], self._iso(r.when)]), ("No", "_nothing", [])], "confirm")

    def _update(self, ref, when):
        row, other = self._target(ref, "_update", [when], "Which one should I move?")
        if other:
            return other
        r = parse_when(when or "", self.clock.now(), base=self.reminders.due(row))
        if isinstance(r, Ask):
            return self._ask(r.question if when else f"Move '{row['text']}' to when?", "when", "_update",
                             [f"id:{row['id']}", "?"])
        if isinstance(r, Choose):
            return self._offer(f"Move '{row['text']}' to when?", [
                (nice(o, self.clock.now()), "_move_to", [row["id"], self._iso(o)]) for o in r.options])
        return self._move_to(row["id"], self._iso(r.when))

    def _move_to(self, rid, when):
        row = self.reminders.get(rid)
        if not row or row["status"] not in ("pending", "fired"):
            return Outcome("error", "That reminder is already closed.")
        if self._passed(when):
            return Outcome("ask", "That time has already passed. When should it be?")
        dt = datetime.fromisoformat(when)
        _, aid = self._logged("update_reminder", rid, lambda: self.reminders.move(rid, dt))
        return Outcome("done", f"Moved '{row['text']}' to {nice(dt, self.clock.now())}.", undo_id=aid)

    def snooze(self, minutes):
        """Typed snooze. Buttons on a fired reminder call snooze_id directly."""
        if not minutes:
            return self._offer("Snooze for how long?", [
                ("10 min", "snooze", [10]), ("30 min", "snooze", [30]), ("1 hour", "snooze", [60])])
        if not 0 < minutes <= 60 * 24 * 30:
            return Outcome("ask", "I can snooze for between 1 minute and 30 days.")
        fired = self.reminders.recently_fired(FIRED_WINDOW_MIN)
        if len(fired) == 1:
            return self.snooze_id(fired[0]["id"], minutes)
        rows = fired or self.reminders.upcoming(5)
        if not rows:
            return Outcome("error", "There are no reminders to snooze.")
        msg = ("Which one should I snooze?" if fired else
               f"Nothing went off in the last {FIRED_WINDOW_MIN} minutes. Push one of these back?")
        return self._offer(msg, [(self._label(r), "snooze_id", [r["id"], minutes]) for r in rows[:5]])

    def snooze_id(self, rid, minutes):
        row = self.reminders.get(rid)
        if not row or row["status"] not in ("pending", "fired"):
            return Outcome("error", "That reminder is already closed.")
        # Went off: count from now. Not yet due: push it back from its own time.
        start = self.clock.now() if row["status"] == "fired" else self.reminders.due(row)
        dt = start + timedelta(minutes=minutes)
        _, aid = self._logged("snooze_reminder", rid, lambda: self.reminders.move(rid, dt, True))
        return Outcome("done", f"Snoozed '{row['text']}' to {nice(dt, self.clock.now())}.", undo_id=aid)

    def fired_button(self, rid, due, act):
        """Buttons under a reminder that went off. `due` ties them to that one firing."""
        row = self.reminders.get(rid)
        if not row or row["status"] != "fired" or int(self.reminders.due(row).timestamp()) != due:
            return Outcome("error", "That one was already dealt with.")
        if act == "done":
            return self._close(rid, "done", "done_reminder", "Done")
        if act == "9am":
            when = (self.clock.now() + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
            _, aid = self._logged("snooze_reminder", rid, lambda: self.reminders.move(rid, when, True))
            return Outcome("done", f"Snoozed '{row['text']}' to {nice(when, self.clock.now())}.", undo_id=aid)
        return self.snooze_id(rid, int(act))

    def cancel_reminder(self, ref):
        return self._cancel(self._clean(ref))

    def _cancel(self, ref):
        row, other = self._target(ref, "_cancel", [], "Which one should I cancel?")
        if other:
            return other
        return self._offer(f"Cancel '{row['text']}', {self._when(row)}?", [
            ("Yes, cancel it", "_cancel_now", [row["id"]]), ("No, keep it", "_nothing", [])], "confirm")

    def _cancel_now(self, rid):
        return self._close(rid, "cancelled", "cancel_reminder", "Cancelled")

    def done_reminder(self, ref):
        return self._done(self._clean(ref))

    def _done(self, ref):
        if ref in (None, ""):
            fired = self.reminders.recently_fired(FIRED_WINDOW_MIN)
            if len(fired) == 1:
                ref = f"id:{fired[0]['id']}"
        row, other = self._target(ref, "_done", [], "Which one is done?")
        return other or self._close(row["id"], "done", "done_reminder", "Done")

    def _close(self, rid, status, tool, word):
        row = self.reminders.get(rid)
        if not row or row["status"] not in ("pending", "fired"):
            return Outcome("error", "That reminder is already closed.")
        _, aid = self._logged(tool, rid, lambda: self.reminders.set_status(rid, status))
        return Outcome("done", f"{word}: '{row['text']}'.", undo_id=aid)

    # --- names ---------------------------------------------------------------------
    def resolve_name(self, kind, typed, items):
        """For tickers and contacts. Returns (key, label) or an Outcome."""
        r = resolve(typed, items, self.aliases.get(kind))
        if isinstance(r, Match):
            return r.item.key, r.item.label
        if isinstance(r, NoMatch):
            return Outcome("error", f"I don't know '{typed}'.")
        return self._offer(f"Which '{typed}'?", [
            (i.label, "_learn", [kind, typed, i.key, i.label]) for i in r.items])

    def _learn(self, kind, typed, key, label):
        self.aliases.learn(kind, typed, key)
        return Outcome("done", f"Got it, '{typed}' means {label}.")

    def clear_chat(self, chat):
        self._chat = chat
        return self._offer("Delete all chat messages and the summary? Reminders, notes and saved facts stay. "
                           "This can't be undone.", [
            ("Yes, delete them", "_clear_chat_now", []), ("No, keep them", "_nothing", [])], "confirm")

    def _clear_chat_now(self):
        self._chat.clear()
        return Outcome("done", "Chat history deleted.")

    # --- notes -----------------------------------------------------------------------
    def add_note(self, text):
        text = " ".join((text or "").split())
        if not text:
            return self._ask("What should I note?", "text", "add_note", ["?"])
        now = to_db(self.clock.now())

        def insert():
            with self.db.tx() as c:
                return c.execute("INSERT INTO notes (text, created_at) VALUES (?,?)", (text, now)).lastrowid
        _, aid = self._logged("add_note", None, insert, "note")
        return Outcome("done", f"Noted: '{text}'.", undo_id=aid)

    def search_notes(self, query=""):
        rows = self.db.all("SELECT * FROM notes ORDER BY id DESC")
        wanted = [w for w in content(query or "") if w not in ("note", "notes", "all", "show", "my")]
        if wanted:
            scored = [(sum(has_word(w, tokens(r["text"])) for w in wanted), r) for r in rows]
            best = max((s for s, _ in scored), default=0)
            rows = [r for s, r in scored if s and s == best]
        rows = rows[:10]
        self.db.set_state("last_notes", [r["id"] for r in rows])
        if not rows:
            return Outcome("list", f"No notes about '{query}'." if wanted else "No notes yet.")
        return Outcome("list", "\n".join(
            f"{n}. {r['text']} ({nice(from_db(r['created_at'], self.clock.tz), self.clock.now())})"
            for n, r in enumerate(rows, 1)))

    def delete_note(self, number):
        ids = self.db.get_state("last_notes", [])
        row = self._row("note", ids[number - 1]) if 1 <= number <= len(ids) else None
        if not row:
            return Outcome("error", "I don't have a note with that number. Try /notes first.")
        return self._offer(f"Delete the note '{row['text']}'?", [
            ("Yes, delete it", "_delete_note_now", [row["id"]]), ("No, keep it", "_nothing", [])], "confirm")

    def _delete_note_now(self, nid):
        row = self._row("note", nid)
        if not row:
            return Outcome("error", "That note is already gone.")

        def delete():
            with self.db.tx() as c:
                c.execute("DELETE FROM notes WHERE id=?", (nid,))
        _, aid = self._logged("delete_note", nid, delete, "note")
        return Outcome("done", f"Deleted: '{row['text']}'.", undo_id=aid)

    # --- facts --------------------------------------------------------------------------
    def forget_fact(self, number):
        row = self.memory.by_number(number)
        if not row:
            return Outcome("error", "I don't have a fact with that number. Try /memory first.")
        return self._offer(f"Forget '{row['content']}'? This can't be undone.", [
            ("Yes, forget it", "_forget_now", [row["id"]]), ("No, keep it", "_nothing", [])], "confirm")

    def _forget_now(self, fid):
        self.memory.forget(fid)
        return Outcome("done", "Forgotten.")

    # --- prices ---------------------------------------------------------------------------
    def get_quote(self, company):
        company = " ".join((company or "").split())
        r = resolve(company, self.tickers, self.aliases.get("ticker"))
        if isinstance(r, Match):
            return self._quote_now(r.item.key, r.item.label)
        if isinstance(r, Options):
            return self._offer(f"Which '{company}'?", [
                (i.label, "_quote_pick", [company, i.key, i.label]) for i in r.items])
        learned = self.aliases.get("ticker").get(company.lower())
        if learned:
            return self._quote_now(learned, f"{company} ({learned})")
        return self._ask(f"I don't have '{company}' in my list. What's its NSE symbol?", "symbol",
                         "_quote_symbol", [company, "?"])

    def _quote_pick(self, typed, key, label):
        self.aliases.learn("ticker", typed, key)
        return self._quote_now(key, label)

    def _quote_symbol(self, typed, symbol):
        o = self._quote_now(f"{symbol}.NS", f"{typed} ({symbol}.NS)")
        if o.kind == "done":  # only learn symbols that really have a price
            self.aliases.learn("ticker", typed, f"{symbol}.NS")
        return o

    def _quote_now(self, symbol, label):
        try:
            return Outcome("done", quote_line(label, self._quote(symbol)))
        except ToolError as e:
            return Outcome("error", str(e))

    # --- web search --------------------------------------------------------------------------
    def web_search(self, query):
        """Leaves this machine, so he always sees the exact words first."""
        query = " ".join((query or "").split())[:200]
        if not query:
            return self._ask("What should I search for?", "text", "web_search", ["?"])
        if self._search is web_search:   # don't ask for a yes that can't work
            try:
                ready = search_key()
            except ToolError as e:
                return Outcome("error", str(e))
            if not ready:
                return Outcome("error", "Web search isn't set up yet. Copy secrets.example.toml to secrets.toml "
                                        "and add your key.", history="(Web search isn't available.)")
        warn = self.private_bits(query)
        note = f" Careful, it includes {', '.join(warn)}." if warn else ""
        return self._offer(f'Search the web for "{query}"?{note}', [
            ("Yes, search", "_search_now", [query]), ("No", "_nothing", [])], "confirm")

    def private_bits(self, text):
        found = []
        if re.search(r"\S+@\S+", text):
            found.append("an email address")
        if any(len(d) >= 6 for d in digits(re.sub(r"(?<=\d)[ -](?=\d)", "", text))):
            found.append("a long number")
        words = tokens(text)
        if "darren" in words or "dsouza" in words:
            found.append("your name")
        for r in self.db.all("SELECT name FROM contacts"):
            if any(w in words for w in tokens(r["name"]) if len(w) > 2):
                found.append(f"{r['name']}'s name")
        for f in self.db.all("SELECT content FROM facts WHERE sensitive=1 AND superseded_by IS NULL"):
            if sum(w in words for w in content(f["content"]) if len(w) > 3 and w != "darren") >= 2:
                found.append("something you told me that's marked sensitive")
                break
        return found

    def _search_now(self, query):
        try:
            results = self._search(query)
        except ToolError as e:
            return Outcome("error", str(e))
        if not results:
            return Outcome("done", f'Nothing came up for "{query}".')
        answer = read_results(self.brain, query, results) if self.brain else ""
        links = "\n".join(f"- {r['title']}\n  {r['url']}" for r in results)
        intro = f"From the search results: {answer}\n" if answer else f'Results for "{query}":\n'
        # `history` keeps web text out of later prompts.
        return Outcome("done", intro + links, history=f'(Showed web results for "{query}".)')

    # --- email drafts: written and shown, never sent -----------------------------------------------
    def draft_email(self, to, request):
        to = " ".join((to or "").split())
        if "@" in to:
            return self._write(to.split("@")[0], to, request)
        if not to:
            return self._write("", "", request)
        r = resolve(to, contact_items(self.db, "email"), self.aliases.get("contact"))
        if isinstance(r, Match):
            return self._write_to(int(r.item.key), request)
        if isinstance(r, Options):
            return self._offer(f"Which '{to}'?", [
                (i.label, "_write_to", [int(i.key), request]) for i in r.items]
                + [("Someone else", "_write", [to, "", request])])
        return self._write(to, "", request)

    def _write_to(self, cid, request):
        c = self.db.one("SELECT * FROM contacts WHERE id=?", (cid,))
        return self._write(c["name"], c["email"], request)

    def _write(self, name, email, request, previous=None, change=None):
        subject, body, check = write_email(self.brain, name, request, previous, change)
        if change:
            request = f"{request}\nThen: {change}"
        with self.db.tx() as c:
            c.execute("INSERT INTO drafts (to_name, to_email, subject, body, request, created_at) "
                      "VALUES (?,?,?,?,?,?)", (name, email, subject, body, request, to_db(self.clock.now())))
        to = f"{name} <{email}>" if email and name else email or (f"{name} (no address saved)" if name else "(nobody yet)")
        msg = f"Draft, not sent:\nTo: {to}\nSubject: {subject}\n\n{body}"
        if check:
            msg += f"\n\nCheck this, you didn't mention it: {', '.join(check)}"
        return Outcome("done", msg, draft=True, history=f"(Email draft for {name or 'nobody yet'}, not sent: \"{body[:600]}\")")

    # --- WhatsApp: prepared here, sent by him ----------------------------------------------------------
    def whatsapp(self, to, request, when=""):
        """`when` is an ISO time he may want to be reminded to send it."""
        to = " ".join((to or "").split())
        r = resolve(to, contact_items(self.db, "phone"), self.aliases.get("contact")) if to else NoMatch()
        if isinstance(r, Match):
            return self._text_to(int(r.item.key), request, when)
        if isinstance(r, Options):
            return self._offer(f"Which '{to}'?", [
                (i.label, "_text_to", [int(i.key), request, when]) for i in r.items]
                + [("Someone else", "_text", [to, "", request, when])])
        return self._text(to, "", request, when)

    def _text_to(self, cid, request, when="", exact=None):
        c = self.db.one("SELECT * FROM contacts WHERE id=?", (cid,))
        return self._text(c["name"], c["phone"], request, when, exact=exact)

    def _text(self, name, phone, request, when="", previous=None, change=None, exact=None):
        text, check = (exact, []) if exact else write_text(self.brain, name, request, previous, change)
        with self.db.tx() as c:
            c.execute("INSERT INTO drafts (channel, to_name, to_email, phone, subject, body, request, created_at) "
                      "VALUES ('whatsapp',?,'',?,'',?,?,?)",
                      (name, phone, text, f"{request}\nThen: {change}" if change else request, to_db(self.clock.now())))
        link = whatsapp_link(phone, text)
        msg = f"WhatsApp for {name or 'someone'}, not sent:\n\n{text}"
        if check:
            msg += f"\n\nCheck this, you didn't mention it: {', '.join(check)}"
        if not phone:
            msg += "\n\n(No number saved, so WhatsApp will ask which chat.)"
        history = f"(WhatsApp message for {name or 'someone'}, not sent yet: \"{text}\")"
        if when and not self._passed(when):
            at = nice(datetime.fromisoformat(when), self.clock.now())
            o = self._offer(msg, [(f"Remind me {at}", "_add_at", [f"WhatsApp {name or 'message'}: {text}", when, link])])
            o.link, o.history, o.draft = link, history, True
            return o
        return Outcome("done", msg, history=history, link=link, draft=True)

    # --- the draft on screen ---------------------------------------------------------------------------
    def current_draft(self):
        """What "it" means in "send it" and "make it shorter": the newest draft, or a message she wrote
        out in quotes while chatting. None after half an hour."""
        since = to_db(self.clock.now() - timedelta(minutes=DRAFT_MIN))
        d = self.db.one("SELECT * FROM drafts WHERE created_at>=? ORDER BY id DESC LIMIT 1", (since,))
        rows = self.db.all("SELECT role, content, created_at FROM messages WHERE created_at>=? ORDER BY id DESC LIMIT 4", (since,))
        for r in rows:
            if d and r["created_at"] <= d["created_at"]:
                break
            text = drafts.quote_in(r["content"])
            if r["role"] == "assistant" and text and not r["content"].startswith("("):
                keep = {k: d[k] for k in ("to_name", "to_email", "phone")} if d else dict(to_name="", to_email="", phone="")
                return {**keep, "channel": "whatsapp", "subject": "", "body": text, "request": "(a message written together in chat)"}
        return d

    def edit_draft(self, change):
        d = self.current_draft()
        quote = drafts.quote_in(change)
        if quote:       # he pasted the version he means
            d = {**(d or dict(to_name="", to_email="", phone="", channel="whatsapp", subject="", request="")), "body": quote}
            change = drafts.without_quote(change)
        if not d:
            return Outcome("error", "I don't have a recent draft to change.")
        change = expand(change)
        if d["channel"] == "whatsapp":
            return self._text(d["to_name"], d["phone"], d["request"], previous=d["body"], change=change)
        return self._write(d["to_name"], d["to_email"], d["request"], d, change)

    def send_draft(self, to="", channel=""):
        """Puts the current draft, word for word, behind a button. He does the sending."""
        d = self.current_draft()
        if not d:
            return Outcome("error", "I don't have a recent message to send. Tell me who it's for and what it should say.")
        if (channel or d["channel"]) == "email":
            return Outcome("done", "I can't send emails yet. You can copy the draft, or say \"send it on WhatsApp\".")
        if not to:
            phone = d["phone"] or next((c["phone"] for c in self.db.all("SELECT name, phone FROM contacts")
                                        if d["to_name"] and c["name"] == d["to_name"]), "")
            return self._text(d["to_name"] or "", phone, d["request"], exact=d["body"])
        r = resolve(to, contact_items(self.db, "phone"), self.aliases.get("contact"))
        if isinstance(r, Match):
            return self._text_to(int(r.item.key), d["request"], exact=d["body"])
        if isinstance(r, Options):
            return self._offer(f"Which '{to}'?", [
                (i.label, "_text_to", [int(i.key), d["request"], "", d["body"]]) for i in r.items]
                + [("Someone else", "_text", [to, "", d["request"], "", None, None, d["body"]])])
        return self._text(to, "", d["request"], exact=d["body"])

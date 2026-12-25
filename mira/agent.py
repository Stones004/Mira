"""One message in, what to show out. Used by the terminal now and Telegram later."""
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field

from .assistant import NO, YES, Outcome
from .brain import BrainError, BrainUnavailable, NotReady
from .clock import to_db
from .context import MessageTooLong
from .planner import FOREIGN, HISTORY, REMIND, make_plan
from .text import looks_pasted

log = logging.getLogger("mira")
REVISE = re.compile(r"\b(formal|informal|shorter|longer|polite\w*|friendl\w*|rewrite|reword|change|add|remove|"
                    r"make it|mention|tone|instead|also say|tell (?:him|her|them))\b", re.I)
UNDO = re.compile(r"^\W*(?:undo|undo (?:that|it))\W*$", re.I)
SECRET_KEY = re.compile(r"\b(?:tvly|sk|ghp|AIza)[-_][\w-]{8,}|\b\d{5,}:[\w-]{30,}")   # API keys, bot tokens
DONE = re.compile(r"^\W*(?:done|finished|did it)\W*$", re.I)


@dataclass
class Turn:
    outcomes: list = field(default_factory=list)
    say: str = ""          # Mira's own words
    problem: str = ""      # shown in brackets


class Agent:
    def __init__(self, assistant, chat, brain, clock):
        self.a, self.chat, self.brain, self.clock = assistant, chat, brain, clock
        self.db = assistant.db
        self.busy = False
        self.last_active = time.monotonic()

    # --- entry points ---------------------------------------------------------
    def handle(self, message, forwarded=False):
        message = message.strip()
        self.busy, self._plan_trace = True, {}
        turn = None
        try:
            turn = self._forwarded(message) if forwarded else self._handle(message)
            return turn
        except NotReady as e:
            return Turn(problem=str(e))
        except BrainUnavailable as e:
            return Turn(problem=f"I can't reach the model. Is the LM Studio server running? {e}")
        except BrainError as e:
            return Turn(problem=f"The model returned an error, so I did nothing more. {e}")
        except MessageTooLong as e:
            return Turn(problem=str(e))
        finally:
            if turn and not SECRET_KEY.search(message):
                self._remember_turn(message, turn)
            self.busy, self.last_active = False, time.monotonic()

    def press(self, token, index):
        """A button, or the number of an option."""
        self.busy, self._plan_trace = True, {}
        try:
            self.a.new_turn()
            if not token or token != self.a.pending_token():
                return Turn([Outcome("error", "Those options have expired. Ask me again.")])
            text = f"(chose option {index + 1})"
            turn = self._finish(text, [self._try(lambda: self.a.choose(token, index))], learn=False)
            self._remember_turn(text, turn)
            return turn
        finally:
            self.busy, self.last_active = False, time.monotonic()

    # --- /wrong ------------------------------------------------------------------
    def _remember_turn(self, message, turn):
        turns = self.db.get_state("last_turns", [])
        turns.append({"message": message, **self._plan_trace,
                      "shown": [o.message[:600] for o in turn.outcomes], "said": turn.say[:600]})
        self.db.set_state("last_turns", turns[-3:])

    def mark_wrong(self, note=""):
        """Keeps the last exchange, so a real mistake can be looked at later. Stays in the local database."""
        turns = self.db.get_state("last_turns", [])
        if not turns:
            return Outcome("error", "There's nothing recent to mark.")
        # After a tapped option, the message that led to it is the interesting one.
        i = len(turns) - 1
        while i > 0 and turns[i]["message"].startswith("(chose option"):
            i -= 1
        with self.db.tx() as c:
            c.execute("INSERT INTO mistakes (created_at, message, note, trace) VALUES (?,?,?,?)",
                      (to_db(self.clock.now()), turns[i]["message"], note.strip(),
                       json.dumps(turns[i:], ensure_ascii=False)))
        tip = "" if note.strip() else " Next time you can add what should have happened: /wrong it should be 9 pm"
        return Outcome("done", f"Marked as wrong: '{turns[i]['message'][:80]}'. Nothing was undone.{tip}")

    def wrong_list(self):
        rows = self.db.all("SELECT * FROM mistakes ORDER BY id")
        self.db.set_state("last_mistakes", [r["id"] for r in rows])
        return "\n".join(f"{n}. {r['message'][:80]}" + (f" -> {r['note']}" if r["note"] else "")
                         for n, r in enumerate(rows, 1)) or "Nothing marked as wrong."

    def wrong_delete(self, n):
        ids = self.db.get_state("last_mistakes", [])
        if not 1 <= n <= len(ids):
            return "Try /wrong list first."
        with self.db.tx() as c:
            c.execute("DELETE FROM mistakes WHERE id=?", (ids[n - 1],))
        return "Removed."

    def _forwarded(self, message):
        """Someone else's words: she can talk about them, but they never act, answer a question or teach her."""
        self.a.new_turn()
        reply = self.chat.say(FOREIGN + message, learn=False)
        return Turn([], reply.text)

    # --- one turn -----------------------------------------------------------------
    def _handle(self, message):
        self.a.new_turn()
        if SECRET_KEY.search(message):   # never sent to the model or saved
            return Turn([Outcome("error", "That looks like a secret key, so I didn't read or save it. "
                                          "Keys only go in secrets.toml, never in chat.")])
        answered = self._try(lambda: self.a.answer(message))
        if answered:
            return self._finish(message, [answered], learn=False)

        skipped = []
        waiting, queue = self.a.drop_pending(), self.db.get_state("queue", [])
        self.db.set_state("queue", None)
        if queue:
            skipped.append(Outcome("done", f"(I left {len(queue)} earlier request{'s' * (len(queue) > 1)} undone. "
                                           "Ask again if you still want it.)"))
        elif waiting and (YES.match(message) or NO.match(message)):
            waiting = None

        if UNDO.match(message):
            return self._finish(message, [*skipped, self.a.undo()], learn=False)
        if DONE.match(message) and self.a.reminders.recently_fired(30):
            return self._finish(message, [*skipped, self.a.done_reminder(None)], learn=False)
        # A bare yes or no with nothing waiting is conversation, never a reason to act.
        if not (YES.match(message) or NO.match(message) or looks_pasted(message)):
            if self.a.recent_draft() and (self._last_tool("draft_email") or self._last_tool("whatsapp")) and REVISE.search(message) \
                    and not re.search(rf"\b(?:{REMIND}|note|search|price)\b", message, re.I) \
                    and not re.search(r"\b(?:e-?mail|mail|draft)\s+(?:\w+\s+)?to\b|\bwhats\s?app\b", message, re.I):
                return self._finish(message, [self._try(lambda: self.a.redraft(message))], tool="whatsapp" if self.a.recent_draft()["channel"] == "whatsapp" else "draft_email")
            plan = self._plan(message)
            if plan.tasks or plan.messages:
                self.db.set_state("queue", [[t.tool, t.args, t.offer] for t in plan.tasks])
                first = [*skipped, *(Outcome("done", m) for m in plan.messages)]
                return self._finish(message, first, mixed=len(message.split()) >= 12)
        if self.db.get_state("failed_turn") == self.a.turn - 1 and (YES.match(message) or NO.match(message)):
            return Turn([*skipped, Outcome("done", "Nothing is waiting for an answer, because that last one didn't work.")])
        reply = self.chat.say(message)
        return Turn(skipped, reply.text + (" [cut off]" if reply.truncated else ""))

    def _plan(self, message):
        last = self.a.last_reminder()
        recent = self.db.all("SELECT text FROM notes ORDER BY id DESC LIMIT 3")
        history = [{"role": m["role"], "content": m["content"][:300]} for m in self.chat.recent()[-HISTORY:]]
        plan = make_plan(
            self.brain, message, self.clock.now(), history=history, hint=self.a.planner_hint(message),
            last_reminder={"text": last["text"], "due": self.a.reminders.due(last)} if last else None,
            last_tool=self._last_tool(), notes=[n["text"] for n in recent],
            open_reminders=[r["text"] for r in self.a.reminders.open()])
        self._plan_trace = {"model": plan.raw, "kept": [[t.tool, t.args, t.offer] for t in plan.tasks],
                            "dropped": plan.dropped}
        return plan

    def _last_tool(self, name=None):
        t = self.db.get_state("last_tool")
        if not t or self.a.turn - t["turn"] > 2 or name and t["tool"] != name:
            return None
        return t

    def _finish(self, message, outcomes, learn=True, mixed=False, tool=None):
        """Runs what is queued until something needs his answer, then saves the exchange."""
        outcomes = [o for o in outcomes if o]
        if not any(self._waiting(o) for o in outcomes):
            outcomes += self._run_queue()
        elif tool is None:
            tool = "keep"
        if tool and tool != "keep":
            self.db.set_state("last_tool", {"tool": tool, "args": {}, "turn": self.a.turn})
        if any(o.kind == "error" for o in outcomes):
            self.db.set_state("failed_turn", self.a.turn)
        shown = "\n".join(o.history or o.message for o in outcomes)
        say = ""
        if mixed and not any(self._waiting(o) or o.kind == "error" for o in outcomes):
            say = self.chat.remark(message, shown)
        if not any(o.message == "Chat history deleted." for o in outcomes):
            self.chat.save(message, "\n".join(filter(None, [shown, say])), learn=learn)
        return Turn(outcomes, say)

    @staticmethod
    def _waiting(o):
        return o.kind in ("choose", "confirm", "ask")

    def _run_queue(self):
        done = []
        queue = self.db.get_state("queue", [])
        while queue:
            tool, args, offer = queue.pop(0)
            # Saved before running, so nothing can run twice after a crash.
            self.db.set_state("queue", queue or None)
            self.db.set_state("last_tool", {"tool": tool, "args": args, "turn": self.a.turn})
            o = self._try(lambda: self._offer(tool, args) if offer else self._run(tool, args))
            done.append(o)
            if self._waiting(o):
                break
        return done

    def _run(self, tool, a):
        x = self.a
        return {
            "add_reminder": lambda: x.add_reminder(a["text"], a["when"]),
            "list_reminders": lambda: x.list_reminders(),
            "update_reminder": lambda: x.update_reminder(a["ref"], a["when"]),
            "cancel_reminder": lambda: x.cancel_reminder(a["ref"]),
            "snooze_reminder": lambda: x.snooze(a["minutes"]),
            "add_note": lambda: x.add_note(a["text"]),
            "search_notes": lambda: x.search_notes(a["query"]),
            "get_quote": lambda: x.get_quote(a["company"]),
            "web_search": lambda: x.web_search(a["query"]),
            "whatsapp": lambda: x.whatsapp(a["to"], a["request"], a["when"]),
            "draft_email": lambda: x.draft_email(a["to"], a["request"]),
        }[tool]()

    def _offer(self, tool, a):
        if tool == "update_reminder":
            return self.a.offer_update(a["ref"], a["when"])
        if tool == "add_note":
            return self.a._offer("Do you want me to keep that?", [
                ("Save as a note", "add_note", [a["text"]]), ("Just chatting", "_nothing", [])])
        return self.a._offer(f"Want a reminder: '{a['text']}', {a['when']}?", [
            ("Yes, remind me", "add_reminder", [a["text"], a["when"]]), ("No", "_nothing", [])], "confirm")

    @staticmethod
    def _try(fn):
        """A tool that fails says so; it never takes the other requests down with it."""
        try:
            return fn()
        except NotReady as e:
            return Outcome("error", str(e))
        except BrainUnavailable:
            return Outcome("error", "I couldn't reach the model for that one.")
        except BrainError as e:
            return Outcome("error", f"That one didn't work: {e}")


class Background(threading.Thread):
    """Memory and summaries, only while he isn't waiting for anything."""

    IDLE, RETRY = 3, 60

    def __init__(self, agent, memory, tell, engine=None):
        super().__init__(daemon=True, name="mira-background")
        self.engine, self.looked = engine, time.monotonic()
        self.agent, self.memory, self.tell = agent, memory, tell
        self.stop = threading.Event()

    def step(self):
        """One piece of work. True if there may be more."""
        db = self.memory.db
        row = db.one("SELECT id, content FROM messages WHERE role='user' AND extracted=0 ORDER BY id LIMIT 1")
        if not row:
            return self.agent.chat.summarise()
        try:
            saved = self.memory.learn(row["content"])
        except BrainError as e:
            log.info("Memory step skipped one message: %s", e)
            saved = []
        with db.tx() as c:
            c.execute("UPDATE messages SET extracted=1 WHERE id=?", (row["id"],))
        if saved:
            self.tell(saved)
        return True

    def run(self):
        wait = 1
        while not self.stop.wait(wait):
            wait = 1
            if self.agent.busy or time.monotonic() - self.agent.last_active < self.IDLE:
                continue
            if self.engine and time.monotonic() - self.looked > 60:
                self.looked = time.monotonic()
                try:
                    self.engine.close_if_idle()
                except Exception:
                    log.exception("Closing LM Studio failed")
            try:
                self.step()
            except BrainUnavailable:
                wait = self.RETRY    # stays queued in the database
            except Exception:
                log.exception("Background step failed")
                wait = self.RETRY
        self.memory.db.close()

"""Terminal front end. Normal sentences go to the agent; slash commands work without the model."""
import argparse
import logging
import re
import socket
import sys
import threading
import time

from . import config as cfgmod
from . import telegram
from .agent import Agent, Background
from .assistant import Assistant
from .autostart import autostart
from .brain import BrainPool, BrainUnavailable, FakeBrain, LMStudioBrain, NotReady
from .chat import Chat
from .clock import Clock
from .context import TokenCounter
from .db import Database
from .engine import Engine, ManagedBrain
from .memory import Memory
from .reminders import Firing, start_scheduler
from .resolver import load_tickers
from .timeparse import parse_minutes
from .tools import ToolError, clean_phone, search_key

HELP = """Just type normally, for example:
  remind me tomorrow 7 pm to call mom       make it 8 instead
  note that the projector remote is in the second drawer
  how is Infosys doing                      search for biryani near Koramangala
  draft an email to Priya about the delay   whatsapp Priya that I'm late
A number, "yes" or "no" answers the question just shown.

/reminders  /notes [words]  /memory         what is saved
/notes delete 2                             /memory forget 2   /memory edit 2 new text
/contacts   /contact add Priya Rao p@x.com  (or a phone number)  /contact remove 2
/undo  /done 1  /snooze 20 min              /remind text | when   /move 1 | when   /cancel 1
/new (summarise and start fresh)            /summary   /quit
/clear (delete the chat history)
/wrong what should have happened            marks her last answer as a mistake
/wrong list   /wrong delete 1
/status (model and memory)   /wake (load the model)   /sleep (unload it and close LM Studio)"""


class Terminal:
    def __init__(self, cfg, db, clock, brain, out=print, engine=None, **tools):
        self.memory = Memory(db, clock, brain)
        self.a = Assistant(db, clock, brain, load_tickers(cfgmod.ROOT / "data" / "tickers.csv"),
                           memory=self.memory, **tools)
        self.chat = Chat(cfg, db, clock, brain, TokenCounter(), self.a, self.memory)
        self.agent = Agent(self.a, self.chat, brain, clock)
        self.db, self.out, self.engine = db, out, engine
        if engine:
            engine.on_wake = lambda: self.out("(waking up the model, this can take up to a minute)")
        self.token = None

    def notify(self, row, late):
        self.out(f"\a\n⏰ {row['text']}" + (" (late, I was off)" if late else "")
                 + (f"\n   Open in WhatsApp: {row['link']}" if row["link"] else "") + "\n   /done or /snooze 10 min")

    def remembered(self, facts):
        self.out("\n🧠 Remembered: " + "; ".join(facts) + "\n   /memory to change it")

    def show_turn(self, t):
        for o in t.outcomes:
            self.show(o)
        if t.say:
            self.out(f"Mira: {t.say}")
        if t.problem:
            self.out(f"[{t.problem}]")

    def show(self, o):
        self.out(o.message)
        for n, label in enumerate(o.options, 1):
            self.out(f"  {n}) {label}")
        self.token = o.token
        if o.link:
            self.out(f"  Open in WhatsApp: {o.link}")
        if o.undo_id:
            self.out("  (/undo to reverse)")

    def handle(self, line):
        """False means quit."""
        line = line.strip()
        if not line:
            return True
        if line.isdigit() and self.token and self.token == self.a.pending_token():
            token, self.token = self.token, None
            self.show_turn(self.agent.press(token, int(line) - 1))
            return True
        self.token = None
        if not line.startswith("/"):
            self.show_turn(self.agent.handle(line))
            return True
        self.a.new_turn()
        cmd, _, arg = line.partition(" ")
        left, _, right = (p.strip() for p in arg.partition("|"))
        match cmd.lower():
            case "/quit" | "/exit":
                return False
            case "/remind" if left and right:
                self.show(self.a.add_reminder(left, right))
            case "/remind":
                self.out("Use: /remind call mom | tomorrow 7 pm")
            case "/reminders":
                self.show(self.a.list_reminders())
            case "/move" if left and right:
                self.show(self.a.update_reminder(left, right))
            case "/move":
                self.out("Use: /move last | 8   or   /move 2 | tomorrow 9 am")
            case "/snooze":
                minutes = parse_minutes(arg) if arg.strip() else 0
                if minutes is None:
                    self.out("I didn't get that length. Try: /snooze 20 min")
                else:
                    self.show(self.a.snooze(minutes))
            case "/cancel":
                self.show(self.a.cancel_reminder(left or None))
            case "/done":
                self.show(self.a.done_reminder(left or None))
            case "/undo":
                self.show(self.a.undo())
            case "/notes":
                word, _, n = arg.strip().partition(" ")
                if word == "delete" and n.strip().isdigit():
                    self.show(self.a.delete_note(int(n)))
                else:
                    self.show(self.a.search_notes(arg))
            case "/memory":
                self._memory(arg.strip())
            case "/contact" | "/contacts":
                self._contacts(arg.strip())
            case "/new":
                empty = not self.chat.recent()
                ok = empty or self.chat.summarise(force=True)
                self.out("Fresh start." if ok else "I couldn't summarise, so I kept the chat as it is.")
            case "/clear":
                self.show(self.a.clear_chat(self.chat))
            case "/status" | "/wake" | "/sleep":
                self._engine(cmd.lower())
            case "/wrong":
                word, _, n = arg.strip().partition(" ")
                if word == "list" and not n:
                    self.out(self.agent.wrong_list())
                elif word == "delete" and n.strip().isdigit():
                    self.out(self.agent.wrong_delete(int(n)))
                else:
                    self.show(self.agent.mark_wrong(arg))
            case "/summary":
                self.out(self.chat.summary() or "No summary yet.")
            case "/help":
                self.out(HELP)
            case _:
                self.out("I don't know that command. Try /help.")
        return True

    def _engine(self, cmd):
        if not self.engine:
            self.out("I'm not managing the model (manage_model is off).")
            return
        self.agent.busy = True    # keeps the background step out of the way
        try:
            if cmd == "/sleep":
                self.out(self.engine.sleep())
            elif cmd == "/status":
                self.out(self.engine.status())
            else:
                self.engine.checked = float("-inf")
                self.engine.ensure()
                self.out("I'm awake.")
        except NotReady as e:
            self.out(str(e))
        finally:
            self.agent.busy = False

    def _memory(self, arg):
        word, _, rest = arg.partition(" ")
        n, _, text = rest.strip().partition(" ")
        if not arg:
            self.out(self.memory.listing())
        elif word == "forget" and n.isdigit():
            self.show(self.a.forget_fact(int(n)))
        elif word == "edit" and n.isdigit() and text.strip():
            row = self.memory.by_number(int(n))
            if row:
                self.memory.edit(row["id"], text)
            self.out("Changed." if row else "I don't have a fact with that number. Try /memory first.")
        else:
            self.out("Use: /memory   /memory forget 2   /memory edit 2 new text")

    def _contacts(self, arg):
        rows = self.db.all("SELECT * FROM contacts ORDER BY name, id")
        word, _, rest = arg.partition(" ")
        m = re.fullmatch(r"(.*?\S)\s+(\S+@\S+\.\S+|\+?[\d(][\d\s().-]{6,}\d)", rest.strip())
        phone = clean_phone(m[2]) if m and "@" not in m[2] else ""
        show = lambda r: f"{r['name']}" + "".join(f", {v}" for v in (r["email"], r["phone"] and "+" + r["phone"]) if v)
        if not arg:
            self.out("\n".join(f"{n}. {show(r)}" for n, r in enumerate(rows, 1))
                     or "No contacts yet. /contact add Priya Rao p@x.com   or   /contact add Priya Rao 98765 43210")
        elif word == "add" and m and (phone or "@" in m[2]):
            field, value = ("phone", phone) if phone else ("email", m[2])
            old = next((r for r in rows if r["name"].lower() == m[1].lower()), None)
            with self.db.tx() as c:
                if old:   # same name: add the missing detail, or replace the old one
                    c.execute(f"UPDATE contacts SET {field}=? WHERE id=?", (value, old["id"]))
                else:
                    c.execute(f"INSERT INTO contacts (name, {field}, source) VALUES (?,?,'typed')", (m[1], value))
            row = self.db.one("SELECT * FROM contacts WHERE lower(name)=lower(?)", (m[1],))
            self.out(f"{'Updated' if old else 'Added'} {show(row)}.")
        elif word == "add" and m:
            self.out("That number doesn't look right. Use 10 digits, or + and the country code.")
        elif word == "remove" and rest.strip().isdigit() and 1 <= int(rest) <= len(rows):
            r = rows[int(rest) - 1]
            with self.db.tx() as c:
                c.execute("DELETE FROM contacts WHERE id=?", (r["id"],))
            self.out(f"Removed {show(r)}.")
        else:
            self.out("Use: /contacts   /contact add Priya Rao p@x.com   /contact add Priya Rao 98765 43210   /contact remove 2")


PORT = 47613


def only_one(port=PORT):
    """Two copies would fire every reminder twice. The port is only held, never listened on, and is
    released even after a crash."""
    s = socket.socket()
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        s.bind(("127.0.0.1", port))
        return s
    except OSError:
        s.close()
        return None


def stop_file():
    return cfgmod.ROOT / "data" / "stop"


def watch_for_stop(stop, every=1.0):
    """`--stop` leaves a file. (Connecting to the port instead would keep it busy for a minute afterwards.)"""
    stop_file().unlink(missing_ok=True)

    def loop():
        while not stop_file().exists():
            time.sleep(every)
        stop_file().unlink(missing_ok=True)
        stop()
    threading.Thread(target=loop, daemon=True, name="mira-stop").start()


def ask_to_stop(port=PORT, wait=75):
    def running():
        lock = only_one(port)
        if lock:
            lock.close()
        return not lock
    if not running():
        return "Mira isn't running."
    stop_file().parent.mkdir(exist_ok=True)
    stop_file().touch()
    end = time.monotonic() + wait
    while time.monotonic() < end:   # she finishes the check she's in
        if not running():
            return "Mira has stopped."
        time.sleep(0.5)
    stop_file().unlink(missing_ok=True)
    return "She didn't stop. If she's open in a window, press Ctrl+C there."


def setup_logging(background):
    if not background:
        logging.basicConfig(level=logging.WARNING, format="[%(levelname)s] %(message)s")
        return
    from logging.handlers import RotatingFileHandler
    path = cfgmod.ROOT / "data" / "mira.log"
    path.parent.mkdir(exist_ok=True)
    h = RotatingFileHandler(path, maxBytes=300_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, handlers=[h], format="%(asctime)s %(levelname)s %(message)s")


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m mira")
    p.add_argument("--fake", action="store_true", help="slash commands only, no model (separate database)")
    p.add_argument("--check", action="store_true", help="test the setup without loading the model")
    p.add_argument("--telegram", action="store_true", help="talk to her through your Telegram bot")
    p.add_argument("--telegram-setup", action="store_true", help="find your Telegram user ID")
    p.add_argument("--background", action="store_true", help="with --telegram: no window, log to data/mira.log")
    p.add_argument("--stop", action="store_true", help="stop the Mira that runs in the background")
    p.add_argument("--autostart", choices=["on", "off", "status"], help="start in the background when you log in")
    args = p.parse_args(argv)
    if args.fake and (args.telegram or args.telegram_setup):
        p.error("--fake can't be combined with Telegram")
    if args.background and not args.telegram:
        p.error("--background needs --telegram")
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    setup_logging(args.background)
    say = (lambda m: logging.getLogger("mira").error(m)) if args.background else print
    if args.stop:
        print(ask_to_stop())
        return 0
    if args.autostart:
        print(autostart(args.autostart))
        return 0
    engine = None
    try:
        if args.fake:
            cfg = cfgmod.Config(brains=(), database=cfgmod.ROOT / "data" / "fake.db")
            brain = FakeBrain()
        else:
            cfg = cfgmod.load_config()
            brains = [LMStudioBrain(b) for b in cfg.brains]
            if cfg.manage_model:
                engine = Engine(cfg, cfg.brains[0])
                brains[0] = ManagedBrain(brains[0], engine)
            brain = BrainPool(brains)
        cfg.persona()
    except cfgmod.ConfigError as e:
        say(f"Setup problem: {e}")
        return 2
    if args.check:
        return check_setup(cfg, brain, engine, args.fake)

    lock = None
    if not args.fake:
        lock = only_one()
        if not lock:
            say("Mira is already running. Stop her first: python -m mira --stop")
            return 2
    if args.telegram_setup:
        return telegram.setup()
    db = Database(cfg.database)
    try:
        term = (telegram.connect(cfg, db, Clock(cfg.timezone), brain, engine=engine) if args.telegram else
                Terminal(cfg, db, Clock(cfg.timezone), brain, engine=engine))
    except (cfgmod.ConfigError, telegram.TelegramError) as e:
        say(f"Setup problem: {e}")
        db.close()
        return 2
    if args.telegram:
        watch_for_stop(term.stopped.set)
    print(f"Mira ({term.chat.persona_name}{', FAKE model' if args.fake else ''}). "
          + ("Listening on Telegram. Keep this window open; Ctrl+C stops her." if args.telegram else "/help for commands."))
    sched = start_scheduler(Firing(term.a.reminders, term.notify, cfg.nag_minutes, cfg.nag_max),
                            cfg.reminder_check_seconds)
    background = Background(term.agent, term.memory, term.remembered, engine)
    if not args.fake:
        background.start()
    status = 0
    try:
        if args.telegram:
            term.run()
        else:
            while term.handle(input("> ")):
                pass
    except (EOFError, KeyboardInterrupt):
        print()
    except telegram.TelegramError as e:
        say(f"Telegram stopped: {e}")
        status = 1
    except Exception:
        logging.getLogger("mira").exception("Mira stopped unexpectedly")
        status = 1
    finally:
        background.stop.set()
        if background.is_alive():
            background.join(timeout=5)
        sched.shutdown(wait=True)
        db.close()
        if engine:
            try:
                engine.close_if_idle(now=True)
            except Exception:
                logging.getLogger("mira").exception("Closing LM Studio failed")
        if lock:
            lock.close()
    return status


def check_setup(cfg, brain, engine, fake):
    if fake:
        print("--check needs the real setup, so leave out --fake.")
        return 2
    ok = True
    for b, bc in zip(brain.brains, cfg.brains):
        try:
            ids = b.models()
            found = bc.model in ids
            ok &= found
            print(f"{b.name}: reachable. Model '{bc.model}' "
                  + ("found." if found else f"NOT found. Available: {', '.join(ids) or 'none'}"))
        except BrainUnavailable as e:
            if engine and b is brain.brains[0]:
                print(f"{b.name}: LM Studio's server is off. She starts it when she needs the model.")
            else:
                ok = False
                print(f"Not reachable: {e}")
    try:
        if engine:
            engine.lms()
            print(engine.status())
        print("Web search: " + ("key found (not tested)." if search_key() else "no key yet, see README.md."))
        token, user = telegram.settings()
        print("Telegram: " + ("token and user ID found (not tested)." if token and user else
                              "token found, but no user ID yet: run --telegram-setup." if token else "not set up yet, see README.md."))
    except (ToolError, cfgmod.ConfigError, NotReady) as e:
        ok = False
        print(e)
    return 0 if ok else 1
